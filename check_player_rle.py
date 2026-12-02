#!/usr/bin/env python3
"""Check the player's F256BMV2 path in its real machine code (main.asm).

    check_player_rle.py [--cpu-dir DIR]

Assembles main.asm and runs read_header and load_frame on the 65816
emulator from the sibling smw project (tools/emu, as check_rle.py does),
feeding a synthetic F256BMV2 file through the real fat.stream_next CMD18
path, byte by byte over the emulated SPI port. Checked:

  - read_header accepts F256BMV2 and rejects bad dimensions, and an older
    header read afterwards gets its old audio offset back
  - mixed raw and RLE frames, into both framebuffers, decode to exactly the
    picture: nothing written above or below it, the bank crossing at $x0000
    included, with vsync_irq interrupting the reads and decodes
  - each frame's palette lands in its PAL_STAGE half, its audio in the ring
  - the last frame ends the stream exactly (CMD12 sent, nothing left)
  - malformed frame headers stop with frame_bad = 1 before any pixel read;
    a file cut short stops with frame_bad = 0 (a read error)

F256BMV3 (delta and hold frames), through the real play loop:
  - read_header accepts F256BMV3, and a V2 header read afterwards clears it
  - full, raw, delta and hold frames: every shown frame flips, in order,
    to exactly its picture, at a slow clock and at clocks fast enough that
    every frame is late -- and nothing is ever dropped (V3 must not drop)
  - holds show nothing and are counted; a delta over a buffer of 0x33
    keeps 0x33 in every skipped pixel and writes nothing outside the picture
  - rejected: a delta before two pictures, a hold before one, a hold with
    pixels, malformed skips, and either encoding in a V2 file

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

scratch = tempfile.TemporaryDirectory(prefix="player-rle-check-")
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

RAW = 320 * 176
TOP_OFF = 32 * 320
BMBUF = (labels["BMBUF0"], labels["BMBUF1"])
PAL_STAGE = labels["PAL_STAGE"]
RING = labels["RING"]
SPI_CTRL, SPI_DATA = labels["sd.SPI_CTRL"], labels["sd.SPI_DATA"]
INT_PENDING0 = labels["irq.INT_PENDING0"]
SOF_BIT = labels["irq.SOF_BIT"]
assert labels["RAW_SIZE"] == RAW and labels["BM2_HDR"] == 6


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


def call(bus, label, every=0, budget=20_000_000):
    """Run label to its rts with 8-bit registers, injecting vsync_irq every
    `every` instructions. Returns C."""
    c = CPU(bus)
    c.e = 0
    c.p = 0x30
    c.s = 0x1FFF
    c.pc = labels[label]
    c.push16(0x1FFE)
    c.table[0x54] = mvn_byte(c)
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
    assert c.s == 0x1FFF and c.dbr == c.d == 0, (label, hex(c.s), c.dbr)
    return bool(c.p & 1)


# ---- a synthetic F256BMV2 file -------------------------------------------
rng = random.Random(2026)


def picture(kind):
    if kind == "flat":                          # Bad Apple-like: long runs
        out = bytearray()
        while len(out) < RAW:
            out += bytes([rng.choice((1, 255))]) * rng.randrange(1, 700)
        return bytes(out[:RAW])
    if kind == "edge":                          # a packet straddles $x0000
        cut = 0x10000 - TOP_OFF                 # first byte in the next bank
        a = bytes([7]) * (cut - 60) + rng.randbytes(120)
        return (a + bytes([9]) * RAW)[:RAW]
    return bytes(rng.randrange(1, 256) for _ in range(RAW))  # noise


def block(enc, pix, audio, pal):
    data = pix if enc == 0 else encode(pix)
    secs = 5 + -(-len(data) // 512)
    b = bytearray(secs * 512)
    struct.pack_into("<HBBH", b, 0, len(audio), enc, secs, len(data))
    b[6:6 + len(audio)] = audio
    b[3 * 512:5 * 512] = pal
    b[5 * 512:5 * 512 + len(data)] = data
    return bytes(b)


def header(n, total, audio_total, **patch):
    h = bytearray(512)
    h[0:8] = b"F256BMV2"
    h[8], h[9], h[10], h[11] = 10, 160, 176, 32
    struct.pack_into("<I", h, 12, n)
    h[16] = 115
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


plan = [(1, "flat"), (1, "edge"), (0, "noise"), (1, "flat"), (0, "flat"),
        (1, "edge")]
frames = []
for enc, kind in plan:
    pix = picture(kind)
    audio = rng.randbytes(rng.choice((0, 1, 505, 506, 507, 1018, 1530)))
    pal = bytes(4) + rng.randbytes(1020)
    frames.append((enc, pix, audio, pal, block(enc, pix, audio, pal)))
body = b"".join(f[4] for f in frames)
filedata = header(len(frames), len(body) // 512,
                  sum(len(f[2]) for f in frames)) + body
count = 0


def open_stream(data):
    bus = Bus(wire_for(data))
    bus.put("fat.remain", len(data), 4)
    bus.put("fat.fast", 1, 1)
    bus.put("fat.into", 0, 1)
    return bus


# ---- read_header ---------------------------------------------------------
bus = open_stream(filedata)
assert call(bus, "read_header")
assert (bus.get("bm_rle", 1), bus.get("vmode", 1), bus.get("bm_wide", 1),
        bus.get("audio_off"), bus.get("tpf")) == (1, 1, 2, 6, 6)
count += 1
for patch in ({"_9": 80}, {"_10": 88}, {"_11": 8}, {"_16": 60}):
    b = open_stream(header(len(frames), 1, 1, **patch))
    assert not call(b, "read_header"), patch
    count += 1
v1 = bytearray(header(1, 1, 0))
v1[0:8] = b"F256BMV1"
b = open_stream(bytes(v1))
b.put("audio_off", 6)
b.put("bm_rle", 1, 1)
assert call(b, "read_header")
assert b.get("bm_rle", 1) == 0 and b.get("audio_off") == 2
count += 1

# ---- every frame, through load_frame ------------------------------------
guard = 0x5A
for buf in (0, 1):
    base = BMBUF[buf] + TOP_OFF
    bus.mem[base - 1] = bus.mem[base + RAW] = guard
for i, (enc, pix, audio, pal, _) in enumerate(frames):
    buf = i & 1
    base = BMBUF[buf] + TOP_OFF
    bus.put("buf", buf)
    bus.put("ring_r", 0)
    bus.put("ring_w", 0)
    assert call(bus, "load_frame", every=4000), f"frame {i}"
    got = bytes(bus.mem[base:base + RAW])
    assert got == pix, (i, next(k for k in range(RAW) if got[k] != pix[k]))
    assert bus.mem[base - 1] == bus.mem[base + RAW] == guard, f"frame {i}"
    assert bytes(bus.mem[PAL_STAGE + 1024 * buf:][:1024]) == pal
    assert bus.get("ring_w") == len(audio)
    assert bytes(bus.mem[RING:RING + len(audio)]) == audio
    assert bus.get("fat.into", 1) == 0
    count += 1
assert bus.get("rle_frames") == sum(f[0] for f in frames)
assert not bus.wire, "the stream did not end exactly"
assert bus.get("fat.fast", 1) == 0 and bus.get("fat.remain", 4) == 0
assert irqs["total"] > 50 and irqs["dbr"] > 0, irqs  # inside MVN / fast fill
count += 1


# The real vsync_irq at several periods, so interrupts land on every phase
# of the decoder (a 1,500-instruction period once caught a lost B byte).
for every in (997, 1500, 2003):
    b = open_stream(filedata)
    assert call(b, "read_header")
    for i in (0, 1):
        b.put("buf", i)
        assert call(b, "load_frame", every=every)
        assert bytes(b.mem[BMBUF[i] + TOP_OFF:][:RAW]) == frames[i][1], (every, i)
        count += 1


# ---- malformed frame headers, and a short file ---------------------------
def one_frame(blk, frame_bad, ok=False):
    data = header(1, len(blk) // 512, 0) + blk
    b = open_stream(data)
    assert call(b, "read_header")
    b.put("frame_bad", 0, 1)
    b.put("buf", 0)
    assert call(b, "load_frame") == ok
    assert b.get("frame_bad", 1) == frame_bad and b.get("fat.into", 1) == 0
    return b


good = bytearray(frames[0][4])
one_frame(bytes(good), 0, ok=True)
count += 1
for off, fmt, v in ((2, "B", 2),                  # unknown encoding
                    (3, "B", good[3] + 1),        # sectors disagree with bytes
                    (4, "H", 0),                  # RLE of nothing
                    (4, "H", RAW + 1),            # bigger than a raw frame
                    (0, "H", 1531)):              # audio past its slot
    bad = bytearray(good)
    struct.pack_into("<" + fmt, bad, off, v)
    b = one_frame(bytes(bad), 1)
    assert len(b.wire) > 4 * 514, "pixels were read on a bad header"
    count += 1
raw = bytearray(frames[2][4])
for off, fmt, v in ((3, "B", 114), (4, "H", RAW - 1)):
    bad = bytearray(raw)
    struct.pack_into("<" + fmt, bad, off, v)
    one_frame(bytes(bad), 1)
    count += 1
packed = encode(frames[0][1])                     # RLE that does not decode
bad = bytearray(good)
bad[5 * 512 + len(packed) - 2:5 * 512 + len(packed)] = b"\x7f\x00"
one_frame(bytes(bad), 1)
count += 1
# Cut short: the header promises more sectors than the file has.
data = header(1, len(good) // 512, 0) + bytes(good)
b = Bus(wire_for(data[:-512]))
b.put("fat.remain", len(data) - 512, 4)
b.put("fat.fast", 1, 1)
assert call(b, "read_header")
b.put("frame_bad", 0, 1)
assert not call(b, "load_frame") and b.get("frame_bad", 1) == 0
count += 1


# ---- dropping a late frame -----------------------------------------------
def late_bus(skip_to):
    """A stream positioned at frame `skip_to`'s block, with that frame
    already past its due tick."""
    data = filedata[:512] + b"".join(f[4] for f in frames[skip_to:])
    b = open_stream(data)
    assert call(b, "read_header")
    b.put("frame", 5)
    b.put("ticks", 1000)
    b.put("due", 1000)                            # due now: late
    return b


b = late_bus(0)                                   # an RLE frame, late
base = BMBUF[0] + TOP_OFF
b.mem[base:base + RAW] = bytes([0x33]) * RAW
assert call(b, "load_frame")
assert b.get("frame_skipped", 1) == 1 and b.get("rle_frames") == 0
assert bytes(b.mem[base:base + RAW]) == bytes([0x33]) * RAW, "decoded anyway"
assert bytes(b.mem[RING:RING + len(frames[0][2])]) == frames[0][2]
b.put("buf", 1)                                   # the stream is in step
assert call(b, "load_frame") and b.get("frame_skipped", 1) == 1
count += 2
b = late_bus(0)                                   # MAX_DROP_RUN in a row:
b.put("drop_run", labels["MAX_DROP_RUN"], 1)      # this one is decoded late
assert call(b, "load_frame") and b.get("frame_skipped", 1) == 0
assert bytes(b.mem[base:base + RAW]) == frames[0][1]
assert b.get("drop_run", 1) == 0
count += 1
b = late_bus(0)
b.put("due", 1001)                                # one tick to spare: decode
assert call(b, "load_frame") and b.get("frame_skipped", 1) == 0
assert bytes(b.mem[base:base + RAW]) == frames[0][1]
count += 1
b = late_bus(2)                                   # a raw frame is never dropped
assert call(b, "load_frame") and b.get("frame_skipped", 1) == 0
assert bytes(b.mem[base:base + RAW]) == frames[2][1]
count += 1


# ---- the play loop, with a clock fast enough to force drops --------------
def play_run(every, data=None, pics=None, palettes=None):
    data = data or filedata
    pics = pics or frames
    b = open_stream(data)
    assert call(b, "read_header")
    call(b, "audio_quota")                        # as play_file does
    call(b, "setup_video")
    shown = [1]                                   # setup_video shows buffer 1
    flipped, loads, runs = [], [], [0]
    c_hooks = {}

    def on_flip(cpu):
        x = cpu.x & 255
        pic = bytes(b.mem[BMBUF[x] + TOP_OFF:][:RAW])
        j = next((k for k, f in enumerate(pics) if f[1] == pic), None)
        assert j is not None, ("flipped to an incomplete picture", every, x,
                               flipped, b.get("frame"), loads)
        assert not flipped or j > flipped[-1], ("out of order", flipped, j)
        if palettes is not None:
            start = PAL_STAGE + x * 1024
            assert bytes(b.mem[start:start + 1024]) == palettes[j], (
                "queued flip's palette was overwritten", every, j)
        flipped.append(j)
        shown.append(x)

    def on_load(cpu):
        runs.append(b.get("drop_run", 1))
        buf = b.get("buf", 1)
        assert buf != shown[-1], ("loading into the buffer on screen",
                                  b.get("frame"), buf)
        loads.append(buf)

    def no_key(cpu):                              # get_key: C=0, no key
        cpu.p &= ~1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    c_hooks[labels["flip_bm"]] = on_flip
    c_hooks[labels["load_bitmap_frame"]] = on_load
    c_hooks[labels["get_key"]] = no_key
    run(b, "play", every, c_hooks)
    assert max(runs) <= 3, runs
    return b, flipped, pics, loads


def run(bus, label, every, hooks):
    c = CPU(bus)
    c.e = 0
    c.p = 0x30
    c.s = 0x1FFF
    c.pc = labels[label]
    c.push16(0x1FFE)
    c.table[0x54] = mvn_byte(c)
    for a, h in hooks.items():
        c.hooks[a] = (lambda h: lambda cpu: h(cpu))(h)
    nxt = every
    for _ in range(40_000_000):
        if c.pc == 0x1FFF:
            break
        if c.count >= nxt and not c.p & 4:
            nxt = c.count + every
            bus.sof = True
            c.interrupt(labels["vsync_irq"])
        c.step()
    else:
        raise AssertionError(("instruction budget", label, hex(c.pc)))


for every, want_drops in ((200_000, False), (2_000, True)):
    b, flipped, _, _ = play_run(every)
    dropped = b.get("dropped")
    assert b.get("frame") == len(frames) and b.get("playback_failed", 1) == 0
    assert flipped[0] == 0 and len(flipped) + dropped == len(frames)
    assert (dropped > 0) == want_drops, (every, dropped, flipped)
    assert b.get("rle_frames") + dropped == sum(f[0] for f in frames)
    count += 1

# Every frame packed and every frame late, as Tigger at 10 fps: before
# MAX_DROP_RUN this showed frame 0 and nothing else, with the sound playing.
late_frames = []
for k in range(10):
    pix = picture("flat")
    audio = rng.randbytes(1400)
    pal = bytes(4) + rng.randbytes(1020)
    late_frames.append((1, pix, audio, pal, block(1, pix, audio, pal)))
body = b"".join(f[4] for f in late_frames)
late_file = header(len(late_frames), len(body) // 512, 1400 * 10) + body
b, flipped, _, _ = play_run(300, late_file, late_frames)
cap = 3                                           # the design, not the label
assert labels["MAX_DROP_RUN"] == cap
assert b.get("dropped") > 0 and len(flipped) >= len(late_frames) // (cap + 1)
assert all(b2 - a <= cap + 1 for a, b2 in zip(flipped, flipped[1:])), flipped
count += 1

# ---- F256BMV3: delta and hold frames -------------------------------------
# A synthetic V3 file built the way the player keeps its buffers: they swap
# on every frame SHOWN, so a delta is coded against the picture shown two
# frames before, and a HOLD shows nothing and swaps nothing.
def v3_block(enc, data, audio, pal):
    secs = 5 + -(-len(data) // 512)
    b = bytearray(secs * 512)
    struct.pack_into("<HBBH", b, 0, len(audio), enc, secs, len(data))
    b[6:6 + len(audio)] = audio
    b[3 * 512:5 * 512] = pal
    b[5 * 512:5 * 512 + len(data)] = data
    return bytes(b)


def changed(base):
    """base with a few stretches repainted, and the mask of what stayed."""
    pic = bytearray(base)
    for _ in range(rng.randrange(1, 12)):
        a = rng.randrange(RAW)
        n = rng.choice((1, 7, 300, 4000, 20000))
        v = rng.randrange(1, 256)
        for k in range(a, min(RAW, a + n)):
            pic[k] = v if rng.randrange(5) else rng.randrange(1, 256)
    same = [pic[k] == base[k] for k in range(RAW)]
    return bytes(pic), same


v3_plan = ["full", "edge", "delta", "delta", "hold", "delta", "raw", "hold",
           "hold", "delta", "delta", "full", "delta"]
v3_frames, v3_shown, bufs, nshown = [], [], [None, None], 0
v3_palettes, buf_palettes = [], [None, None]
pal = bytes(4) + rng.randbytes(1020)          # one scene: one palette
for kind in v3_plan:
    audio = rng.randbytes(rng.choice((0, 506, 1400)))
    if kind == "hold":
        v3_frames.append((3, None, audio, pal, v3_block(3, b"", audio, pal)))
        continue
    hb = nshown & 1
    if kind == "delta":
        pic, same = changed(bufs[hb])
        data = encode_skip(pic, same, 10, 8)
        assert decode(data, RAW, bufs[hb]) == pic
        enc = 2
    elif kind == "raw":
        pic, enc = picture("noise"), 0
        data = pic
    else:
        pic, enc = picture("flat" if kind == "full" else "edge"), 1
        data = encode(pic)
    frame_pal = buf_palettes[hb] if enc == 2 else bytes(4) + rng.randbytes(1020)
    buf_palettes[hb] = frame_pal
    bufs[hb] = pic
    nshown += 1
    v3_frames.append((enc, pic, audio, frame_pal, v3_block(enc, data, audio, frame_pal)))
    v3_shown.append((enc, pic))
    v3_palettes.append(frame_pal)
v3_body = b"".join(f[4] for f in v3_frames)
v3_file = bytearray(header(len(v3_frames), len(v3_body) // 512,
                           sum(len(f[2]) for f in v3_frames)) + v3_body)
v3_file[0:8] = b"F256BMV3"
v3_file = bytes(v3_file)

b = open_stream(v3_file)
assert call(b, "read_header") and b.get("bm_v3", 1) == 1 and b.get("bm_rle", 1) == 1
count += 1
b = open_stream(filedata)                       # a V2 header clears it again
b.put("bm_v3", 1, 1)
assert call(b, "read_header") and b.get("bm_v3", 1) == 0
count += 1

# Slow clock: every shown frame flips, in order, to exactly its picture.
# Fast clock: every frame is late -- V3 must still decode and show them
# all, never drop (a dropped frame would break the next delta).
holds = v3_plan.count("hold")
for every in (200_000, 2_000, 300):
    b, flipped, _, loads = play_run(every, v3_file, v3_shown, v3_palettes)
    assert b.get("playback_failed", 1) == 0 and b.get("frame") == len(v3_plan)
    assert flipped == list(range(len(v3_shown))), (every, flipped)
    assert b.get("dropped") == 0 and b.get("holds") == holds, every
    assert len(loads) == len(v3_plan)
    assert b.get("rle_frames") == sum(e != 0 for e, _ in v3_shown)
    if every == 200_000:
        assert b.get("prefetched") > 0
    count += 1
assert any(f[0] == 2 for f in v3_frames)

# An invalid frame staged during the previous frame's wait must stop playback
# after that pending frame flips, without retrying the failed SD read.
bad_prefetch = bytearray(v3_file)
bad_prefetch[512 + len(v3_frames[0][4]) + 2] = 255
b, flipped, _, _ = play_run(200_000, bad_prefetch, v3_shown, v3_palettes)
assert flipped == [0]
assert b.get("playback_failed", 1) == 2
assert b.get("frame", 2) == 1 and b.get("fat.into", 1) == 0
count += 1


def v3_one(blk, frame_bad, ok=False, shown=0):
    data = bytearray(header(1, len(blk) // 512, 0) + blk)
    data[0:8] = b"F256BMV3"
    b = open_stream(bytes(data))
    assert call(b, "read_header")
    b.put("frame_bad", 0, 1)
    b.put("buf", 0)
    b.put("shown_pics", shown, 1)
    assert call(b, "load_frame") == ok
    assert b.get("frame_bad", 1) == frame_bad and b.get("fat.into", 1) == 0
    return b


delta_blk = v3_frames[2][4]
hold_blk = v3_frames[4][4]
v3_one(delta_blk, 0, ok=True, shown=2)          # a delta with both drawn
v3_one(hold_blk, 0, ok=True, shown=1)           # a hold after a picture
for blk, shown in ((delta_blk, 0), (delta_blk, 1),   # nothing to build on
                   (hold_blk, 0)):                   # nothing to hold
    v3_one(blk, 1, shown=shown)
    count += 1
for off, fmt, v in ((3, "B", 6), (4, "H", 1)):       # a hold with pixels
    bad = bytearray(hold_blk)
    struct.pack_into("<" + fmt, bad, off, v)
    v3_one(bytes(bad), 1, shown=1)
    count += 1
for data in (bytes((0, RAW & 255, RAW >> 8, 0, 1, 0)),   # a skip past the end
             bytes((0, 0xFF, 0xFF)),                     # 65,535 > a frame
             bytes((0, 0, 0)),                           # a skip of nothing
             bytes((0, 1))):                             # its count cut short
    v3_one(v3_block(2, data, b"", pal), 1, shown=2)
    count += 1
for blk in (delta_blk, hold_blk):                     # not in a V2 file
    one_frame(blk, 1)
    count += 1
# A delta over a buffer of 0x33: every skipped pixel must stay 0x33 and
# every sent one be the frame's, with nothing written outside the picture.
data = bytearray(header(1, len(delta_blk) // 512, 0) + delta_blk)
data[0:8] = b"F256BMV3"
b = open_stream(bytes(data))
assert call(b, "read_header")
b.put("buf", 0)
b.put("shown_pics", 2, 1)
b.mem[BMBUF[0]:BMBUF[0] + TOP_OFF + RAW + 512] = bytes([0x33]) * (TOP_OFF + RAW + 512)
assert call(b, "load_frame", every=1500)
plen = struct.unpack_from("<H", delta_blk, 4)[0]
want = decode(delta_blk[5 * 512:5 * 512 + plen], RAW, bytes([0x33]) * RAW)
assert want != v3_frames[2][1]                  # some pixels really are skipped
assert bytes(b.mem[BMBUF[0] + TOP_OFF:][:RAW]) == want
assert bytes(b.mem[BMBUF[0]:BMBUF[0] + TOP_OFF]) == bytes([0x33]) * TOP_OFF
assert bytes(b.mem[BMBUF[0] + TOP_OFF + RAW:][:512]) == bytes([0x33]) * 512
count += 1

print(f"PASS: {count} player F256BMV2/V3 checks ({irqs['total']} interrupts, "
      f"{irqs['dbr']} with DBR moved); hardware timings remain unmeasured")
