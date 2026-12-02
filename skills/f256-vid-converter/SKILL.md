---
name: f256-vid-converter
description: Write or debug a converter that turns any video into a .vid file for the Foenix F256K2 / Jr2 video player (video.pgz). Use when generating F256BMV1/V2/V3 or F256TXV4 files, slicing MP3 audio into frame blocks, writing the 512-byte header, RLE128 or delta-coding frames, or when a .vid plays with audio out of sync, ending early, stuttering, or frames late.
---

# F256K2 `.vid` converter

> **For the person installing this:** put this file at
> `.claude/skills/f256-vid-converter/SKILL.md` in your project (or add it to a
> Claude project's knowledge). Keep these reference files next to it if you
> have them. They are the spec in code form:
> `convert.py` (the reference converter), `rle128.py` (the RLE codec and load-time
> model) and `check_vid.py` (an independent validator). Everything below was
> taken from those files and from hardware measurements on a real F256K2.

You are helping write a converter, possibly in QB64PE, C#, C++ or another
Windows language, that produces `.vid` files the F256K2 player reads from the root of an SD card.
The player is fixed 65816 assembly. **The file must match it byte for byte.**
The player does not tolerate a "close enough" file.

## 1. Audio sync. Read this first.

The player has **no audio clock of its own**. Its 60 Hz frame interrupt feeds
the VS1053b MP3 decoder a fixed number of bytes every tick:

```
bytes per tick = header.audio_total / (header.frame_count * header.ticks_per_frame)
```

(8.16 fixed point). Frames are shown at `t0 + i * ticks_per_frame`. Audio and
picture stay in sync only if that byte rate **is the MP3's real bitrate**,
and the bytes arrive spread evenly across the frames. These rules
are invariants. Breaking any one causes drift, stutter, or audio that ends
early or late:

1. **CBR MP3 only.** Constant bitrate, `libmp3lame`. No VBR/ABR. A VBR
   stream fed at a constant byte rate starves in busy passages and floods in
   quiet ones. No Xing/LAME info frame, no ID3v2, no ID3v1, no cover art.
   Every byte in the audio track must be an MP3 frame byte. Not PCM, not WAV,
   not the X16 tools' `audio.out` format.
2. **MP3 duration == video duration, exactly.** Video duration is
   `frame_count * ticks_per_frame / 60` seconds. Encode the audio *after*
   counting the frames you actually got, and pad or trim it to that length
   (§4). Source files often have an audio track that is longer or shorter than
   the video track, or that starts late. If you trust the source,
   `audio_total` no longer matches the bitrate × duration, and the feed rate
   is wrong for the whole clip.
3. **Slice by the timeline, not by a fixed size.** Frame *i* gets audio bytes
   `[a0, a1)` with
   ```
   a0 = total * i       \ n        (integer division)
   a1 = total * (i + 1) \ n
   ```
   Use **64-bit integers** (`_INTEGER64` in QB64PE, `long` in C#). `total * i`
   passes 2³¹ after a few MB of audio. A 32-bit `LONG` overflows silently and
   scrambles the slices. Do **not** use `ceil(total / n)` per frame: it uses
   up the audio before the last frame and leaves the end silent. Do not
   accumulate a floating-point "bytes per frame": rounding error builds up.
   The slices are arbitrary byte ranges and need not line up with MP3 frame
   boundaries.
4. **`header.audio_total` (+23) must equal the sum of all slice lengths**,
   which is the MP3 file's size.
5. **`ticks_per_frame` must be a whole number of 60 Hz ticks.** fps must be
   one of **6, 7.5, 10, 12, 15, 20** (10, 8, 6, 5, 4, 3 ticks). Never 24, 25,
   30 or 23.976. Resample the video to one of these with ffmpeg's `fps`
   filter. Do not drop or duplicate frames yourself. Write the tick count to
   header +27.
6. **A slice must fit its slot:** ≤ 1,534 bytes (F256TXV4/5, F256BMV1) or ≤ 1,530
   (F256BMV2/3). That caps the bitrate per fps (§6).

### Symptom → cause

| Symptom on the F256 | Likely cause |
|---|---|
| Audio ends before the picture, then silence | Rule 3 (per-frame ceil, or 32-bit overflow in `total*i`), or rule 2 (audio track shorter than the video and not padded), or `audio_total` smaller than the bytes written |
| Audio drifts steadily ahead or behind | Rule 1 (VBR), rule 2, or wrong `ticks_per_frame`/`frame_count` in the header |
| Constant offset from the start | Source audio starts later or earlier than the video (stream `start_time`). Align both to t=0 (§4) |
| Choppy audio, report shows `AUDIO UNDERRUN TICKS` > 0 | Frames load slower than their budget: lower fps, smaller size, or the file is fragmented on the card |
| Report shows `RING OVERFLOWS` > 0 | Slices are front-loaded or larger than the per-tick feed (rules 3/4) |
| `ELAPSED` ≠ `EXPECTED` in the report | Frames ran late: the format or fps is too heavy for this card/core |
| File not listed | Name not ending `.vid`, longer than 52 chars, non-ASCII, or starting with `.` |

The player's end-of-play report is the ground truth: `PLAYED n OF n`,
`LATE FRAMES 0`, `AUDIO UNDERRUN TICKS 0`, `RING OVERFLOWS 0`,
`ELAPSED = EXPECTED` is a healthy file.

## 2. File layout (all formats)

Little-endian throughout. Sector = 512 bytes. Sector 0 is the header; frame
blocks follow, each starting on a sector boundary. Unused bytes are **zero**.

### Header (sector 0)

| Offset | Size | Value |
|---:|---:|---|
| 0 | 8 | magic: `F256BMV1`, `F256BMV2`, `F256BMV3`, `F256TXV4`, `F256TXV5` |
| 8 | 1 | fps rounded for display (7.5 → 8); non-zero |
| 9 | 1 | bitmap: width / 2 (80 or 160). Text: columns (80) |
| 10 | 1 | bitmap: stored height (88 or 176). Text: rows (44) |
| 11 | 1 | bitmap: top row in the 320×240 bitmap = **32**. Text: top text row = 8 |
| 12 | 4 | frame count (non-zero) |
| 16 | 1 | sectors per frame block (BMV2/3: the *largest*, i.e. a raw block) |
| 17 | 2 | audio kbps (metadata) |
| 19 | 4 | audio sample rate Hz (metadata) |
| 23 | 4 | **total MP3 bytes** = sum of all slices |
| 27 | 1 | **ticks per frame** (60/fps). Always write it |
| 28 | 4 | BMV2/BMV3 only: total sectors of all frame blocks (header excluded) |

`frame_count * ticks_per_frame` must fit 32 bits. Whole file < 4 GB (FAT32).

### Palette (bitmap formats)

256 entries × 4 bytes **B, G, R, 0**, 1,024 bytes = 2 sectors. Entry 0 is
black and **pixel index 0 must never appear in the picture**: index 0 is
transparent. Quantise to **255 colours as indices 1–255**. Keep the 4th
byte 0.

### Picture geometry

The visible picture is 640×352 (letterboxed in a 640×480 screen). Fit the
source to 640×352 first: crop to fill if within 3% of that aspect, else
scale down and pad with black. Then scale to the stored size with area
averaging, so the aspect survives the uneven doubling. ffmpeg does all of it:

```
-vf "fps=FPS:start_time=0,scale=640:352:force_original_aspect_ratio=decrease:flags=lanczos,pad=640:352:(ow-iw)/2:(oh-ih)/2,scale=W:H:flags=area" -f rawvideo -pix_fmt rgb24
```

| Stored size | Player shows it as |
|---|---|
| 160×88 | each pixel 2×2 → 320×176, then VICKY ×2 |
| 320×88 | each row doubled → 320×176, then ×2 |
| 320×176 | direct, then ×2 |

## 3. Formats

Build them in this order. Get BMV1 playing in sync before adding compression.

### F256BMV1: uncompressed bitmap (start here)

Block sectors:

| Sectors | Contents |
|---|---|
| 0–2 | `+0` slice length (2 bytes), `+2` MP3 bytes (≤ 1,534) |
| 3–4 | palette (1,024 bytes) |
| 5– | pixels, one byte per pixel = palette index 1–255 |

- **320 wide** (88 or 176 rows): rows back to back across sectors.
  320×88 = 55 sectors (block = **60**), 320×176 = 110 (block = **115**).
- **160×88:** three 160-byte rows per sector, then 32 zero bytes. 30
  sectors; the last holds row 87 and two zero rows. Block = **35**.
  Padding must be zero: the player writes it into the letterbox bar.

### F256BMV2: per-frame raw or RLE128 (320×176 or 320×88)

Header +16 = 115 (320×176) or 60 (320×88); +28 = total block sectors.
Each block's sector 0 starts with a 6-byte frame header:

| Offset | Size | Value |
|---:|---:|---|
| 0 | 2 | slice length (≤ **1,530**) |
| 2 | 1 | encoding: 0 RAW, 1 RLE |
| 3 | 1 | sectors in this block: RAW = 115 / 60; RLE = `5 + ceil(bytes/512)` |
| 4 | 2 | pixel bytes: RAW 56,320 / 28,160; RLE = packed length |
| 6 | … | MP3 slice |

Sectors 3–4 palette, 5+ pixels; packed data is zero-padded to the sector end.
Choose RLE only when it *loads* faster: decoding costs CPU, so busy footage
usually stays raw. Port `bitmap_frame_rle` and the load-time model in
`rle128.py` (`packed_ticks`, `raw_ticks`). The player drops a late RLE frame
(never a raw one, never frame 0) to catch up.

**RLE128:** control byte `c`:
- `0–127`: copy the next `c+1` bytes literally.
- `128–255`: repeat the next byte `(c & 127) + 1` times.

No terminator. A frame's stream decodes to exactly the frame's pixel count,
no more, no less. Store runs shorter than **10** as literals
(`PLAYER_MIN_RUN`). Short repeat packets cost the 65816 more than they save.

### F256BMV3: delta frames + holds (the best compression)

BMV2 plus two encodings:

- **2 DELTA:** RLE128 in *skip mode*. Control `0` is a **skip**, followed
  by a 16-bit LE count 1–65,535 of pixels left as the buffer already holds
  them. A 1-byte literal (which was control 0) is written as a 1-byte repeat
  (`0x80, value`). Sector/length rules as RLE.
- **3 HOLD:** no pixels. 5 sectors, +4 = 0, audio only. The picture stays
  up one more frame, no buffer swap. Still write the current palette.

**Double buffering:** the buffers swap on every frame *shown* (not on holds).
A frame loads into the hidden buffer, which holds the picture shown **two
shown-frames earlier**, not the previous one. Your encoder must track both
buffers exactly as the player decodes them:

- A delta is relative to *that buffer's* last picture, and must use the
  **same palette** that picture was drawn with.
- Split the clip into scenes, starting a new one at a colour-histogram jump
  (a cut) or every 200 frames. Use one 255-colour palette per scene. Each
  buffer's first frame in a scene must be full (RAW or RLE).
- Skip a pixel when its source colour is within `--tol` (RGB distance) of
  what that buffer shows. Compare against the *decoded* buffer, not the
  source, so error never builds up.
- The player **never drops** a BMV3 frame. If your load model says the player
  will run more than ~3 ticks late, emit a HOLD instead.

`bm3_scene` in `convert.py` is the reference implementation. Port it rather
than reinventing it.

### F256TXV4 / TXV5: memory-text "painterly" mode

80×44 cells of 8×8, each a glyph from a per-frame 256-glyph font with a
fg/bg pair, at 15 fps. It is complex: k-means glyph clustering and split
palette halves (even frames use indices 1–127, odd 129–255). Port it only
after the bitmap formats work. The layout is at the top of `convert.py`.

## 4. Recommended pipeline (shell out to ffmpeg)

1. **Frames:** run the §2 `-vf` chain to a raw RGB24 file. Frame count
   `n = filesize / (W*H*3)`. Use this real count, not `duration * fps`.
2. **Duration:** `D = n * ticks_per_frame / 60` seconds, computed from `n`.
3. **Audio**, aligned to t = 0 and cut to exactly `D`:
   ```
   ffmpeg -i IN -map 0:a:0 -vn -af "aresample=async=1:first_pts=0,apad" -t D ^
          -ac 2 -ar 48000 -c:a libmp3lame -b:a KBPSk ^
          -write_xing 0 -id3v2_version 0 -write_id3v1 0 audio.mp3
   ```
   No audio track: write `audio_total = 0`, kbps 0, every slice length 0.
4. **Check the MP3:** size ≈ `KBPS * 125 * D` (within ~0.5%). If not, stop.
5. Quantise each frame, encode, and write the header and blocks, slicing the
   audio per rule 3.
6. **Validate** (§7).

Spill frames to disk, not RAM: a film is gigabytes of RGB. Frames are
independent (except within a BMV3 scene), so convert them in parallel.

## 4b. Quantising with ImageMagick (if the project already uses it)

`convert.py` uses Pillow (median cut + k-means, **no dithering**). ImageMagick
works too. Have it write an **8-bit indexed BMP**, whose palette is
already B,G,R,0, the F256's byte order:

```
magick frame.png -dither None -colors 255 -type Palette BMP3:frame.bmp
```

Reading it back:
- Pixel data starts at the offset in BMP header bytes 10–13. Rows are
  **bottom-up**. Rows are padded to 4 bytes, but 160 and 320 need no padding.
- The palette follows the 54-byte header. Its length is `biClrUsed` (bytes 46–49;
  0 means 256). It can be **fewer than 255 entries**. Zero-fill the rest.
- **Shift every index by +1** and put BMP palette entry *k* at F256 entry
  *k+1*. F256 index 0 must stay unused (transparent), so the BMP's
  index 0 becomes 1. `-colors 255` leaves room for that.
- Never ask for 256 colours. Index 0 would then be used.

**BMV3 scene palettes:** build one palette for the scene from a sample of
its frames, then remap every frame of the scene to it:

```
magick f0001.png f0008.png f0015.png ... -append -dither None -colors 255 -unique-colors scenepal.png
magick frame.png -dither None -remap scenepal.png -type Palette BMP3:frame.bmp
```

**Trap:** ImageMagick may reorder the colour map or drop unused entries in
each output BMP, so the same colour can get a different index in each frame.
Deltas require identical indices across the scene. So don't use the
BMP's indices directly: read the colours from `scenepal.png` once, fix their
order (that order *is* the scene's F256 palette, entries 1–255), and map each
frame BMP's palette entries to it by exact RGB match.

Spawning `magick` once per frame is slow for a film. Convert a whole folder
per call (`magick mogrify -path out -format bmp ...`) or run several in
parallel.

## 5. Writing binary in QB64PE (if applicable)

- `OPEN f$ FOR BINARY AS #1`. `PUT #1, , var` writes little-endian, which is what you need.
  Use `_UNSIGNED _BYTE`, `_UNSIGNED INTEGER` (2), `_UNSIGNED LONG` (4).
- Build each block in a zeroed fixed-length buffer (`STRING * 512*sectors`
  or a `_MEM` block), fill it, write it once. Never let stale bytes from the
  previous frame through.
- `\` is integer division; do the `total * i \ n` in `_INTEGER64`.
- File positions in QB64 are 1-based. Every off-by-one in sector layout
  shows up as garbage or silence.

## 6. Rates that fit (measured on hardware, released 12.5 MHz SD core)

Slice per frame = `kbps * 125 / fps + 1` ≤ slot. The highest standard rate
that fits:

| fps | ticks | max kbps (BMV1/TXV) | max kbps (BMV2/3) |
|---:|---:|---:|---:|
| 6 | 10 | 64 | 64 |
| 7.5 | 8 | 80 | 80 |
| 10 | 6 | 112 | 112 |
| 12 | 5 | 128 | 128 |
| 15 | 4 | 128 | 128 |
| 20 | 3 | 128 | 128 |

Measured frame loads (must be under the tick budget):

| Format | fps | Load / budget |
|---|---:|---|
| TXV4 text | 15 | 2.87 / 4 |
| BMV1 160×88 | 10 | 4.19 / 6 |
| BMV1 320×88 | 10 | 4.88 / 6 (7.5 fps is the safe default) |
| BMV3 320×176, flat animation (Bad Apple) | 10 | avg 2.86, max 5.95 / 6, 0 late |
| BMV3 320×88, flat animation | 15 | passed, 0 late |
| BMV3 320×176, camera footage | 6, `tol 16` | 8.43 / 10. Camera footage at 10 fps stutters |

Raw BMV1 320×176 does **not** fit 7.5 fps on the released core. Prefer
BMV3 for 320×176.

## 7. Validation

- Run `python check_vid.py OUT.vid --mp3 check.mp3` (from the reference
  files) on every file you produce while developing. It reads the file the
  way the player does, independently of any converter, and fails on bad
  geometry, index-0 pixels, non-zero padding, oversized slices, an
  `audio_total` mismatch, or RLE that does not decode to exactly one frame.
- `ffprobe check.mp3`: the reassembled audio's duration must equal
  `frame_count * ticks_per_frame / 60` to within one MP3 frame (~24 ms).
  This catches every sync bug in §1 before the card goes into the F256.
- Byte-compare against `convert.py` on a short clip with the same options.
  Quantisation may differ, but the header, block sizes and slice lengths
  should match exactly.
- Copy the file to the card **root** from the PC, preferably onto a freshly
  formatted card so it is contiguous ("ONE MULTI-BLOCK READ" on the start
  screen). Fragmented files read slower and can run late.

## 8. When unsure

The player is the spec. If this file and `convert.py` disagree, `convert.py`
and `check_vid.py` reflect what the player accepts. Don't guess a field.
Ask the user to check with the F256 developer.
