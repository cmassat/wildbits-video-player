#!/usr/bin/env python3
"""Preview a TILEMAP video format for the F256K2, without any assembly.

    python3 tiles_preview.py CLIP --preview OUT.mp4 [--seconds 30] [--budget 64]

EXPERIMENT (2026-11-20). Writes only an MP4 of what the F256 would show, and
prints what the format would cost to stream. Nothing plays this yet.

THE IDEA. VICKY draws a 320x240 tile layer from 8x8 tiles in full 8-bit
colour (not 2 colours a cell, as memory text). A map cell is 2 bytes: tile
number and tileset (3 bits), so 8 tilesets x 256 = 2,048 tiles are on hand.
VICKY's 2x output makes the 40x22-tile picture the same 640x352 box as the
other formats, at the full 320x176, no doubling and no CPU drawing.

A video becomes a CODEBOOK of tiles that persists across frames, plus a map
per frame:

  - frame 0 loads every tile it needs (a keyframe, before playback starts)
  - every later frame sends its whole map (40x22 x 2 = 1,760 bytes) and at
    most --budget new tiles (64 bytes each, plus a 2-byte slot number). The
    cells the codebook matches worst get them.
  - a new tile replaces the least-recently-used slot that the frame on screen
    does NOT use, so it can load while that frame is showing.

ONE PALETTE FOR THE WHOLE CLIP: tiles hold palette indices, so changing the
palette would recolour every stored tile. That costs colour (measured on
tigger at 320x88: 5.7 dB median against a palette per frame). A palette per
scene, with the codebook rebuilt at each cut, is a later refinement.

Scene cuts are the weak spot: a cut needs hundreds of new tiles and gets
--budget a frame, so it resolves over a few frames ("blocky catch-up").
--cut-budget lets a cut take more, which a player with read-ahead could
afford.
"""

import argparse
import multiprocessing as mp
import os
import sys
import tempfile

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convert as cv                                    # noqa: E402

TW, TH = 40, 22                     # tiles across and down
T = 8                               # tile size, bitmap pixels
PW, PH = TW * T, TH * T             # 320 x 176
NCELL = TW * TH                     # 880
SLOTS = 2048                        # 8 tilesets x 256
SECTOR = 512
MAP_BYTES = NCELL * 2
TICK_CYCLES = 209874                # measured, tests/e2e/cpu_speed
CYCLES_PER_BYTE = 41                # text mode's frame load, 2.87 ticks / 29 sectors


def cells_of(img):
    """(176,320,C) -> (880, 64*C) one row per tile, row-major tiles."""
    c = img.shape[2]
    return (img.reshape(TH, T, TW, T, c).transpose(0, 2, 1, 3, 4)
               .reshape(NCELL, T * T * c))


def image_of(cells, c=3):
    return (cells.reshape(TH, TW, T, T, c).transpose(0, 2, 1, 3, 4)
                 .reshape(PH, PW, c))


def clip_palette(frames, colours=255):
    """One palette from a mosaic of frames across the clip."""
    step = max(1, len(frames) // 120)
    mosaic = np.concatenate(list(frames[::step]), 0)
    return Image.fromarray(mosaic).quantize(colours, method=Image.Quantize.MEDIANCUT,
                                            kmeans=2)


def quantize(item):
    frame, pal_img, dither = item
    q = Image.fromarray(frame).quantize(
        palette=pal_img,
        dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE)
    return np.asarray(q)


class Codebook:
    def __init__(self):
        self.rgb = np.zeros((SLOTS, T * T * 3), np.float32)   # what VICKY draws
        self.sq = np.zeros(SLOTS, np.float32)                 # |tile|^2
        self.valid = np.zeros(SLOTS, bool)
        self.last = np.full(SLOTS, -1, np.int64)              # frame last shown

    def nearest(self, target):
        """Best valid slot for each cell, and its squared error."""
        idx = np.flatnonzero(self.valid)
        t2 = (target ** 2).sum(1)
        d = t2[:, None] - 2 * target @ self.rgb[idx].T + self.sq[idx][None]
        best = d.argmin(1)
        return idx[best], np.maximum(d[np.arange(len(target)), best], 0)

    def put(self, slot, rgb):
        self.rgb[slot] = rgb
        self.sq[slot] = (rgb ** 2).sum()
        self.valid[slot] = True


def encode(frames, qframes, rgbpal, budget, cut_budget, cut_db):
    """Run the codebook over the clip. Returns per-frame pictures as the
    F256 would show them, and how many new tiles each frame carried."""
    book = Codebook()
    shown = []
    sent = []
    prev_map = np.zeros(NCELL, np.int64)
    for i, (src, q) in enumerate(zip(frames, qframes)):
        target = cells_of(src.astype(np.float32))           # what we want
        tiles = cells_of(rgbpal[q].astype(np.float32))      # quantized cells
        if i == 0:
            # Keyframe: every cell its own tile (identical ones shared).
            uniq, inv = np.unique(cells_of(q[..., None]), axis=0, return_inverse=True)
            first = np.zeros(len(uniq), np.int64)
            first[inv[::-1]] = np.arange(NCELL)[::-1]
            for s, cell in enumerate(first):
                book.put(s, tiles[cell])
            m = inv.reshape(-1).astype(np.int64)
            n_new = len(uniq)
        else:
            m, err = book.nearest(target)
            # A cut: the codebook matches this frame far worse than the last.
            mse = err.mean() / (T * T * 3)
            psnr = 10 * np.log10(255 ** 2 / max(mse, 1e-9))
            allow = cut_budget if psnr < cut_db else budget
            # Slots free to overwrite: not on screen now, oldest first.
            busy = np.zeros(SLOTS, bool)
            busy[prev_map] = True
            free = np.flatnonzero(~busy)
            free = free[np.argsort(book.last[free], kind="stable")]
            worst = np.argsort(-err)[:min(allow, len(free))]
            worst = worst[err[worst] > 0]
            for cell, slot in zip(worst, free):
                book.put(slot, tiles[cell])
            n_new = len(worst)
            if n_new:
                m, _ = book.nearest(target)                 # all cells may use them
        book.last[m] = i
        prev_map = m
        shown.append(image_of(book.rgb[m]).clip(0, 255).astype(np.uint8))
        sent.append(n_new)
        if (i + 1) % 100 == 0:
            print(f"  encoded {i + 1}/{len(frames)}", flush=True)
    return shown, sent


def psnr(a, b):
    mse = ((a.astype(np.float32) - b) ** 2).mean()
    return 10 * np.log10(255 ** 2 / max(mse, 1e-9))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--preview", required=True)
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--fps", type=float, default=15, choices=cv.FPS_CHOICES)
    ap.add_argument("--budget", type=int, default=64,
                    help="new tiles a frame (default 64)")
    ap.add_argument("--cut-budget", type=int,
                    help="new tiles a frame at a scene cut (default = --budget)")
    ap.add_argument("--cut-db", type=float, default=24,
                    help="a frame the codebook matches below this PSNR is a cut")
    ap.add_argument("--dither", action="store_true")
    ap.add_argument("--kbps", type=int)
    args = ap.parse_args()
    cut_budget = args.cut_budget or args.budget
    if args.fps == int(args.fps):
        args.fps = int(args.fps)

    frames = cv.read_frames(args.input, args.fps, args.seconds, PW, PH)
    n = len(frames)
    print(f"{n} frames at {args.fps} fps, {PW}x{PH} as {TW}x{TH} tiles of {T}x{T}, "
          f"{SLOTS} slots, budget {args.budget} a frame"
          + (f", {cut_budget} at a cut" if cut_budget != args.budget else ""))
    pal_img = clip_palette(frames)
    flat = pal_img.getpalette()[:768]
    rgbpal = np.array(flat + [0] * (768 - len(flat)), np.uint8).reshape(256, 3)
    with mp.Pool() as pool:
        qframes = pool.map(quantize, [(f, pal_img, args.dither) for f in frames],
                           chunksize=16)

    shown, sent = encode(frames, qframes, rgbpal, args.budget, cut_budget, args.cut_db)

    p_tiles = np.array([psnr(s, f) for s, f in zip(shown, frames)])
    p_pal = np.array([psnr(rgbpal[q], f) for q, f in zip(qframes, frames)])
    # The 320x88 bitmap, for reference: half the rows, each shown twice.
    p_wide = np.array([psnr(f[::2].repeat(2, 0), f) for f in frames])
    print(f"PSNR against the source at 320x176 (mean / worst frame):")
    print(f"  tiles                    {p_tiles.mean():5.1f} / {p_tiles.min():5.1f} dB")
    print(f"  clip palette, no tiling  {p_pal.mean():5.1f} / {p_pal.min():5.1f} dB  "
          f"(the palette's share of the loss)")
    print(f"  320x88 rows doubled      {p_wide.mean():5.1f} / {p_wide.min():5.1f} dB  "
          f"(resolution only, before its palette)")

    kbps = args.kbps or cv.fitting_kbps(args.fps)
    audio_sec = 3
    later = np.array(sent[1:]) if n > 1 else np.zeros(1)
    def sectors(k):
        return audio_sec + -(-(MAP_BYTES + k * (64 + 2)) // SECTOR)
    typical = sectors(args.budget)
    worst = sectors(int(later.max()))
    print(f"keyframe: {sent[0]} tiles ({sent[0] * 64:,} bytes, loaded before play)")
    print(f"new tiles a frame after it: mean {later.mean():.1f}, max {int(later.max())}; "
          f"frames at the full budget: {int((later >= args.budget).sum())} of {n - 1}")
    print(f"a full-budget frame is {typical} sectors ({audio_sec} audio + map + tiles); "
          f"the largest {worst}. Text mode is {cv.FRAME_SECTORS}, 320x88 is 60")
    print(f"at {args.fps} fps: {typical * SECTOR * args.fps:,.0f} bytes/s, "
          f"~{typical * SECTOR * CYCLES_PER_BYTE / TICK_CYCLES:.2f} ticks to read at "
          f"text mode's measured ~{CYCLES_PER_BYTE} cycles/byte, of {60 / args.fps:g}")

    with tempfile.TemporaryDirectory() as tmp:
        mp3 = None
        if cv.has_audio(args.input):
            cv.encode_audio(args.input, args.seconds, kbps, 48000, tmp)
            mp3 = os.path.join(tmp, "audio.mp3")
        cv.write_preview(args.preview, (s.repeat(2, 0).repeat(2, 1) for s in shown),
                         args.fps, mp3)


if __name__ == "__main__":
    main()
