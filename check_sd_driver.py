#!/usr/bin/env python3
"""Check the assembled SD driver and audio ring with the real video IRQ.

Requires 64tass and the CPU emulator from the sibling smw checkout, or:
    python3 check_sd_driver.py --cpu-dir /path/to/smw/tools/emu

Executes the actual player machine code. This checks correctness, not timing;
tests/e2e/sd_speed is the hardware throughput and card-protocol check.
"""

import argparse
from collections import deque
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--cpu-dir",
    type=Path,
    default=HERE.parent / "smw/tools/emu",
    help="directory containing the existing SMW cpu65816.py emulator",
)
parser.add_argument(
    "--main",
    type=Path,
    default=HERE / "main.asm",
    help="player source to assemble (can select a staged driver tree)",
)
args = parser.parse_args()
if not (args.cpu_dir / "cpu65816.py").is_file():
    parser.error("cpu65816.py not found; specify --cpu-dir")
sys.path.insert(0, str(args.cpu_dir))
from cpu65816 import CPU  # noqa: E402

scratch = tempfile.TemporaryDirectory(prefix="f256-sd-check-")
ROOT = Path(scratch.name)
subprocess.run(
    [
        "64tass",
        "--quiet",
        "--vice-labels",
        "--labels=" + str(ROOT / "video.all.labels"),
        "--output-exec=start",
        "--c256-pgz",
        str(args.main),
        "--m65816",
        "-Wno-portable",
        "-o",
        str(ROOT / "video.pgz"),
    ],
    check=True,
)
labels = {}
for line in (ROOT / "video.all.labels").read_text().splitlines():
    _, val, name = line.split()
    labels[name.lstrip(".").replace(":", ".")] = int(val, 16)
image = (ROOT / "video.pgz").read_bytes()


def load():
    mem = bytearray(1 << 24)
    assert image[0] in (ord("Z"), ord("z")), "Expected a PGZ image"
    n = 3 if image[0] == ord("Z") else 4
    i = 1
    while i < len(image):
        addr = int.from_bytes(image[i : i + n], "little")
        i += n
        size = int.from_bytes(image[i : i + n], "little")
        i += n
        if size:
            mem[addr : addr + size] = image[i : i + size]
            i += size
    return mem


# SD_WAIT = 0 (the 25 MHz core): the block readers never poll BUSY, by
# contract -- sd.init proved the byte lands within 7 cycles. Model that
# controller as instant; a slower one is exactly what they do not support.
NO_WAIT = "sd.probe_byte_time" in labels   # assembled only when SD_WAIT = 0


class Bus:
    def __init__(self, rx, busy=0, fault=None):
        self.mem = load()
        self.rx = deque(rx)
        self.delay = 0 if NO_WAIT else busy
        self.left = 0
        self.data = 0xFF
        self.tx = []
        self.audio_tx = []
        self.ring_writes = 0
        self.fault = fault

    def read8(self, a):
        if a == 0xF01D00:
            if self.fault == len(self.tx):
                return 0x80
            if self.left:
                self.left -= 1
                return 0x80
            return 1
        if a == 0xF01D01:
            assert not self.left, "SPI read before ready"
            return self.data
        if a == 0xF01660:
            return 1  # actual video IRQ: SOF
        return self.mem[a]

    def write8(self, a, v):
        if a == 0xF01D01:
            assert not self.left, "SPI write before ready"
            self.tx.append(v)
            self.data = self.rx.popleft() if self.rx else 0xFF
            self.left = self.delay
        elif a == 0xF01D00:
            pass
        elif a == 0xF01660:
            pass
        elif a == 0xF01707:
            self.audio_tx.append(v)
        else:
            self.mem[a] = v
            if 0x014000 <= a < 0x016000:
                self.ring_writes += 1

    def put(self, name, v, n=3):
        a = labels[name]
        self.mem[a : a + n] = v.to_bytes(n, "little")

    def get(self, name, n=3):
        a = labels[name]
        return int.from_bytes(self.mem[a : a + n], "little")


def run(label, bus, p=0x30, interrupt=False):
    c = CPU(bus)
    c.e = 0
    c.p = p
    c.pc = labels[label if "." in label else "sd." + label]
    c.s = 0x1FFF
    # The caller-visible A is 8 bits with M set; bitmap helpers use B as scratch.
    c.a = 0x63 if p & 0x20 else 0x7B63
    c.x = 0x35 if p & 0x10 else 0x7535
    c.y = 0x69 if p & 0x10 else 0x8469
    original = (c.a, c.x, c.y, c.p, c.s, c.dbr, c.d)
    c.push16(0x1FFE)  # RTS to $1fff
    irqs = 0
    triggered = set()
    tx_base = len(bus.tx)
    checkpoints = (
        (5, 129, 130, 449) if label == "read_block_dbl" else (5, 130, 258, 513)
    )
    if label in ("read_block_row2", "read_block_to", "read_block_packed"):
        # Interrupt every lane in an unrolled group and near span/sector ends.
        checkpoints = (4, 5, 6, 7, 129, 130, 257, 258, 512, 513)
    for _ in range(1000000):
        if c.pc == 0x1FFF:
            break
        if (
            interrupt
            and c.dbr == 0xF0
            and len(bus.tx) - tx_base in checkpoints
            and len(bus.tx) not in triggered
        ):
            triggered.add(len(bus.tx))
            c.interrupt(labels["vsync_irq"])
            irqs += 1
        c.step()
    else:
        raise AssertionError("instruction budget exhausted: " + label)
    assert (
        c.a & (255 if p & 0x20 else 65535),
        c.x,
        c.y,
        c.p & ~1,
        c.s,
        c.dbr,
        c.d,
    ) == (original[0], original[1], original[2], original[3] & ~1, *original[4:]), (
        label,
        original,
        (c.a, c.x, c.y, c.p, c.s, c.dbr, c.d),
    )
    if interrupt:
        assert irqs == len(checkpoints), irqs
    return bool(c.p & 1)


payload = bytes(((i * 73 + (i >> 3) * 19) ^ 0xA5) & 255 for i in range(512))
count = 0
for label, stride in [("read_block", 1), ("read_block_to", 1),
                      ("read_block_to2", 2), ("read_block_packed", 1)]:
    live_audio = label in ("read_block_to", "read_block_packed")
    dest_base = 0x080000 if label == "read_block_packed" else 0x040000
    offsets = (0, 0x120, 0xFB00, 0xFF00, 0xFFFF)
    if label == "read_block_packed":
        offsets += (0x6200, 0xFE00, 0x10000)  # patched pages and next-bank fallback
    for p in (0, 0x10, 0x20, 0x30):
        for delay in (0, 1, 3):
            for off in offsets:
                bus = Bus([0xFF, 0xFE, *payload, 0x12, 0x34], delay)
                dest = dest_base + off
                bus.put("sd.dest", dest)
                bus.mem[dest : dest + 1024] = bytes([0x5A]) * 1024
                if live_audio:
                    bus.put("audio_on", 1, 1)
                    bus.put("q_int", 16, 2)
                    bus.put("ring_w", 160, 2)
                    bus.mem[0x014000:0x0140A0] = payload[:160]
                assert run(label, bus, p, True)
                addr = labels["sd.sector"] if label == "read_block" else dest
                assert bytes(bus.mem[addr : addr + 512 * stride : stride]) == payload
                assert bus.get("sd.dest") == dest + (
                    0 if label == "read_block" else 512 * stride
                )
                if label == "read_block_to2":
                    assert bus.mem[addr + 1 : addr + 1024 : 2] == bytes([0x5A]) * 512
                if live_audio:
                    assert bytes(bus.audio_tx) == payload[:160]
                    assert bus.get("underruns", 2) == 0
                assert (
                    not bus.rx and len(bus.tx) == 516 and all(v == 255 for v in bus.tx)
                )
                count += 1
    for rx, fault in [([0x0B], None), ([0xFE, *payload, 0x12, 0x34], 515)]:
        bus = Bus(rx, fault=fault)
        bus.put("sd.dest", dest_base)
        assert not run(label, bus)
        count += 1
# Low-resolution bitmap: compare the full doubled rectangle, including
# unaligned pointers, span boundaries, bank crossings, and IRQs mid-pixel.
for p in (0, 0x10, 0x20, 0x30):
    for delay in (0, 1, 3):
        for off in (0, 0x120, 0xFF00, 0xFFFF):
            dest = 0x040000 + off
            bus = Bus([0xFF, 0xFE, *payload, 0x12, 0x34], delay)
            bus.put("sd.dest", dest)
            bus.mem[dest - 1 : dest + 1921] = bytes([0x5A]) * 1922
            bus.put("audio_on", 1, 1)
            bus.put("q_int", 16, 2)
            bus.put("ring_w", 64, 2)
            bus.mem[0x014000:0x014040] = payload[:64]
            assert run("read_block_dbl", bus, p, True)
            assert bytes(bus.audio_tx) == payload[:64]
            assert bus.get("ring_r", 2) == 64
            expected = b"".join(
                bytes(v for v in payload[y * 160 : (y + 1) * 160] for _ in range(2)) * 2
                for y in range(3)
            )
            assert bus.mem[dest : dest + 1920] == expected
            assert bus.mem[dest - 1] == bus.mem[dest + 1920] == 0x5A
            assert bus.get("sd.dest") == dest + 1920
            assert bus.get("sd.dest2") == dest + 2240
            assert not bus.rx and len(bus.tx) == 516 and all(v == 255 for v in bus.tx)
            count += 1

# Thirty sectors make a low-resolution frame. Use a changing payload for
# every sector and cross a destination bank to catch pointer drift between
# calls; every call also takes IRQs with a pixel live in A.
for delay in (0, 3):
    blocks = [
        bytes(((i * 73 + (i >> 3) * 19 + k * 37) ^ 0xA5) & 255 for i in range(512))
        for k in range(30)
    ]
    wire = [v for block in blocks for v in (0xFF, 0xFE, *block, 0x12, 0x34)]
    bus = Bus(wire, delay)
    dest = 0x04FF80
    bus.put("sd.dest", dest)
    for k, block in enumerate(blocks):
        assert run("read_block_dbl", bus, interrupt=True)
        expected = b"".join(
            bytes(v for v in block[y * 160 : (y + 1) * 160] for _ in range(2)) * 2
            for y in range(3)
        )
        start = dest + k * 1920
        assert bus.mem[start : start + 1920] == expected
        assert bus.get("sd.dest") == start + 1920
    assert not bus.rx and len(bus.tx) == 30 * 516
    count += 1

# Wide bitmap: sector ends, row ends and the 256-byte split need independent
# coverage because 512-byte sectors do not divide 320-byte rows.
for p in (0, 0x10, 0x20, 0x30):
    for delay in (0, 1, 3):
        for off in (0, 0x120, 0xFF00, 0xFFFF):
            for col in (
                0,
                1,
                2,
                3,
                4,
                64,
                128,
                192,
                252,
                253,
                254,
                255,
                256,
                257,
                316,
                319,
            ):
                dest = 0x040000 + off
                bus = Bus([0xFF, 0xFE, *payload, 0x12, 0x34], delay)
                bus.put("sd.dest", dest)
                bus.put("sd.dbl_col", col, 2)
                rows = (col + 512 + 319) // 320
                expected = bytearray([0x5A]) * (rows * 640)
                bus.mem[dest - 1 : dest + len(expected) + 1] = bytes([0x5A]) * (
                    len(expected) + 2
                )
                for i, pixel in enumerate(payload):
                    row, x = divmod(col + i, 320)
                    expected[row * 640 + x] = pixel
                    expected[row * 640 + 320 + x] = pixel
                bus.put("audio_on", 1, 1)
                bus.put("q_int", 16, 2)
                bus.put("ring_w", 160, 2)
                bus.mem[0x014000:0x0140A0] = payload[:160]
                assert run("read_block_row2", bus, p, True)
                assert bus.mem[dest : dest + len(expected)] == expected, (
                    p,
                    delay,
                    off,
                    col,
                    next(
                        (i, a, b)
                        for i, (a, b) in enumerate(
                            zip(bus.mem[dest : dest + len(expected)], expected)
                        )
                        if a != b
                    ),
                )
                assert bus.mem[dest - 1] == bus.mem[dest + len(expected)] == 0x5A
                assert bus.get("sd.dest") == dest + ((col + 512) // 320) * 640
                assert bus.get("sd.dest2") == bus.get("sd.dest") + 320
                assert bus.get("sd.dbl_col", 2) == (col + 512) % 320
                assert bytes(bus.audio_tx) == payload[:160]
                assert bus.get("underruns", 2) == 0
                assert not bus.rx and len(bus.tx) == 516
                count += 1

# All 55 pixel sectors of a 320x88 frame, with the real 192/64/256/128/0
# sequence of sector-end columns and destination bank crossings.
for delay in (0, 3):
    blocks = [
        bytes(((i * 73 + (i >> 3) * 19 + k * 37) ^ 0xA5) & 255 for i in range(512))
        for k in range(55)
    ]
    wire = [v for block in blocks for v in (0xFF, 0xFE, *block, 0x12, 0x34)]
    bus = Bus(wire, delay)
    dest = 0x04FF80
    bus.put("sd.dest", dest)
    for k in range(55):
        assert run("read_block_row2", bus, interrupt=True)
        assert bus.get("sd.dest") == dest + ((k + 1) * 512 // 320) * 640
        assert bus.get("sd.dbl_col", 2) == ((k + 1) * 512) % 320
    pixels = b"".join(blocks)
    expected = b"".join(pixels[y * 320 : (y + 1) * 320] * 2 for y in range(88))
    assert bus.mem[dest : dest + len(expected)] == expected
    assert bus.get("sd.dbl_col", 2) == 0
    assert not bus.rx and len(bus.tx) == 55 * 516
    count += 1

# Both bitmap readers share the CRC tail; retain error and wide-output checks.
for label in ("read_block_dbl", "read_block_row2"):
    for fault in (None, 515):
        bus = Bus([0xFE, *payload, 0x12, 0x34], fault=fault)
        bus.put("sd.dest", 0x040000)
        assert run(label, bus) == (fault is None)
        if fault is None:
            if label == "read_block_dbl":
                for y in range(3):
                    row = bytes(
                        v for v in payload[y * 160 : (y + 1) * 160] for _ in range(2)
                    )
                    for yy in (y * 2, y * 2 + 1):
                        assert (
                            bus.mem[0x040000 + yy * 320 : 0x040000 + (yy + 1) * 320]
                            == row
                        )
            else:
                assert bus.mem[0x040000:0x040140] == payload[:320]
                assert bus.mem[0x040140:0x040280] == payload[:320]
                assert bus.mem[0x040280:0x040340] == payload[320:]
                assert bus.mem[0x0403C0:0x040480] == payload[320:]
        count += 1
for fault in (None, 1, 6, 7, 8, 9, 10, 11):
    bus = Bus([*[0xFF] * 6, 0xFF, 0, 0, 0xFF, 0xFF], fault=fault)
    assert run("multi_stop", bus) == (fault is None)
    count += 1
bus = Bus([*[0xFF] * 6, 0xFF, 4])
assert not run("multi_stop", bus)
count += 1
# A failed final CMD12 must propagate through fat.stream_next as status 6.
for fault in (None, 516, 523, 524):
    bus = Bus([0xFE, *payload, 0x12, 0x34, *[0xFF] * 7, 0, 0xFF, 0xFF], fault=fault)
    bus.put("fat.remain", 512, 4)
    bus.put("fat.fast", 1, 1)
    assert run("fat.stream_next", bus) == (fault is None)
    assert bus.get("fat.fast", 1) == 0
    assert bus.get("fat.status", 1) == (0 if fault is None else 6)
    count += 1


def call_player(label, bus, inject_copy_irqs=False, capture=None):
    """Audio helpers clobber A/X/Y; only their return widths/bank are fixed."""
    c = CPU(bus)
    c.e = 0
    c.p = 0x30
    c.pc = labels[label]
    c.s = 0x1FFF
    c.push16(0x1FFE)

    # The shared emulator normally executes a complete MVN in one host step.
    # Model its byte iterations separately here so IRQs can interrupt the
    # instruction as they can on hardware, with PC returning to the MVN.
    def mvn_byte():
        dst, src = c.fetch8(), c.fetch8()
        c.dbr = dst
        c.w8((dst << 16) | c.y, c.r8((src << 16) | c.x))
        mask = 0xFF if c.x8 else 0xFFFF
        c.x, c.y = (c.x + 1) & mask, (c.y + 1) & mask
        c.a = (c.a - 1) & 0xFFFF
        if c.a != 0xFFFF:
            c.pc = (c.pc - 3) & 0xFFFF

    c.table[0x54] = mvn_byte
    if capture is not None:

        def emit(cpu):
            capture.append(chr(cpu.a & 255))
            cpu.pc = (cpu.pull16() + 1) & 65535
            return True

        def newline(cpu):
            capture.append("\n")
            cpu.pc = (cpu.pull16() + 1) & 65535
            return True

        c.hooks[labels["terminal.write"]] = emit
        c.hooks[labels["terminal.newline"]] = newline
    published = bus.get("ring_w", 2)
    irqs = 0
    for _ in range(1000000):
        if c.pc == 0x1FFF:
            break
        if (
            inject_copy_irqs
            and irqs < 4
            and bus.ring_writes >= (1, 16, 128, 256)[irqs]
            and c.dbr == 1
            and bus.mem[c.pc] == 0x54  # interrupt an in-progress MVN
        ):
            assert bus.get("ring_w", 2) == published
            c.interrupt(labels["vsync_irq"])
            irqs += 1
        c.step()
    else:
        raise AssertionError("audio helper exceeded instruction budget: " + label)
    assert c.s == 0x1FFF and c.dbr == 0 and c.d == 0
    assert c.p & 0x30 == 0x30
    if inject_copy_irqs:
        assert irqs == 4, (irqs, published, bus.ring_writes)
    return c


ring_pattern = bytes(((i * 31 + (i >> 4) * 13) ^ 0xA6) & 255 for i in range(8192))
# Feeding covers no work, exact ring ends, split transfers, underruns and
# maximum occupancy. The independent model uses modulo indexing byte by byte.
for reader in (0, 1, 8190, 8191):
    for available in (0, 1, 16, 257, 8191):
        for quota in (0, 1, 16, 257, 1024):
            bus = Bus([])
            bus.mem[0x014000:0x016000] = ring_pattern
            bus.put("audio_on", 1, 1)
            bus.put("ring_r", reader, 2)
            bus.put("ring_w", (reader + available) & 8191, 2)
            bus.put("q_int", quota, 2)
            call_player("feed_audio", bus)
            sent = min(available, quota)
            expected = bytes(ring_pattern[(reader + i) & 8191] for i in range(sent))
            assert bytes(bus.audio_tx) == expected
            assert bus.get("audio_sent", 4) == sent
            assert bus.get("ring_r", 2) == (reader + sent) & 8191
            assert bus.get("owe", 2) == min(quota - sent, 600)
            assert bus.get("underruns", 2) == int(available < quota)
            count += 1

bus = Bus([])
bus.mem[0x014000:0x016000] = ring_pattern
for name, value, size in (
    ("audio_on", 1, 1),
    ("ring_r", 8190, 2),
    ("ring_w", 100, 2),
    ("q_int", 10, 2),
    ("q_frac", 32768, 2),     # 8.16 quota since the 32-bit player
    ("frac_acc", 32768, 2),
    ("owe", 7, 2),
):
    bus.put(name, value, size)
call_player("feed_audio", bus)
assert bytes(bus.audio_tx) == bytes(ring_pattern[(8190 + i) & 8191] for i in range(18))
assert bus.get("frac_acc", 2) == 0 and bus.get("owe", 2) == 0
count += 1

# Produce a complete three-sector audio slice. ring_w is published once per
# sector; the source header and padding must never enter the ring.
for writer in (0, 1, 7682, 7683, 8190, 8191):
    for length in (0, 1, 2, 16, 510, 511, 512, 1022, 1023, 1534):
        bus = Bus([])
        bus.put("ring_w", writer, 2)
        bus.put("ring_r", writer, 2)
        data = bytes(((i * 47 + (i >> 3) * 17) ^ 0x53) & 255 for i in range(length))
        source = length.to_bytes(2, "little") + data
        source += bytes([0xD7]) * (1536 - len(source))
        expected = bytearray([0x5A]) * 8192
        bus.mem[0x013FFF:0x016001] = bytes([0x5A]) * 8194
        for i, value in enumerate(data):
            expected[(writer + i) & 8191] = value
        for sector in range(3):
            bus.put("sec_k", sector, 2)
            buf = labels["sd.sector"]
            bus.mem[buf : buf + 512] = source[sector * 512 : (sector + 1) * 512]
            call_player("put_audio", bus)
            copied = min(length, (sector + 1) * 512 - 2)
            assert bus.get("ring_w", 2) == (writer + copied) & 8191
            assert bus.get("a_left", 2) == length - copied
        assert bus.mem[0x014000:0x016000] == expected
        assert bus.mem[0x013FFF] == bus.mem[0x016000] == 0x5A
        assert bus.get("overflows", 2) == 0
        assert bus.get("audio_put", 4) == length
        assert bus.get("slice_min", 2) == bus.get("slice_max", 2) == length
        count += 1

# Mid-MVN IRQs may consume only the old, published data, even when the new
# copy wraps. They must preserve MVN's register widths and destination bank.
for writer in (0, 7683, 8191):
    bus = Bus([])
    reader = (writer - 300) & 8191
    bus.put("ring_r", reader, 2)
    bus.put("ring_w", writer, 2)
    bus.put("audio_on", 1, 1)
    bus.put("q_int", 16, 2)
    bus.put("vmode", 1, 1)
    bus.put("flip_pending", 1, 1)
    bus.put("flip_buf", 1, 1)
    palette = payload * 2
    bus.mem[0x016400:0x016800] = palette
    for i in range(300):
        bus.mem[0x014000 + ((reader + i) & 8191)] = ring_pattern[i]
    buf = labels["sd.sector"]
    bus.mem[buf : buf + 512] = (510).to_bytes(2, "little") + payload[:510]
    bus.put("sec_k", 0, 2)
    call_player("put_audio", bus, inject_copy_irqs=True)
    assert bytes(bus.audio_tx) == ring_pattern[:64]
    assert bus.get("ring_r", 2) == (reader + 64) & 8191
    assert bus.get("ring_w", 2) == (writer + 510) & 8191
    assert (
        bytes(bus.mem[0x014000 + ((writer + i) & 8191)] for i in range(510))
        == payload[:510]
    )
    assert bus.get("underruns", 2) == 0
    assert bus.get("audio_put", 4) == 510 and bus.get("audio_sent", 4) == 64
    assert bus.get("flip_pending", 1) == 0
    assert bus.mem[0xF03000:0xF03400] == palette
    count += 1

# A full ring still rejects the entire slice without writing any bytes.
bus = Bus([])
bus.put("ring_r", 1, 2)
bus.put("ring_w", 0, 2)
bus.put("sec_k", 0, 2)
buf = labels["sd.sector"]
bus.mem[buf : buf + 2] = (16).to_bytes(2, "little")
call_player("put_audio", bus)
assert bus.get("overflows", 2) == 1 and bus.get("a_left", 2) == 0
assert bus.get("ring_w", 2) == 0 and bus.ring_writes == 0
assert bus.get("audio_put", 4) == 0
count += 1

# Existing bitmap headers remain valid; full height requires exactly
# 320x176 / 115 sectors, so older row-doubled layouts cannot be confused.
for width, height, sectors, top, mode in (
    (160, 88, 35, 32, 0),
    (320, 88, 60, 32, 1),
    (320, 176, 115, 32, 2),
    (160, 176, 115, 32, None),
    (320, 176, 60, 32, None),
    (320, 88, 115, 32, None),
    (320, 175, 115, 32, None),
    (320, 176, 115, 31, None),
):
    header = bytearray(512)
    header[:8] = b"F256BMV1"
    header[8:12] = bytes((8, width // 2, height, top))
    header[12], header[16], header[27] = 1, sectors, 8
    bus = Bus([0xFF, 0xFE, *header, 0x12, 0x34])
    bus.put("fat.remain", 1024, 4)
    bus.put("fat.fast", 1, 1)
    c = call_player("read_header", bus)
    assert bool(c.p & 1) == (mode is not None)
    if mode is not None:
        assert bus.get("bm_wide", 1) == mode
        assert bus.get("blk_sectors", 1) == sectors
        assert bus.get("tpf", 2) == 8
        assert bus.get("total_ticks", 2) == 8
        for buf in (0, 1):
            bus.put("buf", buf, 2)
            call_player("aim_bm_pix", bus)
            assert bus.get("fat.into", 1) == (3, 4, 1)[mode]
            assert bus.get("sd.dest") == ((4 + buf * 2) << 16) + 32 * 320
    count += 1

for magic, glyphs, sectors in ((b"F256TXV4", 0, 29), (b"F256TXV5", 1, 40)):
    header = bytearray(512)
    header[:8] = magic
    header[8:12] = bytes((15, 80, 44, 8))
    header[12], header[16], header[27] = 1, sectors, 4
    bus = Bus([0xFF, 0xFE, *header, 0x12, 0x34])
    bus.put("fat.remain", 1024, 4)
    bus.put("fat.fast", 1, 1)
    c = call_player("read_header", bus)
    assert c.p & 1 and bus.get("vmode", 1) == 0
    assert bus.get("tx512", 1) == glyphs and bus.get("blk_sectors", 1) == sectors
    count += 1

# The slow (fragmented-file) direct copies must carry into the bank too.
for stride in (1, 2):
    for off in (0xFF00, 0xFFFF):
        bus = Bus([])
        dest = 0x040000 + off
        bus.put("sd.dest", dest)
        bus.put("fat.into", stride, 1)
        source = labels["sd.sector"]
        bus.mem[source : source + 512] = payload
        call_player("fat.copy_into", bus)
        assert bytes(bus.mem[dest : dest + 512 * stride : stride]) == payload
        assert bus.get("sd.dest") == dest + 512 * stride
        count += 1

# Full 320x176 frame: no row duplication, 110 consecutive pixel sectors.
# Its real destination starts at +$2800 and crosses into the next bank.
for buf in (0, 1):
    for delay in (0, 3):
        pixels = bytes(
            ((i * 37 + (i >> 8) * 11) ^ 0xA3) & 255 for i in range(320 * 176)
        )
        wire = [
            v
            for k in range(110)
            for v in (0xFF, 0xFE, *pixels[k * 512 : (k + 1) * 512], 0x12, 0x34)
        ]
        bus = Bus(wire, delay)
        bus.put("buf", buf, 2)
        bus.put("bm_wide", 2, 1)
        call_player("aim_bm_pix", bus)
        dest = bus.get("sd.dest")
        bus.mem[dest - 1 : dest + len(pixels) + 1] = bytes([0x5A]) * (len(pixels) + 2)
        for sector in range(110):
            assert run("read_block_to", bus, interrupt=True)
            assert bus.get("sd.dest") == dest + (sector + 1) * 512
        assert bus.mem[dest : dest + len(pixels)] == pixels
        assert bus.mem[dest - 1] == bus.mem[dest + len(pixels)] == 0x5A
        assert not bus.rx and len(bus.tx) == 110 * 516
        count += 1

# Exercise each bitmap phase loader in both display buffers and through
# CMD18/direct stores as well as CMD17/buffer-and-copy fragmented-file reads.
bitmap_frames = {}
for mode in (0, 1, 2):
    audio = bytes((i * 43 + 7) & 255 for i in range(1335))
    palette = payload * 2
    width, height = ((160, 88), (320, 88), (320, 176))[mode]
    source_pixels = bytes((i * 17 + (i >> 7)) & 255 for i in range(width * height))
    rows = [source_pixels[y * width : (y + 1) * width] for y in range(height)]
    if mode == 0:
        rows += [bytes(width)] * 2
        pixel_blocks = b"".join(
            b"".join(rows[y : y + 3]) + bytes(32) for y in range(0, 90, 3)
        )
        expected = b"".join(bytes(p for p in row for _ in range(2)) * 2 for row in rows)
    else:
        pixel_blocks = source_pixels
        expected = b"".join(row * (2 if mode == 1 else 1) for row in rows)
    audio_slot = len(audio).to_bytes(2, "little") + audio
    audio_slot += bytes(1536 - len(audio_slot))
    frame_data = audio_slot + palette + pixel_blocks
    sectors = (35, 60, 115)[mode]
    assert len(frame_data) == sectors * 512
    bitmap_frames[mode] = frame_data
    for buf in (0, 1):
        for fast in (0, 1):
            wire = []
            for k in range(sectors):
                if not fast:
                    wire.extend([0xFF] * 8 + [0])  # CMD17 select/packet/R1
                wire.extend(
                    (0xFF, 0xFE, *frame_data[k * 512 : (k + 1) * 512], 0x12, 0x34)
                )
            bus = Bus(wire)
            bus.put("vmode", 1, 1)
            bus.put("bm_wide", mode, 1)
            bus.put("buf", buf, 2)
            bus.put("blk_sectors", sectors, 1)
            bus.put("fat.remain", len(frame_data) + 512, 4)
            bus.put("fat.fast", fast, 1)
            bus.put("fat.sec_left", 127, 1)
            dest = ((4 + buf * 2) << 16) + 32 * 320
            bus.mem[dest - 1 : dest + len(expected) + 1] = bytes([0x5A]) * (
                len(expected) + 2
            )
            c = call_player("load_frame", bus)
            assert c.p & 1, (mode, buf, fast)
            assert bus.mem[dest : dest + len(expected)] == expected, (mode, buf, fast)
            assert bus.mem[dest - 1] == bus.mem[dest + len(expected)] == 0x5A
            assert bus.mem[0x014000 : 0x014000 + len(audio)] == audio
            assert bus.get("ring_w", 2) == len(audio)
            pal_addr = 0x016000 + buf * 1024
            assert bus.mem[pal_addr : pal_addr + 1024] == palette
            assert bus.get("fat.into", 1) == 0 and bus.get("fat.remain", 4) == 512
            assert bus.get("sec_k", 2) == sectors
            assert bus.get("fat.status", 1) == 0
            assert not bus.rx and len(bus.tx) == sectors * (516 if fast else 525)
            count += 1

# Text V4/V5 frames retain their font, LUT, glyph and colour routing.
for v5 in (0, 1):
    for buf in (0, 1):
        audio = bytes((i * 43 + 7) & 255 for i in range(1335))
        audio_slot = len(audio).to_bytes(2, "little") + audio
        audio_slot += bytes(1536 - len(audio_slot))
        font = bytes((i * 7 + 9) & 255 for i in range(4096 if v5 else 2048))
        palette = payload
        glyphs = bytes((i * 3 + 11) & 255 for i in range(7168 if v5 else 3584))
        colours = bytes((i * 5 + 17) & 255 for i in range(7168))
        frame_data = audio_slot + font + palette + glyphs + colours
        sectors = 40 if v5 else 29
        assert len(frame_data) == sectors * 512
        wire = [
            v
            for k in range(sectors)
            for v in (0xFF, 0xFE, *frame_data[k * 512 : (k + 1) * 512], 0x12, 0x34)
        ]
        bus = Bus(wire)
        for name, value in (
            ("tx512", v5),
            ("t_font", 3),
            ("t_pal", 11 if v5 else 7),
            ("t_glyph", 12 if v5 else 8),
            ("t_colour", 26 if v5 else 15),
            ("blk_sectors", sectors),
            ("fat.fast", 1),
        ):
            bus.put(name, value, 1)
        bus.put("buf", buf, 2)
        bus.put("fat.remain", len(frame_data) + 512, 4)
        c = call_player("load_frame", bus)
        assert c.p & 1
        font_addr = 0xF0A000 + buf * len(font)
        assert bus.mem[font_addr : font_addr + len(font)] == font
        assert bus.mem[0xF08000 + buf * 512 : 0xF08200 + buf * 512] == palette
        assert bus.mem[0xF08800 + buf * 512 : 0xF08A00 + buf * 512] == palette
        glyph_addr = (0x102800 if buf else 0x100000) + 1280
        stride = 1 if v5 else 2
        assert (
            bytes(bus.mem[glyph_addr : glyph_addr + len(glyphs) * stride : stride])
            == glyphs
        )
        if not v5:
            assert bus.mem[glyph_addr + 1 : glyph_addr + len(glyphs) * 2 : 2] == bytes(
                len(glyphs)
            )
        colour_addr = (0x107800 if buf else 0x105000) + 1280
        assert bus.mem[colour_addr : colour_addr + len(colours)] == colours
        assert bus.mem[0x014000 : 0x014000 + len(audio)] == audio
        assert bus.get("fat.into", 1) == 0 and not bus.rx
        count += 1

# A transport failure in any bitmap phase must propagate and release routing.
for failed_sector in (0, 2, 3, 4, 5, 114):
    frame_data = bitmap_frames[2]
    wire = [
        v
        for k in range(failed_sector)
        for v in (0xFF, 0xFE, *frame_data[k * 512 : (k + 1) * 512], 0x12, 0x34)
    ]
    wire.append(0x0B)  # SD error token at the failed sector
    # CMD12 (six bytes and the stuff byte), then R1 = 0: multi_stop waits up
    # to 65,280 bytes for R1 since 00d040e, so the card must answer.
    wire += [0xFF] * 7 + [0x00]
    bus = Bus(wire)
    bus.put("vmode", 1, 1)
    bus.put("bm_wide", 2, 1)
    bus.put("blk_sectors", 115, 1)
    bus.put("fat.fast", 1, 1)
    bus.put("fat.remain", len(frame_data) + 512, 4)
    c = call_player("load_frame", bus)
    assert not c.p & 1
    assert bus.get("fat.into", 1) == bus.get("fat.fast", 1) == 0
    assert bus.get("fat.status", 1) == 6
    assert bus.get("sec_k", 2) == failed_sector
    count += 1

# Clean EOF also clears any routing left by the caller.
bus = Bus([])
bus.put("vmode", 1, 1)
bus.put("fat.into", 4, 1)
c = call_player("load_frame", bus)
assert not c.p & 1 and bus.get("fat.into", 1) == 0 and not bus.tx
count += 1

# Exact prepared-sample quota and readable diagnostic output. These report
# independent totals to distinguish hardware starvation from missing input.
bus = Bus([])
bus.put("frames", 225, 2)
bus.put("tpf", 8, 2)
bus.put("total_ticks", 1800, 4)  # cached validation result from read_header
bus.put("audio_total", 300240, 4)
call_player("audio_quota", bus)
assert bus.get("q_int", 2) == 166 and bus.get("q_frac", 2) == 52428
bus.put("audio_put", 300240, 4)
bus.put("audio_sent", 300240, 4)
bus.put("slice_min", 1334, 2)
bus.put("slice_max", 1335, 2)
text_output = []
call_player("report_audio_stats", bus, capture=text_output)
report_text = "".join(text_output)
assert "AUDIO COPIED 300240 OF 300240  SENT 300240" in report_text, report_text
assert "AUDIO QUOTA 166+52428/65536 BYTES/TICK  SLICE 1334-1335" in report_text, report_text
count += 1

# Reproduce the hardware report: all frames were loaded, but 224 were late
# and elapsed time exceeded the schedule. Idle timing must not claim a
# sub-budget load; the observed frame interval is 2240 / 224 = 10 ticks.
bus = Bus([])
for name, value, size in (
    ("late", 224, 2),
    ("frame", 225, 2),
    ("frames", 225, 2),
    ("elapsed", 2240, 2),
    ("tpf", 8, 2),
):
    bus.put(name, value, size)
captured = []
call_player("report_load_stats", bus, capture=captured)
load_report = "".join(captured)
assert "FRAME LOAD UNAVAILABLE: DEADLINES MISSED" in load_report, load_report
assert "ACTUAL FRAME INTERVAL AVG 10.00 TICKS" in load_report, load_report
assert "FRAME LOAD AVG" not in load_report
count += 1

bus.put("late", 0, 2)
bus.put("meas_count", 223, 2)
bus.put("idle_sum", 223 * 2000, 4)
bus.put("min_idle", 2000, 2)
captured = []
call_player("report_load_stats", bus, capture=captured)
load_report = "".join(captured)
assert "FRAME LOAD AVG" in load_report and "OF 8 TICKS" in load_report, load_report
assert "UNAVAILABLE" not in load_report
count += 1

# Header duration boundaries: exact 65535-tick durations are valid, while
# every overflow (including a wrap to zero) must fail before audio_quota.
for frame_count, tpf, valid in (
    # 32-bit frame count and tick total since 7bb5337: only a zero count or
    # a product past 32 bits fails. check_player_long.py covers the rest.
    (0, 8, False),
    (1, 8, True),
    (8192, 8, True),
    (65535, 2, True),
    (65536, 1, True),
    (258, 255, True),
    ((1 << 32) - 1, 1, True),
    ((1 << 32) - 1, 2, False),
    ((1 << 31), 2, False),
):
    header = bytearray(512)
    header[:8] = b"F256BMV1"
    header[8:12] = bytes((8, 160, 176, 32))
    header[12:16] = frame_count.to_bytes(4, "little")
    header[16], header[27] = 115, tpf
    bus = Bus([0xFF, 0xFE, *header, 0x12, 0x34])
    bus.put("fat.remain", 1024, 4)
    bus.put("fat.fast", 1, 1)
    c = call_player("read_header", bus)
    assert bool(c.p & 1) == valid, (frame_count, tpf)
    if valid:
        assert bus.get("total_ticks", 4) == frame_count * tpf
        call_player("audio_quota", bus)
        assert bus.get("q_int", 2) == bus.get("q_frac", 2) == 0
    count += 1

# Two-frame scheduling with actual IRQ flips. Completing the second load
# after its SOF has already occurred must count as late, even if slack=0.
# Also cover on-time flips, an already-negative slack, and tick wraparound.
for initial_tick, second_load_tick, expected_late in (
    (0, 8, 0),
    (0, 9, 1),
    (0, 10, 1),
    (65530, 2, 0),
    (65530, 3, 1),
    (65530, 4, 1),
):
    bus = Bus([])
    bus.put("frames", 2, 2)
    bus.put("tpf", 8, 2)
    c = CPU(bus)
    c.e, c.p, c.s, c.pc = 0, 0x30, 0x1FFF, labels["play"]
    c.push16(0x1FFE)
    load_calls = []

    def scripted_load(cpu):
        tick = initial_tick if not load_calls else second_load_tick
        load_calls.append(tick)
        bus.put("ticks", tick, 2)
        cpu.p |= 1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    def no_key(cpu):
        cpu.p &= ~1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    def skip_codec_tail(cpu):
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True

    c.hooks[labels["load_frame"]] = scripted_load
    c.hooks[labels["get_key"]] = no_key
    c.hooks[labels["wait_ticks"]] = skip_codec_tail
    flipped_first = flipped_last = False
    for _ in range(100000):
        if c.pc == 0x1FFF:
            break
        if (
            not flipped_first
            and bus.get("frame", 2) == 1
            and bus.get("flip_pending", 1)
            and c.pc == labels["play._wait_flip"]
        ):
            c.interrupt(labels["vsync_irq"])
            flipped_first = True
        elif (
            not flipped_last and bus.get("frame", 2) == 2 and bus.get("flip_pending", 1)
        ):
            c.interrupt(labels["vsync_irq"])
            flipped_last = True
        c.step()
    else:
        raise AssertionError("scripted playback did not finish")
    assert flipped_first and flipped_last and len(load_calls) == 2
    assert bus.get("late", 2) == expected_late
    assert bus.get("ticks", 2) == (second_load_tick + 1) & 65535
    assert bus.get("elapsed", 2) == (second_load_tick - initial_tick) & 65535
    assert c.s == 0x1FFF and c.dbr == c.d == 0
    captured = []
    call_player("report_load_stats", bus, capture=captured)
    assert ("DEADLINES MISSED" in "".join(captured)) == bool(expected_late)
    count += 1

print(
    f"PASS: {count} assembled-player cases (pixels, SPI, ring copies, audio order/wrap, register/stack/bank restoration, live IRQs, failures)"
)
