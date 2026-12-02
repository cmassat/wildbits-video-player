#!/bin/sh
set -eu
cd "$(dirname "$0")"
64tass --output-exec=start --c256-pgz ../spi_profile.asm --m65816 \
    --map spi_profile.map --list=spi_profile.lst -Wno-portable \
    -o spi_profile.pgz >/dev/null
echo "built spi_profile.pgz (standalone diagnostic; video.pgz is unchanged)"
