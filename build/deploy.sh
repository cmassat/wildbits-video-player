#!/bin/sh
set -eu

# Upload the player into the F256's RAM and run it. Installs nothing.
# Put one or more .vid files in the SD-card root (copied by hand).
#
#   ./deploy.sh                 over /dev/ttyUSB2
#   ./deploy.sh /dev/ttyUSB0
#
# All the logic lives in tools/fnx_deploy.sh.

cd "$(dirname "$0")"

exec ../tools/fnx_deploy.sh \
    --pgz video.pgz \
    --src ../main.asm \
    --src ../keyboard.asm \
    "$@"
