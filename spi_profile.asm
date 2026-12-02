.autsiz
; Standalone SPI controller/loop diagnostic. It clocks the DESELECTED bus,
; not a file: card-token and FAT latency are deliberately excluded.
; RAM shadow and real SPI execute the same instructions and stores, with
; DBR selecting either ordinary RAM or the SPI register bank. Their elapsed
; difference includes BUSY retries AND any I/O access wait states.

MMU_MEM_CTRL = $0000
MMU_IO_CTRL = $0001
STACK_SIZE = $1fff
START_ADDR = $2000
VARIABLE_ADDR = $8000
SECTORS = 4096                  ; 2 MiB payload per row
PAYLOAD_BYTES = SECTORS * 512
BYTES_X60 = PAYLOAD_BYTES * 60
TICK_CYCLES = 209874             ; tests/e2e/cpu_speed hardware calibration
CYCLES_X10 = TICK_CYCLES * 10
OUT_BUF = $040000               ; same 512-byte SRAM target on every block
RAM_BANK = $03
RAM_CTRL = (RAM_BANK << 16) | (sd.SPI_CTRL & $ffff)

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
    ldx #msg_scope
    jsr print_z
    jsr terminal.newline

    ; Match the driver's 12.5 MHz setting, with chip select deasserted.
    #all8
    stz sd.speed
    jsr sd.deselect
    lda #$FF
    jsr sd.exchange
    bcs +
    lda #1
    jmp profile_fail
+   lda #0
    sta @l RAM_CTRL            ; RAM stand-in for a permanently ready CTRL
    lda #RAM_BANK
    sta profile_bank
    #acc8idx16
    ldx #msg_ram
    jsr print_z
    jsr timer_start
    jsr run_0
    #all16
    lda frames
    sta ram_frames
    jsr report_rate

    #all8
    lda #`sd.SPI_DATA
    sta profile_bank
    #acc8idx16
    ldx #msg_spi
    jsr print_z
    jsr timer_start
    jsr run_0
    #all16
    lda frames
    sta spi_frames
    jsr report_rate

    #acc8idx16
    ldx #msg_plus4
    jsr print_z
    jsr timer_start
    jsr run_4
    jsr report_rate
    #acc8idx16
    ldx #msg_plus8
    jsr print_z
    jsr timer_start
    jsr run_8
    jsr report_rate
    #acc8idx16
    ldx #msg_plus16
    jsr print_z
    jsr timer_start
    jsr run_16
    jsr report_rate
    jsr report_excess
    #acc8idx16
    ldx #msg_note
    jsr print_z
    jsr terminal.newline
    ldx #msg_pass
    jsr print_z
    jsr terminal.newline
    #all8
    lda #$a5
    sta test_result
-   wai
    bra -

; Copy the direct reader's four-byte group, adding known CPU work after
; each store while the next byte is already being transferred. NOPs preserve
; flags: the final INY still supplies the group's Y-wrap condition.
profile_pixel .macro nops
-   lda @w sd.SPI_CTRL & $ffff
    bmi -
    lda @w sd.SPI_DATA & $ffff
    stx @w sd.SPI_DATA & $ffff
    sta [sd.dest],y
.rept \nops
    nop
.endrept
    iny
.endmacro

profile_body .macro nops
    #all16
    lda #SECTORS
    sta blocks
_block
    #all16
    lda #<>OUT_BUF
    sta sd.dest
    #all8
    lda #`OUT_BUF
    sta sd.dest + 2
    lda #2
    sta sd.passes
    lda profile_bank
    phb
    pha
    plb
    ldx #$FF
    stx @w sd.SPI_DATA & $ffff
    ldy #0
_page
    #profile_pixel \nops
    #profile_pixel \nops
    #profile_pixel \nops
    #profile_pixel \nops
    bne _page
    inc sd.dest + 1
    bne +
    inc sd.dest + 2
+   dec sd.passes
    bne _page
    ; Drain the prefetch and another byte, corresponding to the reader's
    ; CRC tail. This is identical for the RAM reference and all SPI rows.
-   lda @w sd.SPI_CTRL & $ffff
    bmi -
    lda @w sd.SPI_DATA & $ffff
    stx @w sd.SPI_DATA & $ffff
-   lda @w sd.SPI_CTRL & $ffff
    bmi -
    lda @w sd.SPI_DATA & $ffff
    plb
    jsr timer_tick
    #all16
    dec blocks
    beq _done
    jmp _block
_done
    #all8
.endmacro

run_0
    #profile_body 0
    rts
run_4
    #profile_body 2
    rts
run_8
    #profile_body 4
    rts
run_16
    #profile_body 8
    rts

; Sample the 8-bit SOF clock at every block, accumulating modulo deltas.
; This keeps working when a row takes longer than the counter's 256 ticks.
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

report_rate
    #all16
    lda frames
    bne +
    #all8
    lda #2
    jmp profile_fail
+   #all16
    cmp #( $ffffffff / CYCLES_X10 ) + 1
    bcc +
    #all8
    lda #3
    jmp profile_fail
+   #acc8idx16
    ldx #msg_ticks
    jsr print_z
    #all16
    lda frames
    sta div_n
    stz div_n + 2
    jsr print_dec
    #acc8idx16
    ldx #msg_rate
    jsr print_z
    #all16
    lda #<>BYTES_X60
    sta div_n
    lda #BYTES_X60 >> 16
    sta div_n + 2
    lda frames
    sta div_d
    jsr udiv32
    jsr print_dec
    #acc8idx16
    ldx #msg_cycles
    jsr print_z
    ; Exact fixed-point tenths: frames * calibrated cycles/tick * 10 / 2^21.
    #all16
    stz div_n
    stz div_n + 2
    ldx frames
-   lda div_n
    clc
    adc #<>CYCLES_X10
    sta div_n
    lda div_n + 2
    adc #CYCLES_X10 >> 16
    sta div_n + 2
    dex
    bne -
    ldx #21
-   lsr div_n + 2
    ror div_n
    dex
    bne -
    jsr print_tenths
    jsr terminal.newline
    rts

report_excess
    #acc8idx16
    ldx #msg_excess
    jsr print_z
    #all16
    lda spi_frames
    sec
    sbc ram_frames
    bcs +
    lda #0
+   sta delta
    stz div_n
    stz div_n + 2
    ldx #100
-   lda div_n
    clc
    adc delta
    sta div_n
    lda div_n + 2
    adc #0
    sta div_n + 2
    dex
    bne -
    lda spi_frames
    sta div_d
    jsr udiv32
    jsr print_dec
    #all8
    lda #'%'
    jsr terminal.write
    jsr terminal.newline
    rts

print_tenths
    #all16
    lda #10
    sta div_d
    jsr udiv32
    lda div_r
    sta tenths
    jsr print_dec
    #all8
    lda #'.'
    jsr terminal.write
    lda tenths
    clc
    adc #'0'
    jsr terminal.write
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

profile_fail
    #all8
    sta fail_stage
    lda #$ff
    sta test_result
    #acc8idx16
    ldx #msg_fail
    jsr print_z
    #all16
    lda fail_stage
    and #$00ff
    sta div_n
    stz div_n + 2
    jsr print_dec
-   wai
    bra -

msg_title .text "SPI PROFILE: 2 MIB PER ROW, 60 HZ TIMER", 0
msg_scope .text "DESELECTED CONTROLLER; RAM COPY AT $040000", 0
msg_ram .text "A RAM SHADOW", 0
msg_spi .text "B REAL SPI +0", 0
msg_plus4 .text "C REAL SPI +4", 0
msg_plus8 .text "D REAL SPI +8", 0
msg_plus16 .text "E REAL SPI +16", 0
msg_ticks .text "  TICKS ", 0
msg_rate .text "  B/S ", 0
msg_cycles .text "  CYC/B ", 0
msg_excess .text "SPI/IO EXCESS OVER RAM: ", 0
msg_note .text "EXCESS INCLUDES BUSY POLLS AND IO WAIT STATES.", 0
msg_pass .text "SPI PROFILE COMPLETE - SEND A PHOTO OF THIS TABLE", 0
msg_fail .text "SPI PROFILE FAILED: ", 0

.include "lib/constants.asm"
.include "lib/macros/chip.asm"
.include "lib/irq.asm"
.include "lib/screen/video.asm"
.include "lib/screen/terminal.asm"
.include "lib/fat/sdcard.asm"
.endsection
.section variables
profile_bank .byte RAM_BANK
blocks .word 0
frames .word 0
last_sof .byte 0
ram_frames .word 0
spi_frames .word 0
delta .word 0
div_n .fill 4, 0
div_d .word 0
div_r .word 0
digits .word 0
tenths .word 0
fail_stage .byte 0
test_result .byte 0
.endsection
