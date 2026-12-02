#!/usr/bin/env python3
"""Can LOSSY preprocessing make busy clips fit 320x176 at 10 fps?

    python3 lossy_study.py CLIP [--seconds 60] [--fps 10] [--preview DIR]

STUDY (2026-11-21). Nothing plays this. Every scheme is scored with the
hardware-calibrated cost model in rle128.py (SD read + RLE decode, plus
convert.py's BM2_OTHER_TICKS), against a 6-tick budget at 10 fps.

Schemes (all 320x176, 255 colours unless named):
  base        per-frame palette, exact RLE min_run 10 -- what convert.py --rle
              does today. Calibration: Tigger measured ~8.86 ticks raw.
  dn-L/M/H    the source denoised by ffmpeg (hqdn3d light/medium/heavy)
              before quantising. PLAYER UNCHANGED: still exact RLE.
  dnH-64/32   heavy denoise and fewer colours. Player unchanged.
  skip-T      heavy denoise, one palette per scene, and a new SKIP packet:
              a pixel within T (RGB distance) of what that buffer already
              shows (frame n-2, closed loop) is left alone. Needs a decoder
              change; a skip costs 3 bytes and CYC_SKIP_PACKET cycles.

PSNR is against the undenoised source at 320x176.
"""

import argparse
import multiprocessing as mp
import os
import subprocess
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convert as cv                                    # noqa: E402
import rle128                                           # noqa: E402

PW, PH = 320, 176
BUDGET = 6.0
CYC_SKIP_PACKET = rle128.CYC_SKIP_PACKET   # measured, rle_bench 2026-11-21
MIN_SKIP = 8                         # shorter unchanged stretches are sent

DENOISE = {"L": "hqdn3d=3:2:4:3", "M": "hqdn3d=6:4:8:6", "H": "hqdn3d=10:8:14:10"}


def read(path, fps, seconds, extra="", start=0):
    cmd = ["ffmpeg", "-loglevel", "error", "-ss", str(start), "-i", path, "-t", str(seconds),
           "-vf", f"fps={fps},{cv.fit_filter(path)},scale={PW}:{PH}:flags=area"
           + (f",{extra}" if extra else ""),
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, check=True, capture_output=True).stdout
    n = len(raw) // (PW * PH * 3)
    return np.frombuffer(raw[: n * PW * PH * 3], np.uint8).reshape(n, PH, PW, 3)


def quant(rgb, colours=255, palette_img=None):
    """-> (indices (h,w) uint8 1..255, rgb palette (256,3) with row 0 black)."""
    im = Image.fromarray(rgb)
    if palette_img is None:
        q = im.quantize(colours, method=Image.Quantize.MEDIANCUT, kmeans=2,
                        dither=Image.Dither.NONE)
    else:
        q = im.quantize(palette=palette_img, dither=Image.Dither.NONE)
    idx = np.asarray(q).astype(np.uint16) + 1
    pal = np.array(q.getpalette()[: 3 * 255], np.uint8).reshape(-1, 3)
    pal = np.vstack([np.zeros((1, 3), np.uint8), pal,
                     np.zeros((256 - 1 - len(pal), 3), np.uint8)])
    return idx.astype(np.uint8), pal


def psnr(a, b):
    mse = ((a.astype(np.float32) - b.astype(np.float32)) ** 2).mean()
    return 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)


def score_spatial(item):
    """Per-frame palette + exact RLE. -> (ticks, packed bytes, psnr, shown)."""
    src, ref, colours = item
    idx, pal = quant(src, colours)
    pix = idx.tobytes()
    packed = rle128.encode(pix, rle128.PLAYER_MIN_RUN)
    t = min(rle128.packed_ticks(packed), rle128.raw_ticks(len(pix)))
    shown = pal[idx]
    return t + cv.BM2_OTHER_TICKS, min(len(packed), len(pix)), psnr(shown, ref), shown


def runs(mask):
    """Start/length of each run of True in a 1-D bool array."""
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    s = np.flatnonzero(d == 1)
    return s, np.flatnonzero(d == -1) - s


def scenes(frames, thresh=40.0):
    """Frame numbers that start a scene (mean abs diff of a small thumbnail)."""
    small = frames[:, ::8, ::8].astype(np.float32)
    d = np.abs(np.diff(small, axis=0)).mean((1, 2, 3))
    return [0] + [i + 1 for i in np.flatnonzero(d > thresh)]


def score_skip(frames, ref_frames, tol, interlace=False):
    """Scene palettes + temporal skip against frame n-2, closed loop.
    -> per-frame (ticks, bytes, psnr) and shown frames."""
    cuts = scenes(frames) + [len(frames)]
    out, shown_all = [], []
    for a, b in zip(cuts, cuts[1:]):
        step = max(1, (b - a) // 30)
        mosaic = np.concatenate(list(frames[a:b:step]), 0)
        _, pal = quant(mosaic)
        pimg = Image.new("P", (1, 1))
        pimg.putpalette(pal[1:].reshape(-1).tolist())
        buf = [None, None]                    # what each buffer shows (indices)
        for i in range(a, b):
            idx, _ = quant(frames[i], palette_img=pimg)
            prev = buf[(i - a) & 1]
            if prev is None:                  # first frame on this buffer: full
                pix = idx.tobytes()
                packed = rle128.encode(pix, rle128.PLAYER_MIN_RUN)
                t = min(rle128.packed_ticks(packed), rle128.raw_ticks(len(pix)))
                nbytes = min(len(packed), len(pix))
                new = idx
            else:
                f = frames[i].reshape(-1, 3).astype(np.int32)
                old = pal[prev.reshape(-1)].astype(np.int32)
                same = ((f - old) ** 2).sum(1) <= tol * tol
                if interlace:     # send only this frame's field: each buffer
                    field = ((i - a) >> 1) & 1   # alternates even/odd rows
                    rows = same.reshape(PH, PW)
                    rows[1 - field::2] = True
                s, n = runs(same)
                keep = n >= MIN_SKIP
                skip = np.zeros(same.size, bool)
                for st, ln in zip(s[keep], n[keep]):
                    skip[st:st + ln] = True
                flat = idx.reshape(-1)
                cyc, nbytes = 0.0, 0
                cs, cn = runs(~skip)              # changed stretches, sent RLE
                for st, ln in zip(cs, cn):
                    packed = rle128.encode(flat[st:st + ln].tobytes(),
                                           rle128.PLAYER_MIN_RUN)
                    cyc += rle128.decode_ticks(packed) * rle128.TICK_CYCLES
                    nbytes += len(packed)
                nskip = int(keep.sum())
                cyc += nskip * CYC_SKIP_PACKET
                nbytes += nskip * 3                  # token + 16-bit count
                t = -(-nbytes // 512) * rle128.SECTOR_TICKS + cyc / rle128.TICK_CYCLES
                new = np.where(skip, prev.reshape(-1), flat).reshape(PH, PW)
            buf[(i - a) & 1] = new
            shown = pal[new]
            out.append((t + cv.BM2_OTHER_TICKS, nbytes, psnr(shown, ref_frames[i])))
            shown_all.append(shown)
    return out, shown_all


def report(name, rows):
    t = np.array([r[0] for r in rows])
    b = np.array([r[1] for r in rows])
    p = np.array([r[2] for r in rows])
    print(f"{name:10s} avg {t.mean():5.2f}  p95 {np.percentile(t, 95):5.2f}  "
          f"max {t.max():5.2f}  over6 {int((t > BUDGET).sum()):4d}/{len(t)}  "
          f"bytes {int(b.mean()):6d}  psnr {np.median(p):5.1f} dB", flush=True)


def write_mp4(path, frames, fps):
    h, w = PH * 2, PW * 2
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
                          "-i", "-", "-c:v", "libx264", "-crf", "16",
                          "-pix_fmt", "yuv420p", path], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.repeat(2, 0).repeat(2, 1).tobytes())
    p.stdin.close()
    p.wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--fps", type=int, default=10)
    ap.add_argument("--start", type=float, default=0)
    ap.add_argument("--skip-src", choices=("dnH", "ref"), default="dnH",
                    help="what skip-T quantises: heavy denoise, or the source as is")
    ap.add_argument("--quick", action="store_true", help="base and skip-T only")
    ap.add_argument("--interlace", action="store_true",
                    help="also score il-T: skip-T sending only every other row")
    ap.add_argument("--preview", help="write one MP4 per scheme into this dir")
    ap.add_argument("--skip-tol", type=int, nargs="*", default=[12, 20, 30])
    args = ap.parse_args()

    ref = read(args.clip, args.fps, args.seconds, start=args.start)
    print(f"{args.clip}: {len(ref)} frames", flush=True)
    keys = ["H"] if args.skip_src == "dnH" else []
    if not args.quick:
        keys = list(DENOISE)
    dn = {k: read(args.clip, args.fps, args.seconds, v, args.start) for k in keys
          for v in [DENOISE[k]]}

    jobs = [("base", ref, 255)]
    if not args.quick:
        jobs += [(f"dn-{k}", dn[k], 255) for k in DENOISE] + \
                [("dnH-64", dn["H"], 64), ("dnH-32", dn["H"], 32)]
    shown = {}
    with mp.Pool() as pool:
        for name, frames, colours in jobs:
            res = pool.map(score_spatial, [(f, r, colours) for f, r in zip(frames, ref)],
                           chunksize=4)
            report(name, res)
            shown[name] = [r[3] for r in res]
        tols = args.skip_tol
        src = dn["H"] if args.skip_src == "dnH" else ref
        modes = [False, True] if args.interlace else [False]
        skip_res = pool.starmap(score_skip, [(src, ref, t, il) for il in modes
                                             for t in tols])
    names = [f"{'il' if il else 'skip'}-{t}" for il in modes for t in tols]
    for name, (rows, sh) in zip(names, skip_res):
        report(name, rows)
        shown[name] = sh

    if args.preview:
        os.makedirs(args.preview, exist_ok=True)
        stem = os.path.splitext(os.path.basename(args.clip))[0][:12]
        for name, frames in shown.items():
            write_mp4(os.path.join(args.preview, f"{stem}-{name}.mp4"), frames, args.fps)
        print("previews in", args.preview)


if __name__ == "__main__":
    main()
