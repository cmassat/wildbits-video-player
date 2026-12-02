; RLE128 decoder for 320x88 pictures shown rows doubled (F256BMV2/V3 at
; --size 320x88). Same packets as rle_decode.asm, skip mode included; the
; difference is only where the bytes go. Native mode, D=0, DBR=0. The
; includer defines R2_W (stored row, bytes), R2_H (stored rows) and
; PACKED_BUF (bank-aligned).
;
;   decode_row2   stored row r goes to bitmap rows 2r and 2r+1 under
;                 [rle_out], a 24-bit address set by the caller (the
;                 picture's top-left). rle_out is advanced as it goes.
;
; Input: packed_len bytes at PACKED_BUF, rle_skips as for decode_to. Output:
; exactly R2_W * R2_H stored bytes, each written twice. C=1 valid, C=0
; malformed: a packet that overruns the picture or the input, picture left
; short, or input left over. Nothing outside the picture's rows is written.
;
; WHY A SECOND DECODER. decode_to writes one contiguous run, which is what
; 320x176 is. Here every stored row lands twice, R2_W bytes apart, so a
; packet is cut at the end of each stored row: X is the source, Y the column
; in the stored row (0..R2_W), and rle_out / rle_out2 point at the row's two
; bitmap rows. Long-indirect [dp],y carries into the bank byte, so fills and
; skips need no bank split at all. Only a literal's MVN cannot cross a bank:
; a literal chunk that would is copied a byte at a time instead -- with the
; picture at $x2800 that is only bitmap row 172 (stored row 86), whose
; columns 256-319 are in the next bank.
;
; Cost per stored byte is about twice decode_to's per byte (each is written
; twice), and the SD read is half: README, "320x88 RLE and delta".
;
; IRQs stay enabled. vsync_irq saves A/X/Y at their current widths and
; saves and restores DBR, which the MVNs move.
; One row's copy of a literal chunk: r2_c bytes from PACKED_BUF + r2_src to
; [ptr] + r2_col. All 16-bit on entry and exit. MVN when the chunk stays in
; one bank (its destination-bank operand patched: code runs from RAM in bank
; 0), else a byte at a time through [ptr],y, which crosses banks.
r2_lit_row .macro ptr
    lda \ptr
    clc
    adc r2_col
    tay                        ; destination offset in its bank
    #acc8idx16
    lda \ptr + 2
    adc #0                     ; carry: this chunk starts in the next bank
    sta _mvn + 1               ; MVN encodes dest bank first, then source
    #all16
    tya
    clc
    adc r2_c1
    bcs _slow                  ; its last byte is in the bank above
    ldx r2_src
    lda r2_c1
    phb
_mvn
    mvn #`PACKED_BUF, #0
    plb
    bra _done
_slow
    ldx r2_src
    ldy r2_col
    #acc8idx16
-   lda @l PACKED_BUF,x
    sta [\ptr],y
    inx
    iny
    cpy r2_cend
    bne -
    #all16
_done
.endmacro

.section code
decode_row2
    #all16
    lda rle_out
    clc
    adc #R2_W
    sta rle_out2
    #acc8idx16
    lda rle_out + 2
    adc #0
    sta rle_out2 + 2
    #all16
    lda #R2_H
    sta r2_rows
    ldx #0
    ldy #0

; X = source, Y = column, both 16-bit; A 16-bit.
_r2_packet
    cpy #R2_W
    bne _r2_read
    dec r2_rows
    beq _r2_end                ; every row written
    jsr _r2_next_row
_r2_read
    cpx packed_len
    bcs _r2_fail_near          ; picture short, input exhausted
    #acc8idx16
    lda @l PACKED_BUF,x
    inx
    sta token
    lda token                  ; flags again: inx moved them
    bpl +
    jmp _r2_rep
+   bne _r2_lit                ; 1..127: a literal of token + 1
    bit rle_skips + 1          ; token 0: N = skip mode
    bpl _r2_lit                ; F256BMV2: a one-byte literal
    jmp _r2_skip

_r2_end
    cpx packed_len
    bne _r2_fail               ; input left over
    #all8
    sec
    rts
_r2_fail_near
_r2_fail
    #all8
    clc
    rts

; ---- literal: token + 1 bytes from the source, X .. X + n - 1 -----------
_r2_lit
    #all16
    lda token                  ; repeat_value above it, masked off
    and #$007f
    inc a
    sta r2_n
    txa
    clc
    adc r2_n                   ; one past the packet's last source byte
    bcs _r2_fail
    cmp packed_len
    beq _r2_lit_chunk
    bcs _r2_fail
_r2_lit_chunk
    jsr _r2_take
    bcs +
    jmp _r2_fail
+
    stx r2_src
    #r2_lit_row rle_out
    #r2_lit_row rle_out2
    lda r2_src
    clc
    adc r2_c
    tax
    ldy r2_cend
    lda r2_n
    beq +
    jmp _r2_lit_chunk
+   jmp _r2_packet
_r2_fail_mid
    jmp _r2_fail

; ---- repeat: (token & 127) + 1 copies of the next byte ------------------
_r2_rep                        ; 8-bit A
    cpx packed_len
    bcs _r2_fail_mid
    lda @l PACKED_BUF,x
    inx
    sta repeat_value
    stx r2_src
    #all16
    lda token
    and #$007f
    inc a
    sta r2_n
    lda repeat_value           ; the value in both bytes, built 16-bit: an
    and #$00ff                 ; ISR may not keep an 8-bit A's hidden B
    sta r2_val
    xba
    ora r2_val
    sta r2_val
_r2_fill_chunk
    jsr _r2_take
    bcc _r2_fail_mid
    lda r2_c
    cmp #FAST_FILL
    bcs _r2_fast
_r2_tail                       ; Y .. r2_cend - 1, a byte at a time
    cpy r2_cend
    beq _r2_fill_next
    #acc8idx16
    lda r2_val
-   sta [rle_out],y
    sta [rle_out2],y
    iny
    cpy r2_cend
    bne -
    #all16
_r2_fill_next
    lda r2_n
    bne _r2_fill_chunk
    ldx r2_src
    jmp _r2_packet

; A long run: 16-bit stores, 8 stored bytes (16 written) a pass, then the
; tail through the loop above. An odd column first takes one byte, so the
; words sit on even addresses and none straddles a bank.
_r2_fast
    tya
    lsr a
    bcc _r2_even
    #acc8idx16
    lda r2_val
    sta [rle_out],y
    sta [rle_out2],y
    iny
    #all16
_r2_even
    sty r2_col                 ; free now: _r2_take has used it
    lda r2_cend
    sec
    sbc r2_col
    lsr a
    lsr a
    lsr a                      ; passes, >= 1 as the chunk is >= 16
    beq _r2_tail
    tax                        ; the source is kept in r2_src
    lda r2_val
-   sta [rle_out],y
    sta [rle_out2],y
    iny
    iny
    sta [rle_out],y
    sta [rle_out2],y
    iny
    iny
    sta [rle_out],y
    sta [rle_out2],y
    iny
    iny
    sta [rle_out],y
    sta [rle_out2],y
    iny
    iny
    dex
    bne -
    bra _r2_tail

; ---- skip (F256BMV3): a 16-bit count of bytes left as they are ----------
_r2_skip                       ; 8-bit A; X and X + 1 below packed_len
    #all16
    txa
    inc a
    cmp packed_len
    bcs _r2_fail_far
    lda @l PACKED_BUF,x
    beq _r2_fail_far           ; a skip of 0 is malformed
    inx
    inx
    sta r2_n
_r2_skip_chunk
    jsr _r2_take
    bcc _r2_fail_far
    ldy r2_cend
    lda r2_n
    bne _r2_skip_chunk
    jmp _r2_packet
_r2_fail_far
    jmp _r2_fail

; ---- helpers, all 16-bit -------------------------------------------------
; The next chunk of a packet, r2_n > 0 bytes still to place. Moves to the
; next row first if this one is full. Sets r2_col = Y, r2_c = the chunk
; (to this row's end at most), r2_c1 = r2_c - 1, r2_cend = Y + r2_c, and
; takes r2_c from r2_n. C=0: the picture is already full (overrun).
_r2_take
    cpy #R2_W
    bne +
    dec r2_rows
    beq _r2_full
    jsr _r2_next_row
+   sty r2_col
    lda #R2_W
    sec
    sbc r2_col                 ; room in this row, >= 1
    cmp r2_n
    bcc +                      ; less room than packet: take the room
    lda r2_n
+   sta r2_c
    clc
    adc r2_col
    sta r2_cend
    lda r2_c
    dec a
    sta r2_c1
    lda r2_n
    sec
    sbc r2_c
    sta r2_n
    sec
    rts
_r2_full
    clc
    rts

; Both row pointers down one stored row (two bitmap rows); Y = 0.
_r2_next_row
    lda rle_out
    clc
    adc #2 * R2_W
    sta rle_out
    bcc +
    #acc8idx16
    inc rle_out + 2
    #all16
+   lda rle_out2
    clc
    adc #2 * R2_W
    sta rle_out2
    bcc +
    #acc8idx16
    inc rle_out2 + 2
    #all16
+   ldy #0
    rts
.endsection

.section dpage
rle_out2 .fill 3, 0            ; the second bitmap row of the stored row
.endsection
.cerror rle_out2 + 3 > $100, "dpage must end by $FF: start zeroes only $E0-$FF"
.section variables
r2_rows .word 0                ; stored rows still to finish, this one included
r2_n    .word 0                ; bytes of this packet not yet placed
r2_c    .word 0                ; this chunk's bytes
r2_c1   .word 0                ; ...less one, as MVN takes it
r2_cend .word 0                ; column just past the chunk
r2_col  .word 0                ; column the chunk starts at
r2_src  .word 0                ; source index (a literal's chunk, or past a run)
r2_val  .word 0                ; a run's value in both bytes
.endsection
