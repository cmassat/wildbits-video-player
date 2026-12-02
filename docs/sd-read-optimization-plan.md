# SD read optimization plan

Date: 2026-11-22

The normal player build includes the tested packed-sector reader,
read-ahead, and streamlined decoder. The optional encoder timing model is
enabled with `--read-ahead`. The plan below also records experiments that
were measured separately. Capture filenames refer to the local screenshots.

## Current implementation and measurements

The shared driver is `lib/fat/sdcard.asm`. It starts the next SPI transfer before storing the
previous byte, overlapping transfer time with CPU work. Some readers already
process four bytes per loop; others still branch after every byte.

Recorded measurements in the application's `README.md`:

- Earlier sustained contiguous CMD18 file reads: **361,577 bytes/s**.
- Later isolated SPI diagnostic: **419,430 bytes/s**, approximately **30 CPU
  cycles per byte**.
- The diagnostic's matching RAM-shadow loop: approximately **23 cycles per
  byte**.

The SPI diagnostic clocks a deselected bus. It excludes card-token waits,
filesystem traversal and playback audio work, so its result is not an updated
file-read benchmark. The RAM/real difference includes BUSY polling and I/O
wait states; it does not isolate wire-transfer time.

## 1. Unroll the remaining byte loops

Start with readers that still branch after every byte or source pixel.

| Reader | Current loop | First experiment |
|---|---|---|
| `read_block`: buffered sector reads | One byte per branch | Four, then eight |
| `read_block_to2`: stride-two text glyph writes | One byte per branch | Four, then eight |
| `read_block_to`: consecutive destination writes | Four bytes per branch | Eight |
| `read_block_row2`: doubled bitmap rows | Four bytes in aligned runs | Eight |
| `read_block_dbl`: horizontal and vertical pixel doubling | One source pixel per branch | Four |

A taken loop branch costs three nominal cycles. Its amortized cost is:

| Bytes per branch | Branch cycles per byte |
|---:|---:|
| 1 | 3.000 |
| 4 | 0.750 |
| 8 | 0.375 |

Moving from one to four bytes per branch removes approximately **1,152 branch
cycles per 512-byte sector**. Moving from four to eight removes another
**192**. These are nominal branch-cost estimates, excluding final-branch
differences, setup and any new loop-control instructions.

Actual elapsed savings may be smaller: removing CPU work can cause the next
BUSY check to occur earlier and require another poll.

Use eight-byte groups as the initial upper bound. Larger groups can exceed
the conditional branch's relative range and require different loop control.
Check assembled branch distances and code size for every variant.

Preserve each byte's BUSY check, transfer ordering, index-wrap behavior,
destination advancement and CRC sequencing. Keep scalar fallbacks for
arbitrary row endpoints where required.

## 2. Reduce destination-addressing costs

### Buffered reader

`read_block` currently initializes `dest2` and uses `STA [dest2],Y`, although
its destination is always the fixed sector buffer.

Investigate fixed `STA long,Y` destinations for the two 256-byte halves of
the buffer. This should save **one nominal cycle per byte** compared with
long-indirect indexed stores, while eliminating pointer initialization.
Verify the emitted addressing mode and buffer layout before accepting the
estimate.

Benchmark this separately from unrolling so the contribution of each change
is visible.

### Variable destinations

After the simple changes, investigate patched store addresses or specialized
readers for known buffers. Assess code size, patch setup cost, writable code,
bank crossings and interrupt safety before implementing these options.

## 3. Measure polling behavior before changing synchronization

Retain BUSY polling in the first experiments. Instruction savings change the
timing of subsequent polls, so nominal cycle counts alone cannot predict
hardware throughput.

Compare three measurements:

1. **RAM shadow:** instruction overhead without real SPI interaction.
2. **Real SPI diagnostic:** instruction overhead plus controller interaction.
3. **Sustained CMD18 file reads:** real card and stream throughput.

Use matched diagnostic variants for each candidate loop. Preserve equivalent
setup and destination work when comparing RAM and real SPI.

Removing per-byte polling would require established controller timing or a
documented readiness guarantee. It is a separate investigation, not an
assumption for these optimizations.

## 4. Review overhead paid once per sector

After optimizing the byte loops, inspect:

- Token polling through `exchange`.
- Register saves and restores.
- CRC-tail handling.
- Destination dispatch.
- FAT stream bookkeeping.

Prioritize work repeated 512 times per sector. Measure sector-level overhead
before adding complexity to remove it. Preserve error reporting and protocol
handling.

## Proposed first implementation batch

Implement and benchmark each change separately:

1. Four-byte unrolling in `read_block`.
2. Four-byte unrolling in `read_block_to2`.
3. Fixed-address stores in `read_block`.
4. Eight-byte groups in the applicable readers, retaining only measured wins.

Keep a known working player and diagnostic baseline. Record nominal cycle
savings, code-size changes and hardware results for each variant. Do not
combine changes until their individual effects are understood.

## Verification and acceptance

### First experiment: four-byte `read_block` loop

The baseline and candidate both reported `SD SPEED PASS` on the same card
and file (`sintel_full10.vid`). Each timed read covered 1 MiB.

| Buffered read | Baseline | Four-byte loop | Gain |
|---|---:|---:|---:|
| A: FAT stream (CMD17) | 311,458 B/s | 331,129 B/s | 6.3% |
| E: Contiguous stream (CMD18) | 381,300 B/s | 408,536 B/s | 7.1% |

The unchanged B and C diagnostic rates matched across both runs. The
candidate added 42 bytes of assembled code and passed all 1,248 host driver
checks. This was one hardware run per build. These rates measure buffered
reads, so they do not quantify bitmap playback performance.

Screenshots: baseline (`6beca495-3da7-4681-8f79-75da1a2c9d32.jpg`)
and candidate (`5fe54d1c-9e01-4418-af6b-df9bfcaba0d4.jpg`).

### Bitmap playback experiment: eight-byte `read_block_to` loop

The candidate changed only the direct consecutive reader from four to eight
bytes per loop. It added 56 bytes and passed all 1,248 host driver checks.
Both hardware runs used CMD18 and started `sintel_full10.vid` from the beginning.

| Playback metric | Four-byte baseline | Eight-byte candidate |
|---|---:|---:|
| Actual frame interval at 60 Hz | 9.00 ticks | 9.00 ticks |
| Frames played | 450 | 497 |
| Late frames | 449 | 496 |
| Audio underrun ticks | 2,680 | 2,962 |
| Elapsed ticks | 4,041 | 4,464 |

Both averaged 6.67 FPS, and audio underruns occupied about 66% of the elapsed
ticks in both runs. The playback report could not measure load time because
deadlines were missed. This test showed no playback gain at the display's
timing resolution, so the eight-byte reader remains an experiment.

Screenshots: baseline (`a4656786-6c6f-4e97-9e61-98b45e3ea1da.jpg`)
and candidate (`5830514b-0cb4-43ba-b47e-7c8b99684bd7.jpg`).

The follow-up hardware benchmark timed 1 MiB using direct consecutive CMD18
stores (line H). The four-byte loop took 154 ticks (408,536 B/s, 30.8
cycles/byte). The eight-byte loop took 152 ticks (413,911 B/s, 30.4
cycles/byte), a 1.3% gain in one run per build. Both reported `SD SPEED PASS`
and the buffered CMD18 control was unchanged at 381,300 B/s. The direct
benchmark showed a small gain while both playback builds stayed at 6.67 FPS.

Screenshots: four bytes (`4baa87ed-cc99-4733-adb9-4538e36d0f57.jpg`)
and eight bytes (`80e6ac13-9333-48b9-a6c6-29743a95d58a.jpg`).

### Compressed Sintel playback

The baseline player finished the opening 450 frames of `sintel_delta45.vid`
(F256BMV3, 320×176 at 10 FPS, 29% of the raw size) over contiguous CMD18.
The report showed a 6.00-tick average frame interval and 2,694 elapsed ticks,
matching the expected duration. It decoded 446 frames, held 4, showed 25 late
frames, and recorded 3 audio underrun ticks with no ring overflows. Minimum
slack was −5 ticks. The raw run on the same player averaged 9.00 ticks, with
449 late frames and 2,680 audio underrun ticks over the opening 450 frames.
Compressed playback report (`7df0bf48-6327-4eac-a59c-5307e7287c55.jpg`).

The 9:50–10:35 dragon scene (`sintel_dragon45.vid`, same format and baseline
player) also finished on schedule over contiguous CMD18. The average was
6.00 ticks per frame (10 FPS), with 2,694 elapsed ticks out of 2,694 expected.
It decoded 448 frames, held 2, showed 19 late frames, and recorded zero audio
underruns or ring overflows. Minimum slack was −3 ticks. The playback report
could not separate SD read time from decode time on the late frames.
Dragon scene report (`729d0252-3069-4135-92ab-706281529c04.jpg`).

The instrumented run matched the baseline playback result. Of the 19 packed
frames that missed their due tick, 8 crossed it during reading and staging,
11 during decoding, and none started loading after their deadline. Frame 84
had the worst miss. Its own read and decode phases crossed 4 and 2 SOF ticks,
respectively. These are phase boundaries at 60 Hz, so they identify where
the deadline passed but do not assign the entire delay to that phase.
Instrumented report (`6c5c2048-109b-4d6d-b476-eb2b0f944f50.jpg`).

With one frame of read-ahead, the same dragon scene again finished in 2,694
ticks (10 FPS) and staged 447 of 450 frame blocks before waiting for the
display buffer. Late frames fell from 19 to 0, and minimum slack improved
from −3 to +1 tick. Both runs decoded 448 pictures, held 2, and had zero
audio underruns and ring overflows. Read-ahead reused the packed data buffer
and the two existing display buffers. This is one hardware run of the
45-second scene. Read-ahead report (`acb95466-d4c4-4b46-8c4c-423cd2814c3b.jpg`).

The full `sintel_delta10.vid` also finished on schedule with read-ahead and
contiguous CMD18. The player processed all 8,880 frame slots in 53,274 ticks
(6.00 ticks per slot), decoded 8,449 pictures, and counted 431 encoded holds.
It staged 8,448 blocks before the buffer wait. All 29 late frames crossed
their deadline during decoding, with minimum slack of −1 tick. The audio
ring recorded zero underruns and overflows, and all 12,433,680 audio bytes
were sent. Full-film report (`96dd39de-0653-4309-8c2c-199943722233.jpg`).

The same dragon scene encoded with `--delta --tol 0 --no-fit` processed all
450 slots with read-ahead and contiguous CMD18. It decoded 329 pictures and
had 121 encoded holds, compared with 448 pictures and 2 holds in the
adaptive encode. It reported 4 late frames, all crossing the deadline during
decode, and zero audio underruns or ring overflows. This measures the motion
cadence and playback timing. Whether the trails disappear requires a visual
comparison. Zero-tolerance report (`a8823e7e-7c06-4e46-8ec0-bd43eef7486f.jpg`).

The opening two minutes at zero tolerance also finished over contiguous
CMD18 with read-ahead. The player processed 1,200 slots in 7,188 ticks
(7,194 expected), decoded 814 pictures, and counted 386 encoded holds.
It reported 26 late frames (2 during the read phase and 24 during decode),
minimum slack of −4 ticks, and zero audio underruns or ring overflows.
Opening two-minute report (`b3ac6567-2da8-48cf-8499-241e8fd3ee60.jpg`).

With fixed tolerance 8 (`--delta --tol 8 --no-fit`), the same opening
finished exactly on schedule in 7,194 ticks. It decoded 1,025 pictures and
held 175, with 11 late frames (all during decode), minimum slack of −2
ticks, and zero audio underruns or overflows. The viewer reported that
zero tolerance removed the trails and that the trailing at tolerance 8
was acceptable. Tolerance-8 report (`0bb86d23-1e8c-4a74-a900-118f5ebfbfe9.jpg`).

### Fixed-address store experiment

Two four-byte loops read the same first 8 MiB of contiguous
`sintel_full10.vid` into a reusable 512-byte window at `$080000`. Both
preserved per-byte BUSY polling and verified the first 64 sectors byte for
byte against the reference in a separate pass.

| Store | 60 Hz ticks | Throughput |
|---|---:|---:|
| `STA [dest],Y` | 1,219 | 412,892 B/s |
| `STA long,X` | 1,179 | 426,901 B/s |

Throughput improved 3.4%. The 40-tick difference at 209,874 cycles per
tick is about 1.00 cycle per byte, matching the predicted store savings.
This test reused a fixed window and did not measure the address updates
needed to fill the full packed frame, or playback with that reader.
Store benchmark report (`ba0be633-de97-4004-ac1b-ff7aaf8e3d40.jpg`).

The follow-up advanced through the entire 64 KiB packed-frame bank and
included the cost of patching the store operands for each sector. Over the
same 8 MiB, the indirect reader took 1,222 ticks (411,879 B/s) and the patched
reader took 1,183 ticks (425,457 B/s). That is a 3.3% throughput gain, or
about 0.98 cycles saved per byte. Both readers verified all 128 sectors of
the bank byte for byte. Full-buffer report (`1b004f8f-53f3-4272-8ddf-bd7d82ea77cf.jpg`).

On the two-minute tolerance-8 Sintel clip, the staged player using the
patched reader for packed pixels finished in 7,194 ticks, matching the
baseline. Late frames fell from 11 to 9, all crossing their deadline during
decoding. Minimum slack improved from −2 to −1 tick. Both builds decoded
1,025 pictures, held 175, and had no audio underruns or ring overflows.
This was one playback run per build.
Patched-reader playback report (`56bef07f-89e2-4cda-b5a5-52d252dd1999.jpg`).

### Sintel frame 244 decoder profile

The worst miss in both tolerance-8 runs was frame 244. It is a full RLE
picture with 35,843 packed bytes, 646 literal packets (33,787 pixels), and
705 repeat packets (22,533 pixels). An emulator trace of the assembled
decoder verified all 56,320 output pixels at the player's bank-crossing
offset. The nominal instruction count is about 599,000 cycles (2.85 video
ticks). Literal byte copies account for 39.5%, repeat handling for 36.7%,
common dispatch and bounds checks for 20.2%, and literal setup for 3.6%.
These are instruction estimates without hardware wait states or IRQ costs.
The RAM-only `build/sintel244_decode.pgz` times 256 decodes of the exact
frame and verifies the result on hardware without reading the SD card.

The hardware run reported `DECODE PASS` and took 730 ticks for 256
decodes, or 2.852 ticks (47.5 ms) per decode. This closely matches the
2.854-tick nominal trace for this full RLE frame. It measures RAM decode
and the timer loop, without SD reads, audio feeding, or display flips.
Frame 244 hardware report (`fc4f0b93-a2df-4d55-816c-8616e2945cd1.jpg`).

The staged 32-byte repeat fill took 722 ticks for the same 256 decodes,
down from 730 with the 16-byte fill (1.1% less time, about 0.52 ms per
decode). The hardware verified all 56,320 pixels. All 652 codec and 55
assembled-player host checks passed. The speed result covers one full RLE
frame. 32-byte fill report (`fad87f1d-a4df-4c03-8698-615c6c0066ad.jpg`).

Three tolerance-8 delta frames were also measured in RAM (256 decodes per
case). Both builds verified all three pictures. The typical delta (143)
went from 505 to 504 ticks, the slow delta (54) from 855 to 852, and the
short-repeat case (497) stayed at 534. These deltas gained at most 0.4% in
this run, less than the full RLE frame's 1.1% gain.
16-byte report (`9eda69cd-bf53-4ee9-89a3-4dae30b98c25.jpg`) and
32-byte report (`019de3f3-82a3-4531-94ad-222efac44414.jpg`).

The packet-check candidate retained the 16-byte repeat fill and shortened
the common control flow while keeping the input and output bounds checks.
For the same three delta frames and 256 RAM decodes per case, it took
482 ticks on frame 143 (4.6% less time), 832 on frame 54 (2.7% less), and
520 on frame 497 (2.6% less). It verified every output picture and passed
652 codec and 55 assembled-player host checks.
Packet-check report (`8af14ea6-240d-42c6-a192-dd51c6ed9040.jpg`).

With the same patched SD reader, the packet-check candidate finished the
two-minute tolerance-8 Sintel clip in the expected 7,194 ticks. It reported
8 late frames versus 9 with the original decoder, all crossing their
deadline in decode, with −1 tick minimum slack on both builds. It decoded
1,025 pictures, held 175, and had zero audio underruns or ring overflows.
This was one playback run per build.
Packet-check playback report (`3bbe0f28-6a8e-4e6c-8689-536994ebedcb.jpg`).

### Encoder timing with read-ahead

The converter's optional `--read-ahead` model estimates staged reads and
framebuffer work separately. It permits audio, palette and packed pixels
to read during the preceding buffer wait, then waits for the flip before
decode or raw pixel writes. Scene decisions are made independently, and
the report estimates playback continuously across scenes. It uses the
existing conservative read and decoder cost estimates.

The first two minutes of Sintel at 320×176, 10 FPS and fixed tolerance 8
(`--delta --tol 8 --no-fit --read-ahead`) encoded 132 holds instead of 175.
The resulting file averaged about 220 kB/s versus 211 kB/s and passed
`check_vid.py`. With the option omitted, re-encoding the same clip produced
the original file byte for byte. On the same patched-reader and streamlined
decoder build, both clips finished in 7,194 ticks at 10 FPS with no audio
underruns or ring overflows. The read-ahead encode had 11 late frames
instead of 8, all crossing their deadline during decode. Minimum slack
stayed at −1 tick. The estimate of 293 late flips for this encode was
conservative compared with the 11 observed in this hardware run.
Read-ahead encode playback report (`efb7ac3b-9333-4fb1-b376-56ef78938eee.jpg`).

### Checks for each variant

Use existing assembled-code checks, extending coverage where a changed path
requires it. Verify:

- Exact byte contents and ordering.
- Untouched gaps in stride-two writes.
- Page and 64 KB bank crossings.
- Destination pointers after consecutive sectors.
- Bitmap span endpoints and scalar fallbacks.
- Interrupts during reads, including audio servicing.
- Transfer failures and CRC-tail sequencing.

Relevant existing tools:

- `check_sd_driver.py`: driver correctness with simulated SPI and interrupts.
- `check_spi_profile.py`: standalone diagnostic correctness.
- `build/profile.sh`: builds the standalone SPI diagnostic.
- Core2Test's `tests/e2e/run_sd_speed.sh`: real card throughput benchmark.
- Player reports: frame load, late frames, audio underruns and ring overflows.

Host checks establish correctness, not physical SPI timing. Retain changes
based on repeatable hardware gains and correct playback. Report isolated SPI
throughput and sustained file-read throughput separately.

## Scope

This plan focuses on software improvements for the current controller. New
controller features, automatic transfers, sector buffering and higher SPI
clocks can be evaluated separately once their interfaces are known.
