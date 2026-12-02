#!/usr/bin/env python3
"""Convert a video clip into a video file for the F256K2.

    python3 convert.py myclip.mp4                  -> myclip.vid (text mode)
    python3 convert.py myclip.mp4 --mode bitmap    -> myclip.vid (bitmap mode)
    python3 convert.py myclip.mp4 --out NAME.vid --seconds 30 --preview see.mp4

FORMATS, told apart by the header's magic; the player reads them all.
  text    F256TXV4, the default: memory text, described below, 15 fps.
  bitmap  F256BMV1: 255 colours a frame in a 320 x 240 bitmap, at one of
          three sizes (--size): 160x88, each pixel doubled 2x2 by the player,
          10 fps; or 320x88, only the rows doubled, 7.5 fps by default
          (use --fps 10 with the optimized player); or experimental 320x176,
          written directly without row doubling, default 7.5 fps. See BITMAP
          FORMAT at the end.
  --rle   F256BMV2: 320x176 or 320x88, experimental. Each frame is stored
          raw or RLE128-packed, whichever is estimated to load faster. See
          COMPRESSED BITMAP FORMAT at the end.
  --delta F256BMV3: --rle plus delta and hold frames, the same two sizes.

The audio bitrate defaults to the highest standard MP3 rate, up to 128 kbps,
whose slice fits a frame's 1,534-byte audio slot at the chosen frame rate.

Needs Python 3 with numpy and Pillow (pip install numpy pillow) and ffmpeg on
the PATH. Any format ffmpeg reads will do. Copy the .vid to the SD card's
root and play it with video.pgz, which lists every .vid on the card.

Every frame becomes Core2x memory text, as src/apps/textpic does for a still:
a 127-colour palette, a 256-glyph font designed from that frame, and one glyph
plus a foreground/background pair per 8x8 cell. The picture is letterboxed to
80 x 44 cells (640 x 352) in the middle of the 80 x 60 text screen.

The audio is re-encoded as constant-bitrate MP3 and sliced into the frames, so
the player streams ONE file: the FAT driver has one sector buffer and one open
stream.

FILE FORMAT. Sector 0 is a header; then one 29-sector block per video frame.
Every section starts on a sector boundary, so the player routes each sector
by its number within the block alone, and streams most of them straight to
their destination (src/apps/video/main.asm).

    header (sector 0)
      +0   "F256TXV4"           magic (V1 used LUT 1, V2 put audio last,
                                V3 had 32-sector blocks and 45 rows)
      +8   fps                  1 byte
      +9   cols, rows, top row  1 byte each (80, 44, 8)
      +12  frame count          4 bytes LE
      +16  sectors per frame    1 byte (29)
      +17  audio kbps           2 bytes LE
      +19  audio sample rate    4 bytes LE
      +23  audio bytes total    4 bytes LE

    frame block, sectors:
      0-2    audio      2-byte LE length, then that many MP3 bytes (<= 1,534)
      3-6    font       256 glyphs x 8 bytes, bit 7 = leftmost pixel
      7      palette    128 x B,G,R,pad: this frame's half of LUT 0 --
                        entries 0-127 for even frames, 128-255 for odd
      8-14   glyphs     cols*rows bytes (3,520), then ZERO padding
      15-28  colours    cols*rows x (BG index, FG index) (7,040), then ZERO
                        padding

The player stores the glyph and colour sectors whole, so the padding lands in
the letterbox's bottom bar, where zero (glyph 0, colour 0) is what is already
there. It must stay zero.

44 ROWS, NOT 45. A 640-wide picture of a 1.8:1 clip is 355.6 pixels tall,
44.4 rows; 44 fits it better than 45 did, and with 3,520 cells the glyphs fit
seven sectors and the colours fourteen. A clip within 3% of the box's aspect
is cropped to fill it (here 3.6 pixels of height); anything further off is
letterboxed with black instead.

AUDIO COMES FIRST so it reaches the player at the very start of a frame's
load, about 4 ticks before it is needed. A card stall later in the load then
delays only the picture, never the sound.

THE PALETTE IS SPLIT, NOT DOUBLE-BUFFERED BY LUT. Even frames use colour
indices 1-127 and odd frames 129-255, all in FG/BG LUT 0. The player writes
each frame's half while the other half is on screen. V1 instead gave odd
frames LUT 1 via attribute bits 2-3, and odd frames came out BLACK: measured
2026-11-19 by tests/e2e/memtext_probe, the select bits do switch away from
LUT 0, but LUT 1 is not at $F08400/$F08C00 and its real address is unknown.
127 colours instead of 255 cost 0.23 dB on this clip.

Index 0 is never used: in memory-text overlay mode a cell whose background
index is 0 is transparent (smw docs/03-hardware.md 3q). Index 128 is left
unused too, so both halves are 127 colours.

Glyph bytes carry no font bank. The player fills each text buffer's attribute
bytes once -- font bank 0 for one buffer, bank 1 for the other -- and
alternates, so a frame's font loads into the bank the screen is not showing.
That needs the four font banks measured by textpic 1024.

BITMAP FORMAT (F256BMV1). The same header layout, with these meanings:

      +0   "F256BMV1"           magic
      +9   width / 2            80 (160 wide) or 160 (320 wide)
      +10  height, top          88 or 176, 32 (top is a 320x240 bitmap row)
      +16  sectors per frame    35 (160x88), 60 (320x88), 115 (320x176)
      +27  ticks per frame      60 Hz ticks, so 7.5 fps is 8; +8 is then
                                only the rounded fps, for display
      (frame count and audio fields as above)

    frame block, sectors:
      0-2    audio      as in F256TXV4
      3-4    palette    256 x B,G,R,pad, the frame's whole CLUT 0; entry 0
                        black and never used (bitmap index 0 is transparent)
      160 wide:
      5-34   pixels     three 160-byte rows per sector, then 32 ZERO bytes;
                        the last sector holds row 87 and two ZERO rows
      320 wide:
      5-59   pixels     88 rows of 320 bytes, back to back: rows run on
                        across sectors and exactly fill 55

The text format now also carries +27 (4 at 15 fps); the player uses it
whenever it is non-zero.

The player writes every pixel four times as the sector arrives, so the
padding rows land in the bottom bar as index 0. They must stay zero.
320x176 instead stores 110 complete pixel sectors with no pixel padding;
the updated player writes each pixel once. VICKY's x2 scaling alone displays
these as 640x352 with twice the vertical detail of 320x88. Older players
reject the 176-row header; use the matching updated video.pgz.

With the optimized player, 160x88 measured 4.19 ticks at 10 fps. 320x88
measured 5.44 average / 5.45 maximum ticks at 7.5 fps. Use --fps 10 to
try 320x88 with a 6-tick frame budget and 112 kbps audio; verify playback
on hardware. The wide default remains 7.5 fps (8 ticks) and 80 kbps.

COMPRESSED BITMAP FORMAT (F256BMV2, --rle). 320x176, or 320x88 (below). The
header is F256BMV1's, with magic "F256BMV2", +16 = 115 (the LARGEST block, a raw one),
and +28 the total sectors of all frame blocks, 4 bytes LE. Blocks vary in
length, so each says its own in sector 0, ahead of its audio:

    frame block, sectors:
      0-2    +0 audio length (2 bytes LE, <= 1,530)
             +2 pixel encoding: 0 raw, 1 RLE128
             +3 sectors in this block: 115 raw, 5 + ceil(packed / 512) RLE
             +4 pixel bytes (2 bytes LE): 56,320 raw, else the packed length
             +6 the MP3 bytes
      3-4    palette    as in F256BMV1
      5-     pixels     raw: 110 sectors, 320 x 176 back to back
                        RLE: the packed bytes, then ZERO to the sector's end

RLE128 (rle128.py): control 0-127 copies the next control+1 bytes; 128-255
repeats the next byte (control & 127) + 1 times. Packets never cross a
frame. The player reads the packed sectors into a buffer and decodes them
into the hidden framebuffer (rle_decode.asm). A packed frame that is
already due when its sectors are in is DROPPED -- not decoded, not shown --
so the player never falls more than about one frame behind, and the audio,
which rides in the same blocks, keeps arriving in time.

A frame whose raw read alone would miss the budget is always packed, so it
can be dropped cheaply. Otherwise raw or RLE is chosen per frame from an estimate of read + decode time fitted
to rle_bench.pgz's hardware measurements, rounded to err slow (rle128.py).
A smaller frame is not always a faster one: on busy footage the decode costs
more than the sectors it saves. Bad Apple packs to ~7% and decodes in ~3.5
ticks; Sintel mostly stays raw.

320x88 (--size 320x88 --rle or --delta, 2026-11-25): the same frame headers
and packets over a 28,160-byte picture, +9 = 160 and +10 = 88 as in
F256BMV1, +16 = 60, raw frames 60 sectors. The player writes every stored
row to two bitmap rows (rle_row2.asm). Half the sectors of 320x176 for the
same written bytes; the decode costs in rle128.py are estimates until
measured on hardware.

DELTA-CODED BITMAP FORMAT (F256BMV3, --delta, 2026-11-21). F256BMV2 with
magic "F256BMV3" and two more pixel encodings in the frame header's +2:

      2  DELTA  RLE128 in skip mode: control 0 is a SKIP, then a 16-bit LE
                count 1..65535 of pixels left as the buffer shows them (a
                one-byte literal goes as a one-byte repeat instead). Block
                sectors and +4 as for RLE.
      3  HOLD   no pixels: 5 sectors, +4 = 0. Only the audio counts. The
                player shows the same picture one frame longer, no flip.

BUFFERS SWAP ON EVERY FRAME SHOWN (not on holds), so a frame always loads
into the hidden buffer, which shows the picture shown two frames before.
A delta frame is relative to that picture, and must have the same palette
that picture was drawn with. Holds are the converter's dropped frames:
the player must NOT drop a frame itself, because the next delta into that
buffer would then build on the wrong picture.

The converter (bm3_scene): one 255-colour palette per scene, a scene
ending where the colour histogram jumps (a cut) or after 200 frames. Each
buffer's first frame in a scene is full (raw or RLE). Later frames are
deltas skipping pixels within --tol (RGB distance) of what is on screen,
tracked exactly as the player decodes, so error never builds up. Rate
control simulates the player's clock: a frame estimated over its budget,
less any lateness, tries larger tolerances; more than 3 ticks late, it
becomes a HOLD. (Interlacing -- skipping every other row -- also fitted
busy footage, and was dropped: it combs on anything that moves.)

HALF-RES PREVIEW (--halfres [WxH], experimental, writes no .vid). A candidate
replacement for memory text: 8 bpp pixels with a per-frame palette in a
320 x 240 bitmap that VICKY doubles to 640 x 480. 160x88 is doubled 2x2 by
the player; 320x88 only has its rows doubled, 160x176 only its columns. The picture covers the same 640 x 352
letterbox as the text frames, so the two previews line up. Only the preview
MP4 is written; there is no player for it yet. See todo/TODO.md, "Video
player".

4BPP PREVIEW (--4bpp, experimental, writes no .vid, 2026-12-01). 320x176 at
4 bits a pixel: 55 pixel sectors, the size of raw 320x88. Each 16-row band
(160 x 16 bytes = exactly 5 sectors) gets its own 16 colours, palette
entries 1+16b..16+16b, 176 in all, so a player could expand each byte to two
pixels through a per-band lookup table. Counted (not measured) at ~18 cycles
a pixel, that gains 6 -> 7.5 fps on the 12.5 MHz core and nothing on the
25 MHz core, whose 8bpp loop already stores a pixel in ~18. On 30 s of Tigger: 32.18 dB against
the source, vs 30.64 for 255-colour 320x88 and 39.89 for 320x176. No player
for it yet.
"""

import argparse
import math
import multiprocessing as mp
import os
import shutil
import struct
import subprocess
import sys
import tempfile

try:
    import numpy as np
    from PIL import Image
except ImportError as e:
    sys.exit(f"convert.py needs numpy and Pillow ({e.name} is missing).\n"
             f"Install them with:  python3 -m pip install numpy pillow")

COLS, ROWS, CELL = 80, 44, 8
SCREEN_ROWS = 60
TOP = (SCREEN_ROWS - ROWS) // 2                 # 8
W, H = COLS * CELL, ROWS * CELL                 # 640 x 352
NCELL = COLS * ROWS                             # 3,520

SECTOR = 512
FRAME_SECTORS = 29
SEC_AUDIO, SEC_FONT, SEC_PAL, SEC_GLYPH, SEC_COLOUR = 0, 3, 7, 8, 15
# F256TXV5 (--glyphs 512): two font banks a frame, (glyph, attribute) pairs
TX5_FRAME_SECTORS = 40
TX5_SEC_FONT, TX5_SEC_PAL, TX5_SEC_GLYPH, TX5_SEC_COLOUR = 3, 11, 12, 26
AUDIO_MAX = (SEC_FONT - SEC_AUDIO) * SECTOR - 2          # 1,534

assert NCELL <= (SEC_COLOUR - SEC_GLYPH) * SECTOR
assert NCELL * 2 <= (FRAME_SECTORS - SEC_COLOUR) * SECTOR

HR_SIZES = ("160x88", "320x88", "160x176")     # stored size; bitmap is 320x176

# F256BMV1
BM_W, BM_H, BM_TOP = 160, 88, 32                # top: bitmap row, x2 on screen
BM_H_FULL = 176                               # full vertical detail, no row doubling
BM_ROWS_PER_SEC = 3
BM_SEC_PAL, BM_SEC_PIX = 3, 5
BM_PIX_SECTORS = -(-BM_H // BM_ROWS_PER_SEC)    # 30
BM_FRAME_SECTORS = BM_SEC_PIX + BM_PIX_SECTORS  # 35
BM_W_WIDE = 320
BM_WIDE_SECTORS = BM_SEC_PIX + BM_W_WIDE * BM_H // SECTOR   # 60
assert BM_W_WIDE * BM_H % SECTOR == 0
assert BM_TOP * 2 == TOP * CELL                 # same letterbox as text mode
BM_DEFAULT_FPS = {BM_W: 10, BM_W_WIDE: 7.5}
FPS_CHOICES = (6, 7.5, 10, 12, 15, 20)          # each a whole number of ticks
MP3_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128)


# F256BMV2 (--rle): six bytes of frame header ahead of the audio
BM2_FRAME_HDR = 6
BM2_AUDIO_MAX = (SEC_FONT - SEC_AUDIO) * SECTOR - BM2_FRAME_HDR   # 1,530
BM2_RAW_SECTORS = BM_SEC_PIX + BM_W_WIDE * BM_H_FULL // SECTOR    # 115
BM2_RAW, BM2_RLE = 0, 1
# Everything in a 320x176 frame's load but its pixels -- audio, palette,
# the ISR -- measured as 8.86 - 8.25 ticks at 6 fps (README).
BM2_OTHER_TICKS = 0.61
# --sd-core 25: the 5 sectors of audio and palette at 0.045 instead of
# 0.075 ticks, plus the ISR's unchanged 0.235 (fit to tig176_75.vid, 2026-11-30).
if os.environ.get("F256_SD_CORE") == "25":
    BM2_OTHER_TICKS = 0.46

# F256BMV3 (--delta): F256BMV2 plus DELTA frames (README, "Skip packets")
BM3_DELTA = 2
BM3_HOLD = 3                # no pixels: the player keeps the picture, no flip
BM3_HOLD_LATE = 3.0         # ticks the player may be behind before a hold
BM3_CUT = 0.75              # colour-histogram distance (0-2) that starts a scene
BM3_MAX_SCENE = 200         # frames; a longer scene gets a fresh palette
BM3_MIN_SKIP = 8            # shorter unchanged stretches are sent
BM3_STEPS = (8, 16, 32)     # tolerance added, in turn, to fit the budget


def fitting_kbps(fps, room=AUDIO_MAX):
    """The highest standard rate whose slice, plus its length, fits a frame."""
    return max(k for k in MP3_KBPS if k * 1000 / 8 / fps + 1 <= room)

LUM = np.array([0.299, 0.587, 0.114], np.float32)


def need(tool):
    if not shutil.which(tool):
        sys.exit(f"convert.py needs {tool} on the PATH")


# ---- one frame ---------------------------------------------------------

HALF = 128                                      # LUT entries per frame parity


def palette_for(rgb):
    """127 colours by median cut + k-means, as rows 1-127 of a 128-row table;
    row 0 black and never chosen."""
    q = Image.fromarray(rgb).quantize(colors=HALF - 1,
                                      method=Image.Quantize.MEDIANCUT, kmeans=2)
    used = sorted(np.unique(np.asarray(q)).tolist())
    pal = np.array(q.getpalette()[: 3 * 256], np.float32).reshape(-1, 3)[used]
    pal = np.vstack([np.zeros((1, 3), np.float32), pal,
                     np.zeros((HALF - 1 - len(pal), 3), np.float32)])
    return np.clip(np.rint(pal), 0, 255)


def nearest(pal, colours):
    """Nearest palette row 1..127 for each colour, (n,3) -> (n,)."""
    d = ((colours[:, None, :] - pal[None, 1:]) ** 2).sum(2)
    return d.argmin(1) + 1


def two_means(cells, iters=6):
    """Split every cell into its two best colours at once.
    Returns mask (n,64) and the contrast weight of each cell."""
    lum = cells @ LUM
    mask = lum > np.median(lum, axis=1, keepdims=True)
    for _ in range(iters):
        n1 = mask.sum(1, keepdims=True)
        n0 = 64 - n1
        ok = (n1[:, 0] > 0) & (n0[:, 0] > 0)
        m = mask[..., None]
        c1 = (cells * m).sum(1) / np.maximum(n1, 1)
        c0 = (cells * ~m).sum(1) / np.maximum(n0, 1)
        new = ((cells - c1[:, None]) ** 2).sum(2) < ((cells - c0[:, None]) ** 2).sum(2)
        mask = np.where(ok[:, None], new, mask)
    n1 = mask.sum(1)
    n0 = 64 - n1
    m = mask[..., None]
    c1 = (cells * m).sum(1) / np.maximum(n1, 1)[:, None]
    c0 = (cells * ~m).sum(1) / np.maximum(n0, 1)[:, None]
    weight = ((c1 - c0) ** 2).sum(1) * n1 * n0 / 64 + 1e-3
    return mask, weight


def cluster_glyphs(masks, weights, k=256, iters=12, seed=1):
    """Weighted k-means on 64-bit masks; a mask and its inverse are the same
    glyph with the colours swapped. Glyph 0 stays blank."""
    X = masks.astype(np.float32)
    rng = np.random.default_rng(seed)
    order = np.argsort(-weights)
    pool = min(len(order), k * 4)
    G = np.vstack([np.zeros(64, np.float32),
                   X[order[rng.choice(pool, k - 1, replace=False)]]])
    for it in range(iters + 1):
        D = X @ (1 - G).T + (1 - X) @ G.T
        Dinv = 64 - D
        inv = Dinv < D
        a = np.where(inv, Dinv, D).argmin(1)
        inverted = inv[np.arange(len(X)), a]
        if it == iters:
            break
        Xa = np.where(inverted[:, None], 1 - X, X) * weights[:, None]
        sums = np.zeros_like(G)
        np.add.at(sums, a, Xa)
        wsum = np.bincount(a, weights=weights, minlength=k)[:, None]
        empty = wsum[:, 0] == 0
        G = np.where(empty[:, None], G, np.round(sums / np.maximum(wsum, 1e-9)))
        G[0] = 0
    return G.astype(bool), a, inverted


def convert_frame(item):
    """(frame number, rgb (360,640,3) uint8, glyph count) ->
    (font, palette, glyphs, colours, preview). The frame's parity picks which
    half of LUT 0 its colours use.

    With 512 glyphs (F256TXV5) the font is two banks, and `glyphs` is
    (glyph, attribute) pairs: frame i loads into buffer i & 1, whose cells
    use font banks 2*(i&1) and 2*(i&1)+1, so the attribute is that bank."""
    i, rgb, k, want_preview = item
    base = HALF * (i & 1)
    pal = palette_for(rgb)
    cells = (rgb.astype(np.float32).reshape(ROWS, CELL, COLS, CELL, 3)
                .transpose(0, 2, 1, 3, 4).reshape(NCELL, 64, 3))
    masks, weights = two_means(cells)
    glyphs, assign, inverted = cluster_glyphs(masks, weights, k=k)

    g = glyphs[assign]                               # (n,64) set = drawn "on"
    fg_px = g ^ inverted[:, None]                    # pixels in the cell's FG
    nf = fg_px.sum(1)[:, None]
    nb = 64 - nf
    mean = cells.mean(1)
    fgm = np.where(nf > 0, (cells * fg_px[..., None]).sum(1) / np.maximum(nf, 1), mean)
    bgm = np.where(nb > 0, (cells * ~fg_px[..., None]).sum(1) / np.maximum(nb, 1), mean)
    fg = nearest(pal, fgm)
    bg = nearest(pal, bgm)
    on = np.where(inverted, bg, fg)                  # colour of the glyph's set bits
    off = np.where(inverted, fg, bg)

    font = np.packbits(glyphs.reshape(k, 8, 8), axis=2).reshape(-1)
    palette = np.zeros((256, 4), np.uint8)
    half = palette[base:base + HALF]
    half[:, 0], half[:, 1], half[:, 2] = pal[:, 2], pal[:, 1], pal[:, 0]
    palette = half                                   # only this half is stored
    colours = (np.stack([off, on], 1) + base).astype(np.uint8).reshape(-1)

    preview = None                                   # only for --preview
    if want_preview:
        preview = np.where(g[..., None], pal[on][:, None, :], pal[off][:, None, :])
        preview = (preview.reshape(ROWS, COLS, CELL, CELL, 3)
                          .transpose(0, 2, 1, 3, 4).reshape(H, W, 3).astype(np.uint8))
    if k == 256:
        cells_out = assign.astype(np.uint8)
    else:
        bank = 2 * (i & 1) + (assign >> 8)
        cells_out = np.stack([assign & 0xFF, bank], 1).astype(np.uint8).reshape(-1)
    return font.tobytes(), palette.tobytes(), cells_out.tobytes(), \
        colours.tobytes(), preview


def halfres_frame(item):
    """(rgb (h,w,3), colours, dither) -> (preview (352,640,3), colours used).
    One palette per frame; index 0 stays black and unused, as in text mode,
    so at most 255 colours."""
    rgb, colours, dither = item
    im = Image.fromarray(rgb)
    q = im.quantize(colors=colours, method=Image.Quantize.MEDIANCUT, kmeans=2)
    if dither:      # dither= is ignored alongside method= (Pillow 12): 2nd pass
        q = im.quantize(palette=q, dither=Image.Dither.FLOYDSTEINBERG)
    idx = np.asarray(q)
    pal = np.array(q.getpalette()[: 3 * 256], np.uint8).reshape(-1, 3)
    small = pal[idx]
    h, w = idx.shape
    big = small.repeat(H // h, 0).repeat(W // w, 1)       # what the screen shows
    return big, len(np.unique(idx))


def bitmap_frame(rgb, want_preview=True):
    """rgb (h,w,3) -> (palette 1024 bytes, pixel sectors, preview (352,640,3)).
    255 colours as indices 1-255; 0 is transparent and left to the bars.
    The preview is None unless wanted: 676 KB a frame, 46 GB for a film."""
    if isinstance(rgb, tuple):                  # (rgb, want_preview) from a pool
        rgb, want_preview = rgb
    q = Image.fromarray(rgb).quantize(colors=255, method=Image.Quantize.MEDIANCUT,
                                      kmeans=2, dither=Image.Dither.NONE)
    idx = np.asarray(q).astype(np.uint16)
    pal = np.array(q.getpalette()[: 3 * 255], np.uint8).reshape(-1, 3)
    pal = np.vstack([pal, np.zeros((255 - len(pal), 3), np.uint8)])
    clut = np.zeros((256, 4), np.uint8)
    clut[1:, 0], clut[1:, 1], clut[1:, 2] = pal[:, 2], pal[:, 1], pal[:, 0]
    pixels = (idx + 1).astype(np.uint8)
    h, w = pixels.shape
    if w == BM_W_WIDE:                          # rows back to back
        secs = pixels.reshape(-1)
    else:                                       # three rows a sector + padding
        rows = np.zeros((BM_PIX_SECTORS * BM_ROWS_PER_SEC, BM_W), np.uint8)
        rows[:BM_H] = pixels
        secs = np.zeros((BM_PIX_SECTORS, SECTOR), np.uint8)
        secs[:, :BM_ROWS_PER_SEC * BM_W] = rows.reshape(BM_PIX_SECTORS, -1)
    preview = None
    if want_preview:
        rgbpal = np.vstack([np.zeros((1, 3), np.uint8), pal])
        preview = rgbpal[pixels].repeat(H // h, 0).repeat(W // w, 1)
    return clut.tobytes(), secs.tobytes(), preview


def bitmap_frame_rle(item):
    """(rgb, budget ticks) -> bitmap_frame's pixels raw or RLE128 ->
    (palette, pixel bytes, preview, encoding, estimated ticks).

    Normally whichever is estimated to load faster. But a frame whose RAW
    read alone cannot meet the budget is packed regardless: the player drops
    a late packed frame after reading only its few sectors, while a late raw
    frame must still be read in full and makes the next ones late too."""
    import rle128
    rgb, budget, want_preview = item
    wide = rgb.shape[0] == BM_H                 # 320x88: decode_row2
    clut, pix, preview = bitmap_frame(rgb, want_preview)
    packed = rle128.encode(pix, rle128.PLAYER_MIN_RUN)
    raw_t = rle128.raw_ticks(len(pix), wide)
    rle_t = rle128.packed_ticks(packed, wide=wide)
    raw_fits = raw_t + BM2_OTHER_TICKS <= budget
    if (rle_t < raw_t or not raw_fits) and len(packed) <= len(pix):
        assert rle128.decode(packed, len(pix)) == pix
        return clut, packed, preview, BM2_RLE, rle_t
    return clut, pix, preview, BM2_RAW, raw_t


def colour_hist(rgb):
    """512-bin colour histogram (8 levels a channel), summing to 1."""
    q = (rgb[::2, ::2] >> 5).astype(np.int32)
    h = np.bincount((q[..., 0] * 64 + q[..., 1] * 8 + q[..., 2]).ravel(),
                    minlength=512)
    return h / h.sum()


def scene_starts(frames):
    """First frame of every scene. A scene exists to share a palette, so it
    ends where the COLOURS change -- a cut, or BM3_MAX_SCENE frames -- not
    where things move. Pixel differences could not tell a fast pan from a
    cut on Tigger (both ~56); the histogram distance puts every cut at 0.89+
    and every pan at 0.61 or less. A fade needs no cut: the scene's palette
    is drawn from frames across the whole scene."""
    hists = [colour_hist(f) for f in frames]
    starts = [0]
    for i in range(1, len(frames)):
        if (np.abs(hists[i] - hists[i - 1]).sum() > BM3_CUT or
                i - starts[-1] >= BM3_MAX_SCENE):
            starts.append(i)
    return starts


def scene_palette(frames):
    """255 colours for a whole scene, from a mosaic of up to 30 of its frames.
    -> (palette image for remapping, CLUT bytes, rgb (256,3) with 0 black)."""
    step = max(1, len(frames) // 30)
    mosaic = np.concatenate(list(frames[::step]), 0)
    q = Image.fromarray(mosaic).quantize(colors=255, method=Image.Quantize.MEDIANCUT,
                                         kmeans=2, dither=Image.Dither.NONE)
    pal = np.array(q.getpalette()[: 3 * 255], np.uint8).reshape(-1, 3)
    pal = np.vstack([pal, np.zeros((255 - len(pal), 3), np.uint8)])
    clut = np.zeros((256, 4), np.uint8)
    clut[1:, 0], clut[1:, 1], clut[1:, 2] = pal[:, 2], pal[:, 1], pal[:, 0]
    return q, clut.tobytes(), np.vstack([np.zeros((1, 3), np.uint8), pal])


def bm3_ready(cursor, flip, enc, size, pixels_ticks):
    """End of one frame's work with a single staged block.

    Read audio, palette and packed pixels as soon as the preceding decode
    returns. Raw pixels and decode must wait for the preceding display flip.
    """
    import rle128
    if enc == BM2_RAW:
        return max(cursor + BM2_OTHER_TICKS, flip) + pixels_ticks
    if enc == BM3_HOLD:
        return max(cursor + BM2_OTHER_TICKS, flip)
    read = rle128.raw_ticks(size)
    decode = pixels_ticks - read
    return max(cursor + BM2_OTHER_TICKS + read, flip) + decode


def bm3_flip(ready, due):
    return max(math.floor(ready) + 1, due)


def bm3_scene(item):
    """One scene of F256BMV3: (first frame number, rgb frames, budget ticks,
    tolerance, fit, read_ahead, want_preview) -> per frame (palette, pixel
    bytes, preview, encoding, estimated ticks, how it was coded). Without
    want_preview the preview slot is False: still "not None" for the hold
    test, but no 676 KB picture a frame.

    The budget is the PLAYER's clock, not a fixed figure per frame: a frame
    that runs over (a full frame at a cut, ~9 ticks) leaves the player
    late, and the frames after it are fitted to the budget LESS that
    lateness. More than BM3_HOLD_LATE behind, the frame becomes a HOLD:
    its audio only, ~0.6 ticks, paying back ~5.4. The player keeps the
    picture for one more frame -- a dropped frame chosen here, at a cut,
    instead of by the player at run time, where it would break the deltas.
    Read-ahead mode instead tracks when the CPU is free and when the last
    queued picture flips. Both models start each scene independently so the
    scenes can encode in parallel. The report replays the whole clip's clock.

    BUFFERS SWAP ON EVERY FRAME SHOWN, so a frame loads into the hidden
    buffer, which shows the frame shown two before it -- whatever the
    player's frame numbers. A HOLD frame shows nothing and swaps nothing.
    Each buffer's first frame in a scene is FULL -- what it showed before
    belongs to another palette -- so a scene needs no particular parity.
    Every later frame is a DELTA if that is cheaper or must be: RLE plus
    skips over pixels within the tolerance (RGB distance) of what the
    buffer shows. The skip decision is closed-loop: the buffer is tracked
    exactly as the player will decode it, so error never accumulates past
    the tolerance. A frame over budget tries larger tolerances.
    """
    import rle128
    start, frames, budget, tol, fit, read_ahead, want_preview = item
    ph, pw = frames.shape[1:3]                  # 176x320, or 88x320 doubled
    wide = ph == BM_H
    pimg, clut, rgbpal = scene_palette(frames)
    shown = [None, None]                         # what each buffer shows
    out = []
    late = 0.0                                   # the player's, in ticks
    cursor = flip = -budget
    nshown = 0
    on_screen = None
    for k, rgb in enumerate(frames):
        due = k * budget
        room = due if read_ahead else budget - BM2_OTHER_TICKS - late
        if not read_ahead and late > BM3_HOLD_LATE and on_screen is not None:
            out.append((clut, b"", on_screen, BM3_HOLD, 0.0, "hold"))
            late = max(0.0, late + BM2_OTHER_TICKS - budget)
            continue
        b = nshown & 1
        idx = np.asarray(Image.fromarray(rgb).quantize(
            palette=pimg, dither=Image.Dither.NONE)).astype(np.uint8) + 1
        pix = idx.tobytes()
        packed = rle128.encode(pix, rle128.PLAYER_MIN_RUN)
        packed_full = (BM2_RLE, packed, rle128.packed_ticks(packed, wide=wide), "rle")
        raw = (BM2_RAW, pix, rle128.raw_ticks(len(pix), wide), "raw")

        def score(candidate):
            enc, data, est, _ = candidate
            return bm3_ready(cursor, flip, enc, len(data), est) if read_ahead else est

        # As F256BMV2: RLE when it loads faster, or when a raw read alone
        # would miss the budget.
        if (score(packed_full) < score(raw) or score(raw) > room) and len(packed) <= len(pix):
            full = packed_full
        else:
            full = raw
        choice = full
        if shown[b] is not None:
            src = rgb.reshape(-1, 3).astype(np.int32)
            old = rgbpal[shown[b].reshape(-1)].astype(np.int32)
            dist = ((src - old) ** 2).sum(1)
            tols = [tol] + ([tol + s for s in BM3_STEPS] if fit else [])
            cands = []
            for n, t in enumerate(tols):
                near = dist <= t * t
                d = rle128.encode_skip(pix, near.tolist(),
                                       rle128.PLAYER_MIN_RUN, BM3_MIN_SKIP)
                cand = (BM3_DELTA, d, rle128.packed_ticks(d, True, wide), f"delta{t}")
                cands.append(cand)
                if n == 0 and score(full) <= score(cand) and score(full) <= room:
                    break                        # full is cheaper and fits
                if score(cand) <= room:
                    choice = cand
                    break
            else:
                if score(full) > room:           # nothing fits: the cheapest
                    choice = min(cands + [full], key=score)
        enc, data, est, how = choice
        if read_ahead:
            ready = score(choice)
            show_at = bm3_flip(ready, due)
            if on_screen is not None and show_at - due > BM3_HOLD_LATE:
                out.append((clut, b"", on_screen, BM3_HOLD, 0.0, "hold"))
                cursor = bm3_ready(cursor, flip, BM3_HOLD, 0, 0.0)
                continue
            cursor, flip = ready, show_at
        nshown += 1
        if enc == BM3_DELTA:
            pic = np.frombuffer(rle128.decode(data, len(pix), shown[b].tobytes()),
                                np.uint8).reshape(ph, pw)
        else:
            pic = idx
        shown[b] = pic
        late = max(0.0, late + est + BM2_OTHER_TICKS - budget)
        on_screen = (rgbpal[pic].repeat(H // ph, 0).repeat(W // pw, 1)
                     if want_preview else False)
        out.append((clut, data, on_screen, enc, est, how))
    return out



# ---- the whole clip ----------------------------------------------------

def fit_filter(path, w=W, h=H):
    """Crop to fill the box if the clip is within 3% of its aspect, else
    letterbox: a sliver of black bar is worse than losing a few pixels."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height", "-of", "csv=p=0",
                          path], capture_output=True, text=True, check=True).stdout
    cw, ch = (int(v) for v in out.strip().split(",")[:2])
    if abs((cw / ch) / (w / h) - 1) < 0.03:
        return (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={w}:{h}")
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2")


def read_frames(path, fps, seconds, w=W, h=H, spill=None):
    """Every frame as (n, h, w, 3) RGB. With spill (a directory), ffmpeg
    writes them to a temporary file there and they are memory-mapped, not
    loaded: a whole film is ~6 GB at 320x88 and was held two or three times
    over in RAM (the pipe's chunks, their join, a slice copy) -- the OOM kill
    of 2026-11-25. The file is unlinked at once; the mapping keeps it until
    the process ends. Keep spill on a disk, not /tmp, which is RAM here."""
    cmd = ["ffmpeg", "-loglevel", "error", "-i", path]
    if seconds:
        cmd += ["-t", str(seconds)]
    # Fit to the 640x352 screen, THEN squeeze to the stored size, so a format
    # stretched unevenly on screen (320x88 is x2 by x4) keeps its aspect.
    squeeze = f",scale={w}:{h}:flags=area" if (w, h) != (W, H) else ""
    cmd += ["-vf", f"fps={fps},{fit_filter(path)}{squeeze}",
            "-f", "rawvideo", "-pix_fmt", "rgb24"]
    size = w * h * 3
    if spill is None:
        raw = subprocess.run(cmd + ["-"], check=True, capture_output=True).stdout
        n = len(raw) // size
        return np.frombuffer(raw, np.uint8, n * size).reshape(n, h, w, 3)
    fd, tmp = tempfile.mkstemp(suffix=".rgb", dir=spill)
    os.close(fd)
    try:
        subprocess.run(cmd + ["-y", tmp], check=True)
        n = os.path.getsize(tmp) // size
        if n == 0:
            return np.zeros((0, h, w, 3), np.uint8)
        return np.memmap(tmp, np.uint8, "r", shape=(n, h, w, 3))
    finally:
        os.unlink(tmp)


def has_audio(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                          "-show_entries", "stream=index", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout
    return bool(out.strip())


def encode_audio(path, seconds, kbps, rate, tmp):
    """Constant-bitrate MP3 with no tags, so every byte is audio frames."""
    out = os.path.join(tmp, "audio.mp3")
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-i", path]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-vn", "-ac", "2", "-ar", str(rate), "-codec:a", "libmp3lame",
            "-b:a", f"{kbps}k", "-write_xing", "0", "-id3v2_version", "0",
            "-write_id3v1", "0", out]
    subprocess.run(cmd, check=True)
    return open(out, "rb").read()


def write_preview(dest, pictures, fps, mp3):
    """Each (352,640,3) picture letterboxed into the 640x480 screen, with the
    clip's audio if mp3 is given."""
    sound = (["-i", mp3, "-c:a", "aac", "-shortest"] if mp3 else [])
    enc = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{SCREEN_ROWS * CELL}",
         "-r", str(fps), "-i", "-"] + sound +
        ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", dest],
        stdin=subprocess.PIPE)
    screen = np.zeros((SCREEN_ROWS * CELL, W, 3), np.uint8)
    for picture in pictures:
        screen[TOP * CELL:TOP * CELL + H] = picture
        enc.stdin.write(screen.tobytes())
    enc.stdin.close()
    enc.wait()
    print(f"preview {dest}")


def halfres_main(args):
    """--halfres: preview only. Prints what the format would cost to stream."""
    hw, hh = (int(v) for v in args.halfres.split("x"))
    frames = read_frames(args.input, args.fps, args.seconds, hw, hh)
    n = len(frames)
    print(f"{n} frames at {args.fps} fps, {hw}x{hh} shown x{W // hw} by x{H // hh}, "
          f"{args.colours} colours{', dithered' if args.dither else ''}")
    with tempfile.TemporaryDirectory() as tmp:
        mp3 = None
        if has_audio(args.input):
            encode_audio(args.input, args.seconds, args.kbps, args.rate, tmp)
            mp3 = os.path.join(tmp, "audio.mp3")
        with mp.Pool() as pool:
            out = pool.map(halfres_frame,
                           [(f, args.colours, args.dither) for f in frames], chunksize=8)
        write_preview(args.preview, (p for p, _ in out), args.fps, mp3)
        audio_bytes = os.path.getsize(mp3) if mp3 else 0

    # A frame block as the player would want it: audio, palette, pixels, each
    # on a sector boundary like format 4.
    audio_sec = -(-(2 + -(-audio_bytes // n)) // SECTOR) if mp3 else 0
    pal_sec = -(-(256 * 4) // SECTOR)
    pix_sec = -(-(hw * hh) // SECTOR)
    secs = audio_sec + pal_sec + pix_sec
    rate = secs * SECTOR * args.fps
    print(f"colours used per frame: min {min(c for _, c in out)}, "
          f"max {max(c for _, c in out)}")
    print(f"would be {secs} sectors a frame ({audio_sec} audio + {pal_sec} palette "
          f"+ {pix_sec} pixels), {rate:,} bytes/s at {args.fps} fps -- "
          f"{rate / 361577:.0%} of the measured 361,577 bytes/s "
          f"(format 4 is {FRAME_SECTORS} sectors)")


B4_W, B4_H = 320, 176          # stored 4bpp picture, VICKY x2 to 640x352
B4_BAND = 16                   # rows a band: 16 x 160 bytes = 5 sectors exactly
B4_BANDS = B4_H // B4_BAND     # 11 bands x 16 colours = palette entries 1-176
B4_SAMPLE = 10                 # PSNR comparison on every 10th frame
assert B4_W // 2 * B4_BAND % SECTOR == 0 and B4_BANDS * 16 <= 255


def psnr(a, b):
    mse = ((a.astype(np.float32) - b.astype(np.float32)) ** 2).mean()
    return 99.0 if mse == 0 else 10 * math.log10(255 * 255 / mse)


def quantize_rgb(rgb, colours, dither=False):
    """rgb -> the same picture in `colours` colours, as Pillow picks them.
    Pillow ignores dither= when it also chooses the palette (method=), so a
    dithered picture is a second pass against the chosen palette."""
    im = Image.fromarray(rgb)
    q = im.quantize(colors=colours, method=Image.Quantize.MEDIANCUT, kmeans=2)
    if dither:
        q = im.quantize(palette=q, dither=Image.Dither.FLOYDSTEINBERG)
    pal = np.array(q.getpalette()[: 3 * 256], np.uint8).reshape(-1, 3)
    return pal[np.asarray(q)]


def banded4_frame(item):
    """(rgb (176,320,3), dither, sample) -> (preview (352,640,3), psnr or None).
    Each 16-row band gets its own 16 colours: what a 4bpp stream would show
    if the player expanded every nibble through a per-band lookup table to
    palette entries 1 + 16*band ... 16 + 16*band. With sample, also the PSNR
    of this, 255-colour 320x176 and 255-colour 320x88 against the source."""
    rgb, dither, sample = item
    out = np.concatenate([quantize_rgb(rgb[b * B4_BAND:(b + 1) * B4_BAND], 16, dither)
                          for b in range(B4_BANDS)])
    scores = None
    if sample:
        full = quantize_rgb(rgb, 255)
        half = rgb.reshape(B4_H // 2, 2, B4_W, 3).mean(1).round().astype(np.uint8)
        wide = quantize_rgb(half, 255).repeat(2, 0)
        scores = (psnr(rgb, out), psnr(rgb, full), psnr(rgb, wide))
    return out.repeat(H // B4_H, 0).repeat(W // B4_W, 1), scores


def banded4_main(args):
    """--4bpp: preview only. 320x176 at 4 bits a pixel, 11 bands of 16
    colours, and what it would cost to stream."""
    frames = read_frames(args.input, args.fps, args.seconds, B4_W, B4_H,
                         spill=os.path.dirname(os.path.abspath(args.preview)))
    n = len(frames)
    print(f"{n} frames at {args.fps} fps, 4bpp 320x176, {B4_BANDS} bands of "
          f"{B4_BAND} rows x 16 colours{', dithered' if args.dither else ''}")
    scores = []

    def pictures(pool):
        work = pool.imap(banded4_frame, ((f, args.dither, i % B4_SAMPLE == 0)
                                         for i, f in enumerate(frames)), chunksize=4)
        for i, (pic, s) in enumerate(work):
            if s:
                scores.append(s)
            if (i + 1) % 100 == 0 or i + 1 == n:
                print(f"  converted {i + 1}/{n}", flush=True)
            yield pic

    with tempfile.TemporaryDirectory() as tmp:
        mp3 = None
        if has_audio(args.input):
            encode_audio(args.input, args.seconds, args.kbps, args.rate, tmp)
            mp3 = os.path.join(tmp, "audio.mp3")
        with mp.Pool() as pool:
            write_preview(args.preview, pictures(pool), args.fps, mp3)
    s = np.array(scores)
    print(f"PSNR against the 320x176 source, {len(s)} sampled frames (higher is better):")
    print(f"  4bpp 320x176, banded     {s[:, 0].mean():.2f} dB")
    print(f"  8bpp 320x176, 255 colours {s[:, 1].mean():.2f} dB   (F256BMV1/2/3 320x176)")
    print(f"  8bpp 320x88,  255 colours {s[:, 2].mean():.2f} dB   (rows doubled, same 60 sectors)")
    pix_sec = B4_W // 2 * B4_H // SECTOR                    # 55
    secs = 3 + 2 + pix_sec
    print(f"would be {secs} sectors a frame (3 audio + 2 palette + {pix_sec} pixels). "
          f"Counted, not measured: expanding costs ~36 cycles a byte read (~18 a "
          f"pixel), so a frame loads in ~6.4 ticks on the 12.5 MHz core (7.5 fps; "
          f"raw 320x176 needs 6 fps) and ~5.3 on the 25 MHz core (10 fps, the same "
          f"as raw 320x176 there: storing pixels, not reading, is the limit)")


# --rows: (cycles a byte, ticks a frame besides pixels) per SD core, from the
# player's measured FRAME LOAD: raw 320x176 5.39 and 320x88 3.96 ticks on the
# 25 MHz core (2026-11-30), 0.075 / 0.078 ticks a sector on the 12.5 MHz one.
ROWS_COST = {"25 MHz": (18.4, 26.2, 0.46), "12.5 MHz": (30.7, 32.0, 0.61)}
TICK_CYCLES = 209874                            # CPU cycles a 60 Hz tick


def rows_frame(item):
    """(rgb (n,320,3), sample) -> (preview (352,640,3), psnr or None). 255
    colours, shown as the player would: stored row r covers display rows
    whose r = d * n // 176, so 132 rows double every third one."""
    rgb, src, sample = item
    n = rgb.shape[0]
    pic = quantize_rgb(rgb, 255)
    tall = pic[np.arange(B4_H) * n // B4_H]
    score = psnr(src, tall) if sample else None
    return tall.repeat(H // B4_H, 0).repeat(W // B4_W, 1), score


def rows_main(args):
    """--rows N: preview only. 320xN, 255 colours a frame, rows repeated
    unevenly to fill 176, and what a raw file would cost to load."""
    n_rows = args.rows
    spill = os.path.dirname(os.path.abspath(args.preview))
    frames = read_frames(args.input, args.fps, args.seconds, B4_W, n_rows, spill=spill)
    src = read_frames(args.input, args.fps, args.seconds, B4_W, B4_H, spill=spill)
    n = min(len(frames), len(src))
    print(f"{n} frames at {args.fps} fps, 320x{n_rows} shown as 320x176")
    scores = []

    def pictures(pool):
        work = pool.imap(rows_frame, ((frames[i], src[i], i % B4_SAMPLE == 0)
                                      for i in range(n)), chunksize=4)
        for i, (pic, s) in enumerate(work):
            if s is not None:
                scores.append(s)
            if (i + 1) % 100 == 0 or i + 1 == n:
                print(f"  converted {i + 1}/{n}", flush=True)
            yield pic

    with tempfile.TemporaryDirectory() as tmp:
        mp3 = None
        if has_audio(args.input):
            encode_audio(args.input, args.seconds, args.kbps, args.rate, tmp)
            mp3 = os.path.join(tmp, "audio.mp3")
        with mp.Pool() as pool:
            write_preview(args.preview, pictures(pool), args.fps, mp3)
    print(f"PSNR against the 320x176 source: {np.mean(scores):.2f} dB "
          f"({len(scores)} sampled frames)")
    doubled = B4_H - n_rows                     # stored rows shown twice
    single = n_rows - doubled
    pix_sec = -(-B4_W * n_rows // SECTOR)
    print(f"raw file: {5 + pix_sec} sectors a frame ({single} rows shown once, "
          f"{doubled} twice). Estimated load, from the measured 320x176 and "
          f"320x88 loops (no new loop measured):")
    for core, (once, twice, other) in ROWS_COST.items():
        t = (single * once + doubled * twice) * B4_W / TICK_CYCLES + other
        fits = [f for f in FPS_CHOICES if t <= round(60 / f)]
        best = max(fits) if fits else None
        use = (f"{best} fps, {t / round(60 / best):.0%} of its "
               f"{round(60 / best)} ticks" if best else "under 6 fps")
        print(f"  {core:8s} core: {t:.2f} ticks -> {use}")


# What --help shows. The file formats themselves are documented at the top of
# this file and in README.md; this is only how to drive the script.
KEY = """Convert any video ffmpeg can read into a .vid for the F256K2 player.

FORMATS -- pick one line. Frame loads were measured on hardware (2026-11-20);
a frame must load in fewer ticks than it is shown for (60 ticks a second).

  Look                         Command                                       fps  Frame load
  text, 256 glyphs (default)   convert.py CLIP                                15  2.82-2.88 of 4
  text, 512 glyphs             convert.py CLIP --glyphs 512                   15  3.73 of 4
  bitmap 320x88, rows doubled  convert.py CLIP --mode bitmap --size 320x88   7.5  5.44-5.45 of 8
  bitmap 160x88, 2x2 doubled   convert.py CLIP --mode bitmap                  10  4.19 of 6

  text    "Painterly": 80x44 cells of 8x8, two colours a cell, 127 a frame.
  bitmap  True colour, 255 a frame. 320x88 is sharper; 160x88 is blockier.

COMMON RECIPES
  Bigger 320x88 bitmap at 10 fps (requires the optimized video.pgz):
      convert.py CLIP --mode bitmap --size 320x88 --fps 10 --out wide10.vid
      Uses 6 ticks/frame and defaults to 112 kbps audio. The measured wide
      load fits that budget; check LATE FRAMES and audio underruns at 10 fps.
  Delta-coded 320x176 (F256BMV3), the best for 320x176:
      convert.py CLIP --mode bitmap --size 320x176 --delta --fps 10 --out ba.vid
      Skips pixels that have not changed. Flat-colour animation fits 10 fps
      (all of Bad Apple: 0 late on hardware). Camera footage: add --tol 16
      and use --fps 6 -- at 10 fps it stutters (HOLD frames) and runs late.
      Read the printed estimate: late frames, holds, frame load.
  Delta-coded 320x88 (F256BMV3), experimental, smaller files:
      convert.py CLIP --mode bitmap --size 320x88 --delta --fps 10 --out ba88.vid
      As above at 320x88, rows doubled: about half the sectors of 320x176.
      Needs a video.pgz with rle_row2.asm. Its decode estimates are not yet
      measured; check FRAME LOAD, LATE FRAMES and HOLDS on hardware.
  Compressed 320x176 at 10 fps, experimental (requires the RLE video.pgz):
      convert.py CLIP --mode bitmap --size 320x176 --rle --fps 10 --out ba.vid
      Each frame raw or RLE-packed, whichever loads faster. Flat footage
      such as Bad Apple fits 6 ticks; busy footage stays mostly raw and will
      play LATE -- the script prints its estimate. Up to 112 kbps audio.
  Double vertical detail, experimental 320x176 at 7.5 fps:
      convert.py CLIP --mode bitmap --size 320x176 --out full176.vid
      Requires the updated player. 115 sectors/frame, 8 ticks/frame;
      measure frame load, late frames and audio underruns on hardware.
  First 30 seconds, with a preview MP4 to check on the PC:
      convert.py CLIP --seconds 30 --preview look.mp4
  Name the output (ASCII, up to 52 characters, ending .vid):
      convert.py CLIP --out MYCLIP.vid
  Lower audio quality to save space (any fps):
      convert.py CLIP --kbps 96

LIMITS
  Length   about 17 minutes. Longer clips are refused; cut one with --seconds.
  fps      one of 6, 7.5, 10, 12, 15, 20 (each a whole number of ticks).
           Rates above verified playback speeds need hardware testing;
           the script warns. Check late frames and audio underruns.
  Audio    the default is the highest MP3 rate, up to 128 kbps, that fits a
           frame's 1,534-byte audio slot at the chosen fps.

AFTERWARDS
  Copy the .vid to the ROOT of the F256's SD card from a PC (a fresh or
  roomy card keeps it in one piece, which reads fastest), run video.pgz,
  and pick it from the list.

Needs Python 3 with numpy and Pillow, and ffmpeg on the PATH."""

# Highest fps measured to fit on hardware, per format, for the warning.
MEASURED_MAX_FPS = {("text", 256): 15, ("text", 512): 15,
                    ("bitmap", "160x88"): 10, ("bitmap", "320x88"): 10,
                    ("bitmap", "320x176"): None}
# --sd-core 25, raw bitmap frames: (pixel sectors, ticks a sector), counted
# from the FRAME LOAD averages measured 2026-11-30 (tig160_15 3.39 of 4,
# tig88_12 3.96 of 5, tig176_75 5.39 of 8), less BM2_OTHER_TICKS.
RAW_SECTOR_TICKS_25 = {"160x88": (30, 0.098), "320x88": (55, 0.064),
                       "320x176": (110, 0.045)}
# The player's frame count, tick total and audio total are all 32 bits
# (2026-11-25; 16 and 24 before, ~18 minutes). Past these, FAT32's 4 GB file
# limit (FILE_MAX) always binds first.
AUDIO_TOTAL_MAX = (1 << 32) - 1                 # player: 32-bit audio total
TICKS_MAX = (1 << 32) - 1                       # player: frames x tpf, 32 bits
FRAMES_MAX = (1 << 32) - 1                      # player: 32-bit frame count
FILE_MAX = (1 << 32) - 1                        # FAT32: one file


def mem_available():
    """Bytes of RAM free to use, or None where /proc/meminfo is missing."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def check_length(args, w, h):
    """Refuse a clip BEFORE decoding it if the player cannot take it (README,
    "How long a video can be"), if its decoded frames will not fit on the
    output's disk (read_frames spills them there), or if what stays in RAM
    will not fit: each frame's result (~1 KB palette plus pixel bytes, at
    most a raw frame), and with --preview a 640x352 RGB picture a frame."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", args.input],
                         capture_output=True, text=True).stdout.strip()
    try:
        secs = float(out)
    except ValueError:
        return                                  # unknown length: let it run
    if args.seconds:
        secs = min(secs, args.seconds)
    longest = min(TICKS_MAX / 60,
                  AUDIO_TOTAL_MAX / (max(args.kbps, 1) * 125),
                  FRAMES_MAX / args.fps)
    if secs > longest:
        sys.exit(f"{secs / 60:.1f} minutes is too long: the player handles "
                 f"{longest / 60:.1f} at {args.fps} fps and {args.kbps} kbps.\n"
                 f"Convert part of it with --seconds {int(longest)} or less.")
    n = secs * args.fps
    spill = os.path.dirname(os.path.abspath(args.out))
    disk_need = n * w * h * 3
    disk_have = shutil.disk_usage(spill).free
    if disk_need > disk_have * 0.9:
        sys.exit(f"{secs / 60:.1f} minutes at {args.fps} fps needs about "
                 f"{disk_need / 2**30:.1f} GB free in {spill} for its decoded "
                 f"frames; {disk_have / 2**30:.1f} GB is free.")
    need = n * (1024 + 600 + min(w * h, 320 * 176) + 600)
    if args.preview:
        need += n * W * H * 3
    have = mem_available()
    if have is not None and need > have * 0.8:
        fit = int(secs * have * 0.8 / need)
        sys.exit(f"{secs / 60:.1f} minutes at {args.fps} fps needs about "
                 f"{need / 2**30:.1f} GB of RAM to convert"
                 f"{' (--preview keeps a 640x352 picture a frame)' if args.preview else ''}; "
                 f"{have / 2**30:.1f} GB is available.\n"
                 f"Convert part of it with --seconds {fit} or less"
                 f"{', or leave out --preview' if args.preview else ''}.")


def check_rle_streams(results, fps, raw_bytes, wide):
    """Refuse a clip that cannot even be READ at this rate. The player drops
    late packed frames, but every frame's sectors must still be read --
    they carry its audio -- so if reading alone takes longer than a frame
    on average, the player falls further behind every frame and the sound
    starves. Tigger at 10 fps packs only to ~76% and needs ~7 ticks of
    6 just to read: it showed frame 0 and then nothing (2026-11-21)."""
    import rle128
    budget = round(60 / fps)
    read = np.array([-(-len(r[1]) // SECTOR) * rle128.SECTOR_TICKS
                     for r in results]) + BM2_OTHER_TICKS
    if read.mean() <= budget:
        return
    ok = [f for f in FPS_CHOICES if read.mean() <= round(60 / f) and
          rle128.raw_ticks(raw_bytes, wide) + BM2_OTHER_TICKS
          <= round(60 / f)]
    hint = (f"Try --fps {max(ok)}" if ok else "Try a lower --fps")
    sys.exit(f"--rle at {fps} fps: this clip packs to only "
             f"{sum(len(r[1]) for r in results) / len(results) / raw_bytes:.0%} "
             f"of raw, so just READING a frame takes {read.mean():.2f} ticks "
             f"on average, more than the {budget} a frame gets. It cannot "
             f"keep up, and the sound would starve.\n{hint}: busy footage "
             f"then mostly stays raw, as the plain format does.")


def report_rle(results, fps, raw_bytes):
    """How many frames were packed, and the estimated load against the
    frame's budget. An estimate (rle128.py), not a measurement."""
    n = len(results)
    packed = sum(r[3] == BM2_RLE for r in results)
    est = np.array([r[4] for r in results]) + BM2_OTHER_TICKS
    budget = round(60 / fps)
    worst = int(est.argmax())
    over = int((est > budget).sum())
    print(f"RLE: {packed}/{n} frames packed ({packed / n:.0%}); pixels "
          f"{sum(len(r[1]) for r in results) / n / raw_bytes:.0%} "
          f"of raw on average")
    print(f"estimated frame load avg {est.mean():.2f}, max {est.max():.2f} "
          f"(frame {worst}) of {budget} ticks -- errs slow; measure on hardware")
    if over:
        print(f"note: {over} frames are estimated over the {budget}-tick "
              f"budget. The player drops a packed frame that is already "
              f"late rather than decode it, so expect some dropped frames "
              f"there; a lower --fps would show them all.", file=sys.stderr)


def report_delta(results, fps, raw_bytes, read_ahead=False):
    """How each frame was coded, and the estimated load against budget."""
    n = len(results)
    hows = [r[5] for r in results]
    est = np.array([r[4] for r in results]) + BM2_OTHER_TICKS
    budget = round(60 / fps)
    kinds = {}
    for h in hows:
        k = h.rstrip("0123456789")
        kinds[k] = kinds.get(k, 0) + 1
    tols = sorted({h for h in hows if h.startswith("delta")},
                  key=lambda h: int(h[len("delta"):]))
    print("F256BMV3 frames: " + ", ".join(f"{k} {v}" for k, v in kinds.items()))
    print("  delta frames by tolerance: " +
          ", ".join(f"{h} {hows.count(h)}" for h in tols))
    over = int((est > budget).sum())
    print(f"estimated frame load avg {est.mean():.2f}, max {est.max():.2f} "
          f"(frame {int(est.argmax())}) of {budget} ticks, {over} over "
          f"-- errs slow; measure on hardware")
    print(f"pixels {sum(len(r[1]) for r in results) / n / raw_bytes:.0%} "
          f"of raw on average")
    if read_ahead:
        cursor = flip = first_due = 0
        late = worst = 0
        for i, (_, data, _, enc, est, _) in enumerate(results):
            cursor = bm3_ready(cursor, flip, enc, len(data), est)
            if enc == BM3_HOLD:
                continue
            if i == 0:
                first_due = bm3_flip(cursor, 0)
            due = first_due + i * budget
            flip = bm3_flip(cursor, due)
            late += flip > due
            worst = max(worst, flip - due)
        print(f"read-ahead estimate: {late} late flips, up to {worst} ticks late; "
              f"{hows.count('hold')} encoded holds")
        return
    late, worst, nlate = 0.0, 0.0, 0
    for t in est:                                # holds included, at 0.61
        late = max(0.0, late + t - budget)
        worst = max(worst, late)
        nlate += late > 0
    print(f"the player would be late on {nlate} frames, by at most "
          f"{worst:.1f} ticks; {hows.count('hold')} frames are holds "
          f"(estimate)")


def main():
    ap = argparse.ArgumentParser(
        prog="convert.py", description=KEY,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="File formats and design notes: the top of convert.py, and "
               "README.md.")
    ap.add_argument("input", metavar="CLIP", help="the video to convert")

    g = ap.add_argument_group("format")
    g.add_argument("--mode", choices=("text", "bitmap"), default="text",
                   help="text (the default) or bitmap")
    g.add_argument("--glyphs", type=int, choices=(256, 512), default=256,
                   help="text only: 256 (default) or 512, two font banks a "
                        "frame; looks nearly the same, files ~38%% larger")
    g.add_argument("--size", choices=("160x88", "320x88", "320x176"), default="160x88",
                   help="bitmap only: 160x88 (default), 320x88, or experimental "
                        "320x176 (double vertical detail, default 7.5 fps)")
    g.add_argument("--rle", action="store_true",
                   help="bitmap 320x176 or 320x88, experimental: pack each "
                        "frame with lossless RLE when that loads faster (F256BMV2)")
    g.add_argument("--delta", action="store_true",
                   help="bitmap 320x176 or 320x88, experimental: --rle plus DELTA "
                        "frames that skip unchanged pixels, one palette a "
                        "scene (F256BMV3)")
    g.add_argument("--tol", type=int, default=0, metavar="N",
                   help="--delta: how far (RGB distance) a pixel may be from "
                        "what is on screen and still be skipped; 0 (default) "
                        "skips only exact matches. Try 16-24 for camera footage")
    g.add_argument("--no-fit", action="store_true",
                   help="--delta: do not raise the tolerance of frames "
                        "that are estimated over budget")
    g.add_argument("--read-ahead", action="store_true",
                   help="--delta: fit frames to a player that stages the next "
                        "packed block before the previous display flip")
    g.add_argument("--fps", type=float, choices=FPS_CHOICES,
                   help="frames a second; default 15 for text, 10 for "
                        "160x88, 7.5 for 320x88; use --size 320x88 --fps 10 "
                        "for the faster wide bitmap option")

    g.add_argument("--sd-core", choices=("12.5", "25"), default="12.5",
                   help="SD SPI clock of the FPGA core the file is for: 12.5 "
                        "(default, every released core) or 25, the 2026-11-30 "
                        "test core with the no-wait driver (branch "
                        "sd-25mhz-core). Only the load estimates change: "
                        "which frames are packed or held, and the warnings")

    g = ap.add_argument_group("clip and sound")
    g.add_argument("--out", metavar="NAME.vid",
                   help="output file (default: the clip's name, .vid)")
    g.add_argument("--seconds", type=float, default=0, metavar="N",
                   help="convert only the first N seconds")
    g.add_argument("--kbps", type=int, choices=MP3_KBPS, metavar="KBPS",
                   help="MP3 bitrate: 32 40 48 56 64 80 96 112 128. Default: "
                        "the highest whose slice fits a frame -- 64 at 6 fps, "
                        "80 at 7.5, 112 at 10, 128 from 12 up")
    g.add_argument("--rate", type=int, default=48000, metavar="HZ",
                   choices=(48000, 44100, 32000, 24000, 22050, 16000),
                   help="audio sample rate: 48000 (default), 44100 or 32000; "
                        "24000, 22050 or 16000 suit 56 kbps and below")

    g = ap.add_argument_group("checking")
    g.add_argument("--preview", metavar="LOOK.mp4",
                   help="also write an MP4 of what the F256 will show")
    g.add_argument("--no-check", action="store_true",
                   help="skip re-reading the finished file with check_vid.py")

    g = ap.add_argument_group("experiments (preview only, no .vid)")
    g.add_argument("--halfres", nargs="?", const="160x88", choices=HR_SIZES,
                   help="preview an 8bpp bitmap of this size; needs --preview")
    g.add_argument("--colours", type=int, default=255,
                   help="--halfres palette size a frame (2-255, default 255)")
    g.add_argument("--rows", type=int, metavar="N",
                   help="preview 320xN (88-176), 255 colours, rows repeated "
                        "unevenly to fill 176; needs --preview")
    g.add_argument("--4bpp", dest="bpp4", action="store_true",
                   help="preview 320x176 at 4 bits a pixel: 11 bands of 16 rows, "
                        "16 colours each; needs --preview")
    g.add_argument("--dither", action="store_true",
                   help="--halfres or --4bpp: Floyd-Steinberg dither the palette")
    args = ap.parse_args()
    need("ffmpeg")
    need("ffprobe")
    if not os.path.isfile(args.input):
        sys.exit(f"no such file: {args.input}")
    if args.rows:
        if not args.preview:
            sys.exit("--rows writes only a preview: give --preview NAME.mp4")
        if not 88 <= args.rows <= 176:
            sys.exit("--rows must be 88-176")
        if args.fps is None:
            args.fps = 10
        if args.kbps is None:
            args.kbps = fitting_kbps(args.fps)
        return rows_main(args)
    if args.bpp4:
        if not args.preview:
            sys.exit("--4bpp writes only a preview: give --preview NAME.mp4")
        if args.fps is None:
            args.fps = 10
        if args.kbps is None:
            args.kbps = fitting_kbps(args.fps)
        return banded4_main(args)
    if args.halfres:
        if not args.preview:
            sys.exit("--halfres writes only a preview: give --preview NAME.mp4")
        if not 2 <= args.colours <= 255:
            sys.exit("--colours must be 2-255")
        if args.fps is None:
            args.fps = 15
        if args.kbps is None:
            args.kbps = 128
        return halfres_main(args)
    if args.sd_core == "25":
        # Before rle128 is imported and before the pool starts, so every
        # worker (fork or forkserver) builds the same estimates.
        os.environ["F256_SD_CORE"] = "25"
        global BM2_OTHER_TICKS
        BM2_OTHER_TICKS = 0.46
    bitmap = args.mode == "bitmap"
    v5 = not bitmap and args.glyphs == 512
    bm_w, bm_h = (int(v) for v in args.size.split("x"))
    delta = args.delta
    rle = args.rle or delta
    if rle and not (bitmap and args.size in ("320x176", "320x88")):
        sys.exit(f"{'--delta' if delta else '--rle'} needs --mode bitmap "
                 f"--size 320x176 or 320x88")
    wide_rle = rle and args.size == "320x88"    # rows doubled: decode_row2
    if (args.tol or args.no_fit or args.read_ahead) and not delta:
        sys.exit("--tol, --no-fit and --read-ahead need --delta")
    if not 0 <= args.tol <= 255:
        sys.exit("--tol must be 0-255")
    if rle:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import rle128  # noqa: F401  -- checked here, used by the workers
        except ImportError:
            sys.exit("--rle needs rle128.py next to convert.py")
    audio_room = BM2_AUDIO_MAX if rle else AUDIO_MAX
    if args.fps is None:
        args.fps = BM_DEFAULT_FPS[bm_w] if bitmap else 15
    if args.fps == int(args.fps):
        args.fps = int(args.fps)                # "15 fps", not "15.0 fps"
    if args.kbps is None:
        args.kbps = fitting_kbps(args.fps, audio_room)
    fmt = (args.mode, args.size if bitmap else args.glyphs)
    if wide_rle:
        print(f"experimental {'delta-coded' if delta else 'compressed'} 320x88 "
              f"(F256BMV{3 if delta else 2}): needs a video.pgz with "
              f"rle_row2.asm, and its decode costs are estimates, not yet "
              f"measured; check LATE FRAMES, FRAME LOAD and "
              f"{'HOLDS' if delta else 'audio underruns'} on hardware.",
              file=sys.stderr)
    elif delta:
        print("experimental delta-coded 320x176 (F256BMV3): needs the V3 "
              "video.pgz; check LATE FRAMES, FRAME LOAD and HOLDS on hardware.",
              file=sys.stderr)
    elif rle:
        print("experimental compressed 320x176 (F256BMV2): needs the RLE "
              "video.pgz; check LATE FRAMES, FRAME LOAD and audio underruns "
              "on hardware.", file=sys.stderr)
    elif bitmap and args.sd_core == "25":
        secs, per = RAW_SECTOR_TICKS_25[args.size]
        est = secs * per + BM2_OTHER_TICKS
        budget = round(60 / args.fps)
        fits = [f for f in FPS_CHOICES if est <= round(60 / f)]
        print(f"25 MHz core estimate: raw {args.size} "
              f"loads in ~{est:.2f} of {budget} ticks"
              f"{'' if est <= budget else ' -- LATE'}; fastest that fits: "
              f"{max(fits) if fits else 'none'} fps. Check FRAME LOAD and "
              f"LATE FRAMES on hardware.", file=sys.stderr)
    elif MEASURED_MAX_FPS[fmt] is None:
        print("experimental 320x176 mode: 7.5 fps missed hardware deadlines; "
              "use --fps 6 for a control test and check late frames and audio "
              "underruns.", file=sys.stderr)
    elif args.fps > MEASURED_MAX_FPS[fmt]:
        print(f"warning: {args.fps} fps is faster than this format has been "
              f"measured to play ({MEASURED_MAX_FPS[fmt]} fps). It may play "
              f"LATE and drift from the sound -- check LATE FRAMES in the "
              f"player's report.", file=sys.stderr)
    if not args.out:
        args.out = os.path.splitext(os.path.basename(args.input))[0] + ".vid"
    name = os.path.basename(args.out)
    if not name.lower().endswith(".vid"):
        sys.exit(f"{name}: the player only lists files ending in .vid")
    if len(name) > 52 or not name.isascii() or name.startswith("."):
        print(f"warning: {name!r} -- the player shows ASCII names up to 52 "
              f"characters, and skips names starting with '.'; rename it with "
              f"--out if it does not show up", file=sys.stderr)

    check_length(args, *((bm_w, bm_h) if bitmap else (W, H)))
    spill = os.path.dirname(os.path.abspath(args.out))
    if bitmap:
        frames = read_frames(args.input, args.fps, args.seconds, bm_w, bm_h, spill)
    else:
        frames = read_frames(args.input, args.fps, args.seconds, spill=spill)
    n = len(frames)
    print(f"{n} frames at {args.fps} fps, {args.mode} mode"
          + (f" {args.size}" if bitmap else ""))
    raw_bytes = bm_w * bm_h                     # F256BMV2/3: a raw frame
    frame_sectors = (BM_SEC_PIX + raw_bytes // SECTOR if rle else
                     TX5_FRAME_SECTORS if v5 else FRAME_SECTORS if not bitmap else
                     BM_SEC_PIX + bm_w * bm_h // SECTOR if bm_w == BM_W_WIDE
                     else BM_FRAME_SECTORS)

    with tempfile.TemporaryDirectory() as tmp:
        if has_audio(args.input):
            audio = encode_audio(args.input, args.seconds, args.kbps, args.rate, tmp)
        else:
            print("no audio track: the video will play silently")
            audio = b""
            args.kbps = 0
        per_frame = len(audio) / n
        if per_frame + 1 > audio_room:
            sys.exit(f"{per_frame:.0f} audio bytes a frame exceeds {audio_room}: "
                     f"lower --kbps or raise --fps")

        keep_preview = bool(args.preview)
        with mp.Pool() as pool:
            results = []
            budget = round(60 / args.fps)
            if delta:
                starts = scene_starts(frames)
                print(f"{len(starts)} scenes (a fresh palette and two full "
                      f"frames each)")
                bounds = list(zip(starts, starts[1:] + [n]))
                items = ((a, frames[a:b], budget, args.tol, not args.no_fit,
                          args.read_ahead, keep_preview) for a, b in bounds)
                work = (r for scene in pool.imap(bm3_scene, items) for r in scene)
            else:
                work = (pool.imap(bitmap_frame_rle,
                                  ((f, budget, keep_preview) for f in frames),
                                  chunksize=4) if rle else
                        pool.imap(bitmap_frame, ((f, keep_preview) for f in frames),
                                  chunksize=8) if bitmap else
                        pool.imap(convert_frame,
                                  ((i, f, args.glyphs, keep_preview)
                                   for i, f in enumerate(frames)),
                                  chunksize=4))
            for i, r in enumerate(work):
                results.append(r)
                if (i + 1) % 50 == 0 or i + 1 == n:
                    print(f"  converted {i + 1}/{n}", flush=True)

        if rle:
            check_rle_streams(results, args.fps, raw_bytes, wide_rle)
        header = bytearray(SECTOR)
        header[8] = int(args.fps + 0.5)          # display only: +27 paces it
        header[27] = round(60 / args.fps)
        if bitmap:
            header[0:8] = (b"F256BMV3" if delta else b"F256BMV2" if rle
                           else b"F256BMV1")
            header[9], header[10], header[11] = bm_w // 2, bm_h, BM_TOP
        else:
            header[0:8] = b"F256TXV5" if v5 else b"F256TXV4"
            header[9], header[10], header[11] = COLS, ROWS, TOP
        struct.pack_into("<I", header, 12, n)
        header[16] = frame_sectors
        struct.pack_into("<H", header, 17, args.kbps)
        struct.pack_into("<I", header, 19, args.rate)
        struct.pack_into("<I", header, 23, len(audio))
        if rle:
            struct.pack_into("<I", header, 28, sum(
                BM_SEC_PIX + -(-len(r[1]) // SECTOR) for r in results))

        blocks = (sum(BM_SEC_PIX + -(-len(r[1]) // SECTOR) for r in results)
                  if rle else n * frame_sectors)
        if (1 + blocks) * SECTOR > FILE_MAX:
            sys.exit(f"{(1 + blocks) * SECTOR:,} bytes is past FAT32's 4 GB "
                     f"file limit: convert a shorter part with --seconds, or "
                     f"use --delta, a smaller --size or a lower --fps")
        with open(args.out, "wb") as f:
            f.write(header)
            for i, r in enumerate(results):
                pix_sectors = -(-len(r[1]) // SECTOR) if rle else 0
                block = bytearray((BM_SEC_PIX + pix_sectors if rle else
                                   frame_sectors) * SECTOR)
                if bitmap:
                    sections = ((BM_SEC_PAL, r[0]), (BM_SEC_PIX, r[1]))
                else:
                    font, pal, glyphs, colours, _ = r
                    sections = (((TX5_SEC_FONT, font), (TX5_SEC_PAL, pal),
                                 (TX5_SEC_GLYPH, glyphs), (TX5_SEC_COLOUR, colours))
                                if v5 else
                                ((SEC_FONT, font), (SEC_PAL, pal),
                                 (SEC_GLYPH, glyphs), (SEC_COLOUR, colours)))
                # One slice per write: block[o:][:n] = x assigns into a COPY and
                # silently drops the data -- which the first build did.
                for sec, data in sections:
                    o = sec * SECTOR
                    block[o:o + len(data)] = data
                # Audio bytes are spread by the timeline, not rounded per
                # frame, so the two never drift apart.
                a0 = len(audio) * i // n
                a1 = len(audio) * (i + 1) // n
                chunk = audio[a0:a1]
                o = SEC_AUDIO * SECTOR
                struct.pack_into("<H", block, o, len(chunk))
                if rle:
                    struct.pack_into("<BBH", block, o + 2, r[3],
                                     BM_SEC_PIX + pix_sectors, len(r[1]))
                    o += BM2_FRAME_HDR - 2
                block[o + 2:o + 2 + len(chunk)] = chunk
                f.write(block)

        size = os.path.getsize(args.out)
        if delta:
            report_delta(results, args.fps, raw_bytes, args.read_ahead)
        elif rle:
            report_rle(results, args.fps, raw_bytes)
        if rle:
            frame_sectors = (size // SECTOR - 1) / n        # the average
        rate = int(frame_sectors * SECTOR * args.fps)
        print(f"wrote {args.out}: {size:,} bytes, {n / args.fps:.1f} s, "
              f"{rate:,} bytes/s to stream ({rate / 361577:.0%} of the older "
              f"361,577 bytes/s baseline, before current driver optimizations)")
        print(f"audio {args.kbps} kbps {args.rate} Hz, {len(audio):,} bytes, "
              f"max {max(len(audio) * (i + 1) // n - len(audio) * i // n for i in range(n))} "
              f"a frame")

        if args.preview:
            write_preview(args.preview, (r[2] if bitmap else r[4] for r in results), args.fps,
                          os.path.join(tmp, "audio.mp3") if audio else None)

    if not args.no_check:
        checker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_vid.py")
        if os.path.isfile(checker):
            print("checking the file as the player will read it:")
            if subprocess.run([sys.executable, checker, args.out]).returncode:
                sys.exit("the check FAILED -- please report this, with the clip")

    mb = os.path.getsize(args.out) / 1e6
    print(f"""
Done: {args.out}  ({mb:.1f} MB)

Copy it to the ROOT of the F256's SD card from a PC, then run video.pgz on
the F256 and pick it from the list. Copying onto a freshly formatted card, or
one with plenty of free space, keeps the file in one piece -- the player reads
those fastest (it says "ONE MULTI-BLOCK READ" before playing).""")


if __name__ == "__main__":
    main()
