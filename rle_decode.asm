; RLE128 decoder, shared by rle_bench.asm and the player (main.asm).
; Native mode, D=0, DBR=0. The includer defines RAW_SIZE (bytes a frame
; decodes to, 1..65535) and PACKED_BUF (bank-aligned: offset 0).
;
;   decode_to     output at [rle_out], set by the caller: any 24-bit address
;                 (rle_bench.asm's decode_frame wraps it for DECODE_BUF)
;
; Input: packed_len bytes at PACKED_BUF. Output: exactly RAW_SIZE bytes.
; C=1 valid, C=0 malformed: a packet that overruns the output or the input,
; output left short, or input left over. No byte outside the output is
; written. X indexes the source. Y is the 16-bit offset inside the current
; destination bank, so [rle_out],y (rle_out's low word is kept 0) and the
; literal MVN address the same byte.
;
; BANK CROSSING. MVN cannot cross a bank, and neither can [rle_out],y with a
; 16-bit Y that wraps. So the output is decoded in at most two segments:
; to the end of the first bank, then on from offset 0 of the next. The
; player's 320x176 picture starts at $x2800 and puts its last 1,024 bytes in
; the next bank. A packet that straddles the boundary is split; the MVN's
; destination-bank operand is patched per segment (self-modifying: the code
; runs from RAM in bank 0). The straddle is detected by the carry of the
; same add that bounds the output, so an ordinary packet pays nothing extra.
;
; IRQs stay enabled. The literal MVN is interruptible; vsync_irq saves and
; restores DBR around its own work.
;
; SKIP MODE (F256BMV3): with bit 15 of rle_skips set, token 0 is a SKIP --
; a 16-bit little-endian count 1..65535 follows, and that many output bytes
; are left as they are (what the buffer already shows). A skip is bounded
; and split at the bank like any packet; it costs a store to Y. With
; rle_skips 0, token 0 is a one-byte literal, as in F256BMV2.
FAST_FILL = 16                 ; runs this long take the 16-bit fill
.section code
decode_to
    #all16
    stz rle_rest
    stz seg2_stop
    lda rle_out
    clc
    adc #RAW_SIZE              ; where the output stops, in some bank
    sta seg_stop
    bcc _rd_one_seg            ; ends inside this bank
    beq _rd_one_seg            ; ...or exactly at its end (stop offset 0)
    sta seg2_stop              ; continues into the next bank, to here
    stz seg_stop               ; this bank: to its end
_rd_one_seg
    lda seg_stop
    dec a
    sta seg_last               ; offset of this segment's last byte
    #all8
    lda rle_out + 2
    sta _rd_mvn + 1            ; MVN encodes dest bank first, then source
    #all16
    ldx #0
    ldy rle_out                ; Y = offset in the destination bank
    stz rle_out                ; so [rle_out],y = bank:Y
_rd_packet
    cpy seg_stop
    beq _rd_seg_end_near
    cpx packed_len
    bcs _rd_fail_near          ; output short, input exhausted
    ; X and Y are already 16-bit at every entry to _rd_packet.
    sep #$20
    .as
    lda @l PACKED_BUF,x
    sta token
    beq _rd_zero_token
    inx
_rd_count
    #all16
    and #$007f
    sta run_len                ; count - 1, which is what MVN wants
_rd_bound
    tya
    clc
    adc run_len                ; offset of the packet's last byte
    bcs _rd_carry              ; past this bank's end
    cmp seg_last
    bcc +
    bne _rd_fail_near          ; past the output's end
+   inc a
    sta run_end                ; may be 0: the bank's end
_rd_body
    lda token
    bit #$0080
    bne _rd_repeat
_rd_body_nr                    ; A = token, 16-bit (repeat_value above it)
    bit #$007f
    bne _rd_lit
    bit rle_skips
    bpl _rd_lit                ; F256BMV2: token 0 is a one-byte literal
    ldy run_end                ; skip: the buffer keeps what it shows
    jmp _rd_packet

    ; Literals copy as contiguous blocks at 7 nominal cycles/byte. They
    ; need source bytes X .. X + run_len, all below packed_len.
_rd_lit
    txa
    clc
    adc run_len
    bcs _rd_fail_near
    cmp packed_len
    bcs _rd_fail_near
    lda run_len
    phb
_rd_mvn
    mvn #`PACKED_BUF, #0       ; dest bank patched by decode_to / _rd_seg_end
    plb
    jmp _rd_packet
_rd_seg_end_near
    jmp _rd_seg_end
_rd_fail_near
    jmp _rd_fail

_rd_zero_token
    inx
    bit rle_skips + 1          ; N = bit 15: skip mode
    bpl _rd_count              ; otherwise it's a one-byte literal

; Skip mode, token 0: the count is the next two bytes, X and X + 1, both
; below packed_len. X <= $FFFE here, so the 16-bit read stays in the bank.
_rd_skip_count
    #all16
    txa
    inc a
    cmp packed_len
    bcs _rd_fail_near
    lda @l PACKED_BUF,x
    beq _rd_fail_near          ; a skip of 0 is malformed
    inx
    inx
    dec a
    sta run_len
    bra _rd_bound

; The packet's last byte is past the end of this bank. With a second
; segment, write up to the bank's end now and the rest (rle_rest bytes,
; A + 1) after the switch; without one, the output would overrun.
_rd_carry
    inc a
    sta rle_rest
    lda seg2_stop
    beq _rd_fail_near
    tya
    eor #$ffff                 ; $FFFF - Y = bytes to the bank's end - 1
    sta run_len
    stz run_end
    bra _rd_body

_rd_repeat
    cpx packed_len
    bcs _rd_fail_near
    #acc8idx16
    lda @l PACKED_BUF,x
    inx
    sta repeat_value
_rd_fill                       ; run_len+1 bytes of repeat_value, Y..run_end
    #all16
    lda run_len
    cmp #FAST_FILL - 1
    bcs _rd_fast
    inc a
    and #$fffc
    beq _rd_tail
    sta bulk_len
    tya
    clc
    adc bulk_len
    sta bulk_end
    #acc8idx16
    lda repeat_value
_rd_bulk
    sta [rle_out],y
    iny
    sta [rle_out],y
    iny
    sta [rle_out],y
    iny
    sta [rle_out],y
    iny
    cpy bulk_end
    bne _rd_bulk
_rd_tail
    #all16
    cpy run_end
    beq _rd_next
    #acc8idx16
    lda repeat_value
-   sta [rle_out],y
    iny
    cpy run_end
    bne -
_rd_next
    #all16
    jmp _rd_packet

; A long run: 16 bytes a pass as eight 16-bit `sta abs,y` with DBR = the
; output bank -- nominally 67 cycles, ~4.2 a byte, against ~10 a byte for
; the loop above (sta [dp],y + iny + its share of cpy/bne). The tail of
; fewer than 16 bytes then goes through that loop. Every store stays below
; run_end, which never passes the bank's end, so no store crosses a bank.
; X (the source index) is pushed and doubles as the pass counter; the value
; is pushed too and reloaded stack-relative after each pass's Y += 16.
; While DBR is not 0, only long, stack and direct-page operands are safe.
_rd_fast                       ; A = run_len >= FAST_FILL - 1, 16-bit
    inc a
    lsr a
    lsr a
    lsr a
    lsr a                      ; passes, >= 1
    phx
    tax
    #acc8idx16
    phb
    lda rle_out + 2            ; direct page: safe whatever DBR is
    pha
    plb
    ; The value in both bytes, built 16-bit on the stack. NOT `lda / xba /
    ; lda` in 8-bit mode: an ISR that saves A 8-bit (irq.sof_irq does)
    ; loses the hidden B byte, and an interrupt between the xba and the
    ; rep then filled every other byte with garbage -- found by
    ; check_player_rle.py at a 1,500-instruction interrupt period.
    #all16
    lda @l token               ; long: token, then repeat_value above it
    and #$ff00
    pha
    xba
    ora 1,s
    sta 1,s                    ; A and the stack: value, value
_rd_fast16
    sta @w 0,y
    sta @w 2,y
    sta @w 4,y
    sta @w 6,y
    sta @w 8,y
    sta @w 10,y
    sta @w 12,y
    sta @w 14,y
    tya
    clc
    adc #16
    tay
    lda 1,s
    dex
    bne _rd_fast16
    pla
    #acc8idx16
    plb
    plx
    jmp _rd_tail

; This segment is full. Either the frame is done, or move to the next bank
; and carry on -- with the rest of a split packet first, if there is one.
_rd_seg_end
    lda seg2_stop
    beq _rd_end
    sta seg_stop
    dec a
    sta seg_last
    stz seg2_stop
    #acc8idx16                 ; NOT all8: an 8-bit X would lose the source
    inc rle_out + 2
    lda rle_out + 2
    sta _rd_mvn + 1
    #all16
    ldy #0
    lda rle_rest
    bne +
    jmp _rd_packet
+   stz rle_rest
    dec a
    sta run_len                ; the split packet's remainder, count - 1
    cmp seg_last
    beq +
    bcs _rd_fail               ; past the output's end
+   inc a
    sta run_end
    lda token
    bit #$0080
    beq +
    jmp _rd_fill               ; its value was read before the split
+   jmp _rd_body_nr            ; a literal, or the rest of a skip
_rd_end
    cpx packed_len
    bne _rd_fail               ; input left over
    #all8
    sec
    rts
_rd_fail
    #all8
    clc
    rts
.endsection
.section dpage
rle_out .fill 3, 0
.endsection
.section variables
packed_len .word 0
rle_skips .word 0              ; bit 15 set: token 0 is a skip (F256BMV3)
token .byte 0
repeat_value .byte 0           ; must follow token: _rd_fast reads both
.cerror repeat_value != token + 1, "repeat_value must follow token"
run_len .word 0                ; packet count - 1
run_end .word 0                ; Y offset just past the packet (0: bank end)
bulk_len .word 0
bulk_end .word 0
seg_stop .word 0               ; Y offset where this segment ends (0: bank end)
seg_last .word 0               ; ...and of its last byte
seg2_stop .word 0              ; end offset in the next bank, 0 if none
rle_rest .word 0               ; bytes of a split packet still to write
.endsection
