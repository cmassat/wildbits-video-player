# F256 video player — text-mode and bitmap video with VS1053b audio

A bare-metal 65C816 video player for the Foenix F256K2 / Jr2 (Core2x). It
plays `.vid` files from the SD card with MP3 sound; `convert.py` makes them
on a PC. Start with [the developer guide](docs/player-developer-guide.md).

**Repository layout.** The player's own sources are at the top level;
`lib/` holds the shared drivers it is built from (FAT32 and SD, VS1053b,
interrupts, text terminal, input). `build/` builds, deploys and installs;
`tools/` holds the FoenixMgr helpers the deploy scripts use. Hardware
checks need FoenixMgr at `../../FoenixMgr/FoenixMgr/fnxmgr.py` (or set
`FNXMGR_PATH`); the emulator checks need the sibling `smw` project at
`../smw` (or pass `--cpu-dir`).

**History.** This app grew up in the Core2Test sandbox and moved to its own
repository on 2026-12-02. The notes below are its lab notebook from that
time: references to `tests/e2e/...`, `src/apps/...` and `todo/TODO.md`
name programs and notes in that sandbox, not in this repository.


**Two formats, chosen by the file's header** (2026-11-20). `F256TXV4` is the
text mode below. `F256BMV1` supports bitmap modes, with **320x88 verified at
10 fps** and experimental **320x176**; see [Bitmap mode](#bitmap-mode-f256bmv1). The player
reads the magic and plays either; `convert.py --mode bitmap` writes the new
one, and plain `convert.py` still writes text.

**Status: works on hardware at 15 fps with sound** (2026-11-19, format
`F256TXV4`). Earlier formats played at 12 fps.
The user's verdict: "The audio was good. The whole video was impressive."

The latest player adds an SD-root `.vid` file menu, W/S or joystick selection,
Return/fire to play, and Return/Backspace to stop. Playback and errors return
to the list after the report is acknowledged. **These menu and stop changes
still need a hardware run.** Frame-read failures now stop audio, release the
SD stream, reset direct-read routing, and show an error before returning to
the list.

Built-in keyboard input uses the Core2x **02020112+** 16-byte optical FIFO
protocol, matching `src/apps/keyboard`. The video-local `keyboard.asm` reads
eight row pairs without a priming byte and tests only status bit 0 for FIFO
empty. Return is row 0's key byte (offset 1), bit 1.

Plays a clip as Core2x memory text, the way `textpic` shows a still: every
frame has its own 127-colour palette and its own 256-glyph font, and each 8×8
cell is one glyph in two colours. Audio is MP3, sliced into the same file.

Why text and not a bitmap: a text frame is ~14 KB against ~78 KB, and the SD
card streams 303,935 bytes/s (`tests/e2e/sd_speed`). See
`src/apps/textpic/README.md` and the `sd_speed` README for the numbers.

## The clip

`assets/tigger-2026-09-01.mp4`: 78.8 s, 864×480 (1.8:1), 24 fps, AAC
stereo. It is letterboxed to 80×44 cells (640×352) in rows 8–51 of the 80×60
screen, and played at **15 fps** (format 4; formats 1–3 were 80×45 at 12 fps).
A clip within 3% of the box's shape is cropped to fill it, here 3.6 pixels of
height; anything further off gets black bars. On hardware the edges look cleaner than
the 45-row version's: that one scaled the clip to 356 lines and padded it to
360, so the top and bottom picture rows were part black.

**Not in git:** the clip, `build/tigger.vid` and the preview MP4 are media and
generated files, ignored by `.gitignore`. Only the code and docs are
committed. To rebuild, put the clip back in `assets/`; any other video works
too:

```sh
CLIP=../assets/my-clip.mp4 ./build.sh convert
```

The build script writes `build/tigger.vid`. To convert additional clips with
their own names, run `python3 convert.py my-clip.mp4` from the repository root;
it writes `my-clip.vid` in the current directory. Copy each `.vid` to the
SD-card root and choose it in the player's menu. Clips are fitted to the
640×352 picture area.

`X16 MEDIA STUDIO 6/` (local only, also ignored) is a Commander X16 video
toolkit kept for reference; its ideas for going faster are listed in the
project notes.

## Build and run

```sh
cd build
./build.sh            # assembles video.pgz; no media or Python packages needed
./build.sh convert    # force a fresh conversion (~3.5 min)
```

The normal build includes packed-frame read-ahead for F256BMV3 movies.
To use that extra time when encoding a 320×176 movie, pass the converter
`--delta --tol 8 --no-fit --read-ahead --fps 10`. This reduced encoded
holds from 175 to 132 in the two-minute Sintel hardware test.
See the [SD read optimization notes](docs/sd-read-optimization-plan.md).

Copy `build/tigger.vid` to the SD-card root **by hand**, then:

```sh
./deploy.sh /dev/ttyUSB2
```

To keep the main program on the SD card, build it and run the installer:

```sh
cd build
./build.sh
./install.sh /dev/ttyUSB2
```

`install.sh` copies `video.pgz` to the SD-card root through FoenixMgr and
leaves the board on the FLASH boot LUT. Start `video.pgz` from the F256's
launcher after the copy completes. The default debug port is `/dev/ttyUSB2`;
large `.vid` files still need copying from a PC.

The player lists `.vid` files in the card's root. Choose with W/S or either
joystick, then press Return or fire. Return/Backspace (or the corresponding
joystick buttons) stops playback. After playback the text screen shows a
report; press a key to return to the list:

| Line | Meaning | Healthy |
|---|---|---|
| `PLAYED n OF n` | frames shown | all of them |
| `LATE FRAMES` | frames whose actual display flip happened after their due tick | 0 |
| `MIN SLACK` | the smallest margin any frame had, in 60 Hz ticks | 1 or more |
| `AUDIO UNDERRUN TICKS` | ticks the audio ring could not cover in full | 0 |
| `RING OVERFLOWS` | audio slices dropped for want of room | 0 |
| `FRAME LOAD AVG a MAX m OF t TICKS` | CPU time to load a frame (read, copy, audio interrupt), average and slowest, against its budget | MAX below t |
| `ELAPSED t TICKS (EXPECTED e)` | first frame to last | equal |

`FRAME LOAD` is measured by the wait for each frame's display time: that loop
is exactly 19 cycles a pass, so its pass count is the spare time to within
19 cycles, and load = budget − spare. It decides the next frame rate: 15 fps
gives each frame 4 ticks, so MAX must come in well under 4.

Lateness is counted by the SOF interrupt when it actually flips the buffer.
Finishing a load during the due tick can already have missed that tick's
refresh; such a frame is counted late when it displays on the next refresh.
When any frames are late, the report suppresses the idle-derived load values
and shows the actual average frame interval instead.

**Measured 2026-11-19** (CMD18, 12 fps): AVG 3.83, MAX 3.84 of 5 ticks --
about 804,000 cycles a frame, every frame alike, so no card stalls. Roughly
71% reading, 20% copying out of `sd.sector`, 7% audio. 15 fps needs it under
4 with margin: reading straight into each destination (no copy) and a
29-sector block are the planned cuts, estimated to bring it to ~2.9.

**Then, streaming straight to each destination** (2026-11-19): AVG 3.19,
MAX 3.19 -- 17% less, as estimated -- in the run with the palette bug above.
The fixed build, correct on hardware: **AVG 3.20, MAX 3.21**. 15 fps gives a
frame 4 ticks, so that is already ~20% spare; a 29-sector block should take
it to ~2.95.

**Format 4 at 15 fps, measured on hardware:** AVG 2.87, MAX 2.87 of 4 ticks
(~602,000 cycles a frame) -- 28% spare, every frame alike.

| Build | Frame load (ticks) | Budget | Spare |
|---|---|---|---|
| CMD18, copy out of `sd.sector`, 32 sectors | 3.84 | 5 (12 fps) | 23% |
| + straight to destination | 3.21 | 5 (12 fps) | 36% |
| + 29 sectors (format 4) | **2.87** | **4 (15 fps)** | **28%** |

The silent build's run: 946 of 946, 2 late, min slack −2, elapsed 4,725 =
expected. Its schedule started 2 ticks after launch, before frame 0 could be
loaded, so frame 0 was late by design; the schedule now starts once frame 0
is in.

## Audio

Each frame's MP3 slice is copied into an 8 KiB ring at `$014000` as the frame
loads. The SOF interrupt feeds the VS1053b from it at a **fixed rate**: the
header's total audio bytes over the clip's total ticks, an 8.8 fixed-point
quota (266 + 218/256 bytes a tick for this clip). Rate pacing is the only
kind that works on this hardware: the FPGA's FIFO drains faster than the
codec decodes, so FIFO room says nothing about need (`docs/vs1053.md`).

**Audio ring cleanup.** Both the producer and
codec feeder split transfers at the ring boundary, avoiding per-byte wrap
checks. The producer uses interruptible `MVN` block copies for each contiguous
run and publishes `ring_w` with one 16-bit store only after that sector's
copy is complete. The feeder retains the existing quota, shortfall and
underrun behavior. Host checks cover empty/full rings, exact boundary ends,
wrapped copies, fractional quotas, and IRQs interrupting block moves while
also flipping a bitmap palette. Compare hardware timing against the verified
wide 10 fps result of AVG/MAX **5.06 of 6 ticks** before this cleanup. The
updated version measured **4.88 of 6 ticks**, with zero late frames and
audio underruns, and a longer video also played without lost frames.

Feeding from the interrupt keeps the sound going while the main loop waits
on a slow sector, and **audio is first in each block**, so frame *i*+1's slice
is in the ring about 4 ticks before it is due. A tick the ring can't cover
sends what it has and carries the shortfall forward (up to 600 bytes), so a
brief starvation doesn't leave the sound permanently behind the picture.

## How the player works

Two complete display sets, so a frame is never seen half-loaded:

| | text plane | colour plane | font bank | colours (LUT 0) |
|---|---|---|---|---|
| buffer 0 | `$100000` | `$105000` | 0 | 1–127 |
| buffer 1 | `$102800` | `$107800` | 1 | 129–255 |

Each text plane's attribute bytes are filled once, so all of buffer 1's cells
already select font bank 1. Frame *i* loads into buffer *i* & 1
while the other is on screen. The player's own SOF handler switches both base
pointers in vertical blank once the frame is due, at T0 + *i* × 60/fps ticks.

**Reading the card.** After the header, the player calls `fat.stream_fast`.
If the file is in one piece on the card, every frame then streams under one
multi-block read (CMD18): 361,577 bytes/s against 303,935 with a command per
sector (`tests/e2e/sd_speed`). If the file is fragmented it plays the old
way. The start screen and the report say which. A file copied onto a fresh or
nearly empty card is almost always in one piece.

**SPI cleanup, 2026-11-20 (hardware timing pending).** The buffered reader
and the consecutive/stride-2 direct readers now temporarily select data bank
`$F0`, use shorter SPI register accesses, and start the next transfer with
`STX` without shuffling the received byte through X. This removes a nominal
7 cycles per buffered byte and 9 per direct byte from the loop body; BUSY
waits and setup overhead mean these are not measured throughput gains.
The data bank is restored before returning, and audio interrupts stay enabled.
Both bitmap expansion loops received separate cleanups described below. CRC-transfer
timeouts and CMD12 failures now return errors instead of being ignored.
The speeds above are the measurements from before this cleanup.

`python3 check_sd_driver.py` assembles the player and runs 1248 host-side cases
against a simulated SPI bus, including byte accuracy, stride gaps, injected
video interrupts feeding audio, consecutive bitmap sectors, and transfer
failures. It uses the CPU emulator from the
sibling `smw/tools/emu` checkout; `--cpu-dir` can select another location.
For real throughput and card checks, run `tests/e2e/run_sd_speed.sh` from the
repository root, then compare the player's `FRAME LOAD` report with the
earlier measurements. The benchmark requires a root-directory file of at
least 1 MiB; its CMD18 checks need that file to be contiguous.

Each section **streams straight to its destination** (`fat.into` and
`sd.dest`): the font into its font bank, the glyphs into the text plane's
character bytes (every other byte), the colours into the colour plane. Two
things are still copied out of `sd.sector`: the audio slice, because the ring
wraps, and this frame's palette half, which must reach both FG and BG LUT 0.
Streaming it into FG and copying FG to BG was tried, and every background came
out black: **the memory-text LUTs read back as zero**.
The last glyph and colour sectors are stored whole, so their zero padding
lands in the bottom letterbox bar, where it matches what is already there.
`check_vid.py` checks the padding is zero. The loader runs at most one frame
ahead of the display.

**On hardware 2026-11-19: every frame shows**, with the split-LUT format.
That also proves `COLOR1` (`$107800-$109D7F`) displays, extending the colour
range proven by the terminal (`$105000-$10757F`).

`tigger-preview.mp4` shows exactly what the F256 should display, with the
audio. `tigger.vid` is 15.5 MB, far over FoenixMgr's copy limit (449,536
bytes), so it goes onto the SD card by hand.

## Picture-quality experiments that did not help (2026-11-19)

Tried in the converter, measured on 12 frames across the clip against the
source (PSNR, raw and blurred to approximate viewing distance), and judged by
eye on hardware-sized crops:

| Variant | Raw | At a distance |
|---|---|---|
| classic (what `convert.py` does) | **29.84 dB** | 39.55 dB |
| colour error carried cell to cell (Floyd–Steinberg per cell) | 29.42 | **39.06** |
| 16 fixed Bayer dither glyphs, best setting | 29.62 | 39.70 |
| both | 29.32 | 39.32 |
| each cell's two colours chosen jointly, 3×3 candidates | 29.68 | 39.50 |
| 512 glyphs a frame (two font banks per buffer), 2026-11-20 | +0.24 | +0.21 |
| 1,024 glyphs a frame (all four banks), 2026-11-20 | +0.42 | +0.38 |

None is worth it. The glyph-count rows are gains over 256 glyphs, measured
on 12 tigger frames (base 30.30 / 37.21 dB). Per-cell font banks do work on
hardware (textpic, 2026-11-19); the gain is too small to pay for the ~11
extra sectors a frame, which would cost 15 fps. It was LUT 1, not the font
banks, that failed. A palette picked per frame leaves little snapping error,
so carrying it to neighbours adds more than it removes. Dither glyphs smooth
gradients by ~0.15 dB but leave dotted patches in flat light areas, and the
user judged the classic picture better. Each also made conversion ~2.5×
slower. The blockiness is the format's -- two colours per 8×8 cell -- not
the colour choice. Untested: frame-to-frame stability (shimmer), which
per-frame scores cannot measure.

## File format (`F256TXV4`)

Sector 0 is a header, then one **29-sector block per frame**. Every
section starts on a sector boundary, so the player can route each sector by
its number within the block.

| Header offset | Size | |
|---|---|---|
| +0 | 8 | `"F256TXV4"` |
| +8 | 1 | fps |
| +9 / +10 / +11 | 1 each | cols, rows, top row (80, 44, 8) |
| +12 | 4 | frame count |
| +16 | 1 | sectors per frame (29) |
| +17 | 2 | audio kbps |
| +19 | 4 | audio sample rate |
| +23 | 4 | audio bytes in total |

| Block sectors | Contents |
|---|---|
| 0–2 | audio: 2-byte length, then up to 1,534 MP3 bytes |
| 3–6 | font: 256 glyphs × 8 bytes, bit 7 leftmost |
| 7 | palette: this frame's half of LUT 0, 128 × B,G,R,pad: entries 0–127 for even frames, 128–255 for odd |
| 8–14 | glyph per cell, 3,520 bytes, then zero padding |
| 15–28 | colour per cell, (BG, FG) × 3,520, then zero padding |

At 15 fps that is **222,720 bytes/s**, 62% of the 361,577 a single CMD18 reads.

The audio is constant-bitrate MP3 (128 kbps, 48 kHz stereo) with no tags. It
is sliced by the timeline, not rounded per frame, so audio and video can't
drift apart.

Glyph bytes carry no font bank. The player fills each of its two text buffers'
attribute bytes once (font bank 0 and bank 1), and alternates, so each frame's
font loads into the bank that is not on screen. That relies on the four font
banks `textpic 1024` measured on hardware.

**Colours are split, not double-buffered by LUT.** Even frames use colour
indices 1–127 and odd frames 129–255, all in LUT 0, and each frame's half is
written while the other half is on screen. Version 1 gave odd frames LUT 1
and they came out black: `tests/e2e/memtext_probe` showed LUT 1 is not at
`$F08400`/`$F08C00`. 127 colours instead of 255 cost 0.23 dB on this clip.
Index 0 is never used (transparent in overlay mode), and 128 is left unused
so both halves match.

## Checking a file

```sh
python3 check_vid.py build/tigger.vid --preview build/tigger-preview.mp4 --frames 0,400,900
```

`check_vid.py` reads the file the way the player will, independently of
`convert.py`. It checks every block, reassembles the audio, and renders frames
for comparison with the preview. It exists because the first build's preview
looked perfect while the file held nothing but audio: a slice-assignment bug
dropped the rest. It fails on a zero font or palette, colour index 0, an
oversized audio slice, or a size or audio total that disagrees with the
header.

Verified 2026-11-19: all 946 blocks OK, and the audio reassembles to a valid
78.9 s MP3. Frames 0, 400 and 900 match the preview at 41–43 dB PSNR, with
the remaining difference coming from the preview's own x264 encoding.

## Bitmap mode (`F256BMV1`)

**160x88 and 320x88 work on hardware; 320x176 is experimental.** 8 bpp, 255
colours a frame, with no cell artefacts. In 160x88 mode the player doubles each pixel 2×2
into a 320×240 bitmap, and VICKY doubles that to 640×480. That fills the same
640×352 box as text mode. Compared with text, the colours are smoother and
the edges softer; see `todo/TODO.md` and the side-by-sides in `build/`.

```sh
python3 ../convert.py CLIP --mode bitmap --out NAME.vid --preview NAME.mp4
```

There are three bitmap sizes, chosen with `--size`. **320x88** keeps the full
bitmap width and doubles only the rows. It defaults to 7.5 fps and is verified
at 10 fps with `--fps 10`. **320x176** doubles the vertical detail and writes
each pixel once; it starts at 7.5 fps pending a hardware measurement.

| | Text `F256TXV4` | Bitmap 160x88 | Bitmap 320x88 | Bitmap 320x176 |
|---|---|---|---|---|
| Picture | 80×44 cells, 2 colours each | 160×88, doubled 2×2 | 320×88, rows doubled | 320×176, direct |
| Colours | 127 a frame | 255 a frame | 255 a frame | 255 a frame |
| Block | 29 sectors | 35 sectors | 60 sectors | 115 sectors |
| Recorded frame load | 2.87 ticks | 4.19 ticks | **4.88 ticks at 10 fps** | Not yet measured |
| Default fps | 15 | **10** | **7.5** (8 ticks) | **7.5** (8 ticks) |
| Default audio | 128 kbps | **112 kbps** | **80 kbps** | **80 kbps** |

**7.5 fps** is not a whole number, so header byte +27 now carries the ticks
per frame (8). The player uses it whenever it is non-zero; older files leave
it zero and get `60 / fps` as before. **The audio rate** defaults to the
highest standard MP3 rate whose slice fits the 1,534-byte slot at that frame
rate. Lowering it further saves little: audio is 3 sectors out of 35 or 60.

```sh
python3 ../convert.py CLIP --mode bitmap --size 320x88 --out NAME.vid
```

With the optimized player, select **320x88 at 10 fps** explicitly:

```sh
python3 ../convert.py CLIP --mode bitmap --size 320x88 --fps 10 --out wide10.vid
```

This writes a six-tick frame budget and defaults to 112 kbps audio. Wide
playback at 7.5 fps measured AVG 5.44 / MAX 5.45 ticks after the driver
cleanup, so the 10 fps budget has about 9% loading headroom. Playback at
10 fps was subsequently verified at AVG/MAX 5.46 ticks with zero late
frames and audio underruns. The converter's wide default is still 7.5 fps;
specify `--fps 10` to select the verified faster rate.

**Why 10 fps.** The doubling happens inside the SD byte loop
(`sd.read_block_dbl`, `fat.into = 3`), where each pixel is written four times
while the next byte is on the wire. The estimate is ~62 cycles a pixel and
~4.8 ticks a frame, more than the 4 ticks a 15 fps frame gets. FRAME LOAD in
the report measures it; 12 fps needs margin below its 5-tick budget.

**Low-resolution loop cleanup, 2026-11-20 (new hardware timing pending).**
Before this change, Bad Apple's low-resolution mode measured **AVG 4.97,
MAX 4.97 of 6 ticks** after the ordinary-read cleanup. `sd.read_block_dbl`
now splits each 320-byte output row into spans of 256 and 64 bytes. This
keeps X/Y 8-bit, allows X to hold `$FF` for starting each SPI transfer without
shuffling the pixel value, and removes the per-pixel compare in the first
span. The loop uses shorter SPI register accesses with DBR temporarily set
to `$F0`, restoring it before row helpers. Four pixel stores still overlap
the next transfer; BUSY polling and audio interrupts remain enabled.
Nominal loop-body savings are 12 cycles per source pixel in the first span
and 10 in the last, before row setup and hardware waits. Rerun the same
Bad Apple file to measure the actual gain.

**Measured after the low-resolution cleanup:** Bad Apple reported **AVG 4.19,
MAX 4.19 of 6 ticks**, down from 4.97 (15.7% less loading time). This is a
low-resolution result, not a measurement of wide-mode performance.

**Why 112 kbps.** At 10 fps, 128 kbps is 1,600 bytes a frame, which does not
fit the 1,534-byte audio slot that both formats share.

**Frame block:** sectors 0–2 hold audio, as in text mode. Sectors 3–4 hold
the palette, 256 × B,G,R,pad, with entry 0 unused. Sectors 5–34 hold the
pixels, three 160-byte rows per sector followed by 32 zero bytes. The header
uses the same offsets as `F256TXV4`: +9/+10/+11 are 160, 88 and 32 (the
picture's first bitmap row), and +16 is 35.

**How it plays.** Two framebuffers at `$040000` and `$060000` stay clear of
the menu's directory buffer at `$020000`. A frame's palette streams into a
staging copy at `$016000 + buf × 1024`. The SOF interrupt copies it into
CLUT 0 at the moment it flips bitmap 0's address. VICKY reads the CLUT live,
so it cannot be loaded early the way the text LUT halves are. Index 0 is
transparent, so the bars are index 0 over a black background.

**320x88's pixels** are 88 rows of 320 bytes back to back, exactly 55 sectors.
They are read through `fat.into = 4` (`sd.read_block_row2`), which writes
each byte to two bitmap rows and carries its column across sectors in
`sd.dbl_col`. Header +9 holds width / 2 (80 or 160), since 320 does not fit
a byte.

**Wide-loop cleanup, 2026-11-20 (hardware timing pending).**
`sd.read_block_row2` now also keeps X/Y 8-bit and uses X=`$FF` to start the
next SPI transfer without shuffling the pixel value. Runs stop at column
256, the row end, or the sector end; runs ending at column 256 use Y wrapping
instead of a per-byte compare. SPI accesses use DBR=`$F0` temporarily, with
the caller's bank restored before helpers and returns. The row base and
`sd.dbl_col` retain their original meaning across sectors. Host checks cover
partial rows, bank crossings, live audio interrupts, and all 55 pixel
sectors of a 320x88 frame. The earlier recorded wide load was 7.19 ticks;
10 fps needs the new worst-case load comfortably below 6 ticks. Measure the
same wide file before selecting a faster conversion rate.

**Wide-loop unrolling.** Wide playback at
10 fps subsequently measured AVG/MAX **5.46 of 6 ticks**, with zero late
frames and audio underruns. The byte loop now processes four pixels before
its next loop-boundary check, while polling SPI BUSY separately for every
pixel. Normal video spans all use that path; unaligned caller columns retain
the single-pixel path. Host checks exercise all four pixel positions under
audio interrupts, short spans, bank crossings, and consecutive frame sectors.
After unrolling, the same wide clip at 10 fps measured AVG/MAX **5.06 of
6 ticks**, with zero late frames and audio underruns (7.3% less loading
time than 5.46). This is the baseline for the audio ring cleanup above.

**Files:** `build/tigger_bm.vid` (160x88, 14.1 MB) and `build/tigger_wide.vid`
(320x88, 18.2 MB). Both pass `check_vid.py`.

### Experimental 320x176

```sh
python3 ../convert.py CLIP --mode bitmap --size 320x176 --out full176.vid
```

Use the matching updated `video.pgz`. This retains the `F256BMV1` magic,
with width/2=160, height=176, top=32 and 115 sectors per frame. Older players
reject this height. Three audio sectors and two palette sectors precede
110 sectors of pixels (56,320 bytes), with no row padding. The player uses
`fat.into = 1` to stream pixels consecutively, rather than duplicating rows.
Destination bank carry is supported on both fast and fragmented-file paths.
VICKY's existing x2 scaling displays the same 640x352 picture area with twice
the stored vertical detail. The .vid checker and preview use that scaling.

The default 7.5 fps provides 8 ticks per frame and requires **441,600 B/s**;
10 fps would require 588,800 B/s. Both are new workloads: measure frame load,
late frames and audio underruns before selecting a faster rate.

Prepared sample: `build/badapple_320x176_7p5.vid`, the first 30 seconds of
Bad Apple (225 frames, 13,248,512 bytes), with a matching MP4 preview. Every
block and audio slice passed `check_vid.py`; rendered frames 0, 100 and 224
match the preview. Copy the .vid to the SD-card root by hand and play it with
the updated player. The target is maximum frame load comfortably below
8 ticks, with zero late frames and audio underruns.

**320x176 hardware diagnosis:** the screenshot shows 225/225 frames loaded,
**224 late frames**, minimum slack -447 ticks, and **2,240 elapsed ticks
versus 1,792 expected**. That is an actual frame interval of 10 ticks
(about 6 fps). The reported AVG 7.51 / MAX 7.54 is invalid: the old idle-based
load meter assumed frames met their deadlines. The screenshot also shows
1,316 audio underrun ticks and zero ring overflows. All **300,240 audio
bytes were copied and sent**, with the correct quota and slice lengths;
the data arrived too slowly to sustain the intended audio/video timeline.

The player now suppresses idle-derived load values whenever frames were late
and reports the actual frame interval from elapsed ticks and completed frames.
On-time runs retain the previous detailed load meter. A regression check
uses the screenshot's exact values and verifies a 10.00-tick interval.

The diagnostic player
reports independent copied/sent byte totals, the per-tick feed quota, and
minimum/maximum frame audio-slice lengths. Expected sample values are:

```text
AUDIO COPIED 300240 OF 300240  SENT 300240
AUDIO QUOTA 166+204/256 BYTES/TICK  SLICE 1334-1335
```

Record those lines together with late frames and elapsed ticks. Host checks
verify these counters and the exact prepared-sample quota; scheduled host
playback did not reproduce the hardware underruns. The added counters run
once per audio sector or feeding tick, rather than once per audio byte.

Control clip: `build/badapple_320x176_6fps.vid` uses 180 frames over the same
30 seconds, a 10-tick budget and 64 kbps audio (10,598,912 bytes). Its file
checks pass. **Hardware result before direct-loop unrolling:** AVG 9.51 of
10 ticks, with zero reported audio underruns and ring overflows. This supports
6 fps for the tested clip; 320x88 at 10 fps remains the verified faster mode.

**Direct-reader unrolling.** `sd.read_block_to`, used
for 320x176 pixels and other consecutive destinations, now processes four
bytes per loop-boundary check. Every byte still polls SPI BUSY and starts
the next transfer before storing its pixel. Pointer bank carry, CRC handling
and caller-register preservation are retained. Host checks now interrupt
each position of the direct-read group while feeding audio, and verify full
115-sector frame loads into both display buffers. Rerun the same 6 fps clip
against the **9.51-tick baseline**, keeping its 10-tick budget and audio rate
constant. Reaching 7.5 fps still requires a maximum load comfortably below
8 ticks; no speedup is assumed until hardware measurement.

**Measured after direct-reader unrolling:** the 320x176 control clip runs at
6 fps with AVG/MAX **8.90 of 10 ticks**. The subsequent correctness build
also reported zero late frames, audio underruns and ring overflows. This is
the baseline for the bitmap-loader cleanup below.

**Bitmap-loader cleanup (new timing pending).** Bitmap frames now load in
three phases: three buffered audio sectors, two direct palette sectors, then
the pixel sectors for the selected size. The player sets routing once per
phase and avoids the old `aim`/`after` calls and register-width resets on each
pixel sector. All three bitmap sizes retain fast contiguous-file streaming
and the fragmented-file fallback. A read failure in any phase resets direct
routing and returns an error before the incomplete frame can display.
Text V4/V5 frames retain their own section routing. Host checks verify every
bitmap size and buffer through both SD paths, transport errors in all phases,
and both text formats. Compare the same 6 fps clip against **8.90 ticks**;
the SPI byte loops are unchanged in this cleanup.

## 512 glyphs (`F256TXV5`)

`convert.py --glyphs 512` gives text mode two font banks a frame instead of
one. Buffer 0 draws from banks 0-1 and buffer 1 from banks 2-3; each cell's
attribute byte picks the bank. Per-cell banks are proven by textpic.

The block is 40 sectors: audio 0-2, font 3-10, palette 11, (glyph,
attribute) pairs 12-25, colours 26-39. **Measured on hardware 2026-11-20:
FRAME LOAD 3.80-3.88 ticks at 12 fps** (3.88 and 3.80 on the original
card, 3.80 on a fresh better-brand card; avg = max every time), **and 3.73
of 4 at 15 fps** (`--fps 15`). V4 measured 2.88. The card made no
measurable difference; runs vary by up to ~0.08 ticks. A 15 fps frame costs
less because FRAME LOAD includes the per-tick audio interrupt: a frame
carries 4 ticks of it instead of 5, and 1,067 audio bytes instead of 1,335.
Even with the 0.08 added, 15 fps fits (~3.81 of 4).

**Verdict (user, 2026-11-20): "small difference. I can not tell much of a
difference."** 256 glyphs stays the default; `--glyphs 512` stays as an
option. 512 is also the most a frame can have. The 4 font banks hold
1,024 glyphs, but double buffering keeps half of them on screen while the
other half loads. On the PC it measured only
+0.24 dB over 256 glyphs; the point of the build is to judge it by eye.

## How long a video can be (2026-11-25)

**Up to FAT32's 4 GB file limit.** Until 2026-11-25 a video stopped at
about 17 minutes: the frame count and tick total were 16 bits and the audio
total 24. All three are now 32 bits, along with the frame number, ELAPSED,
and every report counter that follows them.

| Limit | Where | Longest video |
|---|---|---|
| FAT32 file size, 4 GB | the card; `convert.py` refuses a larger file before writing it | 3.9 h of raw 320x88 at 10 fps; ~15 h of Bad Apple-like delta 320x88 at 15 fps (79 KB/s) |
| Disk and RAM while converting | `convert.py` | Decoded frames spill to a temporary file beside the output (5.7 GB for 2 h of 320x88 at 10 fps), memory-mapped, so RAM holds only the encoded results. `--preview` keeps a 640x352 picture a frame (46 GB for a film). It refuses up front when either will not fit, and names a `--seconds` that does |
| Frame count, ticks, audio total: 32 bits | `read_header` | thousands of hours |

How the player handles it:

- **Pacing stays 16-bit.** `due`, `flip_at` and `slack` compare nearby tick
  values by signed difference, which survives the wrap, so `calc_due`
  only uses the low word of `frame`. `ticks` and `t0` are 32 bits for
  ELAPSED only (`set_elapsed` reads both words with interrupts off).
- **Every "frame 0" test checks all 32 bits.** With a 16-bit counter, frame
  65,536 reads as 0, which would have reset the clock and re-armed the audio
  73 minutes into a 15 fps film (109 at 10 fps), not just shown a wrong
  number.
- **The audio quota is 8.16 fixed point**, not 8.8. Rounding down loses
  under 1/65536 byte a tick: about 7 bytes over two hours, where 8.8 could
  have lost ~1.7 KB, most of the codec's 2 KB FIFO.
- **`udiv48`** (48-bit dividend, 32-bit divisor) computes the quota
  (`audio_total << 16` / ticks), the FRAME LOAD average (a 48-bit idle sum
  over a 32-bit count) and the late-run frame interval.

`check_player_long.py` (219 checks) runs the real code on the emulator:
`udiv48` against Python, headers past every old cap and a product past 32
bits rejected, the quota exact to 1/65536, and the play loop across frame
65,536 and the tick counter's 16-bit wrap, with the report printing 32-bit
PLAYED and ELAPSED. Putting back the old frame-0 test or the 16-bit tick
counter each fails it. **Not yet run on hardware past 18 minutes.**

The first full-film conversion (Charade, 113 min) was killed by the kernel's
OOM killer at ~21 GB, twice. Every frame's result carried a 676 KB preview
picture whether or not `--preview` was given, and `read_frames` held the
decoded clip two or three times over. Workers now build previews only for
`--preview`, and frames are memory-mapped from disk. Bad Apple at 15 fps:
peak 2.19 GB -> 0.38 GB, output byte-identical in all four formats.

The per-frame load does not change. The hardware test that matters is a
file past 18.2 minutes (the old tick cap), and ideally past 65,536 frames
(73 min at 15 fps, 109 min at 10 fps): PLAYED, ELAPSED = EXPECTED, 0 audio
underruns, and sound still in sync at the end.

## SPI wait profile

Build the standalone diagnostic from this directory:

```sh
sh build/profile.sh
python3 check_spi_profile.py
```

Copy `build/spi_profile.pgz` to the SD-card root and launch it like the
player. Wait for **SPI PROFILE COMPLETE**, then photograph the table. A
matching binary is in `dist/spi_profile.pgz`. This diagnostic does not alter
the working `video.pgz`; the playback baseline remains 8.86 ticks at 6 fps.

Each row processes 2 MiB into a reused 512-byte SRAM buffer at `$040000`:

| Row | What it measures |
|---|---|
| A RAM SHADOW | Current four-pixel read loop, using RAM stand-ins for the SPI registers |
| B REAL SPI +0 | The same instructions, with the real SPI registers and the card deselected |
| C REAL SPI +4 | Real SPI, with 4 nominal CPU cycles of extra work per payload byte |
| D REAL SPI +8 | Real SPI, with 8 extra cycles per byte |
| E REAL SPI +16 | Real SPI, with 16 extra cycles per byte |

The RAM reference and real baseline use the same machine-code kernel; the
data-bank register selects RAM or I/O. The added work is NOPs after each
store, while the next byte is already transferring. Every byte retains its
BUSY check. Timing uses the 60 Hz SOF counter, accumulated per block across
8-bit counter wrap; cycles/byte use the existing 209,874 cycles/tick
calibration. Each row includes the same block setup, SRAM stores and IRQ work.

**SPI/IO EXCESS OVER RAM** is the fraction of the real baseline time beyond
the RAM reference. It includes both extra BUSY polling and I/O access wait
states; it is not an exact measurement of time spent shifting bits. The
controller is deselected, so card-token waits, FAT traversal and audio work
are excluded. No video file is needed for this test.

If adding CPU work leaves the real-loop time nearly flat (or changes it
non-monotonically), transfer latency and polling alignment are hiding CPU
work. If time rises by approximately the added cycles/byte, that work is on
the critical path. Read all five rows together before choosing another
optimization; host tests do not predict these hardware timings.

`check_spi_profile.py` runs 36 assembled-code checks for copies, BUSY polling,
interrupts, delay counts, timer wrap, report arithmetic, and complete startup.
It uses the same optional `smw/tools/emu` CPU dependency as the player checks,
with `--cpu-dir` available. Failure code 1 means the initial SPI exchange
timed out, 2 means no elapsed SOF ticks, and 3 means a measurement exceeded
the arithmetic range.

## Lossless RLE experiment

The SPI profile measured 419,430 B/s / 30.0 cycles per byte for the real loop,
versus 23.0 cycles per byte for the RAM shadow (23% SPI/I/O excess). Adding
8 cycles of CPU work raised the real cost to 31.1 cycles/byte, demonstrating
overlap with waits. That motivates testing fewer input bytes plus decoding.

`rle128.py` encodes pixel indices losslessly using 1..128-byte literal
packets and repeated-byte packets. It preserves the quantized picture exactly.
The experiment uses 320x176 frames (56,320 pixel bytes each), with no palette
or audio data in the measured payload. The playable format built on it is
`F256BMV2`, below.

Six evenly distributed frames were sampled from each source using the same
fit, scale and palette quantization as `convert.py`:

| Source | Average compressed bytes | Worst sampled bytes | Average padded sectors | Worst padded sectors |
|---|---:|---:|---:|---:|
| Bad Apple | 4,140 (7.4% of raw) | 5,436 (9.7%) | 8.67 | 11 |
| Sintel | 33,416 (59.3%) | 40,791 (72.4%) | 65.67 | 80 |
| Raw reference | 56,320 | 56,320 | 110 | 110 |

These are sampled-frame statistics, not whole-clip guarantees. Exact sample
times and measurements are in `build/rle-study/samples.csv` and `summary.json`.
The matching `rlebench.dat` is generated media and is not committed.

To regenerate the dataset, build the benchmark, and check it:

```sh
python3 rle_study.py BADAPPLE_CLIP SINTEL_CLIP --samples 6
sh build/rle-bench.sh
python3 check_rle.py --dataset build/rle-study/rlebench.dat
```

Extract `dist/rle_bench_kit.zip`, copy **rle_bench.pgz and rlebench.dat** to
the SD-card root from a PC, and launch the PGZ. The dataset is about 7 MiB,
larger than FoenixMgr's copy limit. Wait for **RLE BENCH COMPLETE** and
photograph the table, including its SD mode line. Case IDs 0..5 are Bad Apple;
6..11 are Sintel.

For every case the real-card benchmark separately times eight raw reads,
eight compressed reads, and eight RAM-to-framebuffer decodes. It verifies
the decoded frame byte for byte against the raw reference before and after
the decode timing, outside the clocks. The table reports ticks per frame:

- `B`: compressed bytes, excluding sector padding.
- `RAW`: direct raw-pixel read time.
- `IO`: compressed read time, including sector padding.
- `DEC`: decode time from RAM directly into framebuffer memory.
- `SUM`: IO + DEC, without overlap between those two phases.
- `OK FAST` / `OK SLOW`: verified data, with SUM below / at least RAW.

Eight repeats give 0.125-tick granularity per component; printed hundredths
do not imply finer accuracy. Timings exclude audio, palette loading and
display flips. A result near 8 ticks does not establish whole-video 7.5 fps;
we need headroom in the worst sampled case and a later integrated playback
test. Literal packets use interruptible MVN block copies; repeated pixels used
a four-pixel fill loop when the table above was measured (runs of 16+ now
take a 16-bit fill, see below). All packets are bounded by compressed and decoded
lengths. The benchmark supports CMD18 or the existing fragmented-file fallback.

The dataset passed 223 codec/assembled-code checks when measured (563 now,
with the bank-crossing cases below), including all
sampled pixels, every packet count, IRQs during literal and repeat decoding,
truncated/overflowing packets, metadata bounds, report calculations, and the
full benchmark flow with real stream-reader code and a synthetic SOF clock.
Hardware decode performance is not predicted by those tests. Failure codes:
1 SD init, 2 mount, 3 missing file/open, 4 stream setup, 5 file header,
6 case header, 7 read/truncation, 8 malformed RLE, 9 byte mismatch (offset shown).


## Compressed bitmap (`F256BMV2`, experimental, 2026-11-21)

`convert.py CLIP --mode bitmap --size 320x176 --rle --fps 10` writes 320x176
frames, each stored **raw or RLE128**, whichever is estimated to load faster.
The layout is in `convert.py`'s docstring, "COMPRESSED BITMAP FORMAT".
Blocks vary in length, so each frame's sector 0 starts with a 6-byte frame
header (audio length, encoding, block sectors, pixel bytes) and the audio
follows at +6, up to 1,530 bytes, which allows 112 kbps at 10 fps. Raw
frames are identical to F256BMV1's 320x176 frames. Older formats are
unchanged, and the player still plays them all.

**Player.** A raw frame streams into the hidden framebuffer as before. An RLE
frame's packed sectors stream into `PACKED_BUF` (`$080000`), and
`rle_decode.asm` then decodes them into the hidden framebuffer. Reading and
decoding happen one after the other, not overlapped, and the audio slice is
already in the ring by then. The player checks each frame header against
itself before reading any pixels. A bad header or bad RLE stops playback
with `MALFORMED FRAME HEADER OR RLE DATA`, and the report adds
`RLE FRAMES n OF m`.

**Decoder changes since the benchmark table.**

- *Output pointer.* The caller now supplies a 24-bit output pointer
  (`decode_to`). The picture starts at `$x2800`, so its last 1,024 bytes
  land in the next bank. The output is decoded in two segments, a packet
  that straddles the boundary is split, and the MVN's destination bank is
  patched per segment. The straddle check costs an ordinary packet nothing
  extra.
- *Long runs.* Runs of 16 or more bytes now take a 16-bit fill: eight
  `sta abs,y` with DBR set to the output bank, nominally ~4.2 cycles a byte
  against ~10. **This has not been measured.** The rebuilt
  `dist/rle_bench_kit.zip` contains it, so running that kit again measures
  it on the same 12 frames.

**Raw or RLE, per frame.** `rle128.py` estimates each frame's read + decode
time with costs fitted to the hardware table: 140 / 4.6 cycles per literal
packet / byte and 180 / 10.7 per repeat packet / byte, plus 0.075 ticks a
sector. Each cost is rounded up about 10% from the fit. The estimate is above
every one of the 12 measurements, by 0.2-0.8 ticks. It describes the old
fill, so with the new fill it overstates long runs. `convert.py` prints the
packed count and the estimated frame load (pixels + 0.61 ticks for audio and
palette), and warns about frames estimated over budget.

**Bad Apple at 10 fps (6 ticks), estimates only:**

| Clip | Packed | Size | Est. load, old fill (avg / max) | Projected, 16-bit fill | Frames over 6 (old / proj.) |
|---|---:|---:|---:|---:|---:|
| first 30 s, `build/barle30.vid` | 300/300 | 2.0 MB | 5.08 / 6.46 | 3.84 / 5.51 | 2 / 0 |
| whole clip, `build/barle10.vid` | 2288/2321 | 18.9 MB | 5.31 / 8.86 | 4.12 / 8.86 | 284 / 126 |

**MEASURED on hardware, 2026-11-21:** `barle30.vid` played with FRAME LOAD
avg 3.66, max 5.47 of 6 ticks, 0 late frames, 0 audio underruns, 0 ring
overflows. That is 320x176 at 10 fps, sustained for 30 s. The 16-bit-fill
projection (3.84 / 5.51) was slightly pessimistic, which is the safe
direction. The whole clip has not been played yet.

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

The heavy frames in the whole clip are at 56-61 s and 94-115 s. Thirty-three
frames there stay raw (8.86 ticks), so that stretch will play LATE at 10 fps.
The audio is paced by the ISR, so sound and picture stay together, and late
frames only stutter.

**Checks (no hardware timing):**

```sh
python3 check_rle.py --dataset build/rle-study/rlebench.dat   # 667 decoder checks
python3 check_player_rle.py      # main.asm's F256BMV2 path, 37 checks
python3 check_vid.py FILE.vid    # F256BMV2: walks blocks, decodes independently
```

`check_rle.py` decodes at both player buffers and at edge offsets. It splits
literals and repeats at the bank boundary, covers malformed overruns across
it, and injects IRQs inside the MVN and inside the 16-bit fill while DBR is
moved. `check_player_rle.py` runs the assembled player's `read_header` and
`load_frame` over a synthetic mixed raw/RLE file through the real CMD18
stream code. It checks:

- the pixels in both framebuffers, with nothing written outside them;
- the palette stages and the audio ring;
- that the stream ends exactly;
- malformed headers, which must stop before any pixel read;
- a truncated file.

Mutating the audio offset or removing the bank switch makes it fail.

**To test on hardware:** copy `build/video.pgz` and `build/barle30.vid` (then
`build/barle10.vid`) to the card root and play them. Record FRAME LOAD, LATE
FRAMES, AUDIO UNDERRUN TICKS, RING OVERFLOWS and RLE FRAMES. The previous
player is kept as `build/video-baseline-f232edd8.pgz`.

## Skip packets (`F256BMV3`, step 1 of 3, 2026-11-21)

A custom codec for 320x176: F256BMV2's RLE plus a **skip** packet. A skip
leaves pixels as the buffer already shows them. With two buffers, that is
the frame from two frames back. The idea is the one FLI/FLC delta frames and
QuickTime Animation use, tuned to this machine's decoder and SD costs.

**Stream.** With bit 15 of `rle_skips` set, token 0 is a skip: a 16-bit
little-endian count 1..65535 follows. A one-byte literal, which token 0 used
to mean, is sent as a one-byte repeat (same two bytes). With `rle_skips`
clear the decoder is F256BMV2 exactly. A skip is bounded and split at the
64 KB bank like any packet. `rle128.encode_skip` / `decode(base=)`.

**Hardware, `rle_bench.pgz` (screenshot 8f69aee9):** all 24 cases decoded
byte for byte, 12 plain and 12 skip-mode. A skip case is checked over a
zeroed buffer: pixel indices are never 0, so a misplaced skip shows.

| Cases | Source | IO + decode, ticks |
|---|---|---|
| 0-5 | Bad Apple, plain RLE | 2.75-3.62 (was 3.87-4.50 before the 16-bit fill) |
| 12-17 | Bad Apple, skip vs 0.2 s earlier | 0.62-2.12 |
| 18-23 | Tigger, skip, tolerance 16 | 7.37-9.00 |

Least squares over all 24 (cycles): literal packet 100, literal byte 7.08,
repeat packet 193, repeat byte 10.4 (or 5.30 through the 16-bit fill), skip
packet 145. `rle128.py` now uses these, rounded up ~10%. That model errs
slow on every case, by 0.04-0.78 ticks. The old model priced a literal byte
at 4.6 and ran ~0.3 ticks fast on literal-heavy frames.

**Estimates with that model (`lossy_study.py`, 10 fps, 6-tick budget):**

| Clip | Scheme | Avg | Over budget | PSNR |
|---|---|---:|---:|---:|
| Bad Apple, whole | today (F256BMV2) | 4.01 | 108 / 2321 | exact |
| | exact skips, scene palettes | 2.91 | 8 | 51 dB |
| Tigger, whole | today | 8.86 | 788 / 788 | 40 dB |
| | skip, tolerance 20 (denoised) | 7.52 | 672 | 31 dB |
| | interlaced + skip, tolerance 20 | 5.13 | 76 (scene cuts) | 20 dB, combing (rejected) |

Interlacing is a skip of every other row, and each buffer alternates
fields. It needs no decoder change, only an encoder choice, and its cost is
combing on anything that moves. Denoising, or fewer colours, alone does
nothing for RLE on photographic footage.

**Next:** step 2, the converter (scene palettes, F256BMV3 container);
step 3, the player. A dropped frame would break the
next delta into its buffer, so the converter schedules HOLD frames instead
of the player dropping any (step 2, below).

### Step 2: the converter (`convert.py --delta`, 2026-11-21)

```sh
python3 convert.py CLIP --mode bitmap --size 320x176 --delta --fps 10 \
    [--tol 16] [--no-fit] --preview LOOK.mp4
```

Writes **F256BMV3**. **No player plays it yet** (step 3). The format is in
`convert.py`'s docstring, "DELTA-CODED BITMAP FORMAT". In short: encoding 2
is a DELTA (RLE plus skips over what the hidden buffer shows), and encoding 3
is a HOLD (audio only: the picture stays one more frame). Buffers swap only
on frames that are shown.

- **Scenes** share one palette. A scene ends at a cut, found by the
  colour-histogram distance between frames (> 0.75), or after 200 frames.
  Pixel differences could not tell a fast pan from a cut: on Tigger both
  scored ~56. The histogram put every cut at 0.89+ and every pan at 0.61 or
  less. Each buffer's first frame in a scene is full.
- **Rate control** simulates the player's clock. A frame over budget, less
  any lateness, tries tolerance +8, +16, +32. A frame more than 3 ticks
  late becomes a HOLD, which pays back ~5.4 ticks. **No interlacing**: it
  fitted Tigger at 10 fps, but the user rejected the combing on motion
  (2026-11-21), so the converter never interlaces. Holds
  replace the player's run-time dropping, which deltas cannot survive.
- **Checks.** Every delta is decoded back by `rle128.decode` while
  converting. `check_vid.py` then walks the file with its own decoder,
  keeping both buffers. It fails a delta whose buffer is empty or whose
  palette differs from that buffer's picture. A corrupted palette byte was
  caught. Held and delta frames matched the preview at 38-44 dB (x264).
  The `--rle` (F256BMV2) output for `barle30.vid` is byte-identical to
  before.

**Estimates, whole clips (the model errs slow by 0.04-0.78 ticks):**

| Clip | fps | Options | Coding | Avg / max ticks | Late frames (max) | Holds |
|---|---:|---|---|---:|---:|---:|
| Bad Apple | 10 | (none) | 2,279 exact deltas, 7 lossy, 35 full | 2.94 / 6.07 | 1 (0.1 ticks) | 0 |
| Tigger | 10 | `--tol 16` | 547 at tol 48 | 5.40 / 11.13 | 380 (8.9 ticks) | 143 |
| Tigger | 7.5 | `--tol 16` | 280 at tol 48 | 7.20 / 11.16 | 154 (10.2 ticks) | 32 |
| Tigger | 6 | `--tol 16` | 293 raw, 174 deltas | 8.46 / 8.86 | 0 | 0 |

For comparison, F256BMV2 Bad Apple on hardware dropped 33 frames and showed
79 late. Without interlacing, photographic footage like Tigger does not fit
10 or 7.5 fps: it stutters (holds) and runs late. Its honest rate is 6 fps,
where most frames stay raw. F256BMV3 is for flat-colour animation.

### Step 3: the player (2026-11-21, emulator only)

`video.pgz` plays F256BMV3 as well as every older format. The changes are in
`main.asm` ("DELTA FRAMES"):

- `read_header` accepts `F256BMV3` (sets `bm_v3`); the mode line says
  `BITMAP 320x176 DELTA`.
- `frame_header` accepts encoding 2 (DELTA) only once two pictures have
  loaded, and sets `rle_skips` for it. It accepts encoding 3 (HOLD) only
  after one picture, with 5 sectors and 0 pixel bytes. Neither is accepted
  in a V2 file.
- A HOLD reads no pixel sectors and does not flip. The hidden buffer still
  toggles per flip, so it always shows the picture two flips back, which
  is what the deltas were coded against.
- **V3 never drops a frame**, however late. The report's line reads
  `RLE FRAMES DECODED n OF m  HOLDS k`.

`check_player_rle.py` (54 checks, 17 new) runs the real `play` loop over a
synthetic V3 file with full, raw, delta and hold frames. Every shown frame
flips in order to exactly its picture, at a slow clock and at clocks where
every frame is late, and none is dropped. Malformed V3 frames are rejected.

**To try on hardware** (copy to the SD root by hand; all are over
FoenixMgr's limit except the first):

| File | What | Estimate |
|---|---|---|
| `build/ba3_30.vid` | Bad Apple, 30 s, 10 fps | avg 2.76, max 4.82 of 6; 0 late |
| `build/ba3.vid` | Bad Apple, whole, 10 fps | avg 2.94, max 6.07; 1 frame late by 0.1 |
| `build/tig3_6.vid` | Tigger, 6 fps, `--tol 16` | avg 8.46, max 8.86 of 10; 0 late |

Report: FRAME LOAD, LATE FRAMES, MIN SLACK, AUDIO UNDERRUN TICKS, RING
OVERFLOWS, and the RLE FRAMES / HOLDS line.

**HARDWARE PASS, 2026-11-21: `build/ba3_30.vid`** (Bad Apple, 30 s, 10 fps,
F256BMV3) played with 0 late frames and FRAME LOAD avg 2.65, max 4.77 of 6
ticks. The estimate was 2.76 / 4.82, slightly slow, which is the safe side.
The same 30 s as F256BMV2 measured 3.66 / 5.47: delta frames take about 1
tick off every frame and 0.7 off the worst.

**HARDWARE PASS, 2026-11-21: `build/ba3.vid`** (Bad Apple, whole clip, 10
fps, F256BMV3; screenshot 76892dac). Played 2321 of 2321, all decoded,
HOLDS 0, LATE FRAMES 0, MIN SLACK 1 tick, AUDIO UNDERRUN TICKS 0, RING
OVERFLOWS 0, audio copied = sent = 3,249,792, FRAME LOAD avg 2.86, max 5.95
of 6, elapsed = expected (13,920). Estimate: 2.94 / 6.07, again slightly
slow. The same clip as F256BMV2 dropped 33 frames and showed 79 late. The
worst frame (estimated frame 943) leaves only ~1 tick spare, so a busier
clip will meet holds or late frames.

**HARDWARE PASS, 2026-11-21: `build/tig3_6.vid`** (Tigger, 6 fps, `--tol
16`, F256BMV3, mostly raw frames). FRAME LOAD avg 8.43, max 9.88 of 10
ticks, AUDIO UNDERRUN TICKS 0, RING OVERFLOWS 0. The average matched the
estimate (8.46), but **the worst frame ran ~1 tick over the estimate**
(9.88 vs 8.86). Bad Apple's worst was estimated on the slow side. The
likely cause is SD read variance: a raw frame reads 110 sectors, and the
model is fitted to averaged reads, so a slow stretch of card reads shows
up in raw-heavy clips and hardly at all in packed ones. With 0.12 ticks
spare at 6 fps, a clip like this has almost no margin for its worst frame.

## 320x88 RLE and delta (2026-11-25, hardware pass)

`--rle` and `--delta` now also take `--size 320x88`: the same F256BMV2 and
F256BMV3 frame headers, packets, scenes and holds, over the 28,160-byte
320x88 picture that F256BMV1 shows with its rows doubled. The header is
+9 = 160, +10 = 88, +16 = 60; a raw frame is 60 sectors.

```sh
python3 ../convert.py CLIP --mode bitmap --size 320x88 --delta --fps 10 --out NAME.vid
```

**Player.** Raw frames stream through `fat.into = 4` exactly as F256BMV1's
320x88 does. Packed frames decode with **`rle_row2.asm`** (`decode_row2`),
not `decode_to`, which writes one contiguous run and so only fits 320x176.
`decode_row2` cuts every packet at the end of a stored row and writes each
stored row to both of its bitmap rows: literals as two MVNs, runs as two
stores a byte (16-bit stores for runs of 16 or more), skips just advance.
Writes go through two long pointers (`rle_out`, and `rle_out2` at
`$FD-$FF`, which fills the direct page exactly), so they carry across the
bank boundary on their own; only a literal that crosses it is copied a
byte at a time -- bitmap row 172, stored row 86, columns 256-319.
`read_header` sets `raw_bytes` / `raw_sectors` per size, and `frame_header`
checks against those. The mode line says `BITMAP 320x88 RLE` or `DELTA`.
The 320x176 path is unchanged.

**Converter.** `rle128.py` has a second cost model, `decode_ticks_row2`,
walking packets the way `decode_row2` cuts them. **Its constants are
nominal cycle counts from the code, not hardware measurements** -- about
twice decode_to's per byte and three times per packet -- and raw 320x88
reads use 0.078 ticks a sector (the measured 4.88-tick wide load, less
0.61). Refit them from FRAME LOAD once a file has played.

**Checks.** `check_player_wide.py` (61 checks) runs the real code on the
emulator: `decode_row2` on random pictures and skip masks, packets across
rows, literals across the bank, long fills and skips, malformed streams,
interrupts at several periods; raw and RLE frames through `load_frame`;
and the V3 play loop over full, raw, delta and hold frames at slow and
late clocks. Breaking the bank split, the row step, or the second row's
store each fails it. `check_vid.py` accepts 320x88 V2/V3.
`check_player_rle.py` and `check_rle.py` still pass.

**Estimates** (Bad Apple and Sintel, 10 fps):

| File | Size | Estimate |
|---|---|---|
| `build/ba88_30.vid` | 1.47 MB (320x176: 2.05) | avg 2.38, max 3.72 of 6; 0 late |
| `build/ba88.vid` | 12.3 MB (`ba3.vid`: 17.5) | avg 2.52, max 4.90 of 6; 0 late |
| `build/sin88_60.vid` | 9.2 MB (320x176: 14.0) | `--tol 8 --no-fit --read-ahead`, 60 s: 0 holds, 0 late flips (320x176: 78 holds, 179 late) |

Bad Apple at 15 fps also estimates 0 late (avg 2.36, max 3.90 of 4), but
that leaves almost no margin on an unmeasured model. Run `ba88_30.vid`
first and compare its FRAME LOAD with the estimate before trusting the
others.

**Measured, 2026-11-25.** `ba88_30.vid` on hardware: FRAME LOAD **avg 2.22,
max 3.33 of 6** ticks, against the estimate's 2.38 / 3.72 (ratios 0.93 /
0.90). RLE frames decoded 299 of 299, 0 holds: the first 320x88 packed
file to play through on hardware. The row2 model carries ~10% padding, so its unpadded cycle counts
are close to right and the padding is the margin it was meant to be. The
constants are left as they are: one average/max pair cannot separate the
read cost from the decode costs. Scaled by 0.90, Bad Apple at 15 fps (max
3.90 of 4) projects to ~3.5 of 4: worth building and running, still a
projection until measured.

**HARDWARE PASS, 2026-11-25: `build/ba88.vid`** (Bad Apple, whole clip, 10
fps, F256BMV3, 320x88). Played 2321 of 2321, RLE frames decoded 2319 of
2321 (`check_vid.py`: the other 2 are stored raw), HOLDS 0. FRAME LOAD
**avg 2.36, max 5.99 of 6** ticks; the report prints load values only when
no frame was late. Estimate 2.52 / 4.90. The average is 0.94 of the
estimate, as in the 30 s run. MAX is not comparable to the estimate: with
read-ahead it is the busiest frame *period* (one frame's finish plus the
next one's staging, `main.asm` `report_load_stats`), and 5.99 means one
period had no idle time left. The same effect read 9.99 of 10 for
`tig3_6.vid`. AVG is the number to compare; MIN SLACK is what shows how
close a frame came to being late. Against `ba3.vid` (320x176): 12.3 MB
instead of 17.5, average load 2.36 instead of 2.86.

**HARDWARE PASS, 2026-11-25: Bad Apple at 15 fps, 320x88** (F256BMV3, 4
ticks a frame, 128 kbps audio). Two encodings of the whole clip, both clean:

| | `ba88_15.vid` (exact deltas) | `ba88_15t8.vid` (`--tol 8 --read-ahead`) |
|---|---|---|
| Size | 18.4 MB | 17.8 MB |
| Estimate | avg 2.48; 10 late by up to 0.7 (no read-ahead model) | avg 1.84; 0 late |
| Played / RLE decoded | 3481 / 3481, HOLDS 0 | 3481 / 3481, HOLDS 0 |
| LATE FRAMES / MIN SLACK | 0 / 1 tick | 0 / 1 tick |
| Audio underrun / overflows | 0 / 0, 3,714,048 sent | 0 / 0, 3,714,048 sent |
| FRAME LOAD | avg **2.28**, max 3.94 of 4 | avg **1.66**, max 3.99 of 4 |
| Packed misses | 0 / 0 / 0 | 0 / 0 / 0 |
| Elapsed | 13,920 = expected | 13,920 = expected |

Screenshots `05c64d7f` (exact) and `a338af7e` (tol 8), in
`src/apps/sdcard/screenshots/`. AVG came in at 0.92 and 0.90 of the
estimate. The converter's 10 late frames for the exact file did not happen:
its per-frame estimate leaves out the player's read-ahead, which absorbed
them (frames staged before the buffer wait: 3480 of 3481). So the exact
encoding is enough for Bad Apple at 15 fps; `--tol 8` buys average headroom
(1.66 vs 2.28), not correctness. MAX is the read-ahead period, as above.
