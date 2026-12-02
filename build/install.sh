#!/bin/sh
set -eu

# Copy video.pgz to the F256's SD-card root using FoenixMgr.
#   ./install.sh                  default port: /dev/ttyUSB2
#   ./install.sh /dev/ttyUSB0     choose another debug port
# Run ./build.sh first. Large .vid files go onto the card by hand.
# Shared installer handles FLASH boot and firmware copy timing.

cd "$(dirname "$0")"

exec ../tools/fnx_install.sh \
    --pgz video.pgz \
    --src ../main.asm \
    --src ../keyboard.asm \
    "$@"
