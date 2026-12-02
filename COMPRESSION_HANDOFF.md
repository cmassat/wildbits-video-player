# Compression handoff — 2026-11-21

## Resume here (2026-11-21, third session): F256BMV3 skip packets, step 1

**Why.** `lossy_study.py` (scored with rle128's calibrated model): RLE plus
a SKIP packet over pixels unchanged since that buffer was last drawn (frame
n-2), one palette per scene. Bad Apple, whole clip at 10 fps: frames over
budget 105 -> 6 with exact skips (51 dB, visually the same), avg 3.94 -> 2.82
ticks. Tigger (photographic, not a cartoon): 8.86 -> 7.02 at tolerance 20
(31 dB) -- fits 7.5 fps, not 10. Denoising or fewer colours alone do
nothing for RLE.

**Done, emulator only.** Skip mode in `rle_decode.asm` (bit 15 of
`rle_skips`; token 0 + 16-bit count; F256BMV2 unchanged with it clear),
`rle128.encode_skip`/`decode(base=)`, skip cases in `rle_study.py`
(`--skip-clips`, record byte 64), `rle_bench.asm` zeroes the output before
the checked decode of a skip case. check_rle.py 869, check_player_rle.py 37.

**HARDWARE PASS (screenshot 8f69aee9):** all 24 bench cases OK, incl. 12
skip streams. Skip packet measured ~145 cycles; the cost model is refitted
to all 24 and errs slow on each (README, "Skip packets"). Interlace (skip
every other row) measured as an encoder option: Tigger 10 fps fits (avg
5.13) but combs on motion.

**Step 2 done (converter, emulator/PC only):** `convert.py --delta`
writes F256BMV3 -- encodings 2 DELTA and 3 HOLD, buffers swap only on
shown frames, scene palettes from histogram cuts, rate control against a
simulated player clock (README, "Step 2"). Bad Apple whole clip at 10 fps:
1 frame late by 0.1 tick, 0 holds (estimate). Interlacing REMOVED from the
converter: the user rejected the combing. Without it Tigger does not fit 10
or 7.5 fps (143 / 32 holds, late up to 9-10 ticks); 6 fps fits, mostly raw.

**HARDWARE PASS 2026-11-21: build/ba3.vid, the WHOLE clip** (screenshot
76892dac) -- 2321/2321 decoded, 0 holds, 0 late, min slack 1, 0 underruns,
0 overflows, all audio, FRAME LOAD 2.86 / 5.95 of 6 (estimate 2.94 / 6.07).
F256BMV2 had 33 dropped / 79 late.

**build/tig3_6.vid on hardware:** FRAME LOAD avg 8.43 (est 8.46), max 9.88
of 10 (est 8.86), 0 underruns, 0 overflows. The model's MAX is ~1 tick low
for raw-heavy frames (110-sector reads; fitted to averages). Possible fix,
not done: a per-sector worst-case margin in rle128.packed_ticks/raw_ticks
for the converter's rate control.

**HARDWARE PASS 2026-11-21: build/ba3_30.vid** -- 0 late, FRAME LOAD avg
2.65 / max 4.77 of 6 (estimate 2.76 / 4.82; V2 was 3.66 / 5.47).

**Step 3 done (README, "Step 3"):** the player plays V3.
check_player_rle.py 54. **Next: hardware** -- build/ba3_30.vid, then
build/ba3.vid and build/tig3_6.vid with the new build/video.pgz; report
FRAME LOAD, LATE, MIN SLACK, UNDERRUNS, OVERFLOWS, RLE FRAMES / HOLDS.
Design notes: encodings 2 and 3; rle_skips set for 2;
hold = audio only, no flip; the hidden buffer toggles per SHOWN frame
(already so since frame dropping); and NO run-time dropping for V3: a dropped frame
would break the next delta into that buffer. The converter's HOLD frames
replace it.

## Earlier: second session

**HARDWARE PASS 2026-11-21:** build/barle30.vid (Bad Apple, 30 s, 320x176,
10 fps, F256BMV2) gave FRAME LOAD avg 3.66 / max 5.47 of 6, 0 late frames,
0 underruns, 0 overflows. That is within 0.04-0.18 ticks of the 16-bit-fill
projection, on the pessimistic side. Still to do: play the whole clip
(barle10.vid) and re-run the bench kit to recalibrate rle128.py.

**MEASURED on hardware, whole clip (`barle10.vid`, 2026-11-21, screenshot
a8e2c541):** played 2321 of 2321, RLE 2288, LATE 290, MIN SLACK -237 ticks,
AUDIO UNDERRUN TICKS 565, RING OVERFLOWS 35, audio copied 3,200,788 of
3,249,792 (35 slices of ~1,400 bytes dropped), actual interval 6.00, elapsed
13,920 = expected. So the clip ends on time on average, but the busy
stretches pushed the loader up to ~4 s behind. **The audio is NOT protected,
contrary to what was predicted above.** It travels inside the frame blocks,
so a late loader starves the ring (underruns). Catching up then delivers
slices faster than the ISR drains them, the 8 KiB ring fills, and slices are
dropped (overflows). Lateness cascades: 126 frames were estimated over budget,
290 came out late. Remedies not yet chosen: skip decoding while behind,
store more audio lead, and/or handle frames that are heavy at 10 fps in the
converter.

Compression is now INTEGRATED, opt-in, as F256BMV2 (`convert.py --mode
bitmap --size 320x176 --rle`). It is checked in the emulator only. **Nothing
new has run on hardware yet.** Next step: the user plays `build/barle30.vid`
and then `build/barle10.vid` with the new `build/video.pgz` and reports
FRAME LOAD, LATE FRAMES, AUDIO UNDERRUN TICKS, RING OVERFLOWS and RLE
FRAMES. Ideally they also re-run `dist/rle_bench_kit.zip`, which now
contains the new 16-bit fill, so the cost model can be recalibrated. The
previous player is saved as `build/video-baseline-f232edd8.pgz`.

Done this session (README, "Compressed bitmap"):
- F256BMV2: each block's sector 0 = audio len, encoding, block sectors,
  pixel bytes; audio at +6 (<=1,530 bytes). Header +16 = 115, +28 = total
  block sectors. Raw frames equal F256BMV1 320x176 frames.
- rle_decode.asm is shared by the bench and the player. `decode_to` takes a
  24-bit output and splits at bank crossings: the picture at $x2800 spills
  1,024 bytes into the next bank. The MVN dest bank is patched per segment.
  Runs >=16 take a 16-bit `sta abs,y` fill with DBR = output bank
  (nominally 4.2 vs 10 cycles/byte, NOT MEASURED). `decode_frame` moved
  into rle_bench.asm.
- main.asm: frame_header validation, aim_packed -> PACKED_BUF $080000,
  decode_into_buf, `audio_off` (2, or 6 for V2), frame_bad ->
  playback_failed 2, and an RLE FRAMES report line.
- rle128.py cost model (fitted to the hardware table, rounded up ~10%,
  above all 12 measurements). convert.py picks raw or RLE per frame and
  prints the estimated load.
- check_vid.py walks V2 with its own decoder. check_rle.py: 563 checks.
  New check_player_rle.py: 23 checks of the assembled player path, with
  mutation tests confirmed.

Estimates for Bad Apple at 10 fps: 30 s fits by projection (max 5.51 of 6
with the new fill; 2 frames over with the old-fill model). The whole clip is
projected to have 126 frames over budget, at 56-61 s and 94-115 s; 33 frames
there stay raw. Ideas if hardware agrees: overlap IO with decode, or a
lossy/temporal option for busy frames. Neither has been started.

### Frame dropping (same day, after the whole-clip run)

**Frame dropping (added after that run, emulator-checked only).** If a
packed frame is already past its due tick once its sectors are in, the
player does not decode it and does not flip to it. The screen keeps the
last frame, and `DROPPED` counts it. Its audio has already gone to the ring
and its sectors are read, so the stream stays in step. The player should
then lag by at most about one frame's decode. The hidden buffer now toggles
per flip, not per frame number, so a dropped frame never makes the next one
load into the buffer on screen. `convert.py --rle` packs every frame whose
raw read alone would miss the budget, so such frames can be dropped cheaply:
all 2,321 of Bad Apple's frames are packed now. The report line is
`RLE FRAMES DECODED n OF m  DROPPED k`. Frame 0 is never dropped. Raw frames
are never dropped (their full read is the cost).

**Bug fixed at the same time:** an ISR that saves A in 8-bit mode loses the
hidden B byte, and the first 16-bit fill built its word with `lda/xba/lda`
in 8-bit mode. So an interrupt in that window filled one run with every
other byte wrong. This was a rare one-frame glitch, possible in the build
that played `barle30.vid`. The fill now builds the word 16-bit on the stack,
and `vsync_irq` saves A/X/Y 16-bit. The shared `irq.sof_irq` in `src/irq.asm`
still saves A 8-bit; it is unchanged, but nothing in the decoder now depends
on it. `check_rle.py` (568) sweeps interrupt periods through `irq.sof_irq`,
and the old fill fails it. `check_player_rle.py` (35) does the same with
`vsync_irq` and runs `play` itself with a fast clock. That run checks that
frames are dropped, that no load goes into the buffer on screen, and that
every flip shows a complete frame, in order.

Next: replay build/barle10.vid (regenerated: all frames packed) with the new
build/video.pgz, and check DROPPED, LATE, UNDERRUNS and OVERFLOWS.

**MEASURED on hardware with frame dropping (`barle10.vid`, all frames packed,
2026-11-21, screenshot 304c0d03):** played 2321/2321, decoded 2276,
DROPPED 45 (1.9%), LATE 91, MIN SLACK -5 ticks, AUDIO UNDERRUN TICKS 2, RING
OVERFLOWS 0, audio copied = sent = 3,249,792 (all of it), interval 6.00,
elapsed = expected. Before dropping, the same clip gave 290 late frames,
-237 ticks min slack, 565 underrun ticks, 35 overflows and 49 KB of audio
lost. What remains are frames that start on time but take up to ~11 ticks
to decode (late by up to 5). The drop rule only skips a frame that is
already late, so it cannot stop these. The 2 underrun ticks are the tail of
that.

**Busy clips: Tigger at 10 fps froze on frame 0 (2026-11-21, hardware).**
The sound played, but the picture never moved. Tigger packs only to ~76%
of raw, so reading a frame takes ~6.9 ticks of the 6 it gets. Every frame
after the first was already late when its sectors were in, so every one was
dropped, for good. Two fixes:
- The player drops at most `MAX_DROP_RUN` = 3 frames in a row, then decodes
  one however late, so the picture always moves.
- `convert.py --rle` now refuses a clip whose average read time alone
  exceeds the frame budget, and names an fps that fits. For Tigger that is
  `--fps 6`; there the frames mostly stay raw (8.86 of 10 ticks, the
  measured plain-320x176 baseline).

`check_player_rle.py` (37) adds an every-frame-late `play` run. Setting the
cap to 200 or to 0 makes it fail.

**Repeat threshold (2026-11-21, converter only; not yet played).**
`rle128.encode` takes `min_run`, the shortest run stored as a repeat
packet, and `convert.py --rle` now uses 10 (`PLAYER_MIN_RUN`). A repeat
packet costs ~180 decode cycles of overhead plus 2 bytes read (~61 cycles
at the measured SD rate). A literal byte costs ~4.6 + 30.7. So a run below
about 10 is cheaper as literals; the old encoder repeated any run of 3+.

Scored over all of Bad Apple at 10 fps with the current decoder:

| min_run | Avg | Median | Max | Over 6 ticks | Bytes/frame |
|---:|---:|---:|---:|---:|---:|
| 3 | 3.76 | 3.54 | 10.09 | 114 | 4,801 |
| 8 | 3.59 | 3.47 | 7.41 | 99 | 5,176 |
| **10** | **3.57** | **3.46** | **7.33** | **79** | 5,366 |
| 12 | 3.56 | 3.45 | 7.31 | 82 | 5,547 |

The cost model in `rle128.py` now includes the 16-bit fill, which it
predated. Nominal figures, checked against hardware: the 30-second file
measured FRAME LOAD avg 3.66 / max 5.47, and the model says 3.84 / 5.51.
For the regenerated whole clip, `build/barle10.vid` (every frame packed),
the model gives max 10.30 -> 7.55 and frames over budget 126 -> 105
against the file played with 45 dropped / 91 late. The decoder and the
format are unchanged. `check_rle.py` (667) adds min_run round trips and
min_run-10 streams through the assembled decoder at every bank-crossing
offset.

**MEASURED with min_run 10 (`barle10.vid`, 2026-11-21, screenshot
e603b49a):** decoded 2288 of 2321, DROPPED 33, LATE 79, MIN SLACK -3, AUDIO
UNDERRUN TICKS 0, RING OVERFLOWS 0, all 3,249,792 audio bytes, elapsed =
expected. With min_run 3 it was 45 dropped, 91 late, min slack -5 and 2
underrun ticks. So the whole clip now has clean audio at 10 fps, with ~1.4%
of frames dropped and ~3.4% shown up to 3 ticks late, all in the busy
stretches.

**Decisions, 2026-11-21 (end of day):**

- **DMA delta coding is shelved.** It helps only flat footage (Bad Apple
  87% of pixels unchanged vs two frames back), which already plays well.
  Tigger: only 3% unchanged.
- **Lossy run merging doesn't help busy footage** (estimated, Tigger
  320x176 at 10 fps, 6-tick budget):
  - lossless: 8.86 ticks, 40 dB PSNR;
  - merge tolerance 16: 8.07 ticks, 31 dB;
  - merge tolerance 24: 7.34 ticks, 28 dB;
  - 64 colours: about the same.

  RLE is the wrong tool for grainy, moving footage.
- **Next candidate for busy footage:** a tile codebook (Cinepak-style,
  using VICKY's tilemap). Prototype it as a converter preview MP4 first,
  at 256/512/1024 tiles, before any player work. The user is fine with
  lossy.

## Stable playback baseline

- 320x88 at 10 fps previously reached 4.88 of 6 ticks with zero late frames,
  audio underruns, and ring overflows.
- 320x176 at 6 fps reached about 8.86 of 10 ticks, also with zero late frames,
  audio underruns, and ring overflows. This is the working full-height baseline.
- Earlier 320x176 at 7.5 fps could not sustain playback; the old idle-based
  frame-load meter was misleading on late runs. That reporting was corrected.
- One tick is a 60 Hz SOF interval. 10 fps allows 6 ticks; 7.5 fps allows 8.
- The working build/video.pgz SHA256 starts with f232edd8cb62c5bf and was
  preserved through the compression experiments.
- Many existing changes are uncommitted, including main.asm, convert.py,
  check_vid.py, shared lib/fat/{fat32,sdcard}.asm, and build/dist copies.
  Preserve them. User files build/copy.sh and build/foenixmgr.ini also exist.

## Hardware compression results

Screenshot: screenshots/3760b199-3733-4ed5-91e3-4a82fc4d14d3.jpg.
The card used contiguous CMD18 streaming. Every case completed with OK,
meaning exact byte-for-byte decoding against the raw reference.

Each sample is 320x176 = 56,320 raw pixel bytes (110 sectors). Measurements
average eight repeats and exclude audio, palette work, and display flips.
IO and decoding are staged, not overlapped. Components have 0.125-tick
granularity; printed hundredths do not imply that precision.

| Case | Source | Packed bytes | Raw ticks | Packed IO | Decode | IO + decode |
|---|---|---:|---:|---:|---:|---:|
| 0 | Bad Apple | 3760 | 8.25 | 0.50 | 3.37 | 3.87 |
| 1 | Bad Apple | 3753 | 8.25 | 0.50 | 3.50 | 4.00 |
| 2 | Bad Apple | 5436 | 8.25 | 0.75 | 3.75 | 4.50 |
| 3 | Bad Apple | 3477 | 8.25 | 0.50 | 3.62 | 4.12 |
| 4 | Bad Apple | 3645 | 8.25 | 0.50 | 3.37 | 3.87 |
| 5 | Bad Apple | 4769 | 8.25 | 0.75 | 3.37 | 4.12 |
| 6 | Sintel | 38044 | 8.25 | 5.62 | 6.37 | 12.00 |
| 7 | Sintel | 38883 | 8.25 | 5.62 | 6.12 | 11.75 |
| 8 | Sintel | 24989 | 8.25 | 3.62 | 7.37 | 11.00 |
| 9 | Sintel | 28749 | 8.25 | 4.25 | 4.25 | 8.50 |
| 10 | Sintel | 29042 | 8.25 | 4.25 | 5.00 | 9.25 |
| 11 | Sintel | 40791 | 8.25 | 6.00 | 3.25 | 9.25 |

SUM is calculated from underlying timer counts, so separately truncated
printed components can sum to 0.01 less than the displayed SUM.

Bad Apple averages 4,140 packed bytes (7.4% of raw), with worst sampled
5,436 bytes (9.7%). Sintel averages 33,416 bytes (59.3%), worst sampled
40,791 (72.4%). These are six samples per source, not whole-video bounds.

Conclusion: Bad Apple's pixel work is roughly halved. 320x176 at 10 fps is
promising, but **not verified** until audio, palettes, IRQs, and flips run
together. A smaller encoded frame alone does not imply faster playback:
Sintel needs raw fallback based on estimated total decode + IO cost.

## Implemented experiment

- rle128.py: pure Python codec. Token 0..127 copies the next token+1 literal
  bytes. Token 128..255 repeats the following byte (token & 127)+1 times.
  Packets cover 1..128 pixels; no terminator or no-op. Encoder normally uses
  repeats for runs >=3 and literals otherwise. Strict decoder bounds.
- rle_decode.asm: actual 65816 decoder. Current fixed source PACKED_BUF
  $020000 and output DECODE_BUF $060000; 56,320 decoded bytes. X/Y are
  16-bit indices. Literals use interruptible MVN bank 2 to bank 6; repeats
  use an unrolled four-byte fill plus tail. Preserve DBR and width conventions.
  Both packed input and output bounds are validated, with exact consumption.
  Adapting output banks/back buffers and runtime sizes requires care.
- rle_study.py: samples real source clips using convert.py's fit/scale/palette
  quantization, verifies round trips, and writes the benchmark dataset,
  samples.csv and summary.json under build/rle-study/.
- rle_bench.asm: separate PGZ using real shared FAT/SD streaming. Reads raw
  reference and packed data separately, times decode, verifies outside the
  timing, and reports each component. RAW_BUF $040000; output $060000.
- build/rle-bench.sh: builds the diagnostic and packages
  dist/rle_bench_kit.zip with rle_bench.pgz, rlebench.dat, and instructions.
- check_rle.py: 223 codec/assembled-decoder checks passed, including actual
  sampled frames, malformed packets, timer/report arithmetic, IRQs inside
  MVN and repeat loops, and complete benchmark flow through real stream code.
  CPU emulator comes from sibling F256k/smw/tools/emu; --cpu-dir overrides it.
- README.md: Lossless RLE experiment documents reproduction and diagnostics.

The rlebench.dat container is a **diagnostic format, not a playable format**.
It has a 512-byte F256RLE1 header; each RLEFRAME record has its own 512-byte
metadata followed by eight raw copies and eight sector-padded packed copies.
Do not accidentally adopt that repetition/reference layout for playback.

Useful checks:

```sh
sh build/rle-bench.sh
python3 check_rle.py --dataset build/rle-study/rlebench.dat
PYENV_VERSION=face_fusion ruff check rle128.py rle_study.py check_rle.py
git diff --check
```

## Proposed next implementation (items 1-4 done; 5 awaits hardware)

1. Define an explicitly versioned, opt-in playable format with per-frame
   encoding type and packed length. Keep existing raw formats compatible.
   Preserve sector alignment and streaming; validate sizes before reading.
2. Add converter support using rle128.py. Choose raw or RLE per frame based
   on conservative estimated IO + decode cost, not compressed size alone.
   Packet mix matters: many short packets can be expensive. Calibrate against
   the hardware table and retain enough margin. First target Bad Apple.
3. Integrate decode directly into the inactive framebuffer, adapting the
   benchmark's fixed output bank for the player's actual alternating buffers.
   Check memory map conflicts, bank boundaries, DBR and IRQ safety. Keep audio
   queued before lengthy pixel work and preserve palette/flip sequencing.
4. Add meaningful checks for both raw/RLE records, malformed lengths, mixed
   frames, both output buffers, interrupted decode, and final stream boundaries.
5. Convert a short 320x176 Bad Apple clip at 10 fps, build a separate trial PGZ,
   and have the user test frame load, late frames, audio underrun ticks, and
   ring overflows. Then test a longer clip and whole-clip worst cases.
   Do not claim sustained 10 fps based only on this pixel benchmark.

## Audio discussion at session end

The user asked whether 64 kbps audio would help. Current audio is CBR MP3
decoded by the VS1053b; --kbps 64 already works without a player change.
Lower bitrate reduces ring copying and FIFO writes, hence some CPU time.

Current playable formats reserve three 512-byte audio sectors per frame,
so lowering bitrate **does not reduce SD reads or .vid size** in that layout.
At 10 fps, 64 kbps is nominally 800 audio bytes/frame, which fits two sectors
including the length field. A future format can exploit that; validate the
actual maximum slice and MP3 framing rather than assuming the nominal size.
No audio bitrate or format change was made in response to that question.

Consider 64 kbps as an explicit trial option; do not silently change the
default audio quality. The main measured gain remains pixel compression.

## Added 2026-11-21: sprite tiles and the new SD core

Two new items in `todo/TODO.md` (Video player): **sprite tiles** (60
32x32 sprites as a repointable tile cache, converter study first) and the
**new SD controller RTL** (autotx prebuffering, maybe 25 MHz SPI; estimates
and questions for the core developers there). Study the tilemap codebook
above and the sprite tiles together, on the same clips.

## Resume here: read-ahead and Sintel (2026-11-22)

Commit `117370d` on `video-player` integrates V3 frame read-ahead, the
packed-sector SD reader, the streamlined RLE packet checks, and the
converter's optional `--read-ahead` timing model. From this directory,
`sh build/build.sh` produces `build/video.pgz` byte for byte identical to
the hardware-tested `build/video-tested.pgz`. **`dist/video.pgz` still
contains the older player.** Refresh and verify that copy before using it
as the distribution binary.

The latest hardware test was `build/sintel_first2m_tol8_ahead.vid`, the
opening two minutes at 320×176 and 10 FPS, encoded with
`--delta --tol 8 --no-fit --read-ahead`. It finished on schedule with
zero audio underruns or ring overflows. Encoded holds fell from 175 to 132,
while late frames rose from 8 to 11. The viewer found the trailing at fixed
tolerance 8 acceptable and reported that the read-ahead encode looked much
smoother. The full movie has not been encoded or tested with these settings.

Next playback test: encode the full Sintel source with the same settings
(omit `--seconds 120`), copy it to the SD card root, and run it with the
new player. Check that the report shows CMD18, compare holds and late
frames, and confirm that audio stays clean. Try 15 FPS separately after
the full 10 FPS run. The benchmark history and capture names are in
[the SD read optimization notes](docs/sd-read-optimization-plan.md).
