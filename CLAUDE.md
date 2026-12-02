# CLAUDE.md

Guidance for Claude Code (claude.ai/code) in this repository.

## What this is

A bare-metal 65C816 video player for the Foenix **F256K2 / Jr2 (Core2x)**,
with its PC-side converter. No MicroKernel calls, no C: from `start` the
program owns the MMU, the interrupt vectors, VICKY, the SD controller and the
VS1053b. `main.asm` is assembled by **64tass** into `video.pgz` and uploaded
over the serial debug port with **FoenixMgr**. `convert.py` turns any video
into a `.vid` file the player streams from the SD-card root.

It moved here from the Core2Test sandbox on 2026-12-02. `README.md` is the
lab notebook from that time; `docs/player-developer-guide.md` is the
current description and the place to start.

## Layout

- Top level: the player (`main.asm`, `keyboard.asm`, `rle_decode.asm`,
  `rle_row2.asm`), the hardware diagnostics (`spi_profile.asm`,
  `rle_bench.asm`), the converter and codec (`convert.py`, `rle128.py`), the
  validator (`check_vid.py`) and the emulator checks (`check_*.py`).
- `lib/`: the shared drivers, each a `.namespace` (`irq`, `video`,
  `terminal`, `sd`, `fat`, `vs1053`) contributing to the `code`, `variables`
  and `dpage` sections. Included as `lib/...` from the top-level `.asm` files.
- `build/`: `build.sh`, `deploy.sh`, `install.sh`, `profile.sh`,
  `rle-bench.sh`, and `foenixmgr.ini` (its `port=` line is a stale macOS
  name, so every script passes `--port`).
- `tools/`: FoenixMgr helpers shared by deploy and install.
- `docs/`: the developer guide, the SD read plan, and the driver docs.

## Branches

- `main`: the player as it stands; default branch.
- `video-player`: the same line, kept for continuity with the sandbox.
- `sd-25mhz-core`: experimental support for a test SD core with 25 MHz SPI
  (`SD_WAIT = 0` drops the per-byte BUSY poll). That core may never ship.

## Build and run

Everything is hardware-in-the-loop; build and deploy are separate steps.

```sh
cd build && ./build.sh && ./deploy.sh /dev/ttyUSB2
./build.sh play NAME.vid      # menu-less autoplay player NAME.pgz
```

`deploy.sh` runs from RAM; `install.sh` copies `video.pgz` to the SD-card
root. FoenixMgr is expected at `../../FoenixMgr/FoenixMgr/fnxmgr.py` from the
repository root (`FNXMGR_PATH` overrides). `.vid` files are far over
FoenixMgr's copy limit: copy them to the card by hand.

Emulator checks (need `64tass` and the sibling `smw` project at `../smw`, or
`--cpu-dir`): `check_rle.py`, `check_player_rle.py`, `check_player_wide.py`,
`check_player_long.py`, `check_sd_driver.py`. Run them after any change to
the player or `lib/fat`. `check_spi_profile.py` was already failing at the
move (same assertion in the sandbox).

## Hardware rules

- **Boot order** in `start` is load-bearing: `irq.init_mem` (slot 7 to SRAM so
  the native vectors are writable) → set MOVE_IO + MOVE_FLASH →
  `irq.install` → `cli`. Native-mode IRQ is fetched from `$00FFEE`.
- **Flat I/O.** With MOVE_IO set, page-0 I/O `$Dxxx` appears at `$F01xxx`.
  Any write to `MMU_IO_CTRL` must be read-modify-write; an absolute store
  wipes MOVE_IO and every `$F0xxxx` address stops decoding.
- **`sd.sector` is the only 512-byte buffer and `fat.read_sector` its only
  writer.** Every read destroys the previous contents.
- **VS1053b pacing is by timeline, never by FIFO space.** The FPGA's 2 KB FIFO
  drains faster than the codec decodes; four attempts to pace from it failed.
- **VICKY reads the CLUT live.** Palettes are staged and copied in vblank.
- **dpage** must stay inside `$00E0-$00FF`, be `.virtual`, and be zeroed in
  `start`: PGZ data reaching `$FB` breaks the firmware loader.

## Conventions

- `.autsiz` at the top of every file. Change register widths only with the
  `lib/macros/chip.asm` macros (`#all8`, `#all16`, `#acc8idx16`,
  `#acc16idx8`), which emit `sep`/`rep` and the matching directive. A bare
  `sep`/`rep` desyncs the assembler from the CPU.
- Public calls return `C=1` success, `C=0` failure, with a status byte
  (`sd.result`, `fat.status`, `vs1053.status`) naming the reason.
- Never hardcode an address the assembler gives you a label for; adding one
  variable shifts everything after it. Take addresses from `build/*.map` or
  `build/*.lst`.

## Traps

- **Never trust `fnxmgr --dump`.** It sets bit 5 on roughly one byte in
  sixty, repeatably. Verify on the machine with a checksum instead.
- **`fnxmgr --copy` is fire-and-forget.** It returns before the firmware has
  written anything, always exits 0, and any later fnxmgr command halts the
  CPU mid-write. The tools/ scripts handle the delays.
- **FRAME LOAD MAX with read-ahead is a frame *period*, not one frame.**
  Compare AVG against the converter's estimate; MIN SLACK shows how close a
  frame came to being late.
- Media (`.vid`, `.mp4`, `.webm`, ...) is never committed.
