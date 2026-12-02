.autsiz

; ------------------------------------------------------------------
; video -- video with VS1053b audio. Text mode WORKS ON HARDWARE, with
; clean sound, 2026-11-19. Bitmap mode is new and NOT YET RUN on hardware.
;
; Lists .vid files in the SD-card root and plays one. The header's magic
; picks one of two formats, both written by convert.py (see README.md):
;
;   F256TXV4  TEXT. Core2x memory text, 80x44 cells, 15 fps. Each 29-sector
;             frame block carries the frame's audio slice, font, palette
;             half, glyphs and colours, in that order. Everything below is
;             about this mode unless it says BITMAP.
;   F256BMV1  BITMAP. 160x88 pixels at 8 bpp, each doubled 2x2 into a
;             320x240 bitmap that VICKY doubles again: the same 640x352 box
;             on screen. A 35-sector block: audio, a 256-colour palette,
;             then the pixels. See BITMAP MODE below.
;   F256BMV2  BITMAP 320x176, each frame raw or RLE128-packed. Blocks vary in
;             length; sector 0 says how long, ahead of the audio. See
;             COMPRESSED BITMAP below.
;   F256BMV3  F256BMV2 plus DELTA and HOLD frames. See DELTA FRAMES below.
;             F256BMV2 and V3 also come in 320x88, rows doubled: see 320x88
;             RLE AND DELTA below.
;
; DOUBLE BUFFERING. Two complete sets, so a frame is never seen half-loaded:
;
;               text plane   colour plane   font bank   colours (LUT 0)
;   buffer 0     TEXT0         COLOR0          0           entries 1-127
;   buffer 1     TEXT1         COLOR1          1           entries 129-255
;
; A text plane's attribute bytes are filled once, so every cell of buffer 1
; already selects font bank 1. Frame i loads into buffer i & 1 while the
; other is on screen; the SOF interrupt then switches both base pointers
; together, during vertical blank. Four font banks were measured on hardware
; by textpic 1024 (2026-11-19).
;
; Colours are split, not double-buffered by LUT: both buffers use LUT 0, each
; in its own half. The first build gave buffer 1 LUT 1 instead, and every
; other frame came out BLACK. tests/e2e/memtext_probe (2026-11-19) showed why:
; attribute bits 2-3 do switch away from LUT 0, but LUT 1 is not at
; $F08400/$F08C00 and its real address is unknown.
;
; PACING. Frame i is due at tick T0 + i * (60 / fps), where T0 is set once
; frame 0 has finished loading -- the first, silent build set it two ticks
; after the start, before frame 0 could possibly be ready, and so reported
; two late frames that were the schedule's fault. Frame i waits for frame
; i-1's flip before writing to its framebuffer. V3 can stage its next
; audio, palette and packed pixels while the preceding flip is pending.
;
; AUDIO. Each frame's MP3 slice is copied into an 8 KiB ring in RAM as the
; frame loads, and the SOF interrupt feeds the VS1053b from the ring at a FIXED
; RATE: the header's total audio bytes over the clip's total ticks, as an
; 8.8 fixed-point quota, ~267 bytes a tick. Rate pacing is the only kind that
; works here: the FPGA's 2 KB FIFO drains faster than the codec decodes, so
; "the FIFO has room" says nothing about whether the codec needs data -- four
; attempts to pace from it all raced ahead (docs/vs1053.md). Feeding from the
; interrupt keeps the sound going even while the main loop is stuck in a slow
; sector read, and audio is first in each block, so frame i+1's slice is in
; the ring ~4 ticks before it is due. Audio starts on frame 0's tick, and the
; slices are cut along the same timeline, so sound and picture stay together.
;
; At the end it returns to the normal text screen and prints how it went:
; frames played, frames displayed after their due tick (LATE), the
; smallest margin any frame had (MIN SLACK, in 60 Hz ticks), and any ticks the
; audio ring could not supply in full (UNDERRUNS).
;
; Cost per frame, measured by FRAME LOAD: 3.21 ticks at worst with 32-sector
; blocks and direct streaming (2026-11-19). Format 4's 29-sector blocks should
; bring that to ~2.95, against the 4 ticks a frame gets at 15 fps.
;
; BITMAP MODE. Two framebuffers, BMBUF0/1, take the place of the text
; planes; a flip points bitmap 0 at the other one. The pixel sectors stream
; through fat.into = 3 (sd.read_block_dbl), which writes every pixel four
; times INSIDE the SD byte loop, while the next byte is on the wire: no
; second pass over the frame. Three 160-pixel rows per sector, 32 bytes of
; padding dropped.
;
; One 256-entry CLUT 0, not split like the text LUT: VICKY reads the CLUT
; live (hires, 2026-11-19), so a frame's palette cannot be written while the
; previous frame is showing. Instead it streams into PAL_STAGE[buf], and the
; SOF interrupt copies it into CLUT 0 at the same moment it flips the
; bitmap address (~7,200 cycles of MVN). Index 0 is never used by a picture:
; bitmap index 0 is transparent, and the letterbox bars are index 0 over a
; black background.
;
; ESTIMATED cost: ~62 cycles a pixel byte, ~4.8 ticks a frame. So not 15 fps
; (4 ticks); convert.py defaults bitmap files to 10 fps (6 ticks). FRAME
; LOAD in the report is the measurement.
;
; COMPRESSED BITMAP (F256BMV2, convert.py --rle). 320x176 as F256BMV1, but
; sector 0 of each block starts with a frame header -- audio length, pixel
; encoding (0 raw, 1 RLE128), the block's sectors, the pixel bytes -- and
; the audio follows at +6. A raw frame streams into the framebuffer as
; before. An RLE frame's packed sectors stream into PACKED_BUF, and
; rle_decode.asm then decodes them into the hidden framebuffer: staged, not
; overlapped, after the audio is already in the ring. Every frame header is
; checked before its pixels are read; a bad one stops playback and says so.
; Pixel-only hardware measurement (rle_bench.pgz, 2026-11-21): Bad Apple's
; sampled frames read + decoded in 3.87-4.50 ticks against 8.25 raw.
;
; DELTA FRAMES (F256BMV3, convert.py --delta). Two more encodings:
;   2 DELTA  RLE128 in skip mode (rle_skips bit 15): token 0 + a 16-bit
;            count leaves that many pixels as the hidden buffer shows them.
;   3 HOLD   5 sectors, no pixels: audio (and an unused palette) only. No
;            flip -- the picture on screen stays one more frame.
; The hidden buffer toggles per FLIP, so it always shows the picture shown
; two flips before, which is what a delta was coded against. That makes
; run-time DROPPING unsafe -- the next delta into the dropped frame's buffer
; would build on the wrong picture -- so V3 never drops. The converter
; schedules HOLDs instead, where it knows the player would run late.
;
; 320x88 RLE AND DELTA (F256BMV2/V3 with header +9 = 160, +10 = 88). The
; same frame headers and packets over a 320x88 picture, 28,160 bytes, so a
; raw frame is 60 sectors and streams through fat.into = 4 as F256BMV1's
; 320x88 does. Packed frames decode with rle_row2.asm's decode_row2, which
; writes each stored row to both of its bitmap rows; decode_to is not used.
; ------------------------------------------------------------------

MMU_MEM_CTRL  = $0000
MMU_IO_CTRL   = $0001
STACK_SIZE    = $1fff
START_ADDR    = STACK_SIZE + 1
VARIABLE_ADDR = $8000

; ---- The file format this player accepts (convert.py writes it) ---------
COLS          = 80
ROWS          = 44
TOP           = 8
NCELL         = COLS * ROWS                   ; 3,520
FRAME_SECTORS = 29
SEC_AUDIO     = 0                             ; 3: 2-byte length, MP3 bytes
SEC_FONT      = 3                             ; 4
SEC_PAL       = 7                             ; 1: this frame's half of LUT 0
SEC_GLYPH     = 8                             ; 7, 3,520 bytes used
SEC_COLOUR    = 15                            ; 14, 7,040 bytes used

; ---- ...F256TXV5: 512 glyphs a frame, two font banks per buffer ---------
; Buffer 0 draws from banks 0-1 and buffer 1 from banks 2-3, which sit back
; to back, so a frame's 4 KiB font streams as one run. Each cell's own
; attribute byte picks its bank, so the text section is (glyph, attribute)
; pairs, stored whole -- not every other byte, as V4's glyphs are.
TX5_FRAME_SECTORS = 40
TX5_SEC_FONT  = 3                             ; 8: 512 glyphs x 8 bytes
TX5_SEC_PAL   = 11                            ; 1
TX5_SEC_GLYPH = 12                            ; 14: 3,520 x (glyph, attr)
TX5_SEC_COLOUR = 26                           ; 14
.if TX5_SEC_COLOUR + 14 != TX5_FRAME_SECTORS || TX5_SEC_GLYPH * 512 - TX5_SEC_FONT * 512 != 512 * 8 + 512
    .error "F256TXV5 block layout does not add up"
.endif

; ---- ...and the bitmap format, F256BMV1 --------------------------------
; 160x88 doubles pixels 2x2 (into=3), 320x88 doubles rows (into=4), and
; 320x176 streams each pixel once (into=1). Header +9/+10 select the mode.
BM_W          = 160                           ; pixels, doubled to 320
BM_W_WIDE     = 320                           ; pixels, shown as they are
BM_H          = 88                            ; rows, doubled to 176
BM_H_FULL     = 176                           ; rows, written once
BM_TOP        = 32                            ; bitmap row of the picture's top
BM_FRAME_SECTORS = 35
BM_SEC_PAL    = 3                             ; 2: 256 x B,G,R,pad
BM_SEC_PIX    = 5                             ; 30: 3 rows of 160 + 32 pad each
BM_PIX_SECTORS = (BM_H + sd.DBL_ROWS - 1) / sd.DBL_ROWS
.if BM_SEC_PIX + BM_PIX_SECTORS != BM_FRAME_SECTORS || sd.DBL_W != BM_W
    .error "bitmap block layout does not add up"
.endif
BM_WIDE_SECTORS = BM_SEC_PIX + BM_W_WIDE * BM_H / 512    ; 60: rows run on
BM_FULL_SECTORS = BM_SEC_PIX + BM_W_WIDE * BM_H_FULL / 512 ; 115
.if BM_W_WIDE * BM_H_FULL % 512 != 0 || BM_TOP + BM_H_FULL > BITMAP_H
    .error "full-height bitmap must fit the screen and whole pixel sectors"
.endif
; F256BMV2: 320x176, a frame header ahead of the audio, then raw or RLE.
RAW_SIZE      = BM_W_WIDE * BM_H_FULL         ; 56,320: rle_decode.asm's size
BM2_HDR       = 6                             ; audio length, enc, sectors, bytes
BM2_AUDIO_MAX = 3 * 512 - BM2_HDR             ; 1,530
PACKED_BUF    = sd.PACKED_STORE_BASE           ; rle_decode.asm's source
PACKED_MAX    = RAW_SIZE                      ; RLE only when it is smaller
; ...and at 320x88, rows doubled (rle_row2.asm). raw_bytes / raw_sectors
; hold whichever the header chose.
R2_W          = BM_W_WIDE                     ; rle_row2.asm: stored row
R2_H          = BM_H                          ; ...and stored rows
RAW_WIDE      = R2_W * R2_H                   ; 28,160
MAX_DROP_RUN  = 3                             ; late frames dropped in a row
.if PACKED_BUF & $ffff != 0 || PACKED_BUF < BMBUF1 + BITMAP_BYTES
    .error "the packed buffer must start a bank, clear of the framebuffers"
.endif
.if (PACKED_MAX + 511) / 512 * 512 > $10000 || PACKED_BUF + $10000 > TEXT0
    .error "the packed buffer must hold a whole frame's sectors in one bank"
.endif
.if BM_TOP * BITMAP_W + RAW_SIZE > $20000
    .error "a decoded frame may cross at most one bank boundary"
.endif
.if BM_W_WIDE * BM_H % 512 != 0 || sd.ROW2_W != BM_W_WIDE
    .error "wide bitmap rows must fill whole sectors"
.endif
.if BM_SEC_PAL != SEC_FONT
    .error "both formats must start with the same three audio sectors"
.endif
; The padding rows of the last pixel sector (zero) land under the picture.
.if (BM_TOP + BM_PIX_SECTORS * sd.DBL_ROWS * 2) > BITMAP_H
    .error "pixel sectors would overrun the bitmap"
.endif

; ---- Audio ring -----------------------------------------------------------
; Bank $01 above irq.SLOT7_SHADOW ($010000-$011FFF). A power of two, so an
; index wraps with a mask. 8 KiB is ~0.5 s at 128 kbps; the loader keeps
; only ~1-2 frames (~1.3-2.7 KB) in it.
RING          = $014000
RING_SIZE     = $2000
RING_MASK     = RING_SIZE - 1
OWE_MAX       = 600                           ; bytes a short tick may carry over
.if (RING >> 16) != ((RING + RING_SIZE - 1) >> 16)
    .error "audio ring must fit in one bank for contiguous MVN copies"
.endif

; ---- Buffers ------------------------------------------------------------
;
; All four planes in bank $10, where memory text is proven to read from
; (terminal: $100000-$104AFF text, $105000-$10757F colour). TEXT1 sits in the
; terminal's proven second screen; COLOR1 runs past $10757F, and displays --
; measured by this player on hardware 2026-11-19. One bank keeps every plane offset 16-bit, and lets MVN
; reach all of them with one destination bank.
PLANE_BYTES   = 80 * 60 * 2                   ; 9,600
TEXT0         = $100000
TEXT1         = $102800
COLOR0        = $105000
COLOR1        = $107800
PLANE_BANK    = `TEXT0
.if (`TEXT1) != PLANE_BANK || (`COLOR0) != PLANE_BANK || ((COLOR1 + PLANE_BYTES - 1) >> 16) != PLANE_BANK
    .error "every plane must sit in one bank"
.endif
TOP_TEXT      = TOP * COLS * 2                ; first letterbox cell, text plane
TOP_COLOUR    = TOP * COLS * 2                ; ...and colour plane

; Whole sectors are stored straight into the planes (load_frame), padding and
; all, so the last glyph and colour sectors run past the letterbox into the
; bottom bar. They must still end inside the plane.
.if TOP_TEXT + (SEC_COLOUR - SEC_GLYPH) * 512 * 2 > PLANE_BYTES
    .error "glyph sectors would overrun the text plane"
.endif
.if TOP_COLOUR + (FRAME_SECTORS - SEC_COLOUR) * 512 > PLANE_BYTES
    .error "colour sectors would overrun the colour plane"
.endif
.if TOP_TEXT + (TX5_SEC_COLOUR - TX5_SEC_GLYPH) * 512 > PLANE_BYTES
    .error "V5 glyph/attribute sectors would overrun the text plane"
.endif

; Attribute byte for each buffer: bits 0-1 font bank. Bits 2-3 (LUT 1)
; stay clear -- see the header.
ATTR0         = $00
ATTR1         = $01

; ---- Bitmap buffers -------------------------------------------------------
; Clear of DIR_BUF ($020000-$02FFFF), which the menu still needs afterwards,
; and inside the $020000-$0FFFFF RAM tests/e2e/fat_load_clus proved.
BITMAP_W      = 320
BITMAP_H      = 240
BITMAP_BYTES  = BITMAP_W * BITMAP_H           ; 76,800, $12C00
BMBUF0        = $040000
BMBUF1        = $060000
PAL_STAGE     = $016000                       ; 2 x 1 KiB, above the ring
.if PAL_STAGE < RING + RING_SIZE
    .error "palette stage overlaps the audio ring"
.endif

; ---- The file menu ------------------------------------------------------
DIR_BUF       = $020000                       ; root listing, 64-byte records
DIR_MAX       = $10000                        ; 1,024 records, 16-bit offsets
MAX_FILES     = 200
LIST_TOP      = 3                             ; first list row on screen
LIST_ROWS     = 55                            ; rows 3-57

; ---- Load timing --------------------------------------------------------
IDLE_CYCLES   = 19                            ; one pass of play's wait loop
TICK_CYCLES   = 209874                        ; measured, tests/e2e/cpu_speed
HUNDREDTH     = (TICK_CYCLES + 50) / 100      ; 2,099 cycles

; ---- I/O ----------------------------------------------------------------
MT_CTRL       = $f01300
MT_CURSOR     = $f01301
MT_TEXT_BASE  = $f01304
MT_COLOR_BASE = $f01308
MSTR_CTRL_0   = $f01000
MSTR_CTRL_1   = $f01001
BKG_B         = $f0100d                       ; background B,G,R
FONT_BANK0    = $f0a000                       ; bank n at + n * $800
FG_LUT0       = $f08000                       ; measured: memtext_probe band A
BG_LUT0       = $f08800
IO_BANK       = $f0
; Graphics, as measured in src/gfx/gfx.asm (not included: its direct page
; would leave this program one byte).
LAYER_CTRL_0  = $f01002
LAYER_CTRL_1  = $f01003
BM0_CTRL      = $f01100                       ; +0 bit 0 enable, +1..3 address
BM1_CTRL      = $f01108
BM2_CTRL      = $f01110
CLUT0         = $f03000                       ; B,G,R,pad
MC0_TEXT      = $01
MC0_GRAPH     = $04
MC0_BITMAP    = $08

*= START_ADDR
.dsection code
*= VARIABLE_ADDR
.dsection variables
; Direct page is VIRTUAL: its labels are assigned here but nothing goes
; into the PGZ, and `start` zeroes $E0-$FF instead. MEASURED 2026-11-20: a
; PGZ whose direct-page segment reaches $00FB drops the firmware's loader
; into the machine monitor when launched from the SD card (music_player
; padded to $FB failed, the same padded past $6000 in code worked), though
; deploy.sh's debug-port load was fine. Every dpage variable starts at
; zero, so clearing is exactly what loading did.
; AUTOPLAY: build with -D AUTOPLAY='"name.vid"' (build.sh play NAME.vid) for a
; player that skips the menu, plays that one file from the card root, and
; plays it again on a key. The name matches the long name, ignoring case.
.weak
AUTOPLAY = ""
.endweak
AUTO = len(AUTOPLAY) > 0

*= $e0
.virtual
.dsection dpage
.endvirtual

; A 32-bit counter += 1, with 16-bit A. The label is local to each
; expansion, so a branch to an anonymous + around a call is not captured.
inc32 .macro addr
    inc \addr
    bne _inc32_done
    inc \addr + 2
_inc32_done
.endmacro

.section code
start
    sei
    clc
    xce
    rep #$30
    .al
    .xl
    ldx #STACK_SIZE
    txs
    lda #0
    tcd
    phk
    plb
    ldx #$1e                   ; zero direct page $E0-$FF: see the .virtual
-   stz $e0,x                  ; dpage section at the top
    dex
    dex
    bpl -

    jsr irq.init_mem
    #all8
    lda MMU_IO_CTRL
    ora #$30
    sta MMU_IO_CTRL
    jsr irq.install
    cli

    jsr video.mode_text_ext
    jsr terminal.home
    jsr kb.init
    jsr joy.init
    #acc8idx16
    ldx #msg_title
    jsr print_z
    jsr terminal.newline

    jsr sd.init
    jsr sd.report
    jsr terminal.newline
    jsr fat.mount
    jsr fat.report
    jsr terminal.newline
    #all8
    lda fat.status
    beq +
    #acc8idx16                 ; X must be 16-bit to hold the address
    ldx #msg_no_card
    jmp fail
+
    jsr scan_files
.if AUTO
    jsr find_autoplay
    bcs _auto
    #acc8idx16
    ldx #msg_auto_missing
    jmp fail
_auto
    jsr play_file              ; returns on a key after it ends: play again
    bra _auto

; sel <- the files[] entry whose long name is AUTOPLAY, ignoring case.
; C=1 found, C=0 not on the card.
find_autoplay
    #all16
    stz sel
_ap_file
    #all16
    lda sel
    cmp nfiles
    bcs _ap_none
    jsr selected_record        ; X = its DIR_BUF offset, 8-bit A
    #acc8idx16                 ; tell the assembler what it returned in
    lda @l DIR_BUF + $35,x     ; name length
    cmp #len(AUTOPLAY)
    bne _ap_next
    ldy #0
-   lda @l DIR_BUF,x
    ora #$20                   ; lower case both sides
    sta tmp
    lda autoplay_name,y
    ora #$20
    cmp tmp
    bne _ap_next
    inx
    iny
    cpy #len(AUTOPLAY)
    bne -
    #all8
    sec
    rts
_ap_next
    #all16
    inc sel
    bra _ap_file
_ap_none
    #all8
    clc
    rts
.else
_menu
    jsr menu                   ; returns when a file has been chosen
    jsr play_file
    bra _menu
.endif

; ------------------------------------------------------------
; Play the chosen file, files[sel], and come back. Any problem is shown and
; waits for a key, so the player always returns to the list.
; ------------------------------------------------------------
play_file
    jsr video.mode_text_ext
    jsr terminal.home
    #acc8idx16
    ldx #msg_title
    jsr print_z
    jsr terminal.newline
    jsr selected_record        ; X = the record's offset in DIR_BUF
    jsr print_name
    jsr terminal.newline

    ; Open by the record's first cluster and size: no second directory walk,
    ; and no long-name matching.
    jsr fat.status_clear
    #acc8idx16
    jsr selected_record
    #all16
    lda @l DIR_BUF + $3c,x
    sta fat.open_clus
    lda @l DIR_BUF + $3e,x
    sta fat.open_clus + 2
    lda @l DIR_BUF + $38,x
    sta fat.open_size
    lda @l DIR_BUF + $3a,x
    sta fat.open_size + 2
    #all8
    jsr fat.stream_open_clus
    bcs +
    #acc8idx16
    ldx #msg_no_file
    jmp show_error
+
    jsr read_header
    bcs +
    #acc8idx16
    ldx #msg_bad_header
    jmp show_error
+
    jsr print_header

    ; Stream the frames as one multi-block read (CMD18) if the file is in one
    ; piece on the card: 361,577 bytes/s against 303,935 with a command per
    ; sector (tests/e2e/sd_speed, 2026-11-19). Otherwise carry on as before.
    ; From here until the end of the file nothing else may touch the card,
    ; and nothing does: the player only streams.
    ;
    ; Named labels, not +/++: this block once said `bra ++`, which landed on
    ; `ldx #msg_slow` and announced every contiguous file as FRAGMENTED,
    ; while the report at the end (which reads fast_mode) said ONE PIECE.
    jsr fat.stream_fast
    #all8
    stz fast_mode
    bcc _pf_not_fast
    inc fast_mode
    #acc8idx16
    ldx #msg_fast
    bra _pf_say_mode
_pf_not_fast
    lda fat.status
    beq _pf_fragmented
    #acc8idx16
    ldx #msg_fast_err
    jmp show_error
_pf_fragmented
    #acc8idx16
    ldx #msg_slow
_pf_say_mode
    jsr print_z
    jsr terminal.newline

    jsr audio_quota

    jsr vs1053.init
    bcs +
    jsr fat.stream_stop
    #acc8idx16
    ldx #msg_no_codec
    jmp show_error
+
    ; A moment to read the screen before it goes.
    #all8
    lda #90
    jsr wait_ticks

    jsr setup_video
    jsr play
    ; Every exit, including a short file or a failed read, must release the
    ; stream and its direct destination before another header is read.
    #all8
    stz audio_armed
    stz audio_on
    stz fat.into
    jsr fat.stream_stop
    jsr vs1053.stop
    jsr report
    #acc8idx16
    ldx #msg_back
    jsr print_z
    jsr terminal.newline
    jsr wait_key
    rts

; X = message: show it under whatever is on screen, wait for a key, and
; return from play_file to the list.
show_error
    jsr print_z
    jsr terminal.newline
    #acc8idx16
    ldx #msg_back
    jsr print_z
    jsr terminal.newline
    jsr wait_key
    rts

; ------------------------------------------------------------
; List the root directory and keep every .vid file: their record offsets go
; in files[], nfiles of them. Folders, volume labels and names starting with
; '.' (macOS leaves "._name" files on cards) are skipped.
; ------------------------------------------------------------
scan_files
    #all8
    lda #<DIR_BUF
    sta fat.load_addr
    lda #>DIR_BUF
    sta fat.load_addr + 1
    lda #`DIR_BUF
    sta fat.load_addr + 2
    #all16
    lda #DIR_MAX & $ffff
    sta fat.load_max
    lda #DIR_MAX >> 16
    sta fat.load_max + 2
    stz nfiles
    stz sel
    stz first_shown
    jsr fat.status_clear
    jsr fat.dir_load
    bcs +
    #all8
    rts                        ; nothing listed: the menu says so
+
    #all16
    lda fat.dir_count
    bne +
    jmp _sf_done
+   sta count
    ldx #0
_sf_record
    #acc8idx16
    lda @l DIR_BUF + $36,x     ; attributes
    and #$18                   ; folder or volume label
    bne _sf_next
    lda @l DIR_BUF,x
    cmp #'.'
    beq _sf_next
    lda @l DIR_BUF + $35,x     ; name length
    cmp #5                     ; at least "x.vid"
    bcc _sf_next
    #all16
    and #$00ff
    sta tmp
    txa
    clc
    adc tmp                    ; X + length = just past the name
    tay
    #acc8idx16
    phx
    tyx
    lda @l DIR_BUF - 4,x
    cmp #'.'
    bne _sf_not
    lda @l DIR_BUF - 3,x
    ora #$20                   ; lower case
    cmp #'v'
    bne _sf_not
    lda @l DIR_BUF - 2,x
    ora #$20
    cmp #'i'
    bne _sf_not
    lda @l DIR_BUF - 1,x
    ora #$20
    cmp #'d'
    bne _sf_not
    plx
    #all16
    lda nfiles
    cmp #MAX_FILES
    bcs _sf_done               ; the list is full
    asl
    tay
    txa
    sta files,y
    inc nfiles
    bra _sf_next
_sf_not
    plx
_sf_next
    #all16
    txa
    clc
    adc #64
    tax
    dec count
    bne _sf_record
_sf_done
    #all8
    rts

; X (16-bit) <- the DIR_BUF offset of files[sel]. Returns with 8-bit A and
; 16-bit X: #all8 here would cut X to its low byte.
selected_record
    #all16
    lda sel
    asl
    tay
    lda files,y
    tax
    #acc8idx16
    rts

; Print the record at DIR_BUF + X through the terminal: its long name.
print_name
    #acc8idx16
    lda @l DIR_BUF + $35,x
    sta name_left
    beq +
-   lda @l DIR_BUF,x
    jsr terminal.write
    inx
    dec name_left
    bne -
+   #all8
    rts

; ------------------------------------------------------------
; The menu: show the .vid files, move with W/S or the stick, Return or fire
; to choose. Returns with `sel` chosen. With no files it says how to make one
; and rescans the card on any key.
; ------------------------------------------------------------
menu
    jsr video.mode_text_ext
_menu_draw
    jsr draw_menu
    #all16
    lda nfiles
    bne _menu_keys
    jsr wait_key               ; no files: rescan when asked
    jsr scan_files
    bra _menu_draw
_menu_keys
    jsr wait_key
    #all8                      ; wait_key returns 8-bit; tell the assembler too
    cmp #KEY_RETURN
    beq _menu_go
    cmp #KEY_UP
    beq _menu_up
    cmp #KEY_DOWN
    bne _menu_keys
    #all16                     ; down
    lda sel
    inc a
    cmp nfiles
    bcs _menu_keys
    sta sel
    sec
    sbc first_shown
    cmp #LIST_ROWS
    bcc _menu_draw
    inc first_shown
    bra _menu_draw
_menu_up
    #all16
    lda sel
    beq _menu_keys
    dec sel
    lda sel
    cmp first_shown
    bcs _menu_draw
    sta first_shown
    bra _menu_draw
_menu_go
    #all8
    rts

draw_menu
    jsr screen.clear
    #all8
    lda #0
    jsr screen.row_start
    #acc8idx16
    ldx #msg_title
    jsr screen.put_string
    #all8
    lda #1
    jsr screen.row_start
    #acc8idx16
    ldx #msg_help
    jsr screen.put_string
    #all16
    lda nfiles
    bne +
    #all8
    lda #LIST_TOP
    jsr screen.row_start
    #acc8idx16
    ldx #msg_none
    jsr screen.put_string
    #all8
    lda #LIST_TOP + 2
    jsr screen.row_start
    #acc8idx16
    ldx #msg_none2
    jsr screen.put_string
    #all8
    rts
+
    ; rows LIST_TOP .. : files[top] onwards
    #all16
    stz row
_dm_row
    #all16
    lda first_shown
    clc
    adc row
    cmp nfiles
    bcs _dm_bar
    asl
    tay
    lda files,y
    sta rec
    #all8
    lda row
    clc
    adc #LIST_TOP
    jsr screen.row_start
    lda #' '
    jsr screen.put_char
    jsr screen.put_char
    #acc8idx16
    ldx rec
    lda @l DIR_BUF + $35,x
    sta name_left
    beq _dm_next
-   lda @l DIR_BUF,x
    jsr screen.put_char
    inx
    dec name_left
    bne -
_dm_next
    #all16
    inc row
    lda row
    cmp #LIST_ROWS
    bcc _dm_row
_dm_bar
    #all8
    lda sel                    ; the selection bar
    sec
    sbc first_shown
    clc
    adc #LIST_TOP
    jsr screen.row_highlight
    rts

; Wait for a key from the keyboard or either joystick. Returns it in A
; (8-bit). Polls once a frame.
wait_key
    #all8
    jsr kb.clear_buffer
    jsr joy.clear_buffer
_wk
    #all8
    lda irq.sof_counter
-   cmp irq.sof_counter
    beq -
    jsr get_key
    bcc _wk
    rts

; One poll of both devices: C=1 and A = key code, or C=0.
get_key
    #all8
    jsr kb.handle
    #all8
    jsr joy.handle
    #all8
    jsr kb.getkey
    bcs +
    jsr joy.getkey
+   rts

; ------------------------------------------------------------
; Read sector 0 and check it is a file this player understands.
; Sets frames and tpf (ticks per frame). C=1 OK.
; ------------------------------------------------------------
read_header
    #all8
    stz bm_rle                 ; every format but F256BMV2/3
    stz bm_v3
    lda #2
    sta audio_off
    stz audio_off + 1
    jsr fat.stream_next
    bcs +
    jmp _rh_bad
+   #acc8idx16
    ldx #0
-   lda sd.sector,x
    cmp magic,x
    bne _rh_v5
    inx
    cpx #8
    bne -
    stz vmode                  ; TEXT, V4
    stz tx512
    lda #SEC_FONT
    sta t_font
    lda #SEC_PAL
    sta t_pal
    lda #SEC_GLYPH
    sta t_glyph
    lda #SEC_COLOUR
    sta t_colour
    lda #FRAME_SECTORS
    sta t_frame
    bra _rh_text
_rh_v5
    ldx #0
-   lda sd.sector,x
    cmp magic_v5,x
    bne _rh_bitmap
    inx
    cpx #8
    bne -
    stz vmode                  ; TEXT, V5: 512 glyphs
    lda #1
    sta tx512
    lda #TX5_SEC_FONT
    sta t_font
    lda #TX5_SEC_PAL
    sta t_pal
    lda #TX5_SEC_GLYPH
    sta t_glyph
    lda #TX5_SEC_COLOUR
    sta t_colour
    lda #TX5_FRAME_SECTORS
    sta t_frame
_rh_text
    lda sd.sector + 9
    cmp #COLS
    bne _rh_bad_near
    lda sd.sector + 10
    cmp #ROWS
    bne _rh_bad_near
    lda sd.sector + 11
    cmp #TOP
    bne _rh_bad_near
    lda sd.sector + 16
    cmp t_frame
    bne _rh_bad_near
    jmp _rh_common
_rh_bad_near
    jmp _rh_bad
_rh_bitmap
    ldx #0
-   lda sd.sector,x
    cmp magic_bm,x
    bne _rh_bm2
    inx
    cpx #8
    bne -
    lda #1
    sta vmode                  ; BITMAP
    lda sd.sector + 11
    cmp #BM_TOP
    bne _rh_bad_near
    stz bm_wide
    lda sd.sector + 10
    cmp #BM_H_FULL
    bne +
    jmp _rh_full
+   cmp #BM_H
    bne _rh_bad_near
    lda sd.sector + 9          ; width / 2, as 320 does not fit a byte:
    cmp #BM_W / 2              ; 160 with 35 sectors, or 320 with 60
    beq +
    cmp #BM_W_WIDE / 2
    bne _rh_bad_near
    inc bm_wide
    lda sd.sector + 16
    cmp #BM_WIDE_SECTORS
    bne _rh_bad_near
    jmp _rh_common
+   lda sd.sector + 16
    cmp #BM_FRAME_SECTORS
    bne _rh_bad_near
    jmp _rh_common
_rh_bm2
    ldx #0
-   lda sd.sector,x
    cmp magic_bm2,x
    bne _rh_bm3
    inx
    cpx #8
    bne -
    bra _rh_bm2_ok
_rh_bm3
    ldx #0
-   lda sd.sector,x
    cmp magic_bm3,x
    bne _rh_bad_mid
    inx
    cpx #8
    bne -
    lda #1
    sta bm_v3                  ; F256BMV2 plus delta and hold frames
_rh_bm2_ok
    lda #1
    sta vmode                  ; BITMAP, 320x176 only, raw or RLE a frame
    sta bm_rle
    lda #BM2_HDR
    sta audio_off
    lda sd.sector + 11
    cmp #BM_TOP
    bne _rh_bad_mid
    lda sd.sector + 10
    cmp #BM_H_FULL
    beq _rh_full
    cmp #BM_H                  ; 320x88, rows doubled: decode_row2
    bne _rh_bad_mid
    lda sd.sector + 9
    cmp #BM_W_WIDE / 2
    bne _rh_bad_mid
    lda #1
    sta bm_wide
    #all16
    lda #RAW_WIDE
    sta raw_bytes
    #all8
    lda #BM_WIDE_SECTORS
    sta raw_sectors
    cmp sd.sector + 16
    bne _rh_bad_mid
    jmp _rh_common
_rh_bad_mid
    jmp _rh_bad
_rh_full
    lda sd.sector + 9
    cmp #BM_W_WIDE / 2
    bne _rh_bad_mid
    lda #2
    sta bm_wide
    #all16
    lda #RAW_SIZE
    sta raw_bytes
    #all8
    lda #BM_FULL_SECTORS
    sta raw_sectors
    lda sd.sector + 16
    cmp #BM_FULL_SECTORS
    bne _rh_bad_mid
_rh_common
    sta blk_sectors

    ; tpf from header +27 if the file gives it (7.5 fps is 8 ticks), else
    ; 60 / fps, and then fps must divide 60.
    lda sd.sector + 8
    sta fps
    beq _rh_bad
    stz tpf + 1
    lda sd.sector + 27
    beq +
    sta tpf
    bra _rh_tpf
+   stz tpf
    lda #60
-   cmp fps
    bcc +
    sec
    sbc fps
    inc tpf
    bra -
+   cmp #0
    bne _rh_bad                ; a remainder: fps does not divide 60
_rh_tpf

    ; Frame count, audio total and their duration are all 32 bits: no
    ; length cap below FAT32's 4 GB file (README, "How long a video can be").
    #all16
    lda sd.sector + 23
    sta audio_total
    lda sd.sector + 25         ; bytes 25-26; +27 is tpf
    sta audio_total + 2
    lda sd.sector + 12
    sta frames
    lda sd.sector + 14
    sta frames + 2
    ora frames
    beq _rh_bad16
    ; audio_quota divides by this duration. Reject a 32-bit overflow here
    ; instead of letting a malformed file wrap its denominator.
    stz total_ticks
    stz total_ticks + 2
    ldx tpf
_rh_duration
    lda total_ticks
    clc
    adc frames
    sta total_ticks
    lda total_ticks + 2
    adc frames + 2
    sta total_ticks + 2
    bcs _rh_bad16
    dex
    bne _rh_duration          ; nonzero: both frames and tpf are positive
    #all8
    sec
    rts
_rh_bad16
    #all8
_rh_bad
    #all8
    clc
    rts

; FRAMES n AT f FPS -- from the header read_header accepted.
print_header
    #acc8idx16
    ldx #msg_frames
    jsr print_z
    #acc8idx16
    ldx #frames
    jsr report_u32
    #acc8idx16
    ldx #msg_at
    jsr print_z
    #all16
    lda fps
    and #$00ff
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_fps
    jsr print_z
    ldx #msg_mode_text
    lda tx512
    beq +
    ldx #msg_mode_v5
+   lda vmode
    beq +
    ldx #msg_mode_bm
    lda bm_wide
    beq +
    ldx #msg_mode_bm_wide
    cmp #2
    beq _mode_full
    lda bm_rle
    beq +
    ldx #msg_mode_wide_rle
    lda bm_v3
    beq +
    ldx #msg_mode_wide_delta
    bra +
_mode_full
    ldx #msg_mode_bm_full
    lda bm_rle
    beq +
    ldx #msg_mode_bm_rle
    lda bm_v3
    beq +
    ldx #msg_mode_bm_delta
+   jsr print_z
    ldx #msg_every
    jsr print_z
    #all16
    lda tpf
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_ticks_short
    jsr print_z
    jsr terminal.newline
    #all8
    rts

; ------------------------------------------------------------
; The audio quota per 60 Hz tick, 8.16 fixed point:
;   (audio_total << 16) / (frames * tpf)  ->  q_int . q_frac
; read_header validates the nonzero 32-bit denominator. The fraction
; accumulates in vsync_irq to keep pacing aligned over the whole clip. It
; rounds down by under 1/65536 byte a tick: ~7 bytes over two hours, where
; 8.8 would have lost up to ~1.7 KB, most of the codec's 2 KB FIFO.
; ------------------------------------------------------------
audio_quota
    #all16
    stz ld_n                   ; ld_n = audio_total << 16, 48 bits
    lda audio_total
    sta ld_n + 2
    lda audio_total + 2
    sta ld_n + 4
    lda total_ticks            ; validated once by read_header
    sta ld_d
    lda total_ticks + 2
    sta ld_d + 2
    jsr udiv48
    lda ld_n + 4               ; 65,536+ bytes a tick: no real file, but
    beq +                      ; never let it wrap to a small quota
    lda #$ffff
    sta ld_n
    sta ld_n + 2
+   lda ld_n
    sta q_frac
    lda ld_n + 2
    sta q_int
    #all8
    rts

; ------------------------------------------------------------
; Blank both buffers, take over the screen, install the flip handler.
; Buffer 1 is shown first (blank), so frame 0 loads into buffer 0 unseen.
; ------------------------------------------------------------
setup_video
    #all8
    lda vmode
    beq +
    jsr setup_bitmap
    bra _sv_common
+   lda #0
    sta @l MT_CTRL             ; memory text off while it is rebuilt

    ; Text planes: glyph 0 everywhere, each with its own attribute byte.
    ; Colour planes: index 0, which is black (and transparent in overlay,
    ; over a black background) -- the letterbox bars.
    #all16
    ldx #0
-   lda #ATTR0 << 8
    sta @l TEXT0,x
    lda #ATTR1 << 8
    sta @l TEXT1,x
    lda #0
    sta @l COLOR0,x
    sta @l COLOR1,x
    inx
    inx
    cpx #PLANE_BYTES
    bne -

    #all8
    lda #0
    sta @l BKG_B
    sta @l BKG_B + 1
    sta @l BKG_B + 2
    sta @l MT_CURSOR
    sta @l video.BRDR_CTRL

    ldx #1                     ; show buffer 1
    jsr set_bases

    lda @l MSTR_CTRL_1         ; 60 Hz, memory text + overlay, as textpic
    and #$fe
    ora #$c0
    sta @l MSTR_CTRL_1
    lda #$01                   ; text only
    sta @l MSTR_CTRL_0
    lda #$01
    sta @l MT_CTRL

_sv_common
    ; The audio ring, empty.
    #all16
    stz ring_r
    stz ring_w
    stz owe
    stz underruns
    stz overflows
    stz audio_put
    stz audio_put + 2
    stz audio_sent
    stz audio_sent + 2
    lda #$ffff
    sta slice_min
    stz slice_max
    stz frac_acc
    #all8
    stz audio_on
    stz audio_armed
    stz audio_eof

    ; Replace irq.sof_irq with one that also flips buffers in vertical
    ; blank. irq.install has already masked everything but SOF.
    sei
    lda #<vsync_irq
    sta irq.VEC_IRQ
    lda #>vsync_irq
    sta irq.VEC_IRQ + 1
    stz flip_pending
    cli
    rts

; X (8-bit) = buffer: point both base registers at it. Used at setup, and by
; vsync_irq for every flip.
set_bases
    #all8
    lda base_table + 0,x
    sta @l MT_TEXT_BASE
    lda base_table + 2,x
    sta @l MT_TEXT_BASE + 1
    lda base_table + 4,x
    sta @l MT_TEXT_BASE + 2
    lda base_table + 6,x
    sta @l MT_COLOR_BASE
    lda base_table + 8,x
    sta @l MT_COLOR_BASE + 1
    lda base_table + 10,x
    sta @l MT_COLOR_BASE + 2
    rts

; ------------------------------------------------------------
; BITMAP: blank both framebuffers, show buffer 1 (blank) on bitmap 0 alone.
; Leaves A/X/Y 8-bit.
; ------------------------------------------------------------
setup_bitmap
    #all8
    lda #0
    sta @l MT_CTRL             ; memory text off
    sta @l MSTR_CTRL_0         ; the whole display off while it is rebuilt
    sta @l BM0_CTRL
    sta @l BM1_CTRL            ; a previous program may have left these on
    sta @l BM2_CTRL
    sta @l BKG_B               ; index 0 is transparent: the bars show this
    sta @l BKG_B + 1
    sta @l BKG_B + 2
    sta @l MT_CURSOR
    sta @l video.BRDR_CTRL
    sta @l LAYER_CTRL_0        ; layer 0 <- bitmap 0
    sta @l LAYER_CTRL_1

    #all16                     ; both framebuffers to index 0
    lda #0
    tax
-   sta @l BMBUF0,x
    sta @l BMBUF1,x
    inx
    inx
    bne -                      ; the first 64 KiB of each
-   sta @l BMBUF0 + $10000,x
    sta @l BMBUF1 + $10000,x
    inx
    inx
    cpx #BITMAP_BYTES - $10000
    bne -

    #all8
    ldx #1
    jsr set_bm_addr
    lda #$01                   ; enable, CLUT 0
    sta @l BM0_CTRL
    lda @l MSTR_CTRL_1         ; 60 Hz; memory text and its overlay off
    and #$3e
    sta @l MSTR_CTRL_1
    lda #MC0_GRAPH | MC0_BITMAP
    sta @l MSTR_CTRL_0
    rts

; X (8-bit) = buffer: bitmap 0 shows it.
set_bm_addr
    #all8
    lda bm_table + 0,x
    sta @l BM0_CTRL + 1
    lda bm_table + 2,x
    sta @l BM0_CTRL + 2
    lda bm_table + 4,x
    sta @l BM0_CTRL + 3
    rts

; The flip, BITMAP: X (8-bit) = buffer. Show it, and its palette with it.
; Runs in vsync_irq. The MVN changes DBR, so it is saved around it.
flip_bm
    jsr set_bm_addr
    #all16
    txa                        ; X's high byte is 0 after an 8-bit run
    xba
    asl
    asl                        ; buf * 1024
    clc
    adc #<>PAL_STAGE
    tax
    ldy #<>CLUT0
    lda #1023
    phb
    mvn #`PAL_STAGE, #`CLUT0
    plb
    #all8
    rts

bm_table
    .byte <BMBUF0, <BMBUF1
    .byte >BMBUF0, >BMBUF1
    .byte `BMBUF0, `BMBUF1

; Interleaved by buffer so one index (0 or 1) picks a column.
base_table
    .byte <TEXT0, <TEXT1
    .byte >TEXT0, >TEXT1
    .byte `TEXT0, `TEXT1
    .byte <COLOR0, <COLOR1
    .byte >COLOR0, >COLOR1
    .byte `COLOR0, `COLOR1

; ------------------------------------------------------------
; SOF handler: irq.sof_irq's job (acknowledge, count) plus the flip. Runs at
; the start of vertical blank, so the new base pointers take effect on a
; frame boundary.
; ------------------------------------------------------------
vsync_irq
    ; 16-bit FIRST, so A, X and Y are saved whole whatever the interrupted
    ; code's widths were. An 8-bit pha would lose the hidden B byte, which
    ; this handler then overwrites (lda #0) -- and code that builds a word
    ; with xba in 8-bit mode would resume with it corrupted. rti restores
    ; the interrupted P itself.
    #all16
    pha
    phx
    phy
    php
    phb
    phd
    #all16
    lda #0
    tcd
    #all8
    phk
    plb

    lda @l irq.INT_PENDING0
    and #irq.SOF_BIT
    beq _vi_done
    lda #irq.SOF_BIT
    sta @l irq.INT_PENDING0
    inc irq.sof_counter
    #all16
    #inc32 ticks               ; play's pacing reads only the low word
    #all8
    lda flip_pending
    beq _vi_audio
    #all16
    lda ticks
    sec
    sbc flip_at
    #all8
    bmi _vi_audio              ; not due yet
    beq _vi_flip               ; zero is on time at the actual SOF
    #all16
    #inc32 late                   ; count once when the frame really displays
    #all8
_vi_flip
    ldx flip_buf
    lda vmode
    bne +
    jsr set_bases
    bra ++
+   jsr flip_bm
+   stz flip_pending

_vi_audio
    jsr feed_audio
_vi_done
    pld
    plb
    plp
    ply
    plx
    pla
    rti

; ------------------------------------------------------------
; Audio: send this tick's quota from the ring to the VS1053b. Called by
; vsync_irq once a tick, with DP = 0 and DBR = the program bank.
; ------------------------------------------------------------
feed_audio
    #all8
    lda audio_on
    bne _va_feed
    lda audio_armed            ; armed by play once T0 is known
    beq _fa_quit
    #all16
    lda ticks
    sec
    sbc t0
    #all8
    bmi _fa_quit               ; frame 0 not due yet
    lda #1
    sta audio_on
    stz audio_armed
    bra _va_feed
_fa_quit
    rts                        ; still 8-bit: nothing to send yet
_va_feed
    ; want = q_int + carry out of the fraction + what earlier ticks owe
    #all16
    lda frac_acc
    clc
    adc q_frac
    sta frac_acc
    lda q_int
    adc #0
    clc
    adc owe
    sta want
    lda ring_w                 ; available = (w - r) & mask
    sec
    sbc ring_r
    and #RING_MASK
    cmp want
    bcc _va_short
    lda want
    sta send
    stz owe
    bra _va_send
_va_short
    sta send                   ; everything there is
    lda audio_eof
    and #$00ff
    bne +                      ; the end of the clip, not a starved tick
    #inc32 underruns
+   lda want
    sec
    sbc send
    cmp #OWE_MAX
    bcc +
    lda #OWE_MAX
+   sta owe
_va_send
    lda send
    beq _fa_done
    ; Split at the ring boundary once, rather than testing X for wrap on
    ; every byte. send is at most the available ring contents (< RING_SIZE).
    lda ring_r
    clc
    adc send
    cmp #RING_SIZE
    bcc _va_one_run
    sec
    sbc #RING_SIZE
    sta feed_left             ; bytes to send after wrapping to offset 0
    lda #RING_SIZE
    sec
    sbc ring_r
    tay
    bra _va_first
_va_one_run
    stz feed_left
    ldy send
_va_first
    ldx ring_r
    #acc8idx16
-   lda @l RING,x
    sta @l vs1053.FIFO_DATA
    inx
    dey
    bne -
    #all16
    txa
    and #RING_MASK
    tax
    ldy feed_left
    beq _va_published
    #acc8idx16
-   lda @l RING,x
    sta @l vs1053.FIFO_DATA
    inx
    dey
    bne -
_va_published
    #all16
    stx ring_r
    lda audio_sent
    clc
    adc send
    sta audio_sent
    lda audio_sent + 2
    adc #0
    sta audio_sent + 2
_fa_done
    #all8
    rts

; ------------------------------------------------------------
; Play every frame.
; ------------------------------------------------------------
play
    #all8
    stz stopped
    stz playback_failed
    stz frame_bad
    stz bitmap_staged
    stz back                   ; setup_video shows buffer 1: frame 0 -> 0
    stz drop_run
    stz shown_pics
    #all16
    stz dropped
    stz dropped + 2
    stz holds
    stz holds + 2
    stz rle_frames
    stz rle_frames + 2
    stz frame
    stz frame + 2
    stz late
    stz late + 2
    stz timing_read_late
    stz timing_read_late + 2
    stz timing_decode_late
    stz timing_decode_late + 2
    stz timing_start_late
    stz timing_start_late + 2
    stz timing_worst_late
    stz prefetched
    stz prefetched + 2
    ; Not $7FFF: slack - min_slack is a signed compare and would overflow for
    ; a negative slack, hiding exactly the late frames. Slack never exceeds a
    ; few ticks.
    lda #1000
    sta min_slack
    lda #$ffff                 ; load timing: see the wait loop below
    sta min_idle
    stz idle_sum
    stz idle_sum + 2
    stz idle_sum + 4
    stz meas_count
    stz meas_count + 2

_frame
    ; Wait until the previous frame's flip has happened: until then, this
    ; frame's buffer is still on screen.
    ;
    ; The wait is also the instrument. Each pass is exactly IDLE_CYCLES (inc
    ; abs 8, lda abs 5, and # 3, bne taken 3, all 16-bit, native mode), so
    ; `idle` passes is the time the previous frame left spare, to within one
    ; pass; time stolen by the interrupt is simply not counted as idle. A
    ; frame's load time is then its budget, tpf ticks, minus that.
    ;
    ; This wait follows frame - 1's load. Frame 0 has no full budget -- the
    ; clock starts once it is loaded -- so measuring starts at frame 2's wait,
    ; which times frame 1.
    #all16
    stz idle
_wait_flip
    inc idle
    lda flip_pending
    and #$00ff
    bne _wait_flip

    lda frame + 2              ; frame >= 2, in 32 bits
    bne +
    lda frame
    cmp #2
    bcc _no_measure
+
    #inc32 meas_count
    lda idle
    cmp min_idle
    bcs +
    sta min_idle               ; the least spare time = the slowest load
+   lda idle
    clc
    adc idle_sum
    sta idle_sum
    lda idle_sum + 2
    adc #0
    sta idle_sum + 2
    lda idle_sum + 4           ; 48 bits: two hours of 4-tick budgets can
    adc #0                     ; pass 2^32 passes
    sta idle_sum + 4
_no_measure

    ; The deadline is known before loading (from frame 1: frame 0 sets
    ; t0), so a late compressed frame can be dropped instead of decoded.
    #all16
    lda frame
    ora frame + 2              ; frame 0, not every 65,536th
    beq +
    jsr calc_due
    sta due
+   #all8
    lda back                   ; the hidden buffer: it toggles per flip, so
    sta buf                    ; a dropped frame leaves it hidden
    jsr load_frame
    bcs _frame_loaded
    #all8
    lda frame_bad              ; 1 read error / short file, 2 bad frame
    inc a
    sta playback_failed
    #all16
    stz elapsed
    stz elapsed + 2
    lda frame
    ora frame + 2
    beq +
    jsr set_elapsed
+
    rts                        ; read error or end of file: stop
_frame_loaded
    ; Frame 0 is loaded: start the clock one tick from now, and arm the
    ; audio to start on the same tick.
    #all16
    lda frame
    ora frame + 2              ; frame 0 only: at 65,536 this reset the clock
    bne +
    php
    sei                        ; ticks and ticks + 2 from the same tick
    lda ticks
    clc
    adc #1
    sta t0
    lda ticks + 2
    adc #0
    sta t0 + 2
    plp
    #all8
    lda #1
    sta audio_armed
+
    #all8
    lda frame_skipped
    beq +
    lda frame_hold             ; rep leaves Z alone
    #all16                     ; dropped or held: no flip; the screen keeps
    bne _held                  ; the last frame, the hidden buffer stays hidden
    #inc32 dropped
    jmp _next_frame
_held
    #inc32 holds
    jmp _next_frame
+   #all16
    jsr calc_due
    sta due

    ; slack measures load completion. Presentation lateness is counted
    ; separately by vsync_irq, including a missed SOF when slack was zero.
    sec
    sbc ticks
    sta slack
    lda slack
    sec
    sbc min_slack
    bpl +                      ; values are small: no overflow
    lda slack
    sta min_slack
+
    lda due
    sta flip_at
    #all8
    lda buf
    sta flip_buf
    lda #1
    sta flip_pending           ; last: the ISR reads flip_at/flip_buf after this
    lda back
    eor #1
    sta back
    lda bm_rle
    beq _next_frame
    lda frame_rle
    beq _next_frame
    jsr record_packed_timing

_next_frame
    #all16
    #inc32 frame
    lda frame
    cmp frames
    bne +
    lda frame + 2
    cmp frames + 2
    beq _play_complete
+
    #all8
    jsr get_key                ; Return / Backspace (fire / button 2) stops
    bcc _no_stop
    cmp #KEY_RETURN
    beq _stopped
    cmp #KEY_BACKSPACE
    beq _stopped
_no_stop
    lda bm_v3
    beq _repeat_frame
    lda flip_pending
    beq _repeat_frame
    jsr prefetch_bitmap_frame
_repeat_frame
    jmp _frame
_play_complete

    ; Every audio byte is in the ring: a short tick from here on is the
    ; end of the clip, not an underrun.
    #all8
    lda #1
    sta audio_eof

    ; Let the last flip happen and the last frame show for its full time.
-   lda flip_pending
    bne -
    #all16
    jsr set_elapsed

    ; Let the ring empty, give the codec half a second to play what it
    ; holds, then stop it cleanly.
-   lda ring_r
    cmp ring_w
    bne -
    #all8
    lda #30
    jsr wait_ticks
    stz audio_on
    rts

    ; Stopped by the user: end the CMD18 so the card is free, silence the
    ; codec, and let the report say so.
_stopped
    #all8
    lda #1
    sta stopped
    stz audio_armed
    stz audio_on
    jsr fat.stream_stop
-   lda flip_pending           ; let a frame already due finish its flip
    bne -
    #all16
    jsr set_elapsed
    #all8
    rts

; elapsed (32 bits) <- ticks - t0. Interrupts off for the read, so the two
; words of ticks are from one tick. Called with 16-bit A.
set_elapsed
    php
    sei
    lda ticks
    sec
    sbc t0
    sta elapsed
    lda ticks + 2
    sbc t0 + 2
    sta elapsed + 2
    plp
    rts

; A (16-bit) <- t0 + frame * tpf, the tick frame is due, modulo 65,536:
; only frame's low word matters, and every user compares by signed
; difference, which survives the wrap. Uses div_n and X.
calc_due
    #all16
    lda frame
    sta div_n
    lda #0
    ldx tpf
-   clc
    adc div_n
    dex
    bne -
    clc
    adc t0
    rts

; ------------------------------------------------------------
; Read one frame block into buffer `buf`. C=1 OK. Bitmap frames use fixed
; audio/palette/pixel phases; text frames use their V4/V5 section offsets.
;
; Each section streams STRAIGHT to its destination (fat.into / sd.dest):
; the font into font bank `buf`, the glyphs into the text plane's character
; bytes, the colours into the colour plane. Copied out of sd.sector: the
; audio slice (the ring wraps) and the palette half, which has to reach both
; FG and BG LUT 0 -- and the LUTs read back as zero, so it cannot be streamed
; into one and copied to the other. Measured before this: ~160,000 cycles
; a frame went on copying (README, FRAME LOAD).
;
; The last glyph and colour sectors carry zero padding after the real data.
; Stored whole, it lands in the letterbox's bottom bar rows -- as glyph 0 and
; colour 0, exactly what the bars hold already. check_vid.py checks the
; padding is zero.
; ------------------------------------------------------------
load_frame
    #all8
    stz frame_skipped          ; only load_bitmap_frame ever drops
    lda vmode
    beq load_text_frame
    jmp load_bitmap_frame

load_text_frame
    stz sec_k
_lf_sector
    jsr aim
    jsr fat.stream_next
    bcs +
    stz fat.into
    clc
    rts
+
    jsr after
    #all8
    inc sec_k
    lda sec_k
    cmp blk_sectors
    bne _lf_sector
    stz fat.into               ; leave stream_next's default as found
    sec
    rts

; Stage one V3 frame while the preceding flip is pending. That flip reads
; the other palette slot. PACKED_BUF is free after the preceding decode.
; Only the foreground reads the card. Raw pixels must wait for the flip.
prefetch_bitmap_frame
    #all16
    lda ring_r
    clc
    sbc ring_w
    and #RING_MASK
    cmp #BM2_AUDIO_MAX
    #all8
    bcc _prefetch_done
    lda back
    sta buf
    jsr stage_bitmap_frame
    lda #1
    adc #0                     ; 1 failed, 2 ready, 0 not attempted
    sta bitmap_staged
    cmp #2
    bne _prefetch_done
    #all16
    #inc32 prefetched
    #all8
_prefetch_done
    rts

; Read audio, palette and any packed pixels. This never writes a framebuffer.
stage_bitmap_frame
    #all16
    lda ticks
    sta timing_read_start
    #all8
    stz sec_k
    stz fat.into
    stz frame_hold
    stz frame_rle
_lb_audio
    jsr fat.stream_next
    bcs +
    jmp _stage_fail
+   lda bm_rle                 ; F256BMV2: sector 0 says what follows
    beq _lb_put
    lda sec_k
    bne _lb_put
    jsr frame_header
    bcs +
    jmp _stage_bad
+
_lb_put
    jsr put_audio
    inc sec_k
    lda sec_k
    cmp #BM_SEC_PAL
    bne _lb_audio

    jsr aim_bm_pal
_lb_palette
    jsr fat.stream_next
    bcs +
    jmp _stage_fail
+
    inc sec_k
    lda sec_k
    cmp #BM_SEC_PIX
    bne _lb_palette

    lda frame_rle
    beq _stage_done
    jsr aim_packed
    jsr read_bitmap_pixels
    bcc _stage_fail
    #all16
    lda ticks
    sta timing_read_end
    #all8
_stage_done
    stz fat.into
    sec
    rts
_stage_bad
    #all8
    lda #1
    sta frame_bad
_stage_fail
    stz fat.into
    clc
    rts

read_bitmap_pixels
    #all8
_lb_pixels
    jsr fat.stream_next
    bcc _pixels_done
    inc sec_k
    lda sec_k
    cmp blk_sectors
    bne _lb_pixels
    sec
_pixels_done
    stz fat.into
    rts

load_bitmap_frame
    #all8
    stz frame_skipped
    lda bitmap_staged
    stz bitmap_staged
    beq _load_unstaged
    cmp #2
    beq _load_staged
    clc
    rts
_load_unstaged
    jsr stage_bitmap_frame
    bcs _load_staged
    rts
_load_staged
    lda frame_hold
    beq +
    lda #1                     ; HOLD: no pixel sectors, and no flip
    sta frame_skipped
    sec
    rts
+   lda frame_rle
    bne _load_packed
    jsr aim_bm_pix
    jsr read_bitmap_pixels
    bcs _lb_done
    rts
_load_packed
    lda bm_v3                  ; F256BMV3 never drops: see DELTA FRAMES
    bne _lb_decode
    ; DROP a frame that is already due: decoding it would only make it,
    ; and every frame after it, later. Its audio is already in the ring and
    ; its sectors are read, so the stream stays in step. Never frame 0,
    ; whose due tick does not exist yet.
    ;
    ; At most MAX_DROP_RUN in a row, then one is decoded however late: a
    ; clip whose sectors alone take longer than a frame would otherwise
    ; be late at every check and freeze on frame 0 (seen with Tigger at
    ; 10 fps, 2026-11-21). convert.py refuses such clips, but the picture
    ; must still move if one is played.
    #all16
    lda frame
    ora frame + 2
    beq _lb_decode
    lda ticks
    sec
    sbc due
    bmi _lb_decode             ; not yet due: decode
    #all8
    lda drop_run
    cmp #MAX_DROP_RUN
    bcs _lb_decode             ; dropped enough in a row: show this one
    inc drop_run
    lda #1
    sta frame_skipped
    bra _lb_done
_lb_decode
    #all8
    stz drop_run
    #all16
    lda ticks
    sta timing_decode_start
    #all8
    jsr decode_into_buf
    bcc _lb_bad
    #all16
    lda ticks
    sta timing_decode_end
    #inc32 rle_frames
    #all8
_lb_done
    lda frame_skipped
    bne +
    lda shown_pics             ; buffers that now hold a picture, up to 2
    cmp #2
    bcs +
    inc shown_pics
+   sec
    rts
_lb_bad
    #all8
    lda #1
    sta frame_bad              ; malformed, not a read error: report says so
_lb_fail
    #all8
    stz fat.into
    clc
    rts

; F256BMV2: sector 0 of a block is in sd.sector. Check its frame header and
; set blk_sectors, frame_rle and packed_len from it. C=1 OK. Nothing is
; read on the strength of a header that does not agree with itself:
;   raw  encoding 0, raw_sectors (115, 60 at 320x88), raw_bytes pixel bytes
;   RLE  encoding 1, 1..raw_bytes bytes, 5 + ceil(bytes / 512) sectors
;   V3   encoding 2 (delta) as RLE, once two pictures have loaded;
;        encoding 3 (hold) 5 sectors, 0 pixel bytes, after a picture
frame_header
    #all16
    lda sd.sector              ; the audio slice must fit its sectors
    cmp #BM2_AUDIO_MAX + 1
    bcs _fh_bad_near
    #all8
    stz frame_rle
    stz frame_hold
    stz rle_skips + 1          ; plain RLE unless this is a delta
    lda sd.sector + 2
    beq _fh_raw
    cmp #1
    beq _fh_rle
    ldy bm_v3                  ; encodings 2 and 3 are F256BMV3's
    beq _fh_bad_near
    cmp #3
    beq _fh_hold
    cmp #2
    bne _fh_bad_near
    lda shown_pics             ; a delta needs its buffer drawn: both are
    cmp #2                     ; once two pictures have loaded
    bcc _fh_bad_near
    lda #$80
    sta rle_skips + 1
    bra _fh_rle
_fh_bad_near
    jmp _fh_bad
_fh_rle
    #all16
    lda sd.sector + 4
    beq _fh_bad
    cmp raw_bytes              ; never more than a raw frame
    beq +
    bcs _fh_bad
+   sta packed_len
    clc
    adc #511                   ; <= 56,831: no carry
    xba
    and #$00ff
    lsr a                      ; ceil(bytes / 512)
    clc
    adc #BM_SEC_PIX
    sta tmp
    lda sd.sector + 3
    and #$00ff
    cmp tmp
    bne _fh_bad
    #all8
    sta blk_sectors
    lda #1
    sta frame_rle
    sec
    rts
_fh_raw
    lda sd.sector + 3
    cmp raw_sectors
    bne _fh_bad
    #all16
    lda sd.sector + 4
    cmp raw_bytes
    bne _fh_bad
    #all8
    lda raw_sectors
    sta blk_sectors
    sec
    rts
_fh_hold                       ; 5 sectors and no pixels, after a picture
    lda shown_pics
    beq _fh_bad
    lda sd.sector + 3
    cmp #BM_SEC_PIX
    bne _fh_bad
    #all16
    lda sd.sector + 4
    bne _fh_bad
    #all8
    lda #BM_SEC_PIX
    sta blk_sectors
    lda #1
    sta frame_hold
    sec
    rts
_fh_bad
    #all8
    clc
    rts

; Decode PACKED_BUF into framebuffer `buf` at the picture's top row. The
; picture runs 1,024 bytes into the bank above; decode_to splits for it,
; and decode_row2 (320x88) writes through long pointers that carry.
decode_into_buf
    #all16
    lda #BM_TOP * BITMAP_W
    sta rle_out
    #all8
    ldx buf
    lda bm_table + 4,x
    sta rle_out + 2
    lda bm_wide
    cmp #1
    bne +
    jmp decode_row2
+   jmp decode_to

aim_packed                     ; PACKED_BUF, whole sectors
    #all16
    lda #<>PACKED_BUF
    sta sd.dest
    #all8
    lda #`PACKED_BUF
    sta sd.dest + 2
    lda #fat.INTO_PACKED
    sta fat.into
    rts

; Before sector `sec_k`: say where stream_next should put it.
aim
    #all8
    lda sec_k
    cmp t_font
    bcs +
    stz fat.into               ; audio: into sd.sector, then put_audio
    rts
+   bne +
    jmp aim_font               ; the first font sector; the rest follow on
+   cmp t_pal
    bcc _aim_keep
    cmp t_glyph
    bcs +
    stz fat.into               ; palette: into sd.sector -- see `after`
    rts
+   bne +
    jmp aim_glyphs             ; the first glyph sector
+   cmp t_colour
    bne _aim_keep
    jmp aim_colours            ; the first colour sector
_aim_keep
    rts                        ; a later sector of the same section

; After sector `sec_k`: whatever it still needs.
after
    #all8
    lda sec_k
    cmp #SEC_FONT              ; audio, in both formats
    bcs +
    jmp put_audio
+   cmp t_pal
    bcc _after_done
    cmp t_glyph
    bcs _after_done
    ; This frame's palette half, from sd.sector into BOTH FG and BG LUT 0,
    ; so any cell can pair any two colours.
    ;
    ; NOT streamed into FG and then copied FG -> BG: that was tried
    ; (2026-11-19) and every cell's background came out black. The memory-
    ; text LUTs evidently read back as zero, so an MVN out of them copies
    ; black. They are write-only as far as this code is concerned.
    #all16
    lda buf
    and #$0001
    xba
    asl                        ; half * 512
    sta tmp
    clc
    adc #<>FG_LUT0
    tay
    ldx #sd.sector
    lda #511
    phb
    mvn #0, #IO_BANK
    plb
    #all16
    lda tmp
    clc
    adc #<>BG_LUT0
    tay
    ldx #sd.sector
    lda #511
    phb
    mvn #0, #IO_BANK
    plb
_after_done
    #all8
    rts

; The aim_* routines point sd.dest at their section and set fat.into.
aim_font                       ; font bank `buf`: $F0A000 + buf * $800
    ; (V5: banks 2*buf, 2*buf+1, at buf * $1000.) tx512 is a BYTE, so it is
    ; tested with 8-bit registers: a 16-bit `ldx tx512` also read t_font
    ; (3), never saw zero, and sent every V4 odd frame's font to bank 2
    ; while its cells drew from bank 1.
    #all8
    lda tx512
    tax                        ; X = 0 (V4) or 1 (V5), high byte clear
    #all16
    lda buf
    and #$0001
    xba
    asl
    asl
    asl
    cpx #0
    beq +
    asl
+   clc
    adc #<>FONT_BANK0
    sta sd.dest
    #all8
    lda #IO_BANK
    sta sd.dest + 2
    lda #1
    sta fat.into
    rts

aim_glyphs                     ; text plane `buf`, character bytes
    #all16
    lda #<>TEXT0 + TOP_TEXT
    ldx buf
    beq +
    lda #<>TEXT1 + TOP_TEXT
+   sta sd.dest
    #all8
    lda #PLANE_BANK
    sta sd.dest + 2
    lda #2                     ; V4: glyph bytes only, the attributes stay
    ldx tx512
    beq +
    lda #1                     ; V5: (glyph, attribute) pairs, whole
+   sta fat.into
    rts

aim_colours                    ; colour plane `buf`
    #all16
    lda #<>COLOR0 + TOP_COLOUR
    ldx buf
    beq +
    lda #<>COLOR1 + TOP_COLOUR
+   sta sd.dest
    #all8
    lda #PLANE_BANK
    sta sd.dest + 2
    lda #1
    sta fat.into
    rts

aim_bm_pal                     ; PAL_STAGE + buf * 1024
    #all16
    lda buf
    and #$0001
    xba
    asl
    asl
    clc
    adc #<>PAL_STAGE
    sta sd.dest
    #all8
    lda #`PAL_STAGE
    sta sd.dest + 2
    lda #1
    sta fat.into
    rts

aim_bm_pix                     ; framebuffer `buf`, the picture's top row
    #all8
    ldx buf
    #all16
    lda #BM_TOP * BITMAP_W     ; both buffers start on a bank boundary
    sta sd.dest
    #all8
    lda bm_table + 4,x
    sta sd.dest + 2
    lda #3                     ; 160 wide: 2x2
    ldx bm_wide
    beq +
    cpx #2
    bne _aim_bm_rows
    lda #1                     ; 320x176: direct, no duplicated rows
    bra +
_aim_bm_rows
    #all16
    stz sd.dbl_col             ; 320 wide: rows only, from column 0
    #all8
    lda #4
+   sta fat.into
    rts

; Audio sector 0-2 -> the ring. Sector 0 starts with the slice's 2-byte
; length; the slice then runs on through sectors 1 and 2 as needed. The
; whole slice is checked for room once, at sector 0, and dropped (counted in
; overflows) if it would not fit -- which a ring this size never should.
put_audio
    #all16
    lda sec_k
    bne _pa_more
    lda sd.sector
    sta a_left
    cmp slice_min
    bcs +
    sta slice_min
+   cmp slice_max
    bcc +
    sta slice_max
+
    lda ring_r                 ; free = (r - w - 1) & mask
    clc
    sbc ring_w
    and #RING_MASK
    cmp a_left
    bcs +
    #inc32 overflows
    stz a_left
    #all8
    rts
+
    #all16                     ; arrived 16-bit; resync the assembler too
    ldx audio_off              ; the data follows the length (V2: + header)
    bra _pa_copy
_pa_more
    ldx #0
_pa_copy
    ; this sector's share: min(a_left, 512 - X)
    stx tmp
    lda #512
    sec
    sbc tmp
    cmp a_left
    bcc +
    lda a_left
+   sta count
    lda a_left
    sec
    sbc count
    sta a_left
    lda count
    beq _pa_done
    clc
    adc audio_put
    sta audio_put
    lda audio_put + 2
    adc #0
    sta audio_put + 2
    lda count
    clc
    adc tmp
    sta a_end                  ; copy sd.sector[X .. a_end)
    ; Split at the ring boundary. Each contiguous run can use MVN instead
    ; of a byte copy loop. Publish ring_w only after both runs finish, so
    ; the ISR cannot consume a partially copied slice. MVN is interruptible;
    ; vsync_irq preserves its A/X/Y widths and temporarily changed DBR.
    lda #RING_SIZE
    sec
    sbc ring_w
    cmp count
    bcc +
    lda count
+   sta count                 ; first run's length, always nonzero
    lda tmp
    clc
    adc #<>sd.sector
    tax
    lda ring_w
    clc
    adc #<>RING
    tay
    lda count
    dec a
    phb
    mvn #`sd.sector, #`RING
    plb
    txa
    sec
    sbc #<>sd.sector
    tax                       ; source offset after the first run
    tya
    sec
    sbc #<>RING
    and #RING_MASK
    tay
    cpx a_end
    beq _pa_published
    stx tmp
    txa
    clc
    adc #<>sd.sector
    tax
    ldy #<>RING
    lda a_end
    sec
    sbc tmp
    dec a
    phb
    mvn #`sd.sector, #`RING
    plb
    tya
    sec
    sbc #<>RING
    tay
_pa_published
    sty ring_w                 ; one 16-bit store: the ISR sees it whole
_pa_done
    #all8
    rts

; ------------------------------------------------------------
; Back to the normal text screen, and say how it went.
; ------------------------------------------------------------
report
    ; irq.sof_irq back, so the terminal's own vblank work runs again.
    #all8
    sei
    lda #<irq.sof_irq
    sta irq.VEC_IRQ
    lda #>irq.sof_irq
    sta irq.VEC_IRQ + 1
    cli
    ; Graphics off: mode_text_ext only ORs text in, and would leave a
    ; bitmap showing under it.
    lda #0
    sta @l BM0_CTRL
    lda #MC0_TEXT
    sta @l MSTR_CTRL_0
    jsr video.mode_text_ext
    jsr terminal.home

    #acc8idx16
    ldx #msg_done
    lda stopped
    beq +
    ldx #msg_stopped
+   lda playback_failed
    beq +
    ldx #msg_read_error
    cmp #2
    bne +
    ldx #msg_bad_frame
+   jsr print_z
    jsr terminal.newline
    lda playback_failed
    cmp #1
    bne _no_sd_why
    ; Which SD step failed: fat.sn_fail 1 = a CMD18 block, 2 = the CMD12
    ; after the file's last sector; sd.stop_why 1 no R1, 2 R1 nonzero,
    ; 3 busy timeout; then that R1 and fat.status.
    ldx #msg_sd_why
    jsr print_z
    lda fat.sn_fail
    jsr print_byte_dec
    ldx #msg_stop_why
    jsr print_z
    lda sd.stop_why
    jsr print_byte_dec
    ldx #msg_stop_r1
    jsr print_z
    lda sd.stop_r1
    jsr print_byte_dec
    ldx #msg_fat_status
    jsr print_z
    lda fat.status
    jsr print_byte_dec
    jsr terminal.newline
_no_sd_why
    #acc8idx16

    ldx #msg_slow              ; how the card was read
    lda fast_mode
    beq +
    ldx #msg_fast
+   jsr print_z
    jsr terminal.newline
    lda fast_mode
    beq +
    ldx #msg_stop_wait         ; how late the end-of-file CMD12 answered
    jsr print_z
    #all16
    lda sd.stop_wait
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_stop_bytes
    jsr print_z
    #all16
    lda sd.stop_wait_max
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_stop_seen
    jsr print_z
    ldy #0
-   lda sd.stop_seen,y
    phy
    jsr print_byte_dec
    lda #' '
    jsr terminal.write
    ply
    iny
    cpy #4
    bne -
    jsr terminal.newline
+   #acc8idx16

    ldx #msg_played
    jsr print_z
    #acc8idx16
    ldx #frame
    jsr report_u32
    #acc8idx16
    ldx #msg_of
    jsr print_z
    #acc8idx16
    ldx #frames
    jsr report_u32
    jsr terminal.newline

    #all8
    lda bm_rle
    beq _rp_no_rle
    #acc8idx16
    ldx #msg_rle_frames
    jsr print_z
    #acc8idx16
    ldx #rle_frames
    jsr report_u32
    #acc8idx16
    ldx #msg_of
    jsr print_z
    #acc8idx16
    ldx #frame
    jsr report_u32
    #acc8idx16
    ldx #msg_dropped
    lda bm_v3
    beq +
    ldx #msg_holds             ; V3 never drops; it holds where it must
+   jsr print_z
    #acc8idx16
    ldx #dropped
    lda bm_v3
    beq +
    ldx #holds
+   jsr report_u32
    jsr terminal.newline
_rp_no_rle
    #acc8idx16
    ldx #msg_late
    jsr print_z
    #acc8idx16
    ldx #late
    jsr report_u32
    jsr terminal.newline

    #acc8idx16
    ldx #msg_slack
    jsr print_z
    #all16
    lda min_slack
    bpl +
    #all8
    lda #'-'
    jsr terminal.write
    #all16
    lda min_slack
    eor #$ffff
    inc a
+   sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_ticks
    jsr print_z
    jsr terminal.newline

    #acc8idx16
    ldx #msg_underruns
    jsr print_z
    #acc8idx16
    ldx #underruns
    jsr report_u32
    #acc8idx16
    ldx #msg_overflows
    jsr print_z
    #acc8idx16
    ldx #overflows
    jsr report_u32
    jsr terminal.newline

    jsr report_audio_stats

    jsr report_load_stats
    jsr report_packed_timing

    #acc8idx16
    ldx #msg_elapsed
    jsr print_z
    #acc8idx16
    ldx #elapsed
    jsr report_u32
    #acc8idx16
    ldx #msg_expected
    jsr print_z
    #all16
    lda frames                 ; the last frame is due (frames - 1) * tpf
    sec                        ; after the first, all 32 bits
    sbc #1
    sta ld_d
    lda frames + 2
    sbc #0
    sta ld_d + 2
    stz div_n
    stz div_n + 2
    ldx tpf
-   lda div_n
    clc
    adc ld_d
    sta div_n
    lda div_n + 2
    adc ld_d + 2
    sta div_n + 2
    dex
    bne -
    jsr print_dec
    #acc8idx16
    ldx #msg_close
    jsr print_z
    jsr terminal.newline
    #all8
    rts

; ------------------------------------------------------------
; A (16-bit) = idle passes of the wait loop. Print the matching load time,
;   load = tpf * TICK_CYCLES - idle * IDLE_CYCLES
; as ticks to two decimals (one hundredth = TICK_CYCLES / 100 cycles).
; ------------------------------------------------------------
print_load
    #all16
    sta tmp
    stz div_n                  ; div_n = idle * IDLE_CYCLES, 32-bit
    stz div_n + 2
    ldx #IDLE_CYCLES
-   lda div_n
    clc
    adc tmp
    sta div_n
    lda div_n + 2
    adc #0
    sta div_n + 2
    dex
    bne -
    stz load_c                 ; load_c = tpf * TICK_CYCLES
    stz load_c + 2
    ldx tpf
-   lda load_c
    clc
    adc #<>TICK_CYCLES
    sta load_c
    lda load_c + 2
    adc #TICK_CYCLES >> 16
    sta load_c + 2
    dex
    bne -
    lda load_c                 ; load = budget - idle; clamp at 0
    sec
    sbc div_n
    sta div_n
    lda load_c + 2
    sbc div_n + 2
    sta div_n + 2
    bcs +
    stz div_n
    stz div_n + 2
+   lda #HUNDREDTH             ; hundredths of a tick
    sta div_d
    jsr udiv32
print_hundredths
    #all16
    lda #100
    sta div_d
    jsr udiv32                 ; whole ticks in div_n, hundredths in div_r
    lda div_r
    sta tmp
    jsr print_dec
    #all8
    lda #'.'
    jsr terminal.write
    #all16
    lda tmp                    ; two digits, with a leading zero
    sta div_n
    stz div_n + 2
    lda #10
    sta div_d
    jsr udiv32
    #all8
    lda div_n
    clc
    adc #'0'
    jsr terminal.write
    lda div_r
    clc
    adc #'0'
    jsr terminal.write
    rts

fail
    jsr print_z
    jsr terminal.newline
_fail_halt
    wai
    bra _fail_halt

; A (8-bit) ticks.
wait_ticks
    #all8
    clc
    adc irq.sof_counter
-   cmp irq.sof_counter
    bne -
    rts

; Count which phase crossed the due SOF for packed frames that missed it.
; At equality the ISR has already run, so that SOF can no longer show it.
record_packed_timing
    #all16
    lda frame
    ora frame + 2
    beq _packed_done             ; frame 0 sets the clock after loading
    lda timing_decode_end
    sec
    sbc due
    bmi _packed_done
    inc a                        ; one tick late if decode ended on due SOF
    cmp timing_worst_late
    bcc _packed_classify
    beq _packed_classify
    sta timing_worst_late
    lda frame
    sta timing_worst_frame
    lda frame + 2
    sta timing_worst_frame + 2
    lda timing_read_end
    sec
    sbc timing_read_start
    sta timing_worst_read
    lda timing_decode_end
    sec
    sbc timing_decode_start
    sta timing_worst_decode
_packed_classify
    lda timing_read_start
    sec
    sbc due
    bpl _packed_started_late
    lda timing_read_end
    sec
    sbc due
    bmi _packed_decode_late
    #inc32 timing_read_late
    bra _packed_done
_packed_started_late
    #inc32 timing_start_late
    bra _packed_done
_packed_decode_late
    #inc32 timing_decode_late
_packed_done
    #all8
    rts

report_packed_timing
    #all8
    lda bm_rle
    bne +
    rts
+   #all16
    lda prefetched
    ora prefetched + 2
    beq +
    #acc8idx16
    ldx #msg_prefetched
    jsr print_z
    #acc8idx16
    ldx #prefetched
    jsr report_u32
    jsr terminal.newline
+   #acc8idx16
    ldx #msg_timing_read_late
    jsr print_z
    #acc8idx16
    ldx #timing_read_late
    jsr report_u32
    #acc8idx16
    ldx #msg_timing_decode_late
    jsr print_z
    #acc8idx16
    ldx #timing_decode_late
    jsr report_u32
    #acc8idx16
    ldx #msg_timing_start_late
    jsr print_z
    #acc8idx16
    ldx #timing_start_late
    jsr report_u32
    jsr terminal.newline
    #all16
    lda timing_worst_late
    beq _packed_report_done
    #acc8idx16
    ldx #msg_timing_worst_frame
    jsr print_z
    #acc8idx16
    ldx #timing_worst_frame
    jsr report_u32
    #acc8idx16
    ldx #msg_timing_worst_read
    jsr print_z
    #all16
    lda timing_worst_read
    jsr print_timing_word
    #acc8idx16
    ldx #msg_timing_worst_decode
    jsr print_z
    #all16
    lda timing_worst_decode
    jsr print_timing_word
    jsr terminal.newline
_packed_report_done
    #all8
    rts

print_timing_word
    sta div_n
    stz div_n + 2
    jmp print_dec

; Idle-derived load timing assumes the previous flip happened on schedule.
; Once a deadline is missed, elapsed wall ticks are the useful measurement:
; do not subtract idle time from a budget that the frame already exceeded.
;
; Read-ahead does not invalidate it. Between two on-time flips -- exactly
; tpf ticks apart -- the CPU finishes one frame, stages the next
; (prefetch_bitmap_frame) and idles in _wait_flip for the rest. So
; tpf - idle is still the CPU work per frame period: AVG is as before, and
; MAX is the busiest period (one frame's finish plus the next one's staging)
; rather than one frame on its own. A note line says so.
report_load_stats
    #all16
    lda late
    ora late + 2
    bne +
    jmp _rl_on_time
+
    #acc8idx16
    ldx #msg_load_invalid
_rl_print_unavailable
    jsr print_z
    jsr terminal.newline
    #all16
    lda frame + 2              ; frame >= 2, in 32 bits
    bne +
    lda frame
    cmp #2
    bcc _rl_done
+
    #acc8idx16
    ldx #msg_frame_interval
    jsr print_z
    #all16
    lda frame
    sec
    sbc #1
    sta ld_d
    lda frame + 2
    sbc #0
    sta ld_d + 2
    stz ld_n
    stz ld_n + 2
    stz ld_n + 4
    ldx #100                  ; hundredths of actual frame interval
-   lda ld_n
    clc
    adc elapsed
    sta ld_n
    lda ld_n + 2
    adc elapsed + 2
    sta ld_n + 2
    lda ld_n + 4
    adc #0
    sta ld_n + 4
    dex
    bne -
    jsr udiv48                ; elapsed * 100 / (frames - 1)
    lda ld_n
    sta div_n
    lda ld_n + 2
    sta div_n + 2
    jsr print_hundredths
    #acc8idx16
    ldx #msg_load_ticks
    jsr print_z
    jsr terminal.newline
_rl_done
    #all8
    rts
_rl_on_time
    #all16
    lda prefetched
    ora prefetched + 2
    beq +
    #acc8idx16
    ldx #msg_load_prefetched
    jsr print_z
    jsr terminal.newline
+
    ; FRAME LOAD: the average and the slowest, in ticks, against the budget.
    #acc8idx16
    ldx #msg_load
    jsr print_z
    #all16
    lda meas_count
    ora meas_count + 2
    bne +
    jmp _no_load               ; too short a clip to have measured anything
+   lda idle_sum               ; average idle passes = sum / count
    sta ld_n
    lda idle_sum + 2
    sta ld_n + 2
    lda idle_sum + 4
    sta ld_n + 4
    lda meas_count
    sta ld_d
    lda meas_count + 2
    sta ld_d + 2
    jsr udiv48
    lda ld_n
    jsr print_load
    #acc8idx16
    ldx #msg_load_max
    jsr print_z
    #all16
    lda min_idle
    jsr print_load
    #acc8idx16
    ldx #msg_load_of
    jsr print_z
    #all16
    lda tpf
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_load_ticks
    jsr print_z
_no_load
    jsr terminal.newline

    #all8
    rts

; Audio accounting for hardware diagnosis. These counters are independent
; of the ring indexes and are never used to make playback decisions.
report_audio_stats
    #acc8idx16
    ldx #msg_audio_put
    jsr print_z
    ldx #audio_put
    jsr report_u32
    #acc8idx16
    ldx #msg_of
    jsr print_z
    ldx #audio_total
    jsr report_u32
    #acc8idx16
    ldx #msg_audio_sent
    jsr print_z
    ldx #audio_sent
    jsr report_u32
    jsr terminal.newline
    #acc8idx16
    ldx #msg_audio_quota
    jsr print_z
    #all16
    lda q_int
    sta div_n
    stz div_n + 2
    jsr print_dec
    #all8
    lda #'+'
    jsr terminal.write
    #all16
    lda q_frac
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_audio_slice
    jsr print_z
    #all16
    lda slice_min
    sta div_n
    stz div_n + 2
    jsr print_dec
    #all8
    lda #'-'
    jsr terminal.write
    #all16
    lda slice_max
    sta div_n
    stz div_n + 2
    jsr print_dec
    jsr terminal.newline
    rts

; X points to a 32-bit diagnostic value in bank zero.
report_u32
    #all16
    lda @w 0,x
    sta div_n
    lda @w 2,x
    sta div_n + 2
    jsr print_dec
    rts

; ---- Printing (as tests/e2e/sd_speed) ------------------------------------

; ld_n (48 bits) / ld_d (32 bits) -> ld_n quotient, ld_r remainder. For
; the sums and totals that outgrew udiv32's 16-bit divisor: the audio
; quota, the load average and the frame interval. Leaves 16-bit A/X/Y.
udiv48
    #all16
    stz ld_r
    stz ld_r + 2
    ldx #48
_u48
    asl ld_n
    rol ld_n + 2
    rol ld_n + 4
    rol ld_r
    rol ld_r + 2
    bcs _u48_sub               ; bit 32 of the remainder: past any divisor
    lda ld_r + 2
    cmp ld_d + 2
    bcc _u48_next
    bne _u48_sub
    lda ld_r
    cmp ld_d
    bcc _u48_next
_u48_sub
    lda ld_r                   ; modulo 2^32, right even with bit 32 set
    sec
    sbc ld_d
    sta ld_r
    lda ld_r + 2
    sbc ld_d + 2
    sta ld_r + 2
    inc ld_n                   ; the quotient bit asl just cleared
_u48_next
    dex
    bne _u48
    rts

; div_n (32 bits) / div_d (16 bits) -> div_n quotient, div_r remainder.
udiv32
    #all16
    stz div_r
    ldx #32
_ud
    asl div_n
    rol div_n + 2
    rol div_r
    bcs _ud_sub
    lda div_r
    cmp div_d
    bcc _ud_next
_ud_sub
    lda div_r
    sec
    sbc div_d
    sta div_r
    inc div_n
_ud_next
    dex
    bne _ud
    rts

; Print A (8-bit) in decimal. Returns 8-bit A, 16-bit X/Y.
print_byte_dec
    #all16
    and #$00ff
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    rts

; Print div_n in decimal. Destroys div_n.
print_dec
    #all16
    stz digits
_pd
    lda #10
    sta div_d
    jsr udiv32
    #all8
    lda div_r
    clc
    adc #'0'
    pha
    inc digits
    #all16
    lda div_n
    ora div_n + 2
    bne _pd
    #all8
_pd_out
    pla
    jsr terminal.write
    dec digits
    bne _pd_out
    rts

print_z
    #acc8idx16
_char
    lda @w 0,x
    beq _done
    jsr terminal.write
    inx
    bra _char
_done
    #acc8idx16
    rts

magic
    .text "F256TXV4"
magic_v5
    .text "F256TXV5"
magic_bm
    .text "F256BMV1"
magic_bm2
    .text "F256BMV2"
magic_bm3
    .text "F256BMV3"
msg_title
    .text "F256 VIDEO PLAYER", 0
msg_mode_text
    .text ", TEXT 80x44", 0
msg_mode_v5
    .text ", TEXT 80x44, 512 GLYPHS", 0
msg_mode_bm
    .text ", BITMAP 160x88", 0
msg_mode_bm_wide
    .text ", BITMAP 320x88", 0
msg_mode_bm_full
    .text ", BITMAP 320x176", 0
msg_mode_bm_rle
    .text ", BITMAP 320x176 RLE", 0
msg_mode_bm_delta
    .text ", BITMAP 320x176 DELTA", 0
msg_mode_wide_rle
    .text ", BITMAP 320x88 RLE", 0
msg_mode_wide_delta
    .text ", BITMAP 320x88 DELTA", 0
msg_rle_frames
    .text "RLE FRAMES DECODED ", 0
msg_dropped
    .text "  DROPPED ", 0
msg_holds
    .text "  HOLDS ", 0
msg_stop_wait
    .text "SD STOP: R1 AFTER ", 0
msg_stop_bytes
    .text " BYTES, MOST ", 0
msg_stop_seen
    .text "  FIRST ", 0
msg_sd_why
    .text "SD FAIL AT ", 0
msg_stop_why
    .text "  CMD12 WHY ", 0
msg_stop_r1
    .text "  R1 ", 0
msg_fat_status
    .text "  FAT STATUS ", 0
msg_bad_frame
    .text "PLAYBACK FAILED: MALFORMED FRAME HEADER OR RLE DATA", 0
msg_every
    .text ", EVERY ", 0
msg_ticks_short
    .text " TICKS", 0
msg_help
    .text "W/S OR STICK: CHOOSE   RETURN OR FIRE: PLAY   RETURN/BACKSPACE: STOP", 0
msg_none
    .text "NO .VID FILES IN THE SD-CARD ROOT.", 0
msg_none2
    .text "MAKE ONE WITH convert.py ON A PC, COPY IT TO THE CARD, THEN PRESS A KEY.", 0
msg_back
.if AUTO
    .text "PRESS RETURN OR FIRE TO PLAY AGAIN", 0
msg_auto_missing
    .text "NOT ON THE CARD: PUT ", AUTOPLAY, " IN THE ROOT FOLDER", 0
autoplay_name
    .text AUTOPLAY
.else
    .text "PRESS RETURN OR FIRE FOR THE LIST", 0
.endif
msg_stopped
    .text "PLAYBACK STOPPED", 0
msg_read_error
    .text "PLAYBACK FAILED: FRAME READ ERROR OR TRUNCATED FILE", 0
msg_no_card
    .text "NO CARD: fat.mount failed", 0
msg_no_file
    .text "COULD NOT OPEN THE FILE", 0
msg_bad_header
    .text "NOT A PLAYABLE .VID: NEEDS F256TXV4/V5 OR F256BMV1/V2", 0
msg_load_invalid
    .text "FRAME LOAD UNAVAILABLE: DEADLINES MISSED", 0
msg_load_prefetched
    .text "READ-AHEAD: FRAME LOAD = CPU WORK PER FRAME PERIOD, INCL. STAGING THE NEXT", 0
msg_prefetched
    .text "FRAMES STAGED BEFORE BUFFER WAIT ", 0
msg_timing_read_late
    .text "PACKED MISSES: READ PHASE ", 0
msg_timing_decode_late
    .text "  DECODE PHASE ", 0
msg_timing_start_late
    .text "  ALREADY LATE ", 0
msg_timing_worst_frame
    .text "WORST PACKED MISS: FRAME #", 0
msg_timing_worst_read
    .text "  READ PHASE TICKS ", 0
msg_timing_worst_decode
    .text "  DECODE TICKS ", 0
msg_frame_interval
    .text "ACTUAL FRAME INTERVAL AVG ", 0
msg_load
    .text "FRAME LOAD AVG ", 0
msg_load_max
    .text "  MAX ", 0
msg_load_of
    .text "  OF ", 0
msg_load_ticks
    .text " TICKS", 0
msg_fast
    .text "SD: ONE MULTI-BLOCK READ (CMD18) - THE FILE IS IN ONE PIECE", 0
msg_slow
    .text "SD: A COMMAND PER SECTOR - THE FILE IS FRAGMENTED", 0
msg_fast_err
    .text "SD: COULD NOT READ THE FAT OR START CMD18", 0
msg_no_codec
    .text "VS1053B DID NOT INITIALISE", 0
msg_underruns
    .text "AUDIO UNDERRUN TICKS ", 0
msg_overflows
    .text "  RING OVERFLOWS ", 0
msg_audio_put
    .text "AUDIO COPIED ", 0
msg_audio_sent
    .text "  SENT ", 0
msg_audio_quota
    .text "AUDIO QUOTA ", 0
msg_audio_slice
    .text "/65536 BYTES/TICK  SLICE ", 0
msg_frames
    .text "FRAMES ", 0
msg_at
    .text " AT ", 0
msg_fps
    .text " FPS", 0
msg_done
    .text "PLAYBACK FINISHED", 0
msg_played
    .text "PLAYED ", 0
msg_of
    .text " OF ", 0
msg_late
    .text "LATE FRAMES ", 0
msg_slack
    .text "MIN SLACK ", 0
msg_ticks
    .text " TICKS (60 HZ)", 0
msg_elapsed
    .text "ELAPSED ", 0
msg_expected
    .text " TICKS (EXPECTED ", 0
msg_close
    .text ")", 0

.endsection

.section variables
fps         .byte 0
vmode       .byte 0            ; 0 TEXT (F256TXV4), 1 BITMAP (F256BMV1)
tx512       .byte 0            ; TEXT: 1 for F256TXV5, 512 glyphs a frame
t_font      .byte 0            ; TEXT: first sector of each section, by format
t_pal       .byte 0
t_glyph     .byte 0
t_colour    .byte 0
t_frame     .byte 0            ; ...and the block's length
bm_wide     .byte 0            ; BITMAP: 0 160x88, 1 320x88, 2 320x176 direct
bm_rle      .byte 0            ; 1 for F256BMV2: a frame header, raw or RLE
frame_rle   .byte 0            ; F256BMV2: this frame is RLE-packed
raw_bytes   .word RAW_SIZE     ; F256BMV2/3: a raw frame's pixel bytes...
raw_sectors .byte BM_FULL_SECTORS ; ...and its block's sectors (by size)
frame_bad   .byte 0            ; load_frame failed on a malformed frame
audio_off   .word 2            ; where a block's MP3 bytes start: 2, V2 6
rle_frames  .fill 4, 0         ; diagnostic: RLE frames decoded
dropped     .fill 4, 0         ; RLE frames read but not decoded: already late
frame_skipped .byte 0          ; load_frame dropped this frame: do not flip
bm_v3       .byte 0            ; 1 for F256BMV3: delta and hold frames too
frame_hold  .byte 0            ; F256BMV3: this frame is a HOLD
shown_pics  .byte 0            ; pictures loaded this file, up to 2: a delta
                               ; needs both buffers drawn
holds       .fill 4, 0         ; diagnostic: HOLD frames (V3)
drop_run    .byte 0            ; frames dropped in a row, up to MAX_DROP_RUN
back        .byte 0, 0         ; the hidden buffer, 0 or 1 (word: buf is read 16-bit)
blk_sectors .byte 0            ; from the header: 29 or 35
fast_mode   .byte 0            ; 1 when the file streams as one CMD18
stopped     .byte 0            ; 1 if the user stopped playback
playback_failed .byte 0        ; frame read failed before the expected end
nfiles      .word 0            ; .vid files found by scan_files
sel         .word 0            ; the menu's selection
first_shown .word 0            ; the first file shown
row         .word 0
rec         .word 0
name_left   .byte 0
files       .fill MAX_FILES * 2, 0   ; DIR_BUF offsets of the .vid records
idle        .word 0            ; wait-loop passes, this frame
min_idle    .word 0            ; fewest passes over the clip: the slowest load
idle_sum    .fill 6, 0         ; 48 bits
meas_count  .fill 4, 0
load_c      .fill 4, 0
tpf         .word 0
total_ticks .fill 4, 0         ; validated frames * tpf, nonzero, 32 bits
frames      .fill 4, 0
frame       .fill 4, 0         ; 32 bits; pacing uses only the low word
buf         .word 0            ; 0 or 1; read 16-bit in places, high byte 0
sec_k       .word 0            ; sector within the frame block
count       .word 0
tmp         .word 0
ticks       .fill 4, 0         ; 60 Hz, kept by vsync_irq; pacing uses the low word
t0          .fill 4, 0
due         .word 0
slack       .word 0
min_slack   .word 0
late        .fill 4, 0
bitmap_staged       .byte 0     ; 0 none, 1 stage failed, 2 stage ready
prefetched          .fill 4, 0
timing_read_start   .word 0
timing_read_end     .word 0
timing_decode_start .word 0
timing_decode_end   .word 0
timing_read_late    .fill 4, 0
timing_decode_late  .fill 4, 0
timing_start_late   .fill 4, 0
timing_worst_late   .word 0
timing_worst_frame  .fill 4, 0
timing_worst_read   .word 0
timing_worst_decode .word 0
elapsed     .fill 4, 0
flip_at     .word 0            ; ISR input: flip at this tick or later
flip_buf    .byte 0            ; ISR input: to this buffer
flip_pending .byte 0           ; set last by play, cleared by the ISR
audio_total .fill 4, 0         ; from the header
audio_put   .fill 4, 0         ; diagnostic: audio bytes copied into the ring
audio_sent  .fill 4, 0         ; diagnostic: bytes delivered to codec FIFO
slice_min   .word $ffff        ; diagnostic: smallest frame audio slice
slice_max   .word 0            ; diagnostic: largest frame audio slice
q_int       .word 0            ; audio bytes a tick, integer part
q_frac      .word 0            ; ...and 1/65536ths
frac_acc    .word 0            ; ISR: the fraction so far
want        .word 0            ; ISR scratch
send        .word 0            ; ISR scratch
feed_left   .word 0            ; ISR: second audio run after ring wrap
owe         .word 0            ; ISR: bytes a short tick still owes
ring_r      .word 0            ; ISR reads from here
ring_w      .word 0            ; put_audio writes here
a_left      .word 0            ; bytes of this frame's slice still to copy
a_end       .word 0
underruns   .fill 4, 0         ; ticks the ring could not cover
overflows   .fill 4, 0         ; slices dropped for want of room
audio_on    .byte 0            ; ISR is feeding
audio_armed .byte 0            ; ISR starts feeding at tick t0
audio_eof   .byte 0            ; every slice is in the ring
div_n       .fill 4, 0
ld_n        .fill 6, 0         ; udiv48: dividend, then quotient
ld_d        .fill 4, 0         ; udiv48: divisor
ld_r        .fill 4, 0         ; udiv48: remainder
div_d       .word 0
div_r       .word 0
digits      .word 0
.endsection

.include "lib/constants.asm"
.include "lib/macros/chip.asm"
.include "lib/irq.asm"
.include "lib/screen/video.asm"
.include "lib/screen/terminal.asm"
.include "lib/screen/screen.asm"
.include "lib/input/keys.asm"
.include "keyboard.asm"         ; Core2x 02020112+ 16-byte optical FIFO
.include "lib/input/joystick.asm"
.include "lib/fat/includes.asm"
.include "lib/audio/vs1053b.asm"
.include "rle_decode.asm"
.include "rle_row2.asm"         ; 320x88 F256BMV2/3, rows doubled
