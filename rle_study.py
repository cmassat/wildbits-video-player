#!/usr/bin/env python3
"""Sample 320x176 frames, measure RLE128, and write a raw/RLE SD benchmark file.

--skip-clips adds SKIP-MODE cases (F256BMV3) after the ordinary ones: frame
t coded against frame t - 0.2 s (two frames back at 10 fps, what the
player's other buffer shows), both on frame t's palette. A pixel within
--skip-tol (RGB distance) of the old one, in a stretch of MIN_SKIP+, is
skipped. The record's reference has 0 where the stream skips: the bench
zeroes the output first, and pixel indices are never 0. Record byte 64 is 1.
"""

import argparse
import csv
import json
from pathlib import Path
import struct
import subprocess

import numpy as np
import convert
from PIL import Image
from rle128 import encode, decode, encode_skip, PLAYER_MIN_RUN

SECTOR = 512
RAW_SIZE = 320 * 176
MAGIC = b"F256RLE1"
MIN_SKIP = 8
REC_FLAGS = 64


def frame_rgb(path, timestamp, fit):
    result = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", str(timestamp), "-i", str(path),
         "-frames:v", "1", "-vf", fit + ",scale=320:176:flags=area",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True)
    if len(result.stdout) != RAW_SIZE * 3:
        raise ValueError(f"could not decode one frame at {timestamp:g}s: {path}")
    return np.frombuffer(result.stdout, np.uint8).reshape(176, 320, 3)


def skip_sample(path, timestamp, fit, tol):
    """-> (packed skip stream, reference with 0 where it skips)."""
    old_rgb = frame_rgb(path, max(0.0, timestamp - 0.2), fit)
    rgb = frame_rgb(path, timestamp, fit)
    q = Image.fromarray(rgb).quantize(colors=255, method=Image.Quantize.MEDIANCUT,
                                      kmeans=2, dither=Image.Dither.NONE)
    new = np.asarray(q).astype(np.int32) + 1
    old = np.asarray(Image.fromarray(old_rgb).quantize(
        palette=q, dither=Image.Dither.NONE)).astype(np.int32) + 1
    pal = np.vstack([np.zeros((1, 3)),
                     np.array(q.getpalette()[: 3 * 255]).reshape(-1, 3)])
    shown = pal[old.reshape(-1)]
    near = ((rgb.reshape(-1, 3) - shown) ** 2).sum(1) <= tol * tol
    pixels = new.astype(np.uint8).tobytes()
    packed = encode_skip(pixels, near.tolist(), PLAYER_MIN_RUN, MIN_SKIP)
    return packed, decode(packed, RAW_SIZE, bytes(RAW_SIZE))


def sample(path, timestamp, fit):
    result = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-ss",
            str(timestamp),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            fit + ",scale=320:176:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        check=True,
        capture_output=True,
    )
    if len(result.stdout) != RAW_SIZE * 3:
        raise ValueError(f"could not decode one frame at {timestamp:g}s: {path}")
    rgb = np.frombuffer(result.stdout, np.uint8).reshape(176, 320, 3)
    return convert.bitmap_frame(rgb)[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("clips", nargs="+", type=Path)
    ap.add_argument(
        "--samples", type=int, default=6, help="evenly distributed frames per clip"
    )
    ap.add_argument(
        "--repeats", type=int, default=8, help="copies per hardware timing row (1..16)"
    )
    ap.add_argument("--out-dir", type=Path, default=Path("build/rle-study"))
    ap.add_argument("--skip-clips", nargs="*", type=Path, default=[],
                    help="clips for skip-mode cases, --samples each")
    ap.add_argument("--skip-tol", type=float, default=16,
                    help="RGB distance a skipped pixel may be off by (0: exact)")
    args = ap.parse_args()
    total = args.samples * (len(args.clips) + len(args.skip_clips))
    if not 1 <= total <= 64 or not 1 <= args.repeats <= 16:
        ap.error("use 1..64 total samples and 1..16 repeats")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    header = bytearray(512)
    header[:8] = MAGIC
    struct.pack_into(
        "<HHHHI",
        header,
        8,
        total,
        args.repeats,
        320,
        176,
        RAW_SIZE,
    )
    rows = []
    with (args.out_dir / "rlebench.dat").open("wb") as out:
        out.write(header)
        jobs = [(c, False) for c in args.clips] + [(c, True) for c in args.skip_clips]
        for clip_id, (clip, skips) in enumerate(jobs):
            duration = float(
                subprocess.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration",
                        "-of",
                        "csv=p=0",
                        str(clip),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            )
            fit = convert.fit_filter(str(clip))
            for sample_id in range(args.samples):
                timestamp = duration * (sample_id + 0.5) / args.samples
                if skips:
                    packed, raw = skip_sample(clip, timestamp, fit, args.skip_tol)
                    assert decode(packed, RAW_SIZE, bytes(RAW_SIZE)) == raw
                else:
                    raw = sample(clip, timestamp, fit)
                    packed = encode(raw)
                    assert decode(packed, RAW_SIZE) == raw
                assert len(raw) == RAW_SIZE
                sectors = (len(packed) + 511) // 512
                record = bytearray(512)
                record[:8] = b"RLEFRAME"
                struct.pack_into(
                    "<HHIH", record, 8, len(rows), clip_id, len(packed), sectors
                )
                label = f"{clip_id + 1}:{timestamp:.1f}s".encode("ascii")
                record[18 : 18 + len(label)] = label
                record[REC_FLAGS] = 1 if skips else 0
                out.write(record)
                for _ in range(args.repeats):
                    out.write(raw)
                padded = packed + bytes(sectors * 512 - len(packed))
                for _ in range(args.repeats):
                    out.write(padded)
                row = dict(
                    id=len(rows),
                    clip=str(clip),
                    time_seconds=round(timestamp, 6),
                    raw_bytes=len(raw),
                    packed_bytes=len(packed),
                    packed_sectors=sectors,
                    skips=skips,
                    ratio=round(len(packed) / len(raw), 6),
                )
                rows.append(row)
                print(
                    f"{row['id']:02d} {clip.name[:16]:16s} {timestamp:7.1f}s: {len(packed):5d} bytes, {len(packed) / len(raw):6.1%}, {sectors:3d} sectors",
                    flush=True,
                )
    with (args.out_dir / "samples.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summaries = []
    for clip, skips in jobs:
        subset = [r for r in rows if r["clip"] == str(clip) and r["skips"] == skips]
        summary = dict(
            clip=str(clip),
            skips=skips,
            samples=len(subset),
            average_bytes=round(
                sum(r["packed_bytes"] for r in subset) / len(subset), 1
            ),
            worst_bytes=max(r["packed_bytes"] for r in subset),
            average_sectors=round(
                sum(r["packed_sectors"] for r in subset) / len(subset), 2
            ),
            worst_sectors=max(r["packed_sectors"] for r in subset),
        )
        summaries.append(summary)
        print(json.dumps(summary), flush=True)
    (args.out_dir / "summary.json").write_text(
        json.dumps(
            dict(
                repeats=args.repeats,
                raw_bytes=RAW_SIZE,
                samples=rows,
                summaries=summaries,
            ),
            indent=2,
        )
        + "\n"
    )
    print(f"Benchmark dataset: {args.out_dir / 'rlebench.dat'}")


if __name__ == "__main__":
    main()
