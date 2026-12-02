.autsiz
; Standalone real-card raw-read / RLE128 read+decode experiment. No audio,
; palette loading or display flips are timed. The working player is separate.
MMU_MEM_CTRL = $0000
MMU_IO_CTRL = $0001
STACK_SIZE = $1fff
START_ADDR = $2000
VARIABLE_ADDR = $8000
RAW_SIZE = 320 * 176
RAW_SECTORS = RAW_SIZE / 512
PACKED_MAX = RAW_SIZE + (RAW_SIZE + 127) / 128
PACKED_BUF = $020000
RAW_BUF = $040000
DECODE_BUF = $060000
REC_FLAGS = 64                 ; record byte: 1 = a skip-mode (F256BMV3) stream
*= START_ADDR
.dsection code
*= VARIABLE_ADDR
.dsection variables
*= $e0
.virtual
.dsection dpage
.endvirtual
.section code
start
    sei
    clc
    xce
    #all16
    ldx #STACK_SIZE
    txs
    lda #0
    tcd
    phk
    plb
    ldx #$1e
-   stz $e0,x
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
    #acc8idx16
    ldx #msg_title
    jsr print_z
    jsr terminal.newline
    jsr sd.init
    #all8
    lda sd.result
    cmp #1
    beq +
    lda #1
    jmp bench_fail
+   jsr fat.mount
    #all8
    lda fat.status
    beq +
    lda #2
    jmp bench_fail
+   #all16
    lda #filename
    sta fat.fname
    jsr fat.stream_open
    bcs +
    #all8
    lda #3
    jmp bench_fail
+   jsr fat.stream_fast
    #all8
    lda fat.status
    beq +
    lda #4
    jmp bench_fail
+   #acc8idx16
    ldx #msg_slow
    lda fat.fast
    beq +
    ldx #msg_fast
+   jsr print_z
    jsr terminal.newline
    #all8
    stz fat.into
    jsr next_block
    jsr validate_header
    bcs +
    lda #5
    jmp bench_fail
+   #all16
    stz case_index
_case
    #all8
    stz fat.into
    jsr next_block
    jsr validate_record
    bcs +
    lda #6
    jmp bench_fail
+
    jsr timer_start
    jsr read_raw
    bcs +
    lda #7
    jmp bench_fail
+   #all16
    lda frames
    sta raw_ticks
    jsr timer_start
    jsr read_packed
    bcs +
    lda #7
    jmp bench_fail
+   #all16
    lda frames
    sta io_ticks
    jsr clear_for_skips
    jsr decode_frame
    bcs +
    lda #8
    jmp bench_fail
+   jsr compare_frame
    bcs +
    lda #9
    jmp bench_fail
+
    jsr timer_start
    #all16
    lda repeats
    sta repeats_left
_decode
    jsr decode_frame
    bcs +
    lda #8
    jmp bench_fail
+   jsr timer_tick
    #all16
    dec repeats_left
    bne _decode
    lda frames
    sta decode_ticks
    jsr compare_frame
    bcs +
    lda #9
    jmp bench_fail
+   jsr report_case
    #all16
    inc case_index
    dec cases_left
    beq _complete
    jmp _case
_complete
    #all8
    stz fat.into
    jsr fat.stream_stop
    #acc8idx16
    ldx #msg_done
    jsr print_z
    jsr terminal.newline
    #all8
    lda #$a5
    sta test_result
-   wai
    bra -

; All container blocks are sector aligned, including the final block.
next_block
    jsr fat.stream_next
    bcc _nb_fail
    #all16
    lda fat.chunk
    cmp #512
    bne _nb_fail
    #all8
    sec
    rts
_nb_fail
    #all8
    lda #7
    jmp bench_fail

validate_header
    #all8
    ldx #0
-   lda sd.sector,x
    cmp file_magic,x
    bne _vh_fail
    inx
    cpx #8
    bne -
    #all16
    lda sd.sector + 8
    beq _vh_fail
    cmp #65
    bcs _vh_fail
    sta cases_left
    lda sd.sector + 10
    beq _vh_fail
    cmp #17
    bcs _vh_fail
    sta repeats
    lda sd.sector + 12
    cmp #320
    bne _vh_fail
    lda sd.sector + 14
    cmp #176
    bne _vh_fail
    lda sd.sector + 16
    cmp #RAW_SIZE
    bne _vh_fail
    lda sd.sector + 18
    bne _vh_fail
    #all8
    sec
    rts
_vh_fail
    #all8
    clc
    rts

validate_record
    #all8
    ldx #0
-   lda sd.sector,x
    cmp record_magic,x
    bne _vr_fail
    inx
    cpx #8
    bne -
    #all16
    lda sd.sector + 8
    cmp case_index
    bne _vr_fail
    lda sd.sector + 10
    sta clip_index
    lda sd.sector + 14
    bne _vr_fail
    lda sd.sector + 12
    beq _vr_fail
    cmp #PACKED_MAX + 1
    bcs _vr_fail
    sta packed_len
    clc
    adc #511
    ldx #9
-   lsr a
    dex
    bne -
    cmp sd.sector + 16
    bne _vr_fail
    sta packed_sectors
    ; Skip mode or not. rlebench.dat files from before skips have 0 here.
    stz rle_skips
    lda sd.sector + REC_FLAGS
    and #$00ff
    beq +
    cmp #1
    bne _vr_fail
    lda #$8000
    sta rle_skips
+   #all8
    sec
    rts
_vr_fail
    #all8
    clc
    rts

read_raw
    #all16
    lda repeats
    sta repeats_left
_rr_frame
    lda #<>RAW_BUF
    sta sd.dest
    #all8
    lda #`RAW_BUF
    sta sd.dest + 2
    #all16
    lda #RAW_SECTORS
    sta read_left
    jsr read_blocks
    bcc _rr_fail
    #all16
    dec repeats_left
    bne _rr_frame
    #all8
    sec
    rts
_rr_fail
    #all8
    clc
    rts

read_packed
    #all16
    lda repeats
    sta repeats_left
_rp_frame
    lda #<>PACKED_BUF
    sta sd.dest
    #all8
    lda #`PACKED_BUF
    sta sd.dest + 2
    #all16
    lda packed_sectors
    sta read_left
    jsr read_blocks
    bcc _rp_fail
    #all16
    dec repeats_left
    bne _rp_frame
    #all8
    sec
    rts
_rp_fail
    #all8
    clc
    rts

read_blocks
    #all8
    lda #1
    sta fat.into
_rb
    jsr fat.stream_next
    bcc _rb_fail
    #all16
    lda fat.chunk
    cmp #512
    bne _rb_fail
    jsr timer_tick
    #all16
    dec read_left
    beq _rb_ok
    #all8
    bra _rb
_rb_ok
    #all8
    sec
    rts
_rb_fail
    #all8
    clc
    rts

; A skip stream leaves bytes as they are. Before the checked decode the
; output is zeroed, and the record's reference has 0 wherever the stream
; skips: pixel indices are 1..255, so a skip that writes, or a write that
; skips, both show. Not timed. The timed repeats then decode over the
; checked output, which a correct skip stream leaves unchanged.
clear_for_skips
    #all16
    lda rle_skips
    beq _cs_done
    lda #0
    ldx #0
-   sta @l DECODE_BUF,x
    inx
    inx
    cpx #RAW_SIZE
    bne -
_cs_done
    #all8
    rts

compare_frame
    #acc8idx16
    ldx #0
-   lda @l RAW_BUF,x
    cmp @l DECODE_BUF,x
    bne _cf_fail
    inx
    cpx #RAW_SIZE
    bne -
    #all8
    sec
    rts
_cf_fail
    stx first_bad
    #all8
    clc
    rts

report_case
    #acc8idx16
    ldx #msg_case
    jsr print_z
    #all16
    lda case_index
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_clip
    jsr print_z
    #all16
    lda clip_index
    sta div_n
    stz div_n + 2
    jsr print_dec
    #all16
    lda rle_skips
    beq +
    #acc8idx16
    ldx #msg_skip
    jsr print_z
+   #acc8idx16
    ldx #msg_bytes
    jsr print_z
    #all16
    lda packed_len
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_raw
    jsr print_z
    #all16
    lda raw_ticks
    jsr print_average
    #acc8idx16
    ldx #msg_io
    jsr print_z
    #all16
    lda io_ticks
    jsr print_average
    #acc8idx16
    ldx #msg_dec
    jsr print_z
    #all16
    lda decode_ticks
    jsr print_average
    #acc8idx16
    ldx #msg_sum
    jsr print_z
    #all16
    lda io_ticks
    clc
    adc decode_ticks
    jsr print_average
    #all16
    lda io_ticks
    clc
    adc decode_ticks
    cmp raw_ticks
    #acc8idx16
    ldx #msg_slow_result
    bcs +
    ldx #msg_fast_result
+   jsr print_z
    jsr terminal.newline
    rts

; A=aggregate ticks across repeats. Print average ticks with two decimals.
print_average
    #all16
    sta amount
    stz div_n
    stz div_n + 2
    ldx #100
-   lda div_n
    clc
    adc amount
    sta div_n
    lda div_n + 2
    adc #0
    sta div_n + 2
    dex
    bne -
    lda repeats
    sta div_d
    jsr udiv32
    lda #100
    sta div_d
    jsr udiv32
    lda div_r
    sta hundredths
    jsr print_dec
    #all8
    lda #'.'
    jsr terminal.write
    #all16
    lda hundredths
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

bench_fail
    #all8
    sta fail_stage
    stz fat.into
    jsr fat.stream_stop
    #acc8idx16
    ldx #msg_fail
    jsr print_z
    #all16
    lda fail_stage
    and #$00ff
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_case
    jsr print_z
    #all16
    lda case_index
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_offset
    jsr print_z
    #all16
    lda first_bad
    sta div_n
    stz div_n + 2
    jsr print_dec
    jsr terminal.newline
    #all8
    lda #$ff
    sta test_result
-   wai
    bra -

filename .text "rlebench.dat",0
file_magic .text "F256RLE1"
record_magic .text "RLEFRAME"
msg_title .text "RLE128: REAL SD READ + DECODE, TICKS PER PIXEL FRAME",0
msg_fast .text "SD: CMD18 CONTIGUOUS",0
msg_slow .text "SD: CMD17 FALLBACK (FRAGMENTED)",0
msg_case .text "CASE ",0
msg_clip .text " C",0
msg_skip .text "S",0           ; after the clip number: a skip stream
msg_bytes .text " B",0
msg_raw .text " RAW ",0
msg_io .text " IO ",0
msg_dec .text " DEC ",0
msg_sum .text " SUM ",0
msg_fast_result .text " OK FAST",0
msg_slow_result .text " OK SLOW",0
msg_done .text "RLE BENCH COMPLETE - PIXELS ONLY; SEND A PHOTO",0
msg_fail .text "RLE BENCH FAILED ",0
msg_offset .text " OFFSET ",0

timer_start
    #all8
    lda irq.sof_counter
-   cmp irq.sof_counter
    beq -
    lda irq.sof_counter
    sta last_sof
    #all16
    stz frames
    #all8
    rts

timer_tick
    #all8
    lda irq.sof_counter
    tax
    sec
    sbc last_sof
    stx last_sof
    #all16
    and #$00ff
    clc
    adc frames
    sta frames
    #all8
    rts

udiv32
    #all16
    stz div_r
    ldx #32
-   asl div_n
    rol div_n + 2
    rol div_r
    bcs +
    lda div_r
    cmp div_d
    bcc _ud_next
+   lda div_r
    sec
    sbc div_d
    sta div_r
    inc div_n
_ud_next
    dex
    bne -
    rts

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
-   lda @w 0,x
    beq +
    jsr terminal.write
    inx
    bra -
+   #acc8idx16
    rts

.include "lib/constants.asm"
.include "lib/macros/chip.asm"
.include "lib/irq.asm"
.include "lib/screen/video.asm"
.include "lib/screen/terminal.asm"
.include "lib/fat/includes.asm"
.endsection
.section code
; The decoder at the benchmark's fixed output buffer.
decode_frame
    #all16
    lda #<>DECODE_BUF
    sta rle_out
    #all8
    lda #`DECODE_BUF
    sta rle_out + 2
    jmp decode_to
.endsection
.include "rle_decode.asm"
.section variables
cases_left .word 0
case_index .word 0
clip_index .word 0
repeats .word 0
repeats_left .word 0
packed_sectors .word 0
read_left .word 0
raw_ticks .word 0
io_ticks .word 0
decode_ticks .word 0
first_bad .word 0
frames .word 0
last_sof .byte 0
amount .word 0
hundredths .word 0
div_n .fill 4,0
div_d .word 0
div_r .word 0
digits .word 0
fail_stage .byte 0
test_result .byte 0
.endsection
