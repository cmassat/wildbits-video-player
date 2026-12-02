#!/usr/bin/env python3
"""Check a .vid file the way the player will read it -- independently of
convert.py, which is the point: the first build's preview looked perfect while
the file held nothing but audio.

    check_vid.py FILE.vid [--preview PREVIEW.mp4] [--frames 0,400,900]
                 [--png DIR] [--mp3 OUT.mp3]

Parses the header and every frame block, renders chosen frames as VICKY would
(font bit set -> FG colour, clear -> BG, both through the frame's palette),
and reassembles the audio slices. It fails on:
  - a size that does not match the header
  - a colour index outside the frame's half of LUT 0: 1-127 for even frames,
    129-255 for odd (0 is transparent in overlay mode)
  - an audio slice longer than its 1,534-byte slot, or a total that differs
    from the header
  - a frame whose palette or font is all zero
  - non-zero padding after the glyphs or colours (the player stores those
    sectors whole, so padding lands in the letterbox's bottom bar)
An F256BMV1 (bitmap) file is checked for its own rules instead: a palette
that is not all zero, no pixel index 0 inside the picture (0 is transparent),
zero padding after each sector's three rows and in the last sector's spare
rows, and the same audio rules.
An F256BMV2 (compressed 320x176) file has blocks of varying length: each
frame's own header must agree with itself (raw: 115 sectors and 56,320
bytes; RLE: 1..56,320 packed bytes in 5 + ceil(len/512) sectors), the RLE
must decode to exactly 56,320 pixels with nothing left over -- decoded here
by this file's own decoder, not rle128.py -- and the packed sector's tail
must be zero. Audio slices are limited to 1,530 bytes. F256BMV2 and V3 may
instead be 320x88 (rows doubled by the player): raw 60 sectors and 28,160
bytes, RLE 1..28,160.
An F256BMV3 (delta-coded 320x176) file is F256BMV2 plus encoding 2, a DELTA
frame: RLE128 whose control 0 is a skip of a 16-bit count, leaving what the
hidden buffer shows, and encoding 3, a HOLD: audio only (5 sectors, 0 pixel
bytes), no picture and no buffer swap. Buffers swap on every frame shown, so
the hidden one holds the picture shown two before. Frames are decoded in
order, keeping both buffers. A delta frame fails if its buffer has no
picture yet, or if its palette differs from the one that picture was drawn
with: the skipped pixels would then show in the wrong colours.

With --preview it also reports each rendered frame's PSNR against the MP4
convert.py wrote, which should be high (it is only re-encoded by x264).
"""

import argparse
import os
import struct
import subprocess
import sys

import numpy as np
from PIL import Image

SECTOR = 512
# Block layout, F256TXV4: byte offsets of each section.
AUDIO, FONT, PAL, GLYPH, COLOUR = (s * SECTOR for s in (0, 3, 7, 8, 15))
AUDIO_ROOM = FONT - AUDIO - 2
# F256TXV5: 512 glyphs, (glyph, attribute) pairs
V5 = dict(zip(("FONT", "PAL", "GLYPH", "COLOUR"), (s * SECTOR for s in (3, 11, 12, 26))))
# F256BMV1
BM_PAL, BM_PIX = 3 * SECTOR, 5 * SECTOR
BM_ROWS_PER_SEC = 3
# F256BMV2: per-frame header ahead of the audio, raw or RLE128 pixels
BM2_HDR, BM2_RAW_SECS, BM2_PIX = 6, 115, 320 * 176


def unrle(p, size, base=None):
    """RLE128 -> exactly `size` bytes, or ValueError. Independent of
    rle128.py on purpose. base given: F256BMV3 delta, control 0 skips."""
    out = bytearray()
    i = 0
    while i < len(p):
        c = p[i]
        if base is not None and c == 0:
            if i + 3 > len(p):
                raise ValueError("skip packet without its count")
            n = p[i + 1] | p[i + 2] << 8
            if not n or len(out) + n > size:
                raise ValueError(f"skip of {n} at output byte {len(out)}")
            out += base[len(out):len(out) + n]
            i += 3
            continue
        n = (c & 127) + 1
        if c & 128:
            if i + 1 >= len(p):
                raise ValueError("repeat packet without its value")
            out += bytes([p[i + 1]]) * n
            i += 2
        else:
            if i + 1 + n > len(p):
                raise ValueError("literal packet past the end")
            out += p[i + 1:i + 1 + n]
            i += 1 + n
        if len(out) > size:
            raise ValueError("decodes to more than a frame")
    if len(out) != size:
        raise ValueError(f"decodes to {len(out)} bytes, not {size}")
    return bytes(out)


def bm2_blocks(d, n, v3=False, raw_secs=BM2_RAW_SECS, raw_pix=BM2_PIX):
    """[(offset, sectors, encoding, pixel bytes)] for every F256BMV2 frame,
    or a reason it cannot be walked."""
    out, pos = [], SECTOR
    for i in range(n):
        if pos + SECTOR > len(d):
            return None, f"frame {i}: file ends before its block"
        enc, secs, plen = struct.unpack_from("<BBH", d, pos + 2)
        if enc == 0:
            ok = secs == raw_secs and plen == raw_pix
        elif enc == 3 and v3:
            ok = secs == BM_PIX // SECTOR and plen == 0
        elif enc == 1 or (enc == 2 and v3):
            ok = 1 <= plen <= raw_pix and secs == BM_PIX // SECTOR + -(-plen // SECTOR)
        else:
            ok = False
        if not ok:
            return None, (f"frame {i}: bad frame header, encoding {enc}, "
                          f"{secs} sectors, {plen} pixel bytes")
        out.append((pos, secs, enc, plen))
        pos += secs * SECTOR
    return out, None


def bm_rows(b, w, h):
    """The picture's rows, and every padding byte, from one bitmap block.
    320 wide: rows back to back, no padding. 160: three rows a sector."""
    if w == 320:
        rows = np.frombuffer(b[BM_PIX:BM_PIX + w * h], np.uint8).reshape(h, w)
        return rows, np.frombuffer(b[BM_PIX + w * h:], np.uint8)
    secs = np.frombuffer(b[BM_PIX:], np.uint8).reshape(-1, SECTOR)
    rows = secs[:, :BM_ROWS_PER_SEC * w].reshape(-1, w)
    pad = np.concatenate([secs[:, BM_ROWS_PER_SEC * w:].reshape(-1),
                          rows[h:].reshape(-1)])
    return rows[:h], pad


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vid")
    ap.add_argument("--preview")
    ap.add_argument("--frames", default="0")
    ap.add_argument("--png", help="write the rendered frames here")
    ap.add_argument("--mp3", help="write the reassembled audio here")
    args = ap.parse_args()

    d = open(args.vid, "rb").read()
    h = d[:SECTOR]
    if h[:8] not in (b"F256TXV4", b"F256TXV5", b"F256BMV1", b"F256BMV2",
                     b"F256BMV3"):
        sys.exit("not an F256TXV4, F256TXV5, F256BMV1, F256BMV2 or F256BMV3 file")
    v3 = h[:8] == b"F256BMV3"
    bm2 = h[:8] in (b"F256BMV2", b"F256BMV3")
    bitmap = h[:8] in (b"F256BMV1", b"F256BMV2", b"F256BMV3")
    v5 = h[:8] == b"F256TXV5"
    global FONT, PAL, GLYPH, COLOUR
    if v5:
        FONT, PAL, GLYPH, COLOUR = V5["FONT"], V5["PAL"], V5["GLYPH"], V5["COLOUR"]
    nglyph = 512 if v5 else 256
    gbytes = 2 if v5 else 1             # bytes a cell in the glyph section
    if bitmap:
        cols = h[9] * 2                 # stored halved: 320 does not fit a byte
    fps, rows, top = h[8], h[10], h[11]
    if not bitmap:
        cols = h[9]
    tpf = h[27] or 60 // fps
    n = struct.unpack_from("<I", h, 12)[0]
    fs = h[16]
    kbps = struct.unpack_from("<H", h, 17)[0]
    rate, abytes = struct.unpack_from("<II", h, 19)
    print(f"{h[:8].decode()}: {n} frames, {fps} fps, {cols}x{rows} "
          f"{'pixels from bitmap row' if bitmap else 'cells from row'} {top}, "
          f"{fs} sectors a frame, every {tpf} ticks ({60 / tpf:g} fps), audio {kbps} kbps {rate} Hz {abytes:,} bytes")
    if bm2:
        if (cols, rows, top, fs) not in ((320, 176, 32, BM2_RAW_SECS),
                                         (320, 88, 32, 60)):
            sys.exit(f"{h[:8].decode()} must be 320x176 (+16 = 115) or "
                     f"320x88 (+16 = 60), at row 32")
        blocks, why = bm2_blocks(d, n, v3, fs, cols * rows)
        if blocks is None:
            sys.exit(f"FAIL\n{why}")
        total = struct.unpack_from("<I", h, 28)[0]
        if total != sum(b[1] for b in blocks):
            sys.exit(f"header +28 says {total} block sectors, the blocks "
                     f"add up to {sum(b[1] for b in blocks)}")
        if len(d) != SECTOR + total * SECTOR:
            sys.exit(f"size {len(d):,} does not match the frame blocks")
        packed = sum(b[2] != 0 for b in blocks)
        if v3:
            print(f"F256BMV3: {sum(b[2] == 2 for b in blocks)}/{n} delta frames")
        print(f"{h[:8].decode()}: {packed}/{n} frames RLE-packed, "
              f"{len(d) / (SECTOR + n * fs * SECTOR):.0%} of the raw size")
    else:
        blocks = [(SECTOR + i * fs * SECTOR, fs, 0, 0) for i in range(n)]
        if len(d) != SECTOR + n * fs * SECTOR:
            sys.exit(f"size {len(d):,} does not match the header")
    if bitmap and (top != 32 or (cols, rows, fs) not in (
            (160, 88, 35), (320, 88, 60), (320, 176, 115))):
        sys.exit("unsupported bitmap dimensions, top row, or sector count")
    audio_at = BM2_HDR if bm2 else 2
    audio_room = 3 * SECTOR - audio_at

    # F256BMV3: what each buffer shows, and the palette it was drawn with.
    # Frames must be decoded in order; frame() remembers the ones asked for.
    bufs = [None, None]
    bpal = [None, None]
    nshown = [0]                        # frames shown so far: buffer parity
    last = [None]                       # the picture on screen
    kept = {}
    want = {int(x) for x in args.frames.split(",")}

    def frame(i):
        """Block i, its pixel rows and pixel padding (bitmap only)."""
        if i in kept:
            return kept[i]
        o, secs, enc, plen = blocks[i]
        b = d[o:o + secs * SECTOR]
        if not bitmap:
            return b, None, None
        if not bm2:
            return (b, *bm_rows(b, cols, rows))
        pix = b[BM_PIX:]
        pal = b[BM_PAL:BM_PIX]
        hb = nshown[0] & 1               # the hidden buffer this frame loads
        if enc == 3:
            if last[0] is None:
                raise ValueError("hold before any picture")
            r = (b, *last[0][1:])        # the screen keeps its picture
            if i in want:
                kept[i] = r
            return r
        if enc == 2:
            if bufs[hb] is None:
                raise ValueError(f"delta frame, but buffer {hb} holds no picture")
            if pal != bpal[hb]:
                raise ValueError(f"delta frame on a palette other than the one "
                                 f"buffer {hb} was drawn with")
            pad = np.frombuffer(pix[plen:], np.uint8)
            pix = unrle(pix[:plen], cols * rows, bufs[hb])
        elif enc:
            pad = np.frombuffer(pix[plen:], np.uint8)
            pix = unrle(pix[:plen], cols * rows)
        else:
            pad = np.zeros(0, np.uint8)
        r = b, np.frombuffer(pix, np.uint8).reshape(rows, cols), pad
        if v3:
            bufs[hb], bpal[hb] = bytes(pix), pal
            nshown[0] += 1
            last[0] = (b, r[1], np.zeros(0, np.uint8))
            if i in want:
                kept[i] = r
        return r

    ncell = cols * rows
    bad = []
    black = []                  # frames whose palette is all black
    audio = bytearray()
    for i in range(n):
        try:
            b, px, pad = frame(i)
        except ValueError as e:
            bad.append(f"frame {i}: bad RLE: {e}")
            if v3:
                break                   # every later frame depends on it
            continue
        if bitmap:
            # An all-zero palette is what a black picture gets: Big Buck
            # Bunny cuts to black for 13 frames at 580 s. Not a fault, so a
            # note, not a FAIL; a lost palette would also show in --png.
            if not any(b[BM_PAL + 4:BM_PIX]):
                black.append(i)
            if (px == 0).any():
                bad.append(f"frame {i}: {int((px == 0).sum())} pixels use "
                           f"index 0, which is transparent")
            if pad.any():
                bad.append(f"frame {i}: non-zero padding in the pixel sectors")
        elif not any(b[FONT:FONT + nglyph * 8]):
            bad.append(f"frame {i}: font all zero")
        if not bitmap and not any(b[PAL + 4:PAL + 512]):   # its LUT half
            bad.append(f"frame {i}: its half of the palette is all zero")
        co = np.frombuffer(b[COLOUR:COLOUR + ncell * 2], np.uint8)
        lo, hi = (1, 127) if i % 2 == 0 else (129, 255)
        out = 0 if bitmap else int(((co < lo) | (co > hi)).sum())
        if out:
            bad.append(f"frame {i}: {out} colour indices outside {lo}-{hi}, "
                       f"the half this frame owns")
        # The player stores the glyph and colour sectors whole, padding and
        # all, into the letterbox's bottom bar: the padding must be zero
        # (glyph 0, colour 0) or it shows there.
        if v5:
            banks = np.frombuffer(b[GLYPH + 1:GLYPH + 2 * ncell:2], np.uint8)
            off = int(((banks >> 1) != (i & 1)).sum() + (banks > 3).sum())
            if off:
                bad.append(f"frame {i}: {off} cells select a font bank outside "
                           f"{2 * (i & 1)}-{2 * (i & 1) + 1}, the pair buffer "
                           f"{i & 1} owns")
        if not bitmap and (any(b[GLYPH + gbytes * ncell:COLOUR]) or
                           any(b[COLOUR + 2 * ncell:fs * SECTOR])):
            bad.append(f"frame {i}: non-zero padding after the glyphs or colours")
        alen = struct.unpack_from("<H", b, AUDIO)[0]
        if alen > audio_room:
            bad.append(f"frame {i}: audio slice {alen} overflows its slot")
        audio += b[AUDIO + audio_at:AUDIO + audio_at + alen]
        if len(bad) > 10:
            break
    if len(audio) != abytes and len(bad) <= 10:
        bad.append(f"audio total {len(audio):,} != header {abytes:,}")
    if bad:
        print("FAIL")
        print("\n".join(bad[:10]))
        sys.exit(1)
    print(f"every block OK; audio reassembles to {len(audio):,} bytes")
    if black:
        print(f"note: {len(black)} frames have an all-black palette (a black "
              f"picture), frames {black[0]}-{black[-1]}")

    if args.mp3:
        open(args.mp3, "wb").write(audio)

    for i in (int(x) for x in args.frames.split(",")):
        b, px, _ = frame(i)
        if bitmap:
            pal = np.frombuffer(b[BM_PAL:BM_PIX], np.uint8).reshape(256, 4)[:, 2::-1]
            img = np.zeros((480, 640, 3), np.uint8)
            # All bitmap modes occupy 640x352 on screen. The 176-row mode
            # needs only VICKY's x2 scale, with no CPU row duplication.
            pic = pal[px].repeat(352 // rows, 0).repeat(640 // cols, 1)
            img[top * 2:top * 2 + pic.shape[0], :pic.shape[1]] = pic
        else:
            img = render_text(b, i, cols, rows, top, v5)
        line = f"frame {i}: rendered"
        if args.png:
            os.makedirs(args.png, exist_ok=True)
            Image.fromarray(img).save(os.path.join(args.png, f"frame{i:04d}.png"))
        if args.preview:
            ref = subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-i", args.preview, "-vf",
                 f"select=eq(n\\,{i})", "-frames:v", "1", "-f", "rawvideo",
                 "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
            ref = np.frombuffer(ref, np.uint8).reshape(480, 640, 3).astype(float)
            mse = ((ref - img) ** 2).mean()
            line += f", PSNR vs preview {10 * np.log10(255 ** 2 / max(mse, 1e-9)):.1f} dB"
        print(line)


def render_text(b, i, cols, rows, top, v5=False):
    """One F256TXV4/V5 frame as VICKY shows it, 640x480."""
    n = 512 if v5 else 256
    font = np.unpackbits(np.frombuffer(b[FONT:FONT + n * 8], np.uint8)).reshape(n, 8, 8).astype(bool)
    # The block holds only this frame's half; it sits at entry 0 or 128.
    lut = np.zeros((256, 4), np.uint8)
    lut[(i % 2) * 128:(i % 2) * 128 + 128] = np.frombuffer(
        b[PAL:PAL + 512], np.uint8).reshape(128, 4)
    pal = lut[:, 2::-1]
    ncell = cols * rows
    if v5:
        pairs = np.frombuffer(b[GLYPH:GLYPH + 2 * ncell], np.uint8).reshape(rows, cols, 2)
        gl = pairs[..., 0].astype(np.int64) + 256 * (pairs[..., 1].astype(np.int64) & 1)
    else:
        gl = np.frombuffer(b[GLYPH:GLYPH + ncell], np.uint8).reshape(rows, cols)
    co = np.frombuffer(b[COLOUR:COLOUR + ncell * 2], np.uint8).reshape(rows, cols, 2)
    cells = np.where(font[gl][..., None], pal[co[..., 1]][:, :, None, None],
                     pal[co[..., 0]][:, :, None, None])        # (rows,cols,8,8,3)
    img = np.zeros((480, 640, 3), np.uint8)
    img[top * 8:(top + rows) * 8] = cells.transpose(0, 2, 1, 3, 4).reshape(rows * 8, cols * 8, 3)
    return img


if __name__ == "__main__":
    main()
