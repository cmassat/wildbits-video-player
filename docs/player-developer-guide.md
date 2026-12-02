# Video player developer guide

Checked against the source at Core2Test commit `f28748c` (branch `video-player`),
2026-12-02. It covers the current implementation, experimental formats
included, and does not propose changes. Where an older comment or README
entry disagrees, the code and the latest recorded hardware results win.

Paths are relative to the repository root. References to `tests/e2e/...`
and `src/apps/sdcard` name programs in the Core2Test sandbox the player came
from; they are not in this repository.

## Contents

1. Architecture
2. Source map
3. Memory map
4. Framebuffers: there is no separate video RAM
5. Startup and file selection
6. File formats
7. SD streaming and direct destinations
8. Frame loading: what is written where, and what is copied
9. Presentation: the flip is a pointer swap
10. Read-ahead
11. Timing and late-frame policy
12. RLE and delta decoding
13. Audio
14. Interrupt and register contracts
15. Completion, stop and errors
16. Diagnostics
17. Build, conversion and checks
18. Known gaps

## 1. Architecture

The player is a native-mode 65816 assembly program for the F256 Core2x
(F256K2 / Jr2). It owns the machine from `start` onward: no MicroKernel
calls. It reads a custom, sector-aligned `.vid` file from FAT32, loads each
picture into a hidden display buffer, and shows it on a scheduled 60 Hz
screen refresh. MP3 audio travels in the same frame blocks and is decoded by
the VS1053b.

The PC converter (`convert.py`) does the expensive image processing and
compression. The machine receives ready-to-display fonts, palettes, glyphs
or indexed pixels; it never decodes a desktop video format.

```text
Source video
    |
    v
convert.py -> .vid on SD card
                  |
                  v
             FAT32 stream
                  |
             SD SPI reader
                  |
          +-------+----------+----------------+
          |                  |                |
       MP3 slices      palette/font/      packed pixels
          |             raw pixels            |
       audio ring       hidden buffer     RLE decoder
          |                  ^                |
          |                  +----------------+
          v                  |
     SOF interrupt: paced audio + scheduled display flip
          |                  |
       VS1053b             VICKY
```

## 2. Source map

| File | Responsibility |
|---|---|
| `main.asm` | Startup, menu, autoplay, header validation, frame loading, read-ahead, presentation, audio ring, reports |
| `rle_decode.asm` | `decode_to`: bounded RLE128 decoder for 320x176, including delta skip mode |
| `rle_row2.asm` | `decode_row2`: the same packets for 320x88, writing each stored row to two bitmap rows |
| `keyboard.asm` | Core2x optical keyboard FIFO input |
| `lib/fat/fat32.asm` | FAT32 directory, file streams, contiguity check, `fat.into` dispatch |
| `lib/fat/sdcard.asm` | SD init, SPI, CMD17/CMD18/CMD12, the specialised sector readers |
| `lib/irq.asm` | Shared interrupt setup and the normal SOF handler |
| `lib/audio/vs1053b.asm` | Codec init, FIFO registers, stop handling |
| `convert.py` | PC conversion: audio slicing, frame encoding, rate control, file writing |
| `rle128.py` | Host codec and the per-frame read/decode cost model |
| `check_vid.py` | Independent file validator and preview reconstruction |
| `skills/f256-vid-converter/` | Spec-level notes for writing a `.vid` converter in another language |

## 3. Memory map

Buffer addresses are fixed constants in `main.asm` and
`lib/fat/sdcard.asm`. The code and variable ranges come from the current
`build/video.map` and move with every build. Never hardcode those; take
them from the map or listing.

### Bank 0: program

| Address | Size | Contents |
|---|---:|---|
| `$0000E0`–`$0000FF` | 32 B | Direct page: long pointers for indirect addressing (`rle_out2` fills it to `$FF`) |
| up to `$001FFF` | | Stack, top `$1FFF`, grows down |
| `$002000`–`$0074B3` | 21,684 B | Code (current build) |
| `$008000`–`$008679` | 1,658 B | Variables (current build) |
| `$00832B` | 512 B | `sd.sector`, the driver's one sector buffer (current build) |

### Banks 1–8: player buffers

| Address | Size | Contents | Written by | Read by |
|---|---:|---|---|---|
| `$014000`–`$015FFF` | 8 KiB | Audio ring | Main loop, per audio sector (MVN) | SOF interrupt, to the VS1053b |
| `$016000`–`$0163FF` | 1 KiB | Palette stage, buffer 0 | SD stream, direct | SOF interrupt at the flip |
| `$016400`–`$0167FF` | 1 KiB | Palette stage, buffer 1 | SD stream, direct | SOF interrupt at the flip |
| `$020000`–`$02FFFF` | 64 KiB | Root-directory records (1,024 × 64 B) | Startup | Menu, `play_file` |
| `$040000`–`$052BFF` | 76,800 B | `BMBUF0`: bitmap framebuffer 0, 320×240 8 bpp | SD stream or decoder | VICKY |
| `$060000`–`$072BFF` | 76,800 B | `BMBUF1`: bitmap framebuffer 1 | SD stream or decoder | VICKY |
| `$080000`–`$08FFFF` | ≤ 56,320 B used | `PACKED_BUF`: one frame's packed pixels | SD stream, direct | RLE decoder |

### Text-mode buffers (F256TXV4/V5)

| Address | Contents |
|---|---|
| `$100000`, `$102800` | Text planes 0 and 1 |
| `$105000`, `$107800` | Colour planes 0 and 1 |

### VICKY I/O (MOVE_IO set: page-0 I/O appears at `$F0xxxx`)

| Address | Contents |
|---|---|
| `$F01000`–`$F01001` | Master control |
| `$F01100` | Bitmap 0: `+0` enable/CLUT, `+1..+3` 24-bit framebuffer address |
| `$F03000`–`$F033FF` | CLUT 0: 256 × (B, G, R, pad) |
| `$F08000`, `$F08800` | Memory-text foreground / background LUT 0 |
| `$F0A000` onward | Font banks, 2 KiB each |

The assembler enforces the layout. `main.asm` stops with `.error` if
`PACKED_BUF` doesn't start a bank clear of the framebuffers, if a whole
packed frame wouldn't fit in one bank, if the palette stage overlaps the
audio ring, or if a decoded frame would cross more than one bank boundary.
`read_block_packed` additionally requires `PACKED_BUF` in bank `$08`.

## 4. Framebuffers: there is no separate video RAM

On the Core2x, VICKY scans its bitmap straight out of system SRAM. A
framebuffer is any 76,800-byte block of ordinary RAM that bitmap 0's
address register points at. So:

- writing a pixel into `BMBUF0` or `BMBUF1` *is* writing video memory;
- there is no "build in RAM, then copy to VRAM" step anywhere;
- switching the visible buffer is three register writes (section 9).

All bitmap modes show a 320×240 bitmap that VICKY doubles to 640×480. The
picture is 320×176 stored rows, placed at row 32 (`BM_TOP`), giving a
640×352 box on screen, the same as text mode. The picture starts at offset
`$2800` in its framebuffer's bank and ends 1,024 bytes into the next bank.
Rows 0–31 and 208–239 are letterbox: index 0, which is transparent, so the
black background colour shows through. Both framebuffers are cleared to
index 0 once at setup. After that only picture rows are written.

Text modes use the same idea with text and colour planes: two complete sets,
each with its own font banks and its own half of LUT 0.

## 5. Startup and file selection

`start` enters native mode, sets the stack and direct page, enables the I/O
mapping, installs interrupts, and initialises the terminal, keyboard and
joystick. It initialises the SD card and mounts FAT32. A mount failure
prints `NO CARD` and halts in `fail`.

`scan_files` loads root-directory records into `DIR_BUF` (up to 1,024
records of 64 bytes) and keeps up to 200 `.vid` entries. Matching is case
insensitive. Directories, volume labels and names starting with `.` are
skipped. The listing is captured once at startup, not refreshed after each
playback.

**Menu build** (`./build.sh`): W/S or the joystick moves, Return or fire
plays. **Autoplay build** (`./build.sh play NAME.vid`, which assembles with
`-D AUTOPLAY="NAME.vid"` into `NAME.pgz`): there's no menu. `find_autoplay`
matches the long name ignoring case, plays it, and plays it again on Return
or fire. If the file is missing it says so. With `AUTOPLAY` unset the menu
build is unchanged.

`play_file` opens the chosen record by its first cluster and size, with no
second directory walk. It then reads and validates the header, tries
contiguous streaming, computes the audio quota, initialises the codec, sets
up the display and calls `play`.

## 6. File formats

Every file starts with a 512-byte header. Frame blocks follow on sector
boundaries. Multi-byte integers are little endian.

### Common header

| Offset | Bytes | Meaning |
|---:|---:|---|
| 0 | 8 | Magic: `F256TXV4`, `F256TXV5`, `F256BMV1`, `F256BMV2`, `F256BMV3` |
| 8 | 1 | FPS; nonzero |
| 9 | 1 | Text columns, or bitmap width ÷ 2 (160 means 320) |
| 10 | 1 | Text rows, or stored bitmap height (88 or 176) |
| 11 | 1 | Text top row (8), or bitmap top row (32) |
| 12 | 4 | Frame count, nonzero, 32 bits |
| 16 | 1 | Frame-block sectors; for BMV2/V3, the size of a *raw* frame (115 at 320x176, 60 at 320x88) |
| 17 | 2 | Audio bitrate, kbps (converter metadata) |
| 19 | 4 | Audio sample rate (converter metadata) |
| 23 | 4 | Total MP3 bytes, 32 bits |
| 27 | 1 | 60 Hz ticks per frame; 0 means `60 / fps` |
| 28 | 4 | Total frame-block sectors, BMV2/V3 (written by the converter, not used by the player) |

`read_header` checks the magic, the geometry and block size for that
format, a nonzero frame count, and that `frames × ticks_per_frame` fits in
32 bits. When offset 27 is zero, FPS must divide 60 exactly. Before
2026-11-25 the frame count and tick total were 16 bits and the audio total
was 24. Length is now limited only by FAT32's 4 GB file size.

### Text: F256TXV4 and F256TXV5

80×44 cells from row 8 of an 80×60 text screen. Each cell is 8×8 pixels,
giving a 640×352 picture.

| Section | TXV4 sectors | TXV5 sectors |
|---|---|---|
| Audio | 0–2 | 0–2 |
| Font | 3–6: 256 glyphs | 3–10: 512 glyphs |
| Palette | 7 | 11 |
| Glyph data | 8–14: one byte per cell | 12–25: glyph + attribute per cell |
| Colour data | 15–28 | 26–39 |
| Total | 29 | 40 |

Colour data is background/foreground index pairs. Each picture uses one
half of LUT 0 (127 usable colours): buffer 0 uses entries 1–127, buffer 1
uses 129–255, and 0 and 128 are reserved. TXV4 presets attributes so each
buffer selects its own font bank and streams glyph bytes into every other
text-plane byte. TXV5 streams whole glyph/attribute pairs and uses two font
banks per buffer.

### Uncompressed bitmap: F256BMV1

| Stored picture | Expansion on load | Block sectors |
|---|---|---:|
| 160×88 | Pixels doubled both ways (`fat.into = 3`) | 35 |
| 320×88 | Rows doubled (`fat.into = 4`) | 60 |
| 320×176 | None (`fat.into = 1`) | 115 |

Sectors 0–2 carry audio (2-byte length, then up to 1,534 MP3 bytes from
offset 2), 3–4 carry a 1 KiB palette, and the rest carry pixels. At
160-wide, each pixel sector holds three 160-byte rows plus 32 padding
bytes. Wider layouts run rows continuously across sector boundaries.

### Compressed bitmap: F256BMV2 and F256BMV3

320×176 or 320×88 (header +10). Every block keeps three audio sectors and
two palette sectors. The pixel payload varies in length, so sector 0 opens
with a frame header:

| Block offset | Bytes | Meaning |
|---:|---:|---|
| 0 | 2 | Audio slice length, ≤ 1,530 |
| 2 | 1 | Encoding |
| 3 | 1 | Sectors in this block |
| 4 | 2 | Pixel payload bytes |
| 6 | | MP3 slice, continuing through sectors 1–2 |

`frame_header` accepts:

| Enc. | Formats | Contract |
|---:|---|---|
| 0 RAW | V2, V3 | Exactly a raw frame: 56,320 B / 115 sectors (320×176) or 28,160 B / 60 sectors (320×88) |
| 1 RLE | V2, V3 | 1 to raw-size packed bytes; `5 + ceil(bytes / 512)` sectors |
| 2 DELTA | V3 | As RLE; both buffers must already hold a picture |
| 3 HOLD | V3 | 0 pixel bytes, 5 sectors, after at least one picture; no flip |

Nothing is read on the strength of a frame header that disagrees with
itself. A bad one stops playback with `MALFORMED FRAME HEADER OR RLE DATA`.

## 7. SD streaming and direct destinations

After the header, `fat.stream_fast` checks whether the rest of the file is
contiguous. If it is, it starts one CMD18 multi-block read for the whole
file. Nothing else may touch the card until the stream ends, and nothing
does. Otherwise the player falls back to the FAT-chain path with one
command per sector. A failed contiguity check is reported separately from a
merely fragmented file. The report's first SD line says which path ran.

`fat.stream_next` delivers the next sector; `fat.into` picks where it goes:

| `fat.into` | Destination | Fast-path reader |
|---:|---|---|
| 0 | `sd.sector` | `sd.read_block` |
| 1 | Consecutive bytes at 24-bit `sd.dest` | `sd.read_block_to` |
| 2 | Every other byte at `sd.dest` | `sd.read_block_to2` |
| 3 | Pixels doubled horizontally and vertically | `sd.read_block_dbl` |
| 4 | Rows doubled | `sd.read_block_row2` |
| 5 (`INTO_PACKED`) | Consecutive bytes in bank `$08`, sector-aligned | `sd.read_block_packed` |

`read_block_packed` patches the page byte of its unrolled long stores before
it starts, so it must run from writable bank-0 code with DBR 0. If its
destination isn't sector-aligned in bank `$08` it falls back to
`read_block_to`.

On the fragmented path each sector lands in `sd.sector` first, and
`copy_into` then honours the same routing, which adds a copy the fast path
avoids.

The hot loops poll BUSY, read the byte, start the next transfer, then store
the byte, so the store overlaps the wire. Several switch DBR to `$F0` for
shorter SPI accesses. Interrupts stay enabled. On the current 12.5 MHz SPI
core a byte takes 17 cycles, and each loop pads its first BUSY check to
land at exactly 17 cycles (measured 2026-11-24: FRAME LOAD on `tig3_6.vid`
fell from 8.58 to 8.10 ticks). Every reader stores all 512 bytes, padding
included, so the converter's padding rules matter.

At end of file, `multi_stop` sends CMD12 and waits up to 65,280 bytes for
R1. `sd.stop_why`, `sd.stop_r1`, `fat.sn_fail` and `sd.stop_wait` record how
it went, for the report.

## 8. Frame loading: what is written where, and what is copied

`load_frame` dispatches to text or bitmap. Every byte from the card is
written **once**, by the SD byte loop, straight to where it's used. There
are only three copies, listed below.

| Data | Path | Copy | Why |
|---|---|---|---|
| Raw pixels | SD → hidden framebuffer | None; doubled inside the SD loop when the format needs it | Nothing to gain by staging |
| RLE / delta pixels | SD → `PACKED_BUF` → decoder → hidden framebuffer | Packed bytes stored once, then decoded | Lets the SD read happen before the flip (section 10) |
| Bitmap palette | SD → `PAL_STAGE[buf]` → CLUT 0 | 1 KiB MVN in the flip interrupt (~7,200 cycles) | VICKY reads the CLUT live |
| Text palette | SD → `sd.sector` → both LUT 0s | One sector | The LUTs are write-only (read-back failed on hardware) |
| Audio | SD → `sd.sector` → ring → VS1053b | MVN per audio sector, ≤ 1,530 B a frame | The codec needs a steady rate, not frame-sized bursts |

**Text frames.** `aim` sets the destination before each sector and `after`
does any remaining work. Fonts, glyphs and colours stream straight to their
final places.

**Bitmap frames** (`stage_bitmap_frame`, then `load_bitmap_frame`) load in
three phases:

1. Audio sectors into `sd.sector`, then `put_audio` into the ring. For
   BMV2/V3, sector 0's frame header is checked first.
2. Palette sectors into the stage slot belonging to the hidden buffer.
3. Pixels. Raw frames stream into the hidden framebuffer. Packed frames
   stream into `PACKED_BUF`; after that, `decode_to` (320×176) or
   `decode_row2` (320×88) writes the hidden framebuffer. HOLD frames have
   no pixels.

Steps 1, 2 and the packed read of step 3 never touch a framebuffer, which
is what allows them to run ahead (section 10).

**Why the palette can't go straight to CLUT 0.** There's one 256-entry CLUT,
and VICKY reads it live while scanning (measured 2026-11-19). Writing frame
*i+1*'s colours while frame *i* is on screen recolours frame *i* mid-scan.
So the palette waits in its stage slot until the flip.

**Why packed pixels are staged rather than decoded off the wire.** The
decode target is the buffer that's on screen until the pending flip
happens. Staging lets the SD read run during that wait. Decoding straight
from the stream would save one store per packed byte, but every SD read
would then wait until after the flip, in series with the decode. The
decoder would also need to suspend and resume packets that span sector
boundaries. On the 12.5 MHz core the store is nearly free because the CPU
is waiting on SPI anyway. That trade hasn't been measured; `rle_bench.pgz`
is the harness for it.

## 9. Presentation: the flip is a pointer swap

```text
            on screen                 hidden (being filled)
          +-----------+              +-----------+
VICKY --> |  BMBUF0   |              |  BMBUF1   | <-- SD stream / decoder
          | $040000   |              | $060000   |
          +-----------+              +-----------+
                  \                       /
                   \___ flip at vblank __/      (3 register writes)
                        roles swap
```

1. Setup shows blank buffer 1; frame 0 loads into buffer 0. `back` names
   the hidden buffer and `buf` captures it for the current load.
2. When a picture is ready, the main loop writes `flip_buf` and `flip_at`
   (the due tick), then sets `flip_pending` **last**, so the interrupt never
   sees a half-written request. It then toggles `back`.
3. The SOF interrupt `vsync_irq` checks `flip_pending` every tick. On or
   after `flip_at` it calls `flip_bm`:

   ```asm
   set_bm_addr                 ; X = buffer 0 or 1
       lda bm_table + 0,x      ; address low
       sta @l BM0_CTRL + 1
       lda bm_table + 2,x      ; address high
       sta @l BM0_CTRL + 2
       lda bm_table + 4,x      ; bank
       sta @l BM0_CTRL + 3
   ```

   It then MVNs that buffer's staged palette into CLUT 0 in the same vblank,
   and clears `flip_pending`. A flip after its due tick counts as late.
4. Before writing pixels for the next frame, the main loop waits in
   `_wait_flip` for `flip_pending` to clear. Until then, the next target is
   still on screen.

Text mode is the same, except the flip rewrites the text and colour plane
bases from `base_table` and copies nothing.

`back` toggles once per *presented* picture. Dropped and HOLD frames don't
toggle it, so buffer ownership follows what was shown, not file-frame
parity. Delta frames depend on that: the hidden buffer always holds the
picture shown two flips earlier, which is what the converter coded the
delta against.

## 10. Read-ahead

For F256BMV3, while a flip is pending, the main loop calls
`prefetch_bitmap_frame` before waiting. If the ring has room for a full
slice, it runs `stage_bitmap_frame` for the next frame: audio, palette
(into the slot the pending flip isn't using), and packed pixels into
`PACKED_BUF`, which the previous decode has finished with. Raw pixels still
wait for the flip.

```text
time -->      flip i-1 due                     flip i due
                  |                                |
main loop: [decode i into hidden][read i+1 packed  ][decode i+1] ...
                                  (prefetch, while  ^
                                   flip i pending)  waits for flip i
```

`bitmap_staged` hands the result to the next `load_bitmap_frame`: 0 not
attempted, 1 failed, 2 ready. The report counts staged frames as `FRAMES
STAGED BEFORE BUFFER WAIT`. On Bad Apple at 15 fps, 3,480 of 3,481 frames
were staged ahead, and that absorbed the 10 late frames the converter's
per-frame model (which leaves read-ahead out) predicted.

## 11. Timing and late-frame policy

The clock is the 60 Hz SOF interrupt:

```text
due = t0 + frame_index * ticks_per_frame
```

10 fps is 6 ticks, 15 fps is 4, 7.5 fps is 8, and 6 fps is 10. `t0` is set
to the next tick once frame 0 has loaded, and audio is armed for that tick,
so startup isn't charged to frame 0. Pacing compares tick values by signed
16-bit difference, which survives wraparound. `ticks`, `t0` and `frame` are
32 bits for the report and for every "is this frame 0" test.

**BMV2 dropping.** A packed frame whose pixels finished arriving at or after
its due tick is skipped rather than decoded. Its audio and sectors have
already been consumed, so the stream stays in step. Frame 0 is never
dropped, and at most three in a row (`MAX_DROP_RUN`) are, so the picture
keeps moving. Raw frames are never dropped.

**BMV3 never drops.** A delta builds on the hidden buffer's picture, so
skipping one would corrupt every delta after it. Instead, the converter
inserts HOLD frames where its model predicts the player would run late.

None of this guarantees deadlines: a decode that starts on time can still
finish late, and a slow read delays later audio.

## 12. RLE and delta decoding

RLE128: control bytes 0–127 copy the next `control + 1` literal bytes;
128–255 repeat the next byte `(control & 127) + 1` times.

**`decode_to`** (320×176) must consume the packed input exactly and produce
exactly 56,320 pixels. Running out of input, leftover input and output
overrun are all rejected. Literals use interruptible MVN. Runs of 16 or
more use a 16-bit fill. Output crosses one bank boundary (section 4); the
decoder splits packets there and patches its MVN destination-bank operand,
so it runs from writable RAM.

**`decode_row2`** (320×88) cuts every packet at the end of a stored row and
writes each row to two bitmap rows: literals as two MVNs, runs as two
stores per byte (16-bit for runs of 16 or more), skips by advancing. It
writes through two long pointers, `rle_out` and `rle_out2` (`$FD`–`$FF`),
which carry across the bank boundary by themselves. Only a literal that
crosses it (stored row 86, columns 256–319) is copied a byte at a time.

**Delta mode** (BMV3) reserves token 0 for a skip followed by a nonzero
16-bit count. Skipped pixels keep what the hidden buffer already holds. A
one-byte literal in skip mode is sent as a repeat packet. The converter
tracks both buffers and the palette history, uses scene palettes, and
fills each buffer with a full picture before relying on deltas.

## 13. Audio

`put_audio` reads the slice length and checks there's room for the whole
slice. If there isn't, it counts a ring overflow and discards the slice.
The ring keeps one byte empty to tell full from empty. Each audio sector is
MVN'd into the ring, split at the wrap. `ring_w` is published with one
16-bit store after that sector's copy, so the interrupt never consumes a
partly copied sector.

`audio_quota` computes an 8.16 fixed-point byte quota with `udiv48` (8.8
before 2026-11-25):

```text
quota = total_audio_bytes / (frames * ticks_per_frame)
```

At every SOF, `feed_audio` sends the integer quota plus the fractional
carry and any shortfall still owed, split at the wrap, then publishes
`ring_r`. If the ring runs short it sends what it has, counts an underrun
(before EOF), and carries up to 600 owed bytes forward.

Pacing is by the timeline, not by FIFO space. The FPGA's 2 KB FIFO drains
faster than the codec decodes, so "the FIFO has room" says nothing about
demand: four attempts to pace from it all raced ahead
(`docs/vs1053.md`). The converter cuts one MP3 stream into
timeline-proportional byte slices, which need not align with MP3 frames.

## 14. Interrupt and register contracts

`vsync_irq` saves A/X/Y at 16-bit width first, so the hidden B byte
survives code that was interrupted with 8-bit A. It saves DBR and the
direct page, sets its own, acknowledges SOF, increments `ticks`, handles
any due flip, feeds audio, and restores. This is required because it can
interrupt an MVN, a 16-bit fill, or an SD loop running with DBR = `$F0`.

The width macros (`#all8`, `#all16`, …) also declare widths to the
assembler. When editing mixed-width code, check both the runtime width and
the emitted operand width. Several mode flags are bytes next to other
fields, so a 16-bit load picks up a neighbour.

## 15. Completion, stop and errors

After the last block the player marks audio EOF, waits for the last flip,
records elapsed time, lets the ring empty, gives the codec half a second,
and switches audio off. Elapsed time runs from frame 0's due tick to the
last presentation.

Return or Backspace (fire or button 2) stops playback. The keys are checked
between frame loads, so a long load delays the stop. The stop path disarms
audio, ends the CMD18 stream, and lets an already-queued flip finish.

A failed read or premature EOF reports `FRAME READ ERROR OR TRUNCATED FILE`,
followed by `SD FAIL AT` (`fat.sn_fail`: 1 a CMD18 block, 2 the final
CMD12), `CMD12 WHY` (`sd.stop_why`: 1 no R1, 2 R1 nonzero, 3 busy timeout),
`R1`, and `FAT STATUS`. A bad frame header or decode reports `MALFORMED
FRAME HEADER OR RLE DATA`. `play_file` always cleans up the same way: disarm
audio, reset `fat.into`, stop the stream and codec, restore the shared SOF
handler and text display, show the report, and return to the menu on a
key.

## 16. Diagnostics

| Report line | Meaning |
|---|---|
| `SD: ONE MULTI-BLOCK READ` / `A COMMAND PER SECTOR` | Contiguous CMD18 stream, or fragmented file |
| `SD STOP: R1 AFTER n BYTES, MOST m` | How long the end-of-file CMD12 took to answer |
| `PLAYED n OF m` | File frames processed; drops and holds are shown separately |
| `LATE FRAMES` | Flips that happened after their due tick |
| `MIN SLACK` | Smallest margin between a picture being ready and its due tick |
| `ELAPSED n TICKS (EXPECTED m)` | Wall time against the file's duration |
| `FRAME LOAD AVG / MAX` | CPU busy time per frame period: budget minus measured idle. Printed only when no frame was late |
| `ACTUAL FRAME INTERVAL AVG` | Replaces FRAME LOAD when frames were late |
| `RLE FRAMES DECODED / DROPPED / HOLDS` | Packed pictures decoded, and skipped intervals by policy |
| `FRAMES STAGED BEFORE BUFFER WAIT` | Frames read ahead (section 10) |
| `PACKED MISSES: READ / DECODE / ALREADY LATE` | For late packed frames, which phase crossed the due tick |
| `WORST PACKED MISS` | That frame's number, read ticks and decode ticks |
| `AUDIO UNDERRUN TICKS / RING OVERFLOWS` | Pre-EOF ticks short of the quota; slices discarded |
| `AUDIO COPIED / SENT`, `AUDIO QUOTA` | Producer and consumer byte totals; the 8.16 quota and slice range |

FRAME LOAD comes from the idle loop in `_wait_flip`: 19 cycles a pass, 209,874
CPU cycles per tick (measured by Core2Test's `tests/e2e/cpu_speed`). Interrupt
time counts as busy. With read-ahead, AVG is still CPU work per frame period,
but MAX is the busiest *period* (one frame's finish plus the next one's
staging), not one frame. A MAX at the budget (5.99 of 6) means that period
had no idle time left, not that a frame was late. Compare AVG against the
converter's estimate, and use MIN SLACK to see how close a frame came to
being late.

### Latest hardware results (12.5 MHz SD core)

| Clip | Format | Result |
|---|---|---|
| Bad Apple, whole, 10 fps | BMV3 320×176 (`ba3.vid`) | 2,321/2,321, 0 holds, 0 late, 0 underruns; load avg 2.86 of 6 |
| Bad Apple, whole, 10 fps | BMV3 320×88 (`ba88.vid`, 12.3 MB) | 2,321/2,321, 0 holds, 0 late; load avg 2.36 of 6 |
| Bad Apple, whole, 15 fps | BMV3 320×88 (`ba88_15.vid`) | 3,481/3,481, 0 holds, 0 late, 0 underruns, min slack 1; load avg 2.28 of 4 |
| Bad Apple, whole, 15 fps | BMV3 320×88, `--tol 8 --read-ahead` | Same, load avg 1.66 of 4 |
| Tigger, 6 fps | BMV3 320×176, tolerance 16 (`tig3_6.vid`) | 0 late, 0 underruns; load avg 8.10 of 10 after the 17-cycle padding |

These are recorded runs of specific clips and builds, not guarantees for
other media. A file longer than the old 18.2-minute cap has not yet been
played on hardware.

A test SD core with 25 MHz SPI (5-cycle bytes) is being evaluated on branch
`sd-25mhz-core`; it is not in this branch. On that core the SD loops are
CPU-bound, the 17-cycle padding is unnecessary, and `tig3_6.vid` measured
avg 5.98 ticks instead of 8.10.

## 17. Build, conversion and checks

```sh
cd build
./build.sh                    # video.pgz, with .map and .lst
./build.sh play NAME.vid      # NAME.pgz, menu-less autoplay player
./deploy.sh /dev/ttyUSB2      # run from RAM over the debug port

cd ..
python3 convert.py INPUT.mp4 --mode bitmap --size 320x176 --delta --fps 10 --out OUTPUT.vid
python3 convert.py INPUT.mp4 --mode bitmap --size 320x88  --delta --fps 15 --out OUTPUT.vid
python3 check_vid.py OUTPUT.vid
```

Assembly needs `64tass`. Conversion needs Python 3 with Pillow and numpy,
and ffmpeg with libmp3lame. `.vid` files are far over FoenixMgr's copy
limit, so copy them to the SD-card root by hand.

Host-side checks run the real assembled code on the 65816 emulator from
the sibling `smw` project (`--cpu-dir` selects it):

| Check | Cases | Covers |
|---|---:|---|
| `check_sd_driver.py` | 1,345 | SD readers, streaming, audio ring and quota, header limits, CMD12 failure |
| `check_rle.py` | 652 | `decode_to`, delta skips, malformed input, interrupts |
| `check_player_rle.py` | 55 | BMV2/V3 320×176 loading and play loop |
| `check_player_wide.py` | 61 | 320×88: `decode_row2`, bank crossing, V3 play loop |
| `check_player_long.py` | 219 | 32-bit counts, `udiv48`, frame 65,536 and tick wrap |
| `check_spi_profile.py` | | SPI wait profiling build |

These check bytes, state transitions, malformed input and interrupt
behaviour. Throughput and playback timing only come from hardware runs.

When changing a read loop, also read `sd-read-optimization-plan.md`. On
every exit path, keep buffer ownership, the publication order of ring and
flip state, palette consistency, SD protocol sequencing and cleanup intact.

## 18. Known gaps

- The bad-header message still reads `NEEDS F256TXV4/V5 OR F256BMV1/V2`,
  although F256BMV3 is accepted.
- The `decode_row2` cost constants in `rle128.py` are nominal cycle counts
  from the code. They predict hardware AVG to within about 10% (ratios
  0.90–0.94) but haven't been refitted.
- Staging packed pixels versus decoding them off the wire (section 8) is
  unmeasured on either SD core.
- Memory-text LUT 1 is unused: its address is unknown (not `$F08400` or
  `$F08C00`), which is why the text buffers split LUT 0 between them.
