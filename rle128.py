"""Lossless RLE128: 1..128-byte literal packets or repeated-byte packets.

Control 0..127: copy control+1 literal bytes.
Control 128..255: repeat the following byte (control&127)+1 times.
There are no terminators or no-op codes; lengths bound every frame.

SKIP MODE (F256BMV3, 2026-11-21). Control 0 is instead a SKIP: the next two
bytes are a little-endian count 1..65535 of output bytes to leave as they
are -- whatever that buffer already shows. A one-byte literal, which control
0 meant, is sent as a one-byte repeat (control 128), the same two bytes.
Streams without skip mode are unchanged, so F256BMV2 files still decode.
"""

import os

SKIP = 0
SKIP_MAX = 0xFFFF


# Shortest run the player's encoder repeats. A repeat packet costs ~180
# cycles of decode overhead plus 2 bytes read (~61 cycles of SD time), while
# a literal byte costs ~4.6 + 30.7; below ~10 a run is cheaper as literals.
# Scored over all of Bad Apple at 10 fps with the current decoder (README,
# "Repeat threshold"): 3 -> 10 takes the worst frame 10.09 -> 7.33 ticks and
# frames over budget 114 -> 79, for 12% more bytes. The default stays 3, the
# encoding rle_bench.pgz was measured with.
PLAYER_MIN_RUN = 10


def encode(data: bytes, min_run: int = 3) -> bytes:
    """min_run: the shortest run stored as a repeat packet (>= 2)."""
    out = bytearray()
    i = 0
    while i < len(data):
        run = 1
        while run < 128 and i + run < len(data) and data[i + run] == data[i]:
            run += 1
        if run >= min_run:
            out.extend((128 | (run - 1), data[i]))
            i += run
            continue
        start = i
        while i < len(data) and i - start < 128:
            run = 1
            while run < 128 and i + run < len(data) and data[i + run] == data[i]:
                run += 1
            if run >= min_run:
                break
            i += min(run, 128 - (i - start))
        out.append(i - start - 1)
        out.extend(data[start:i])
    return bytes(out)


def decode(data: bytes, expected_size: int, base: bytes = None) -> bytes:
    """base given: skip mode, and skipped bytes come from base."""
    out = bytearray()
    i = 0
    while i < len(data):
        control = data[i]
        i += 1
        if base is not None and control == SKIP:
            if i + 2 > len(data):
                raise ValueError("truncated skip packet")
            count = data[i] | data[i + 1] << 8
            i += 2
            if count == 0:
                raise ValueError("empty skip packet")
            if len(out) + count > expected_size:
                raise ValueError("decoded frame exceeds expected size")
            out.extend(base[len(out) : len(out) + count])
            continue
        count = (control & 127) + 1
        if len(out) + count > expected_size:
            raise ValueError("decoded frame exceeds expected size")
        if control & 128:
            if i == len(data):
                raise ValueError("missing repeat value")
            out.extend(bytes((data[i],)) * count)
            i += 1
        else:
            if i + count > len(data):
                raise ValueError("truncated literal packet")
            out.extend(data[i : i + count])
            i += count
    if len(out) != expected_size:
        raise ValueError("decoded frame is short")
    return bytes(out)


def encode_skip(data: bytes, skip, min_run: int = 3, min_skip: int = 1) -> bytes:
    """Skip mode. skip[i] true: output byte i may be left as it is. Only
    stretches of min_skip+ become skip packets; shorter ones are sent."""
    n = len(data)
    out = bytearray()
    i = 0
    send_from = 0

    def send(a, b):
        packed = encode(data[a:b], min_run)
        j = 0
        while j < len(packed):            # no control 0: a 1-byte literal
            c = packed[j]                 # becomes a 1-byte repeat
            if c & 128:
                out.extend(packed[j : j + 2])
                j += 2
            elif c == 0:
                out.extend((128, packed[j + 1]))
                j += 2
            else:
                out.extend(packed[j : j + 2 + c])
                j += 2 + c

    while i < n:
        if not skip[i]:
            i += 1
            continue
        j = i
        while j < n and skip[j]:
            j += 1
        if j - i >= min_skip:
            if send_from < i:
                send(send_from, i)
            k = i
            while k < j:
                m = min(j - k, SKIP_MAX)
                out.extend((SKIP, m & 255, m >> 8))
                k += m
            send_from = j
        i = j
    if send_from < n:
        send(send_from, n)
    return bytes(out)


# ---- what a packed frame costs the player ---------------------------------
# Fitted 2026-11-21 to 24 frames measured on hardware by rle_bench.pgz
# (screenshot 8f69aee9; README, "Skip packets"): 12 plain RLE (Bad Apple,
# Sintel) and 12 skip-mode (Bad Apple, Tigger). Least squares, in cycles:
#   literal packet 100, literal byte 7.08 (MVN is 7 on paper),
#   repeat packet 193, repeat byte 10.4 (runs < 16) / 5.30 (16-bit fill),
#   skip packet 145.
# The earlier 12-frame fit gave 4.17 a literal byte; that table had few
# literal-heavy frames, and the model ran ~0.3 ticks fast on Tigger's.
# Each is rounded UP ~10% so the estimate errs slow: it decides raw-or-RLE
# per frame, and a frame wrongly packed costs more than one wrongly left raw.
TICK_CYCLES = 209874                    # one 60 Hz tick, tests/e2e/cpu_speed
SECTOR_TICKS = 0.075                    # 110 raw pixel sectors read in 8.25
# The 25 MHz SPI core (2026-11-30) with SD_WAIT = 0: a byte is 5 cycles on
# the wire, so read loops are CPU-bound. read_block_to is 16.75 cycles a
# byte by count; tests/e2e/sd_speed E measured 20.6 a byte with the block
# overhead (610,820 B/s), 0.0503 ticks a sector. MEASURED 2026-11-30 on
# hardware: raw 320x176 tig176_75.vid FRAME LOAD avg = max 5.39 ticks for
# 115 sectors, so 5.39 = 115 s + 0.235 (ISR) gives 0.0448 (18.4 cyc/B).
# convert.py --sd-core 25 selects these through F256_SD_CORE, which the
# pool's workers inherit.
SD_CORE_25 = os.environ.get("F256_SD_CORE") == "25"
if SD_CORE_25:
    SECTOR_TICKS = 0.045
CYC_LIT_PACKET, CYC_LIT_BYTE = 110, 7.8
CYC_REP_PACKET, CYC_REP_BYTE = 212, 11.5
FAST_FILL = 16                          # runs this long take the 16-bit fill
CYC_FAST_BYTE = 5.8
CYC_SKIP_PACKET = 160


def packet_stats(packed: bytes, skips: bool = False):
    """(literal packets, literal bytes, repeat packets, repeat bytes,
    skip packets)."""
    lp = lb = rp = rb = sp = 0
    i = 0
    while i < len(packed):
        if skips and packed[i] == SKIP:
            sp += 1
            i += 3
            continue
        n = (packed[i] & 127) + 1
        if packed[i] & 128:
            rp += 1
            rb += n
            i += 2
        else:
            lp += 1
            lb += n
            i += 1 + n
    return lp, lb, rp, rb, sp


def decode_ticks(packed: bytes, skips: bool = False) -> float:
    cycles = 0.0
    i = 0
    while i < len(packed):
        if skips and packed[i] == SKIP:
            cycles += CYC_SKIP_PACKET
            i += 3
            continue
        n = (packed[i] & 127) + 1
        if packed[i] & 128:
            cycles += CYC_REP_PACKET + n * (CYC_FAST_BYTE if n >= FAST_FILL
                                            else CYC_REP_BYTE)
            i += 2
        else:
            cycles += CYC_LIT_PACKET + n * CYC_LIT_BYTE
            i += 1 + n
    return cycles / TICK_CYCLES


# ---- ...and at 320x88, rows doubled (rle_row2.asm's decode_row2) -----------
# NOT MEASURED. Nominal 65816 cycles counted from rle_row2.asm, plus ~10% as
# above. decode_row2 cuts every packet at the end of a stored row (a CHUNK
# each) and writes each byte to two bitmap rows, so a byte costs about twice
# decode_to's and a packet about three times. Refit from the player's report
# (FRAME LOAD, and the packed read/decode split) once a file has played.
ROW2_W = 320
ROW2_PACKET = 45                        # fetch and dispatch a token
ROW2_CHUNK = 100                        # _r2_take: one row's share of a packet
ROW2_ROW = 65                           # step both row pointers
ROW2_LIT_PACKET, ROW2_LIT_CHUNK, ROW2_LIT_BYTE = 40, 165, 15.4  # two MVNs
ROW2_REP_PACKET, ROW2_REP_CHUNK, ROW2_REP_BYTE = 66, 25, 24.0
ROW2_FAST_CHUNK, ROW2_FAST_BYTE = 110, 10.6                     # >= FAST_FILL
ROW2_SKIP_PACKET, ROW2_SKIP_CHUNK = 40, 15
# Raw 320x88 pixels stream through fat.into = 4, which writes two rows:
# README's 4.88-tick wide frame load, less BM2_OTHER_TICKS, over 55 sectors.
ROW2_SECTOR_TICKS = 0.078
# 25 MHz core, no BUSY poll: row2_pixel is 22 cycles plus 1.5 of group
# control, 6.75 more a byte than read_block_to, so 20.6 + 6.75 + run setup
# ~28 cycles a byte. MEASURED 2026-11-30: raw tig88_12.vid avg 3.96 =
# 55 r + 0.46, r = 0.0636 (counted 0.070).
if SD_CORE_25:
    ROW2_SECTOR_TICKS = 0.064


def decode_ticks_row2(packed: bytes, skips: bool = False) -> float:
    cycles = 0.0
    col = 0                             # column in the stored row
    i = 0
    while i < len(packed):
        cycles += ROW2_PACKET
        if skips and packed[i] == SKIP:
            n = packed[i + 1] | packed[i + 2] << 8
            kind = "skip"
            i += 3
        else:
            n = (packed[i] & 127) + 1
            kind = "rep" if packed[i] & 128 else "lit"
            i += 2 if kind == "rep" else 1 + n
        cycles += {"skip": ROW2_SKIP_PACKET, "rep": ROW2_REP_PACKET,
                   "lit": ROW2_LIT_PACKET}[kind]
        while n:
            if col == ROW2_W:
                col = 0
                cycles += ROW2_ROW
            c = min(n, ROW2_W - col)
            cycles += ROW2_CHUNK
            if kind == "lit":
                cycles += ROW2_LIT_CHUNK + c * ROW2_LIT_BYTE
            elif kind == "rep" and c >= FAST_FILL:
                cycles += ROW2_FAST_CHUNK + c * ROW2_FAST_BYTE
            elif kind == "rep":
                cycles += ROW2_REP_CHUNK + c * ROW2_REP_BYTE
            else:
                cycles += ROW2_SKIP_CHUNK
            col += c
            n -= c
    return cycles / TICK_CYCLES


def packed_ticks(packed: bytes, skips: bool = False, wide: bool = False) -> float:
    """Estimated ticks to read and decode one packed frame's pixels.
    wide: 320x88 rows doubled, decode_row2 instead of decode_to."""
    decode = decode_ticks_row2 if wide else decode_ticks
    return -(-len(packed) // 512) * SECTOR_TICKS + decode(packed, skips)


def raw_ticks(nbytes: int, wide: bool = False) -> float:
    """Estimated ticks to read the same pixels raw (wide: 320x88, rows
    doubled as they stream)."""
    return -(-nbytes // 512) * (ROW2_SECTOR_TICKS if wide else SECTOR_TICKS)
