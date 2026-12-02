#!/usr/bin/env python3
"""Check the player's long-video limits in its real machine code.

    check_player_long.py [--cpu-dir DIR]

Assembles main.asm and runs it on the 65816 emulator from the sibling smw
project (tools/emu), as check_player_wide.py does. The frame count, the tick
total, the audio total and every counter that follows them are 32 bits since
2026-11-25; before that a video stopped at ~18 minutes. Checked:

  - udiv48 against Python on random and edge values
  - read_header takes frame counts and audio totals past 16 and 24 bits,
    computes frames * tpf in 32 bits, and rejects zero frames and a
    product past 32 bits
  - audio_quota is exactly floor(audio_total * 65536 / ticks) as 8.16
  - the play loop runs across frame 65,536 (low word 0) and the tick
    counter's 16-bit wrap: the clock is not reset, every frame flips, and
    the report prints 32-bit PLAYED and ELAPSED

The play test does not load pictures: load_frame and flip_bm are stubbed,
so only the counting and pacing are under test. check_player_wide.py and
check_player_rle.py cover the picture paths.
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
ap = argparse.ArgumentParser(description=__doc__,
                             formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--cpu-dir", type=Path,
                default=HERE.parent / "smw/tools/emu")
args = ap.parse_args()
if not (args.cpu_dir / "cpu65816.py").exists():
    ap.error("specify --cpu-dir containing cpu65816.py")
sys.path.insert(0, str(args.cpu_dir))
from cpu65816 import CPU  # noqa: E402

scratch = tempfile.TemporaryDirectory(prefix="player-long-check-")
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

SPI_CTRL, SPI_DATA = labels["sd.SPI_CTRL"], labels["sd.SPI_DATA"]
INT_PENDING0 = labels["irq.INT_PENDING0"]
SOF_BIT = labels["irq.SOF_BIT"]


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
            return self.data
        if a == INT_PENDING0:
            return SOF_BIT if self.sof else 0
        return self.mem[a]

    def write8(self, a, v):
        if a == SPI_DATA:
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
        self.mem[a:a + n] = (value % (1 << 8 * n)).to_bytes(n, "little")

    def get(self, name, n=2):
        a = labels[name]
        return int.from_bytes(self.mem[a:a + n], "little")


def ret(carry=None):
    """A hook that returns from the hooked routine at once."""
    def h(cpu):
        if carry is not None:
            cpu.p = cpu.p | 1 if carry else cpu.p & ~1
        cpu.pc = (cpu.pull16() + 1) & 65535
        return True
    return h


def run(bus, label, every=0, hooks=None, budget=40_000_000, m16=False):
    c = CPU(bus)
    c.e = 0
    c.p = 0x00 if m16 else 0x30
    c.s = 0x1FFF
    c.pc = labels[label]
    c.push16(0x1FFE)
    for a, h in (hooks or {}).items():
        c.hooks[a] = (lambda h: lambda cpu: h(cpu))(h)
    nxt = every
    for _ in range(budget):
        if c.pc == 0x1FFF:
            break
        if every and c.count >= nxt and not c.p & 4:
            nxt = c.count + every
            bus.sof = True
            c.interrupt(labels["vsync_irq"])
        c.step()
    else:
        raise AssertionError(("instruction budget", label, hex(c.pc)))
    return bool(c.p & 1)


count = 0
rng = random.Random(6553)

# ---- udiv48 --------------------------------------------------------------
cases = [(0, 1), (1, 1), ((1 << 48) - 1, 1), ((1 << 48) - 1, (1 << 32) - 1),
         ((1 << 47), (1 << 31) + 1), (3_714_048 << 16, 13_920),
         ((1 << 32) - 1 << 16, 432_000)]
cases += [(rng.getrandbits(48), rng.getrandbits(rng.randint(1, 32)) or 1)
          for _ in range(200)]
for n, d in cases:
    b = Bus()
    b.put("ld_n", n, 6)
    b.put("ld_d", d, 4)
    run(b, "udiv48", m16=True)
    assert (b.get("ld_n", 6), b.get("ld_r", 4)) == (n // d, n % d), (n, d)
    count += 1


# ---- read_header and audio_quota -----------------------------------------
def header(n, audio_total, tpf=6, fps=10):
    h = bytearray(512)
    h[0:8] = b"F256BMV3"
    h[8], h[9], h[10], h[11] = fps, 160, 88, 32
    struct.pack_into("<I", h, 12, n)
    h[16] = 60
    struct.pack_into("<H", h, 17, 128)
    struct.pack_into("<I", h, 19, 48000)
    struct.pack_into("<I", h, 23, audio_total)
    h[27] = tpf
    return bytes(h)


def open_stream(data):
    w = [v for k in range(len(data) // 512)
         for v in (255, 254, *data[k * 512:(k + 1) * 512], 18, 52)]
    bus = Bus(w + [255] * 7 + [0, 255, 255])
    bus.put("fat.remain", len(data), 4)
    bus.put("fat.fast", 1, 1)
    bus.put("fat.into", 0, 1)
    return bus


two_hours = 2 * 3600
accept = [
    (1, 0, 6), (65_535, 1_000, 6), (65_536, 1_000, 6),
    (two_hours * 10, two_hours * 16_000, 6),      # 2 h, 10 fps, 128 kbps
    (two_hours * 15, two_hours * 16_000, 4),      # 2 h, 15 fps
    (8 * 3600 * 10, (1 << 32) - 1, 6),            # 8 h, audio at 32 bits
    ((1 << 32) // 6 - 1, 1 << 24, 6),             # ticks just under 2^32
]
for n, audio, tpf in accept:
    b = open_stream(header(n, audio, tpf, 60 // tpf))
    assert run(b, "read_header"), (n, audio, tpf)
    ticks = n * tpf
    assert (b.get("frames", 4), b.get("total_ticks", 4),
            b.get("audio_total", 4), b.get("tpf")) == (n, ticks, audio, tpf)
    run(b, "audio_quota")
    q = (audio << 16) // ticks
    q = min(q, (1 << 32) - 1)
    assert (b.get("q_int"), b.get("q_frac")) == (q >> 16, q & 0xFFFF), \
        (n, audio, hex(q), b.get("q_int"), b.get("q_frac"))
    count += 1
for n, tpf in ((0, 6), ((1 << 32) // 6 + 1, 6), ((1 << 32) - 1, 4)):
    b = open_stream(header(n, 1_000, tpf, 60 // tpf))
    assert not run(b, "read_header"), (n, tpf)
    count += 1


# ---- the play loop across frame 65,536 and the tick wrap ------------------
def play_across(tpf=6, jump_from=3, jump_to=65_533, total=65_540,
                ticks_start=0xFFF0):
    b = open_stream(header(total, 0, tpf, 60 // tpf))
    assert run(b, "read_header")
    run(b, "audio_quota")
    run(b, "setup_video")
    b.put("ticks", ticks_start, 4)
    seen, flips, t0_after = [], [0], {}

    def load(cpu):
        f = b.get("frame", 4)
        if f == jump_from and not t0_after:
            # Skip to just short of 65,536. t0 moves back by the same
            # number of frames, so every due tick stays where it was.
            b.put("frame", jump_to, 4)
            b.put("t0", b.get("t0", 4) - (jump_to - jump_from) * tpf, 4)
            t0_after["t0"] = b.get("t0", 4)
            f = jump_to
        seen.append(f)
        b.put("frame_skipped", 0, 1)
        b.put("frame_rle", 0, 1)
        return ret(carry=True)(cpu)

    def flip(cpu):
        flips[0] += 1
        return ret()(cpu)

    run(b, "play", every=300, hooks={labels["load_frame"]: load,
                                     labels["flip_bm"]: flip,
                                     labels["get_key"]: ret(carry=False)},
        budget=20_000_000)
    return b, seen, flips[0], t0_after.get("t0")


b, seen, flips, t0 = play_across()
assert seen == [0, 1, 2] + list(range(65_533, 65_540)), seen
assert b.get("frame", 4) == 65_540 and b.get("playback_failed", 1) == 0
assert b.get("t0", 4) == t0, ("the clock was reset", hex(b.get("t0", 4)), hex(t0))
assert flips == len(seen), (flips, len(seen))
assert b.get("late", 4) == 0, b.get("late", 4)
assert b.get("ticks", 4) >> 16 == 1, hex(b.get("ticks", 4))   # wrapped
expected = (65_540 - 1) * 6
assert expected - 1 <= b.get("elapsed", 4) <= expected + 1, b.get("elapsed", 4)
count += 1

# The report prints them in 32 bits.
out = []
run(b, "report", hooks={labels["terminal.write"]:
                        lambda cpu: out.append(cpu.a & 255) or ret()(cpu)})
text = bytes(out).decode("ascii", "replace")
assert "PLAYED 65540 OF 65540" in text, text
assert f"ELAPSED {b.get('elapsed', 4)} TICKS (EXPECTED {expected})" in text, text
count += 1

print(f"PASS: {count} player long-video checks (frame 65,536, 32-bit ticks, "
      f"8.16 audio quota)")
