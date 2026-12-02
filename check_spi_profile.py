#!/usr/bin/env python3
"""Check spi_profile's assembled loops, reports and startup (not hardware speed)."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--cpu-dir", type=Path, default=HERE.parent / "smw/tools/emu"
)
args = parser.parse_args()
if not (args.cpu_dir / "cpu65816.py").is_file():
    parser.error("cpu65816.py not found; specify --cpu-dir")
sys.path.insert(0, str(args.cpu_dir))
from cpu65816 import CPU  # noqa: E402

scratch = tempfile.TemporaryDirectory(prefix="spi-profile-check-")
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
        str(HERE / "spi_profile.asm"),
    ],
    check=True,
)
labels = {}
for line in (tmp / "labels").read_text().splitlines():
    _, addr, name = line.split()
    labels[name.lstrip(".").replace(":", ".")] = int(addr, 16)
SPI_CTRL = labels["sd.SPI_CTRL"]
SPI_DATA = labels["sd.SPI_DATA"]
SPI_BANK = SPI_DATA >> 16
RAM_BANK = labels["RAM_BANK"]
RAM_DATA = (RAM_BANK << 16) | (SPI_DATA & 65535)
OUT_BUF = labels["OUT_BUF"]
image = (tmp / "test.pgz").read_bytes()


class Bus:
    def __init__(self, delay=0):
        self.mem = bytearray(1 << 24)
        width = 3 if image[0] == ord("Z") else 4
        pos = 1
        while pos < len(image):
            addr = int.from_bytes(image[pos : pos + width], "little")
            pos += width
            size = int.from_bytes(image[pos : pos + width], "little")
            pos += width
            if size:
                self.mem[addr : addr + size] = image[pos : pos + size]
                pos += size
        self.delay, self.busy, self.data = delay, 0, 255
        self.starts = 0
        self.io_starts = 0
        self.ctrl_reads = 0

    def read8(self, addr):
        if addr == SPI_CTRL:
            self.ctrl_reads += 1
            if self.busy:
                self.busy -= 1
                return 0x80
            return 0
        if addr == SPI_DATA:
            assert not self.busy, "read while SPI busy"
            return self.data
        if addr == 0xF01660:
            return 1
        return self.mem[addr]

    def write8(self, addr, value):
        if addr == SPI_DATA:
            assert not self.busy, "write while SPI busy"
            assert value == 255
            self.starts += 1
            self.io_starts += 1
            self.data, self.busy = 255, self.delay
        elif addr in (SPI_CTRL, 0xF01660):
            pass
        else:
            self.mem[addr] = value
            if addr == RAM_DATA:
                assert value == 255
                self.starts += 1
            # Shorten each 4096-block run to two blocks without changing
            # the loop instructions. Reporting still uses the real 2 MiB
            # constants and is checked independently below.
            if addr == labels["blocks"] + 1 and self.get("blocks") == 4096:
                self.put("blocks", 2)

    def put(self, name, value, size=2):
        addr = labels[name]
        self.mem[addr : addr + size] = value.to_bytes(size, "little")

    def get(self, name, size=2):
        addr = labels[name]
        return int.from_bytes(self.mem[addr : addr + size], "little")


def make_cpu(bus, label, output=None):
    c = CPU(bus)
    c.e, c.p, c.pc, c.s = 0, 0x30, labels[label], 0x1FFF
    c.push16(0x1FFE)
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


def finish(c, bus, inject=False):
    seen = set()
    for _ in range(1000000):
        if c.pc == 0x1FFF or bus.get("test_result", 1) == 255:
            break
        point = bus.starts % 514
        if (
            inject
            and c.dbr in (RAM_BANK, SPI_BANK)
            and point in (3, 4, 5, 6, 257, 258, 512)
            and bus.starts not in seen
        ):
            seen.add(bus.starts)
            c.interrupt(labels["irq.sof_irq"])
        c.step()
    else:
        raise AssertionError("execution budget exceeded")
    return seen


count = 0
for bank in (RAM_BANK, SPI_BANK):
    for delay in (0, 1, 3):
        for label in ("run_0", "run_4", "run_8", "run_16"):
            bus = Bus(delay)
            bus.put("profile_bank", bank, 1)
            bus.mem[OUT_BUF - 1] = 0x5A
            bus.mem[OUT_BUF + 512] = 0x5A
            c = make_cpu(bus, label)
            nops = [0]

            def count_nops(cpu, addr):
                if cpu.r8(addr) == 0xEA and cpu.dbr == bank:
                    nops[0] += 1

            c.trace = count_nops
            seen = finish(c, bus, inject=True)
            assert c.s == 0x1FFF and c.dbr == c.d == 0 and c.p & 0x30 == 0x30
            assert bus.mem[OUT_BUF : OUT_BUF + 512] == bytes([255]) * 512
            assert bus.mem[OUT_BUF - 1] == bus.mem[OUT_BUF + 512] == 0x5A
            assert bus.get("sd.dest", 3) == OUT_BUF + 512
            assert bus.starts == 2 * 514 and len(seen) == 14
            assert bus.get("frames") == 14  # actual IRQ handler and timer_tick
            assert bus.io_starts == (2 * 514 if bank == SPI_BANK else 0)
            assert (bus.ctrl_reads > 0) == (bank == SPI_BANK)
            assert (
                nops[0]
                == {"run_0": 0, "run_4": 2, "run_8": 4, "run_16": 8}[label] * 2 * 512
            )
            count += 1

# The zero-delay kernel is byte-for-byte the current direct reader's four-
# pixel group, compiled in the same image with the same direct-page layout.
bus = Bus()
driver_group = labels["sd.read_block_to._rbt_byte"]
kernel = bus.mem[driver_group : driver_group + 4 * 14]
assert kernel in bus.mem[labels["run_0"] : labels["run_4"]]
count += 1

for ticks in (120, 240, 600, 2046):
    bus, out = Bus(), []
    bus.put("frames", ticks)
    c = make_cpu(bus, "report_rate", out)
    finish(c, bus)
    expected_rate = (2 * 1024 * 1024 * 60) // ticks
    tenths = ticks * 209874 * 10 // (2 * 1024 * 1024)
    actual = "".join(out)
    assert f"TICKS {ticks}" in actual, actual
    assert f"B/S {expected_rate}" in actual, actual
    assert f"CYC/B {tenths // 10}.{tenths % 10}" in actual, actual
    count += 1

for ticks, stage in ((0, 2), (2047, 3)):
    bus = Bus()
    bus.put("frames", ticks)
    finish(make_cpu(bus, "report_rate", []), bus)
    assert bus.get("test_result", 1) == 255 and bus.get("fail_stage", 1) == stage
    count += 1

for ram, spi, expected in ((100, 150, 33), (150, 150, 0), (200, 150, 0)):
    bus, out = Bus(), []
    bus.put("ram_frames", ram)
    bus.put("spi_frames", spi)
    finish(make_cpu(bus, "report_excess", out), bus)
    assert f"{expected}%" in "".join(out), "".join(out)
    count += 1

bus = Bus()
bus.put("last_sof", 250, 1)
bus.put("irq.sof_counter", 3, 1)
bus.put("frames", 1000)
finish(make_cpu(bus, "timer_tick"), bus)
assert bus.get("frames") == 1009 and bus.get("last_sof", 1) == 3
count += 1

# Execute the full startup and all five rows with a synthetic SOF clock.
# These simulated elapsed values validate flow only, not hardware timings.
bus, out = Bus(1), []
c = make_cpu(bus, "start", out)
c.p = 0x34
next_tick = 1000
for _ in range(2000000):
    if bus.get("test_result", 1):
        break
    if c.count >= next_tick and not c.p & 4 and not c.e:
        next_tick = c.count + 1000
        c.interrupt(labels["irq.sof_irq"])
    c.step()
else:
    raise AssertionError("full diagnostic did not finish")
assert bus.get("test_result", 1) == 0xA5, "".join(out)
for label in (
    "A RAM SHADOW",
    "B REAL SPI +0",
    "C REAL SPI +4",
    "D REAL SPI +8",
    "E REAL SPI +16",
    "SPI PROFILE COMPLETE",
):
    assert label in "".join(out), "".join(out)
count += 1
print(
    f"PASS: {count} assembled profiler checks (data, waits, IRQs, wrap, math, full startup); hardware speed is unmeasured"
)
