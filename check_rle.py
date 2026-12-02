#!/usr/bin/env python3
"""Check the lossless codec and the actual 65816 benchmark/decoder machine code."""

import argparse
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
from collections import deque
from rle128 import encode, decode, encode_skip

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument(
    "--cpu-dir", type=Path, default=HERE.parent / "smw/tools/emu"
)
ap.add_argument("--dataset", type=Path)
args = ap.parse_args()
if not (args.cpu_dir / "cpu65816.py").exists():
    ap.error("specify --cpu-dir containing cpu65816.py")
sys.path.insert(0, str(args.cpu_dir))
from cpu65816 import CPU  # noqa: E402

scratch = tempfile.TemporaryDirectory(prefix="rle-check-")
tmp = Path(scratch.name)
subprocess.run(
    [
        "64tass",
        "--quiet",
        "--m65816",
        "--c256-pgz",
        "--output-exec=start",
        "--vice-labels-numeric",
        "--labels=" + str(tmp / "labels"),
        "-Wno-portable",
        "-o",
        str(tmp / "test.pgz"),
        str(HERE / "rle_bench.asm"),
    ],
    check=True,
)
labels = {}
for line in (tmp / "labels").read_text().splitlines():
    _, addr, name = line.split()
    labels[name.lstrip(".").replace(":", ".")] = int(addr, 16)
image = (tmp / "test.pgz").read_bytes()
RAW = labels["RAW_SIZE"]
SRC = labels["PACKED_BUF"]
DST = labels["DECODE_BUF"]
SPI_CTRL = labels["sd.SPI_CTRL"]
SPI_DATA = labels["sd.SPI_DATA"]


class Bus:
    def __init__(self, wire=()):
        self.mem = bytearray(1 << 24)
        width = 3 if image[0] == ord("Z") else 4
        p = 1
        while p < len(image):
            addr = int.from_bytes(image[p : p + width], "little")
            p += width
            size = int.from_bytes(image[p : p + width], "little")
            p += width
            if size:
                self.mem[addr : addr + size] = image[p : p + size]
                p += size
        self.wire = deque(wire)
        self.busy = 0
        self.data = 255
        self.output_writes = 0
        self.strict = False

    def read8(self, a):
        if a == SPI_CTRL:
            if self.busy:
                self.busy -= 1
                return 128
            return 1
        if a == SPI_DATA:
            assert not self.busy
            return self.data
        if a == 0xF01660:
            return 1
        if self.strict and SRC <= a < SRC + 65536:
            assert a < SRC + self.get("packed_len"), ("source overread", a)
        return self.mem[a]

    def write8(self, a, v):
        if a == SPI_DATA:
            assert not self.busy
            self.data = self.wire.popleft() if self.wire else 255
            self.busy = 1
        elif a in (SPI_CTRL, 0xF01660):
            pass
        else:
            self.mem[a] = v
            if DST <= a < DST + RAW:
                self.output_writes += 1

    def put(self, name, value, n=2):
        a = labels[name]
        self.mem[a : a + n] = value.to_bytes(n, "little")

    def get(self, name, n=2):
        a = labels[name]
        return int.from_bytes(self.mem[a : a + n], "little")


def cpu_for(bus, label, output=None):
    c = CPU(bus)
    c.e = 0
    c.p = 0x30
    c.s = 0x1FFF
    c.pc = labels[label]
    c.push16(0x1FFE)

    def mvn_byte():
        dst, src = c.fetch8(), c.fetch8()
        c.dbr = dst
        c.w8((dst << 16) | c.y, c.r8((src << 16) | c.x))
        mask = 255 if c.x8 else 65535
        c.x = (c.x + 1) & mask
        c.y = (c.y + 1) & mask
        c.a = (c.a - 1) & 65535
        if c.a != 65535:
            c.pc = (c.pc - 3) & 65535

    c.table[0x54] = mvn_byte
    if output is not None:

        def emit(cpu):
            output.append(chr(cpu.a & 255))
            cpu.pc = (cpu.pull16() + 1) & 65535
            return True

        def newline(cpu):
            output.append("\n")
            cpu.pc = (cpu.pull16() + 1) & 65535
            return True

        c.hooks[labels["terminal.write"]] = emit
        c.hooks[labels["terminal.newline"]] = newline
    return c


irq_in_fast_fill = [0]


def call(label, bus, output=None, interrupts=False, writes=None):
    """writes: bytes the call stores in the output (skip streams store
    fewer than RAW); the interrupt points are the ones it reaches."""
    c = cpu_for(bus, label, output)
    seen = set()
    points = tuple(t for t in (1, 3, 127, 128, 513, RAW - 1)
                   if writes is None or t <= writes)
    for _ in range(2000000):
        if c.pc == 0x1FFF:
            break
        # The 16-bit fill writes two bytes an instruction, so fire on
        # passing each point, not only on landing exactly on it.
        due = [
            t
            for t in points
            if t not in seen and bus.output_writes >= t
        ]
        if interrupts and not c.p & 4 and due:
            seen.update(due)
            if c.dbr:
                irq_in_fast_fill[0] += 1  # DBR is the output bank
            c.interrupt(labels["irq.sof_irq"])
        c.step()
    else:
        raise AssertionError(("instruction budget", label, c.pc))
    assert c.s == 0x1FFF and c.dbr == c.d == 0 and c.p & 0x30 == 0x30
    if interrupts:
        assert len(seen) == len(points), (seen, points)
    return bool(c.p & 1)


rng = random.Random(256)
count = 0
for n in (0, 1, 2, 3, 4, 127, 128, 129, 255, 256, 257, 511, 512, RAW):
    for data in (
        bytes([0]) * n,
        bytes([255]) * n,
        bytes(i & 255 for i in range(n)),
        rng.randbytes(n),
    ):
        assert decode(encode(data), n) == data
        count += 1
for min_run in (2, 3, 10, 16, 128):  # the player's encoder uses 10
    for data in (
        b"".join(bytes([v]) * (v % 23 + 1) for v in range(256)),
        rng.randbytes(3000),
        bytes(RAW),
    ):
        packed = encode(data, min_run)
        assert decode(packed, len(data)) == data
        i = 0
        while i < len(packed):  # no repeat packet shorter than min_run
            n = (packed[i] & 127) + 1
            if packed[i] & 128:
                assert n >= min_run, (min_run, n)
                i += 2
            else:
                i += 1 + n
        count += 1
for _ in range(100):
    data = b"".join(
        bytes([rng.randrange(256)]) * rng.randrange(1, 180)
        if rng.randrange(2)
        else rng.randbytes(rng.randrange(1, 180))
        for _ in range(rng.randrange(1, 20))
    )
    assert decode(encode(data), len(data)) == data
    count += 1
for packed, n in (
    (b"\x80", 1),
    (b"\x02\x01\x02", 3),
    (b"\xff\x01", 127),
    (b"\x00\x01", 2),
    (b"\x00\x01\x00\x02", 1),
):
    try:
        decode(packed, n)
    except ValueError:
        pass
    else:
        raise AssertionError("malformed Python stream accepted")
    count += 1

fixtures = []
for data in (
    bytes(RAW),
    bytes([255]) * RAW,
    bytes(i & 255 for i in range(RAW)),
    rng.randbytes(RAW),
):
    fixtures.append((encode(data), data))
# Independent packets cover every count 1..128, not merely encoder output.
packed = bytearray()
raw = bytearray()
k = 1
while len(raw) < RAW:
    n = min((k - 1) % 128 + 1, RAW - len(raw))
    value = (k * 47) & 255
    packed.extend((128 | n - 1, value))
    raw.extend(bytes([value]) * n)
    k += 1
fixtures.append((bytes(packed), bytes(raw)))
records = []
dataset_skips = []
if args.dataset:
    content = args.dataset.read_bytes()
    assert content[:8] == b"F256RLE1"
    cases, repeats, w, h, rawsize = struct.unpack_from("<HHHHI", content, 8)
    assert (w, h, rawsize) == (320, 176, RAW)
    pos = 512
    for i in range(cases):
        record = content[pos : pos + 512]
        pos += 512
        assert record[:8] == b"RLEFRAME"
        sample_id, clip, plen, sectors = struct.unpack_from("<HHIH", record, 8)
        assert sample_id == i and sectors == (plen + 511) // 512
        original = content[pos : pos + RAW]
        pos += RAW * repeats
        candidate = content[pos : pos + plen]
        pos += sectors * 512 * repeats
        if record[64]:  # skip mode: the reference has 0 where it skips
            assert record[64] == 1
            assert decode(candidate, RAW, bytes(RAW)) == original
            dataset_skips.append((candidate, original))
        else:
            assert decode(candidate, RAW) == original
            fixtures.append((candidate, original))
        records.append((record, original, candidate))
    assert pos == len(content)

for packed, expected in fixtures:
    assert len(packed) <= labels["PACKED_MAX"]
    for interrupt in (False, True):
        bus = Bus()
        bus.put("packed_len", len(packed))
        bus.mem[SRC : SRC + len(packed)] = packed
        bus.mem[DST - 1 : DST + RAW + 1] = bytes([0x5A]) * (RAW + 2)
        bus.strict = True
        assert call("decode_frame", bus, interrupts=interrupt)
        assert bus.mem[DST : DST + RAW] == expected
        assert bus.mem[DST - 1] == bus.mem[DST + RAW] == 0x5A
        count += 1
for packed in (
    b"",
    b"\xff",
    b"\x7f\x01",
    b"\x00\x01",
    encode(bytes(RAW)) + b"\x00\x02",
    encode(bytes(RAW + 1)),
):
    bus = Bus()
    bus.put("packed_len", len(packed))
    bus.mem[SRC : SRC + len(packed)] = packed
    bus.mem[DST - 1 : DST + RAW + 1] = bytes([0x5A]) * (RAW + 2)
    bus.strict = True
    assert not call("decode_frame", bus)
    assert bus.mem[DST - 1] == bus.mem[DST + RAW] == 0x5A
    count += 1

# decode_to: a caller-chosen 24-bit output that may cross a 64 KiB bank, as
# the player's 320x176 picture does ($x2800 + 56,320 runs 1,024 bytes into
# the next bank). Every packet that straddles the boundary is split.
def packet_at(packed, pos):
    """The kind of packet ('lit'/'rep') covering output byte pos, and
    whether it starts there."""
    i = out = 0
    while i < len(packed):
        n = (packed[i] & 127) + 1
        if out <= pos < out + n:
            return ("rep" if packed[i] & 128 else "lit"), out == pos
        out += n
        i += 2 if packed[i] & 128 else 1 + n
    raise AssertionError("pos beyond the stream")


def decode_to(packed, base, interrupts=False, skips=False, writes=None):
    bus = Bus()
    bus.put("packed_len", len(packed))
    bus.put("rle_skips", 0x8000 if skips else 0)
    bus.mem[SRC : SRC + len(packed)] = packed
    bus.mem[base - 1 : base + RAW + 1] = bytes([0x5A]) * (RAW + 2)
    bus.put("rle_out", base, 3)
    bus.strict = True
    global DST
    saved, DST = DST, base  # output_writes counts writes in this window
    try:
        ok = call("decode_to", bus, interrupts=interrupts, writes=writes)
    finally:
        DST = saved
    assert bus.mem[base - 1] == bus.mem[base + RAW] == 0x5A, "wrote outside"
    return ok, bytes(bus.mem[base : base + RAW])


streams = [(p, e) for p, e in fixtures]
for _ in range(6):  # mixed packets; lengths force straddles of both kinds
    data = b"".join(
        bytes([rng.randrange(1, 256)]) * rng.randrange(3, 140)
        if rng.randrange(2)
        else rng.randbytes(rng.randrange(1, 140))
        for _ in range(900)
    )[:RAW]
    data += bytes(RAW - len(data))
    streams.append((encode(data), data))
    streams.append((encode(data, 10), data))  # the player's min_run
bases = [0x042800, 0x062800, 0x04FFFF, 0x050000 - RAW, 0x04FF80, 0x040001]
straddles = set()
for packed, expected in streams:
    for base in bases + [0x040000 + rng.randrange(0x2000, 0x10000)]:
        first = 0x10000 - (base & 0xFFFF)
        if first < RAW:
            straddles.add(packet_at(packed, first))
        for interrupt in (False, True):
            ok, got = decode_to(packed, base, interrupt)
            if not (ok and got == expected):
                bad = next((i for i in range(RAW) if got[i] != expected[i]), None)
                raise AssertionError((hex(base), interrupt, ok, bad, len(packed), streams.index((packed, expected))))
            count += 1
# Periodic interrupts through irq.sof_irq, which saves A 8-bit: every phase
# of the 16-bit fill gets hit, so a fill that kept a word in the hidden B
# byte across instructions would come out with every other byte wrong.
flat = b"".join(bytes([v]) * 77 for v in range(1, 256)) * 3
flat = (flat + bytes(RAW))[:RAW]
for period in (37, 41, 59, 101, 211):  # much under 37 the ISR starves it
    bus = Bus()
    packed = encode(flat)
    bus.put("packed_len", len(packed))
    bus.mem[SRC : SRC + len(packed)] = packed
    bus.put("rle_out", 0x042800, 3)
    c = cpu_for(bus, "decode_to")
    nxt = period
    for _ in range(3_000_000):
        if c.pc == 0x1FFF:
            break
        if c.count >= nxt and not c.p & 4:
            nxt = c.count + period
            c.interrupt(labels["irq.sof_irq"])
        c.step()
    assert c.pc == 0x1FFF and c.p & 1, period
    got = bytes(bus.mem[0x042800 : 0x042800 + RAW])
    assert got == flat, (period, next(i for i in range(RAW) if got[i] != flat[i]))
    count += 1
# Interrupts landed inside the 16-bit fill, while DBR was the output bank.
assert irq_in_fast_fill[0] > 0
# A literal and a repeat split mid-packet, and a boundary on a packet edge.
assert {("lit", False), ("rep", False)} <= straddles, straddles
assert any(start for _, start in straddles), straddles
for packed in (
    encode(bytes(RAW)) + b"\x00\x02",           # input left over
    encode(bytes(RAW))[:-2],                    # output short
    encode(bytes(RAW - 1)) + b"\x81\x07",       # repeat overruns the end
    encode(bytes(RAW - 1)) + b"\x01\x07\x07",   # literal overruns the end
    encode(bytes(RAW - 1)) + b"\x00",           # literal missing its byte
    encode(bytes(RAW - 1)) + b"\x80",           # repeat missing its value
):
    for base in (0x042800, 0x050000 - RAW, 0x04FFFF):
        ok, _ = decode_to(packed, base)
        assert not ok, (packed[-4:], hex(base))
        count += 1

# ---- skip mode (F256BMV3) -------------------------------------------------
# Token 0 + a 16-bit count leaves that many output bytes as they are. The
# window decode_to fills with 0x5A is what the buffer "already shows", so a
# skipped byte must come out 0x5A and every other byte must be the frame's.
OLD = bytes([0x5A]) * RAW


def skip_packet_at(packed, pos):
    """Like packet_at, in skip mode: ('skip'|'lit'|'rep', starts at pos)."""
    i = out = 0
    while i < len(packed):
        if packed[i] == 0:
            n, kind, step = packed[i + 1] | packed[i + 2] << 8, "skip", 3
        else:
            n = (packed[i] & 127) + 1
            kind = "rep" if packed[i] & 128 else "lit"
            step = 2 if packed[i] & 128 else 1 + n
        if out <= pos < out + n:
            return kind, out == pos
        out += n
        i += step
    raise AssertionError("pos beyond the stream")


def skip_stream(seed, longest):
    r = random.Random(seed)
    data = bytearray()
    mask = []
    while len(data) < RAW:
        n = r.randrange(1, longest)
        if r.randrange(3) == 0:  # a stretch the buffer keeps
            data += bytes(n)
            mask += [True] * n
        elif r.randrange(2):
            data += bytes([r.randrange(1, 256)]) * n
            mask += [False] * n
        else:
            data += bytes(r.randrange(1, 256) for _ in range(n))
            mask += [False] * n
    data, mask = bytes(data[:RAW]), mask[:RAW]
    return data, mask


skip_streams = []
for seed, longest in ((1, 40), (2, 300), (3, 3000), (4, 20000)):
    data, mask = skip_stream(seed, longest)
    for min_skip in (1, 8):
        packed = encode_skip(data, mask, 10, min_skip)
        expected = decode(packed, RAW, OLD)
        assert all(expected[i] == (0x5A if mask[i] and min_skip == 1 else data[i])
                   or (mask[i] and expected[i] == 0x5A) for i in range(RAW))
        skip_streams.append((packed, expected))
        count += 1
# Hand-built: one skip of the whole frame, and skips of every small count.
skip_streams.append((bytes((0, RAW & 255, RAW >> 8)), OLD))
packed, raw = bytearray(), bytearray()
k = 1
while len(raw) < RAW:
    n = min(k % 300 + 1, RAW - len(raw))
    if k & 1:
        packed += bytes((0, n & 255, n >> 8))
        raw += OLD[len(raw) : len(raw) + n]
    else:
        v = (k * 29) & 255 or 1
        m = min(n, 128)
        packed += bytes((128 | m - 1, v))
        raw += bytes([v]) * m
    k += 1
skip_streams.append((bytes(packed), bytes(raw)))
assert decode(skip_streams[-1][0], RAW, OLD) == skip_streams[-1][1]

def written(packed):
    """Output bytes a skip stream stores (not skips)."""
    i = n = 0
    while i < len(packed):
        if packed[i] == 0:
            i += 3
            continue
        k = (packed[i] & 127) + 1
        n += k
        i += 2 if packed[i] & 128 else 1 + k
    return n


skip_straddles = set()
for packed, expected in skip_streams:
    for base in bases + [0x040000 + rng.randrange(0x2000, 0x10000)]:
        first = 0x10000 - (base & 0xFFFF)
        if first < RAW:
            skip_straddles.add(skip_packet_at(packed, first))
        for interrupt in (False, True):
            ok, got = decode_to(packed, base, interrupt, skips=True,
                                writes=written(packed))
            if not (ok and got == expected):
                bad = next((i for i in range(RAW) if got[i] != expected[i]), None)
                raise AssertionError(("skip", hex(base), interrupt, ok, bad))
            count += 1
# The dataset's own skip records, decoded over zeros as the bench does.
for packed, expected in dataset_skips:
    for base in (0x062800, 0x060000):
        bus = Bus()
        bus.put("packed_len", len(packed))
        bus.put("rle_skips", 0x8000)
        bus.mem[SRC : SRC + len(packed)] = packed
        bus.put("rle_out", base, 3)
        assert call("decode_to", bus)
        assert bytes(bus.mem[base : base + RAW]) == expected
        count += 1
# Timed interrupts through irq.sof_irq, so they also land between and in
# skips, which store nothing for the write-count points above to catch.
for packed, expected in skip_streams[1::3]:
    for period in (37, 101):
        bus = Bus()
        bus.put("packed_len", len(packed))
        bus.put("rle_skips", 0x8000)
        bus.mem[SRC : SRC + len(packed)] = packed
        bus.mem[0x042800 : 0x042800 + RAW] = OLD
        bus.put("rle_out", 0x042800, 3)
        c = cpu_for(bus, "decode_to")
        nxt = period
        for _ in range(3_000_000):
            if c.pc == 0x1FFF:
                break
            if c.count >= nxt and not c.p & 4:
                nxt = c.count + period
                c.interrupt(labels["irq.sof_irq"])
            c.step()
        assert c.pc == 0x1FFF and c.p & 1, period
        assert bytes(bus.mem[0x042800 : 0x042800 + RAW]) == expected, period
        count += 1
# A skip was split across the bank, and some packet ended right on it.
assert ("skip", False) in skip_straddles, skip_straddles
assert any(start for _, start in skip_straddles), skip_straddles
# The same streams are NOT skip streams with rle_skips clear: token 0 is a
# one-byte literal again, so they decode to something else or fail.
ok, got = decode_to(skip_streams[0][0], 0x042800)
assert not (ok and got == skip_streams[0][1])
count += 1
lead = encode_skip(bytes([7]) * (RAW - 1), [False] * (RAW - 1), 10)
for packed in (
    lead + b"\x00\x00\x00",                  # skip of 0
    lead + b"\x00\x01",                       # count missing its high byte
    lead + b"\x00",                            # count missing
    lead + b"\x00\x02\x00",                  # skip overruns the end
    bytes((0, RAW & 255, RAW >> 8)) + b"\x00\x01\x00",  # input left over
    bytes((0, 0xFF, 0xFF)),                    # 65,535 > the frame
    bytes((0, (RAW - 1) & 255, (RAW - 1) >> 8)),            # output short
):
    for base in (0x042800, 0x050000 - RAW, 0x04FFFF):
        ok, got = decode_to(packed, base, skips=True)
        assert not ok, (packed[-4:], hex(base))
        count += 1

for ticks, reps, expected in (
    (1, 8, "0.12"),
    (71, 8, "8.87"),
    (80, 8, "10.00"),
    (65535, 16, "4095.93"),
):
    bus = Bus()
    bus.put("repeats", reps)
    out = []
    c = cpu_for(bus, "print_average", out)
    c.a = ticks
    c.p = 0  # A/X/Y 16-bit entry
    for _ in range(100000):
        if c.pc == 0x1FFF:
            break
        c.step()
    assert "".join(out) == expected, "".join(out)
    count += 1

# Full benchmark flow, with real stream reads and decoder, two different
# records, a synthetic SOF clock and startup-only card/FAT discovery hooks.
selected = records[:1] + records[-1:] if records else []
if selected:
    header = bytearray(512)
    header[:8] = b"F256RLE1"
    struct.pack_into("<HHHHI", header, 8, len(selected), 1, 320, 176, RAW)
    filedata = bytes(header)
    for i, (record, raw, packed) in enumerate(selected):
        record = bytearray(record)
        struct.pack_into("<H", record, 8, i)
        filedata += bytes(record) + raw + packed + bytes((-len(packed)) % 512)
    wire = [
        v
        for k in range(len(filedata) // 512)
        for v in (255, 254, *filedata[k * 512 : (k + 1) * 512], 18, 52)
    ]
    wire += [255] * 7 + [0, 255, 255]  # final CMD12
    bus = Bus(wire)
    out = []
    c = cpu_for(bus, "start", out)
    c.p = 0x34

    def stub_init(cpu):
        bus.put("sd.result", 1, 1)
        cpu.p |= 1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    def stub_mount(cpu):
        bus.put("fat.status", 0, 1)
        cpu.p |= 1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    def stub_open(cpu):
        bus.put("fat.remain", len(filedata), 4)
        cpu.p |= 1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    def stub_fast(cpu):
        bus.put("fat.fast", 1, 1)
        cpu.p |= 1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    for name, fn in (
        ("sd.init", stub_init),
        ("fat.mount", stub_mount),
        ("fat.stream_open", stub_open),
        ("fat.stream_fast", stub_fast),
    ):
        c.hooks[labels[name]] = fn
    next_tick = 7000
    for _ in range(8000000):
        if bus.get("test_result", 1):
            break
        if c.count >= next_tick and not c.p & 4 and not c.e:
            next_tick = c.count + 7000
            c.interrupt(labels["irq.sof_irq"])
        c.step()
    else:
        raise AssertionError("full benchmark timed out")
    assert bus.get("test_result", 1) == 0xA5, "".join(out)
    assert (
        "CASE 0" in "".join(out)
        and "CASE 1" in "".join(out)
        and "RLE BENCH COMPLETE" in "".join(out)
    )
    assert not bus.wire
    count += 1

# Metadata bounds keep corrupted datasets inside the allocated buffers.
base_header = bytearray(512)
base_header[:8] = b"F256RLE1"
struct.pack_into("<HHHHI", base_header, 8, 1, 8, 320, 176, RAW)
for patch in (
    None,
    (8, "H", 0),
    (8, "H", 65),
    (10, "H", 0),
    (10, "H", 17),
    (12, "H", 160),
    (14, "H", 88),
    (16, "I", RAW + 1),
    (16, "I", RAW + 65536),
):
    header = bytearray(base_header)
    if patch is not None:
        offset, fmt, value = patch
        struct.pack_into("<" + fmt, header, offset, value)
    bus = Bus()
    a = labels["sd.sector"]
    bus.mem[a : a + 512] = header
    assert call("validate_header", bus) == (patch is None)
    count += 1

candidate = encode(bytes(RAW))
base_record = bytearray(512)
base_record[:8] = b"RLEFRAME"
struct.pack_into(
    "<HHIH", base_record, 8, 0, 1, len(candidate), (len(candidate) + 511) // 512
)
for patch in (
    None,
    (8, "H", 1),
    (12, "I", 0),
    (12, "I", labels["PACKED_MAX"] + 1),
    (14, "H", 1),
    (16, "H", 0),
    (0, "B", 0),
    (64, "B", 2),  # flags: only 0 and 1 are defined
):
    record = bytearray(base_record)
    if patch is not None:
        offset, fmt, value = patch
        struct.pack_into("<" + fmt, record, offset, value)
    bus = Bus()
    a = labels["sd.sector"]
    bus.mem[a : a + 512] = record
    assert call("validate_record", bus) == (patch is None)
    assert bus.get("rle_skips") == 0 or patch is not None
    count += 1
record = bytearray(base_record)
record[64] = 1
bus = Bus()
bus.mem[labels["sd.sector"] : labels["sd.sector"] + 512] = record
assert call("validate_record", bus) and bus.get("rle_skips") == 0x8000
count += 1

bus = Bus()
bus.mem[DST + RAW - 1] = 1
assert not call("compare_frame", bus)
assert bus.get("first_bad") == RAW - 1
count += 1

print(
    f"PASS: {count} codec/assembled-decoder checks; hardware timings remain unmeasured"
)
