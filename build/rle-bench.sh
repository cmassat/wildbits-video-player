#!/bin/sh
set -eu
cd "$(dirname "$0")"
64tass --output-exec=start --c256-pgz ../rle_bench.asm --m65816 \
    --map rle_bench.map --list=rle_bench.lst -Wno-portable \
    -o rle_bench.pgz >/dev/null
echo "built rle_bench.pgz (requires rlebench.dat in the SD-card root)"
python3 - <<'PY'
from pathlib import Path
import shutil
import zipfile

dist = Path('../dist')
dist.mkdir(exist_ok=True)
shutil.copy2('rle_bench.pgz', dist / 'rle_bench.pgz')
data = Path('rle-study/rlebench.dat')
if data.exists():
    with zipfile.ZipFile(dist / 'rle_bench_kit.zip', 'w', zipfile.ZIP_DEFLATED) as z:
        z.write('rle_bench.pgz', 'rle_bench.pgz')
        z.write(data, 'rlebench.dat')
        z.writestr('README.txt', '''Copy rle_bench.pgz and rlebench.dat to the SD-card ROOT.
Launch rle_bench.pgz and wait for RLE BENCH COMPLETE, then photograph the table.
This standalone diagnostic leaves the working video.pgz unchanged.

CASE 0..5: sampled Bad Apple frames. CASE 6..11: sampled Sintel frames.
CASE 12..17 (C2S) and 18..23 (C3S): SKIP-MODE streams (F256BMV3) of Bad
Apple and Tigger, each frame coded against the one 0.2 s earlier. The S
after the clip number marks them. They measure what a skip packet costs.
B = compressed bytes, RAW = raw pixel read ticks/frame, IO = compressed read
ticks/frame, DEC = decode ticks/frame, SUM = IO+DEC. Each timing averages
eight repeats. Every sample is verified byte for byte outside the timing.
OK FAST means SUM < RAW; OK SLOW means compression did not win for that frame.
These are pixel-only timings: audio and palette work are excluded.
The dataset contains 320x176 frames, not a playable compressed video format.
''')
    print('packaged dist/rle_bench_kit.zip')
else:
    print('Generate build/rle-study/rlebench.dat with rle_study.py to package a kit')
PY
