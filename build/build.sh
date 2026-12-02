#!/bin/sh
set -eu

# Assemble the player, video.pgz. Convert media only when explicitly asked.
#
#   ./build.sh                 player only
#   ./build.sh convert         force a fresh conversion too
#
# Conversion needs Python 3 with Pillow and numpy, and ffmpeg with libmp3lame.
# tigger.vid (15.5 MB) goes onto the SD-card root BY HAND: it is far over
# FoenixMgr's copy limit.

cd "$(dirname "$0")"

CLIP=${CLIP:-../assets/tigger-2026-09-01.mp4}   # any video: CLIP=... ./build.sh convert
VID=tigger.vid

OUT=video
DEFS=""

case "${1:-}" in
    "") ;;
    play)
    # ./build.sh play NAME.vid -> NAME.pgz, which skips the menu and plays
    # NAME.vid from the card root (long name, any case), again on a key.
    NAME=${2:?usage: $0 play NAME.vid}
    case "$NAME" in
        */*) echo "build.sh: give the name on the card, not a path" >&2; exit 1 ;;
        *[!A-Za-z0-9._-]*) echo "build.sh: keep the name to letters, digits and . _ -" >&2; exit 1 ;;
        *.vid|*.VID) ;;
        *) echo "build.sh: $NAME does not end in .vid" >&2; exit 1 ;;
    esac
    OUT=${NAME%.*}
    DEFS="-D AUTOPLAY=\"$NAME\""
    ;;
    convert)
    if [ ! -f "$CLIP" ]; then
        echo "build.sh: no clip at $CLIP -- media is not kept in git." >&2
        echo "Put a video there, or name one: CLIP=path/to/clip.mp4 ./build.sh convert" >&2
        exit 1
    fi
    python3 ../convert.py "$CLIP" --out "$VID" --preview tigger-preview.mp4
    ;;
    *) echo "usage: $0 [convert | play NAME.vid]" >&2; exit 1 ;;
esac

# shellcheck disable=SC2086  # DEFS is empty or one -D word
64tass \
    $DEFS \
    --map "$OUT.map" \
    --output-exec=start \
    --c256-pgz \
    ../main.asm \
    --m65816 \
    --list="$OUT.lst" \
    -Wno-portable \
    -o "$OUT.pgz" >/dev/null
echo "built $OUT.pgz"
