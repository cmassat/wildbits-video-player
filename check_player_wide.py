#!/usr/bin/env python3
"""Check the player's 320x88 F256BMV2/V3 path in its real machine code.

    check_player_wide.py [--cpu-dir DIR]

Assembles main.asm and runs it on the 65816 emulator from the sibling smw
project (tools/emu), as check_player_rle.py does for 320x176. Checked:

  - read_header accepts F256BMV2/V3 at 320x88 (60-sector raw frames) and
    rejects other sizes; a 320x176 header read afterwards restores 115
  - decode_row2 on its own: random pictures and skip masks, packets that
    cross stored rows, a literal across the bank boundary (stored row 86),
    long fills and long skips -- every stored row lands in both bitmap rows,
    nothing outside the picture is written, with vsync_irq interrupting
  - malformed streams (overrun, short, input left over, bad skips) fail
  - mixed raw and RLE frames through load_frame into both buffers
  - the V3 play loop: full, raw, delta and hold frames flip in order to
    exactly their pictures at a slow clock and at clocks where every frame
    is late, never dropping one
  - frame headers sized for 320x176 are rejected in a 320x88 file

It does not time anything: hardware playback is the measurement.
"""

import argparse
import random
import struct
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from rle128 import decode, encode, encode_skip  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__,
                             formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--cpu-dir", type=Path,
                default=HERE.parent / "smw/tools/emu")
args = ap.parse_args()
if not (args.cpu_dir / "cpu65816.py").exists():
    ap.error("specify --cpu-dir containing cpu65816.py")
sys.path.insert(0, str(args.cpu_dir))
from cpu65816 import CPU  # noqa: E402

scratch = tempfile.TemporaryDirectory(prefix="player-wide-check-")
tmp = Path(scratch.name)
subprocess.run(["64tass", "--quiet", "--m65816", "--c256-pgz",
                "--output-exec=start", "--vice-labels-numeric",
                "--labels=" + str(tmp / "labels"), "-Wno-portable",
                "-o", str(tmp / "test.pgz"), str(HERE / "main.asm")], check=True)
labels = {}
for line in (tmp / "labels").read_text().splitlines():
    _, addr, name = line.split()
    labels[name.lstrip(".").replace(":", ".")] = int(addr, 16)
image = (tmp / "test.pgz").read_bytes()

W, H = 320, 88
RAW = W * H                                     # stored bytes
SHOWN = RAW * 2                                 # bitmap bytes, rows doubled
TOP_OFF = 32 * 320
BMBUF = (labels["BMBUF0"], labels["BMBUF1"])
PACKED_BUF = labels["PACKED_BUF"]
PAL_STAGE = labels["PAL_STAGE"]
RING = labels["RING"]
SPI_CTRL, SPI_DATA = labels["sd.SPI_CTRL"], labels["sd.SPI_DATA"]
INT_PENDING0 = labels["irq.INT_PENDING0"]
SOF_BIT = labels["irq.SOF_BIT"]
assert labels["RAW_WIDE"] == RAW and labels["R2_W"] == W
assert (TOP_OFF + 172 * W) & 0xFFFF == 0xFF00   # bitmap row 172 straddles


def shown(pix):
    """What the bitmap holds for a stored picture: each row twice."""
    return b"".join(pix[r * W:(r + 1) * W] * 2 for r in range(H))


class Bus:
    def __init__(self, wire=()):
        self.mem = bytearray(1 << 24)
        width = 3 if image[0] == ord("Z") else 4
        p = 1
        while p < len(image):
            addr = int.from_bytes(image[p:p + width], "little")
            p += width
            size = int.from_bytes(image[p:p + width], "little")
            p += width
            if size:
                self.mem[addr:addr + size] = image[p:p + size]
                p += size
        self.wire = deque(wire)
        self.busy = 0
        self.data = 255
        self.sof = False

    def read8(self, a):
        if a == SPI_CTRL:
            if self.busy:
                self.busy -= 1
                return 128
            return 1
        if a == SPI_DATA:
            assert not self.busy
            return self.data
        if a == INT_PENDING0:
            return SOF_BIT if self.sof else 0
        return self.mem[a]

    def write8(self, a, v):
        if a == SPI_DATA:
            assert not self.busy
            self.data = self.wire.popleft() if self.wire else 255
            self.busy = 1
        elif a == INT_PENDING0:
            self.sof = False
        elif a == SPI_CTRL or a >> 16 == 0xF0:
            pass
        else:
            self.mem[a] = v

    def put(self, name, value, n=2):
        a = labels[name]
        self.mem[a:a + n] = value.to_bytes(n, "little")

    def get(self, name, n=2):
        a = labels[name]
        return int.from_bytes(self.mem[a:a + n], "little")


def mvn_byte(c):
    def op():
        dst, src = c.fetch8(), c.fetch8()
        c.dbr = dst
        c.w8((dst << 16) | c.y, c.r8((src << 16) | c.x))
        mask = 255 if c.x8 else 65535
        c.x = (c.x + 1) & mask
        c.y = (c.y + 1) & mask
        c.a = (c.a - 1) & 65535
        if c.a != 65535:
            c.pc = (c.pc - 3) & 65535
    return op


irqs = {"total": 0, "dbr": 0}


def run(bus, label, every=0, hooks=None, budget=40_000_000):
    """Run label to its rts with 8-bit registers, injecting vsync_irq every
    `every` instructions. Returns C."""
    c = CPU(bus)
    c.e = 0
    c.p = 0x30
    c.s = 0x1FFF
    c.pc = labels[label]
    c.push16(0x1FFE)
    c.table[0x54] = mvn_byte(c)
    for a, h in (hooks or {}).items():
        c.hooks[a] = (lambda h: lambda cpu: h(cpu))(h)
    nxt = every
    for _ in range(budget):
        if c.pc == 0x1FFF:
            break
        if every and c.count >= nxt and not c.p & 4:
            nxt = c.count + every
            bus.sof = True
            irqs["total"] += 1
            irqs["dbr"] += c.dbr != 0
            c.interrupt(labels["vsync_irq"])
        c.step()
    else:
        raise AssertionError(("instruction budget", label, hex(c.pc)))
    if not hooks:
        assert c.s == 0x1FFF and c.dbr == c.d == 0, (label, hex(c.s), c.dbr)
    return bool(c.p & 1)


rng = random.Random(8832)
count = 0


# ---- decode_row2 on its own ----------------------------------------------
def decode_direct(packed, skips=False, buf=0, every=0, fill=0x33):
    """Run decode_row2 over a buffer of `fill`. Returns (C, the picture
    area, everything outside it intact?)."""
    b = Bus()
    base = BMBUF[buf]
    area = TOP_OFF + SHOWN
    b.mem[base:base + area + 1024] = bytes([fill]) * (area + 1024)
    b.mem[PACKED_BUF:PACKED_BUF + len(packed)] = packed
    b.put("packed_len", len(packed))
    b.put("rle_skips", 0x8000 if skips else 0)
    b.mem[labels["rle_out"]:labels["rle_out"] + 3] = (base + TOP_OFF).to_bytes(3, "little")
    ok = run(b, "decode_row2", every)
    pic = bytes(b.mem[base + TOP_OFF:base + area])
    outside = (b.mem[base:base + TOP_OFF] == bytes([fill]) * TOP_OFF and
               b.mem[base + area:base + area + 1024] == bytes([fill]) * 1024)
    return ok, pic, outside


def picture(kind):
    if kind == "flat":                          # Bad Apple-like: long runs
        out = bytearray()
        while len(out) < RAW:
            out += bytes([rng.choice((1, 255))]) * rng.randrange(1, 900)
        return bytes(out[:RAW])
    if kind == "rows":                          # runs that cross row ends
        out = bytearray()
        while len(out) < RAW:
            out += bytes([rng.randrange(1, 256)]) * rng.choice((3, 17, 40, 319, 321, 700))
            out += rng.randbytes(rng.choice((1, 5, 128, 200)))
        return bytes(out[:RAW])
    if kind == "edge":                          # literals across the bank
        a = bytearray(bytes([7]) * RAW)
        s = 86 * W + 200                        # stored row 86, columns 200+
        a[s:s + 120] = rng.randbytes(120)
        return bytes(a)
    return rng.randbytes(RAW)                   # noise


for kind in ("flat", "rows", "edge", "noise", "flat", "rows"):
    pix = picture(kind)
    for min_run in (3, 10):
        data = encode(pix, min_run)
        ok, pic, outside = decode_direct(data, buf=count & 1)
        assert ok and outside, (kind, min_run)
        assert pic == shown(pix), (kind, next(k for k in range(SHOWN) if pic[k] != shown(pix)[k]))
        count += 1

# Skip mode over a known picture: what the skips leave must be the old one.
for kind in ("flat", "rows", "edge", "noise"):
    old = picture(kind)
    new = bytearray(old)
    for _ in range(rng.randrange(1, 14)):
        a = rng.randrange(RAW)
        n = rng.choice((1, 7, 300, 319, 4000, 20000))
        v = rng.randrange(1, 256)
        for k in range(a, min(RAW, a + n)):
            new[k] = v if rng.randrange(5) else rng.randrange(1, 256)
    new = bytes(new)
    same = [new[k] == old[k] for k in range(RAW)]
    data = encode_skip(new, same, 10, 8)
    assert decode(data, RAW, old) == new
    b = Bus()
    base = BMBUF[1]
    b.mem[base + TOP_OFF:base + TOP_OFF + SHOWN] = shown(old)
    b.mem[PACKED_BUF:PACKED_BUF + len(data)] = data
    b.put("packed_len", len(data))
    b.put("rle_skips", 0x8000)
    b.mem[labels["rle_out"]:labels["rle_out"] + 3] = (base + TOP_OFF).to_bytes(3, "little")
    assert run(b, "decode_row2", every=1500)
    assert bytes(b.mem[base + TOP_OFF:][:SHOWN]) == shown(new), kind
    count += 1

# Hand-made streams: one long skip, a fill over many rows, a literal that
# ends exactly at the bank, a skip of the whole picture.
skip_all = bytes((0, RAW & 255, RAW >> 8))
ok, pic, outside = decode_direct(skip_all, skips=True)
assert ok and outside and pic == bytes([0x33]) * SHOWN
count += 1
stream = bytearray()
left = RAW
while left:                                     # repeats of 128, crossing rows
    n = min(128, left)
    stream += bytes((128 + n - 1, 0x44))
    left -= n
ok, pic, outside = decode_direct(bytes(stream))
assert ok and outside and pic == bytes([0x44]) * SHOWN
count += 1
for start in (86 * W + 192, 86 * W + 200, 86 * W + 255, 86 * W + 256):
    lit = rng.randbytes(64)
    pix = bytearray(bytes([9]) * RAW)
    pix[start:start + 64] = lit
    pix = bytes(pix)
    data = (bytes((0, start & 255, start >> 8)) + bytes((63,)) + lit +
            bytes((0, (RAW - start - 64) & 255, (RAW - start - 64) >> 8)))
    ok, pic, outside = decode_direct(data, skips=True, fill=9, every=997)
    assert ok and outside and pic == shown(pix), start
    count += 1

# Interrupt phases on a busy frame.
pix = picture("rows")
data = encode(pix, 3)
for every in (997, 1500, 2003):
    ok, pic, outside = decode_direct(data, buf=1, every=every)
    assert ok and outside and pic == shown(pix), every
    count += 1
assert irqs["total"] > 50 and irqs["dbr"] > 0, irqs

# Malformed: nothing outside the picture may be written, and C=0.
bad = [
    (bytes((0, RAW & 255, RAW >> 8)) + bytes((128, 1)), True),   # 1 too many
    (bytes((0, (RAW - 1) & 255, (RAW - 1) >> 8)), True),         # 1 short
    (skip_all + bytes((128, 1)), True),                          # left over
    (bytes((0, 0, 0)), True),                                    # skip of 0
    (bytes((0, 1)), True),                                       # count cut
    (bytes((0, 0xFF, 0xFF)), True),                              # past the end
    (bytes((0, (RAW - 2) & 255, (RAW - 2) >> 8, 2, 1, 2, 3)), True),  # literal over
    (bytes((0, (RAW - 2) & 255, (RAW - 2) >> 8, 2, 1)), True),   # literal cut
    (bytes((0, (RAW - 2) & 255, (RAW - 2) >> 8, 130)), True),    # repeat, no value
    (bytes((0, (RAW - 1) & 255, (RAW - 1) >> 8, 0)), False),     # V2: literal cut
    (b"", False),                                                # nothing
]
for data, skips in bad:
    ok, pic, outside = decode_direct(data, skips=skips)
    assert not ok and outside, data[:8]
    count += 1


# ---- the file format, through read_header and load_frame -----------------
def block(enc, data, audio, pal):
    secs = 5 + -(-len(data) // 512)
    b = bytearray(secs * 512)
    struct.pack_into("<HBBH", b, 0, len(audio), enc, secs, len(data))
    b[6:6 + len(audio)] = audio
    b[3 * 512:5 * 512] = pal
    b[5 * 512:5 * 512 + len(data)] = data
    return bytes(b)


def header(n, total, audio_total, magic=b"F256BMV2", **patch):
    h = bytearray(512)
    h[0:8] = magic
    h[8], h[9], h[10], h[11] = 10, 160, 88, 32
    struct.pack_into("<I", h, 12, n)
    h[16] = 60
    struct.pack_into("<H", h, 17, 112)
    struct.pack_into("<I", h, 19, 48000)
    struct.pack_into("<I", h, 23, audio_total)
    h[27] = 6
    struct.pack_into("<I", h, 28, total)
    for off, v in patch.items():
        h[int(off[1:])] = v
    return bytes(h)


def wire_for(data):
    w = [v for k in range(len(data) // 512)
         for v in (255, 254, *data[k * 512:(k + 1) * 512], 18, 52)]
    return w + [255] * 7 + [0, 255, 255]       # the final CMD12


def open_stream(data):
    bus = Bus(wire_for(data))
    bus.put("fat.remain", len(data), 4)
    bus.put("fat.fast", 1, 1)
    bus.put("fat.into", 0, 1)
    return bus


plan = [(1, "flat"), (1, "edge"), (0, "noise"), (1, "rows"), (0, "flat"),
        (1, "edge")]
frames = []
for enc, kind in plan:
    pix = picture(kind)
    audio = rng.randbytes(rng.choice((0, 1, 505, 506, 507, 1018, 1530)))
    pal = bytes(4) + rng.randbytes(1020)
    data = pix if enc == 0 else encode(pix, 10)
    frames.append((enc, pix, audio, pal, block(enc, data, audio, pal)))
assert all(len(f[4]) == 60 * 512 for f in frames if f[0] == 0)
body = b"".join(f[4] for f in frames)
filedata = header(len(frames), len(body) // 512,
                  sum(len(f[2]) for f in frames)) + body

for magic in (b"F256BMV2", b"F256BMV3"):
    b = open_stream(header(1, 1, 0, magic))
    assert run(b, "read_header")
    assert (b.get("bm_rle", 1), b.get("bm_wide", 1), b.get("raw_bytes"),
            b.get("raw_sectors", 1), b.get("audio_off"),
            b.get("bm_v3", 1)) == (1, 1, RAW, 60, 6, magic[-1] == ord("3"))
    count += 1
for patch in ({"_16": 115}, {"_9": 80}, {"_10": 44}, {"_11": 8}):
    b = open_stream(header(1, 1, 0, **patch))
    assert not run(b, "read_header"), patch
    count += 1
b = open_stream(header(1, 1, 0, _10=176, _16=115))  # 320x176 afterwards
b.put("raw_bytes", RAW)
b.put("raw_sectors", 60, 1)
assert run(b, "read_header")
assert (b.get("bm_wide", 1), b.get("raw_bytes"), b.get("raw_sectors", 1)) == (2, 320 * 176, 115)
count += 1

bus = open_stream(filedata)
assert run(bus, "read_header")
guard = 0x5A
for buf in (0, 1):
    base = BMBUF[buf] + TOP_OFF
    bus.mem[base - 1] = bus.mem[base + SHOWN] = guard
for i, (enc, pix, audio, pal, _) in enumerate(frames):
    buf = i & 1
    base = BMBUF[buf] + TOP_OFF
    bus.put("buf", buf)
    bus.put("ring_r", 0)
    bus.put("ring_w", 0)
    assert run(bus, "load_frame", every=4000), f"frame {i}"
    got = bytes(bus.mem[base:base + SHOWN])
    assert got == shown(pix), (i, enc, next(k for k in range(SHOWN) if got[k] != shown(pix)[k]))
    assert bus.mem[base - 1] == bus.mem[base + SHOWN] == guard, f"frame {i}"
    assert bytes(bus.mem[PAL_STAGE + 1024 * buf:][:1024]) == pal
    assert bus.get("ring_w") == len(audio)
    assert bytes(bus.mem[RING:RING + len(audio)]) == audio
    assert bus.get("fat.into", 1) == 0
    count += 1
assert bus.get("rle_frames") == sum(f[0] for f in frames)
assert not bus.wire, "the stream did not end exactly"
count += 1


def one_frame(blk, frame_bad, ok=False, magic=b"F256BMV2", shown_pics=0):
    data = header(1, len(blk) // 512, 0, magic) + blk
    b = open_stream(data)
    assert run(b, "read_header")
    b.put("frame_bad", 0, 1)
    b.put("buf", 0)
    b.put("shown_pics", shown_pics, 1)
    assert run(b, "load_frame") == ok
    assert b.get("frame_bad", 1) == frame_bad and b.get("fat.into", 1) == 0
    return b


one_frame(frames[0][4], 0, ok=True)
one_frame(frames[2][4], 0, ok=True)
count += 2
big = encode(picture("noise"), 10)              # RLE bigger than raw here
assert len(big) > RAW
one_frame(block(1, big[:RAW + 1], b"", bytes(1024)), 1)
count += 1
raw176 = bytes(320 * 176)                       # a 320x176 raw frame
one_frame(block(0, raw176, b"", bytes(1024)), 1)
count += 1
bad = bytearray(frames[2][4])                   # raw, sectors of 320x176
struct.pack_into("<B", bad, 3, 115)
one_frame(bytes(bad), 1)
count += 1


# ---- F256BMV3 through the play loop --------------------------------------
def play_run(every, data, pics, palettes):
    b = open_stream(data)
    assert run(b, "read_header")
    run(b, "audio_quota")
    run(b, "setup_video")
    on = [1]
    flipped, loads = [], []

    def on_flip(cpu):
        x = cpu.x & 255
        pic = bytes(b.mem[BMBUF[x] + TOP_OFF:][:SHOWN])
        j = next((k for k, f in enumerate(pics) if shown(f[1]) == pic), None)
        assert j is not None, ("flipped to an incomplete picture", every, x, flipped)
        assert not flipped or j > flipped[-1], ("out of order", flipped, j)
        start = PAL_STAGE + x * 1024
        assert bytes(b.mem[start:start + 1024]) == palettes[j]
        flipped.append(j)
        on.append(x)

    def on_load(cpu):
        buf = b.get("buf", 1)
        assert buf != on[-1], ("loading into the buffer on screen", buf)
        loads.append(buf)

    def no_key(cpu):
        cpu.p &= ~1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    run(b, "play", every, {labels["flip_bm"]: on_flip,
                           labels["load_bitmap_frame"]: on_load,
                           labels["get_key"]: no_key})
    return b, flipped, loads


v3_plan = ["full", "edge", "delta", "delta", "hold", "delta", "raw", "hold",
           "hold", "delta", "delta", "full", "delta"]
v3_frames, v3_shown, v3_pals = [], [], []
bufs, buf_pals, nshown = [None, None], [None, None], 0
pal = bytes(4) + rng.randbytes(1020)
for kind in v3_plan:
    audio = rng.randbytes(rng.choice((0, 506, 1400)))
    if kind == "hold":
        v3_frames.append(block(3, b"", audio, pal))
        continue
    hb = nshown & 1
    if kind == "delta":
        base_pic = bufs[hb]
        pic = bytearray(base_pic)
        for _ in range(rng.randrange(1, 10)):
            a = rng.randrange(RAW)
            n = rng.choice((1, 7, 319, 321, 4000))
            v = rng.randrange(1, 256)
            for k in range(a, min(RAW, a + n)):
                pic[k] = v if rng.randrange(5) else rng.randrange(1, 256)
        pic = bytes(pic)
        data = encode_skip(pic, [pic[k] == base_pic[k] for k in range(RAW)], 10, 8)
        assert decode(data, RAW, base_pic) == pic
        enc = 2
    elif kind == "raw":
        pic, enc = picture("noise"), 0
        data = pic
    else:
        pic, enc = picture("flat" if kind == "full" else "edge"), 1
        data = encode(pic, 10)
    fpal = buf_pals[hb] if enc == 2 else bytes(4) + rng.randbytes(1020)
    buf_pals[hb] = fpal
    bufs[hb] = pic
    nshown += 1
    v3_frames.append(block(enc, data, audio, fpal))
    v3_shown.append((enc, pic))
    v3_pals.append(fpal)
v3_body = b"".join(v3_frames)
v3_file = header(len(v3_frames), len(v3_body) // 512, 0, b"F256BMV3") + v3_body
# the audio total is the sum of the slices
v3_file = bytearray(v3_file)
struct.pack_into("<I", v3_file, 23, sum(struct.unpack_from("<H", f, 0)[0] for f in v3_frames))
v3_file = bytes(v3_file)

holds = v3_plan.count("hold")
for every in (200_000, 2_000, 300):
    b, flipped, loads = play_run(every, v3_file, v3_shown, v3_pals)
    assert b.get("playback_failed", 1) == 0 and b.get("frame") == len(v3_plan)
    assert flipped == list(range(len(v3_shown))), (every, flipped)
    assert b.get("dropped") == 0 and b.get("holds") == holds, every
    assert len(loads) == len(v3_plan)
    assert b.get("rle_frames") == sum(e != 0 for e, _ in v3_shown)
    count += 1

delta_blk = v3_frames[2]
one_frame(delta_blk, 0, ok=True, magic=b"F256BMV3", shown_pics=2)
one_frame(delta_blk, 1, magic=b"F256BMV3", shown_pics=1)   # nothing to build on
one_frame(delta_blk, 1)                                    # not in a V2 file
count += 3

print(f"PASS: {count} player 320x88 F256BMV2/V3 checks ({irqs['total']} interrupts, "
      f"{irqs['dbr']} with DBR moved); hardware timings remain unmeasured")
