; Fast 68000 live MXC06 sprite_ram -> Amiga bob translator + live HUD sync.
;
; Replaces C sprites.c to eliminate ~150 raster lines/picture of conversion and
; HUD-scanning overhead on stock 7MHz A500.
;
; spr.lut v2 layout (built by amiga/tools/build_stage_sprites.py):
;   0..4095:    uint16_t code_ofs[2048]   (entry index for 16x16 cell, or $FFFF)
;   4096..6143: uint16_t tall_ofs[1024]   (entry index for h=2 16x32 tall bob, or $FFFF)
;   6144..:     entries[], 4 bytes each:
;                 [0] key = bit7(last) | bit6(ty>>4) | (col<<2) | (fy<<1) | fx
;                 [1] tx_ty = (tx<<4) | (ty & 15)
;                 [2..3] uint16_t bob_id

MAX_LIVE_BOBS   equ     128
HUD_CELLS       equ     128

        xref    _hud_put
        xref    _hud_colours
        xref    _hud_colours_changed

        xdef    _sprites_build_live
        xdef    _live_recs
        xdef    _sprites_missing
        xdef    _hud_sync_reset
        xdef    _hud_sync_ram

        section code,code

; ------------------------------------------------------------------
; uint16_t sprites_build_live(a0 = spr_lut, a1 = sprbuf,
;                             d0.w = max_entries, d1.w = cam_x, d2.w = cam_y)
; Translates live MXC06 entries in sprbuf into _live_recs (3 words/bob: x,y,id).
; Returns bob count in d0.w.
; ------------------------------------------------------------------
_sprites_build_live:
        movem.l d2-d7/a2-a6,-(sp)
        move.l  a0,d3
        beq.w   .ret_zero

        ; a2 = code_ofs (tall_ofs at +4096), a3 = entries (spr_lut + 6144)
        move.l  a0,a2
        lea     6144(a0),a3

        ; a0 = sprbuf (current entry), a4 = end_ptr (limit), stack = sprbuf_end
        move.l  a1,a0
        lea     2048(a1),a4
        move.l  a4,-(sp)                ; 0(sp) = sprbuf_end (hard 2KB cap)

        tst.w   d0
        beq.s   .lim_full
        cmp.w   #256,d0
        bhi.s   .lim_full
        lsl.w   #3,d0
        lea     (a1,d0.w),a4            ; a4 = sprbuf + max_entries * 8
.lim_full:
        ; a5.w = cam_x, a6.w = base_y (cam_y - 8), a1 = _live_recs, d6.w = count
        movea.w d1,a5
        subq.w  #8,d2
        movea.w d2,a6
        lea     _live_recs,a1
        moveq   #0,d6

        ; Stack frame during loop:
        ;   0(sp)  = w_rem.w
        ;   2(sp)  = h_val.w
        ;   4(sp)  = y0.w
        ;   6(sp)  = px_col.w
        ;   8(sp)  = sprbuf_end.l
        subq.l  #8,sp

.outer:
        cmpa.l  a4,a0
        bhs.w   .done
        move.w  (a0),d0                 ; d0 = spr[offs]
        bmi.s   .active
        addq.l  #8,a0
        bra.s   .outer

.active:
        move.w  4(a0),d2                ; d2 = spr[offs + 2]

        ; want_key (bits 5..2 = col, bit 1 = fy, bit 0 = fx) -> d7.b
        move.w  d2,d7
        rol.w   #6,d7                   ; bits 15..12 -> bits 5..2
        and.w   #$003C,d7
        move.w  d0,d3
        rol.w   #3,d3                   ; bits 14..13 -> bits 1..0
        and.w   #3,d3
        or.b    d3,d7                   ; d7.b = want_key (0..63)

        ; x0 = 240 - sign_ext9(d2 & $1FF) -> 6(sp)
        and.w   #$01FF,d2
        btst    #8,d2
        beq.s   .xpos
        sub.w   #$0200,d2
.xpos:
        neg.w   d2
        add.w   #240,d2
        move.w  d2,6(sp)

        ; y0 = 240 - sign_ext9(d0 & $1FF) -> 4(sp)
        move.w  d0,d1
        and.w   #$01FF,d1
        btst    #8,d1
        beq.s   .ypos
        sub.w   #$0200,d1
.ypos:
        neg.w   d1
        add.w   #240,d1
        move.w  d1,4(sp)

        ; h = 1 << ((d0 >> 11) & 3) -> 2(sp)
        move.w  d0,d4
        rol.w   #5,d4                   ; bits 12..11 -> bits 1..0
        and.w   #3,d4
        moveq   #1,d3
        lsl.w   d4,d3
        move.w  d3,2(sp)

        ; w = 1 << ((d0 >> 9) & 3) -> 0(sp)
        move.w  d0,d4
        rol.w   #7,d4                   ; bits 10..9 -> bits 1..0
        and.w   #3,d4
        moveq   #1,d5
        lsl.w   d4,d5
        move.w  d5,0(sp)

.col_loop:
        cmpa.l  8(sp),a0                ; guard against 2KB sprbuf end
        bhs.w   .done

        ; Horizontal visibility: px_col < 256 && px_col > -16
        move.w  6(sp),d2                ; d2 = px_col
        cmp.w   #256,d2
        bge.w   .next_col
        cmp.w   #-16,d2
        ble.w   .next_col

        ; Fast path: h == 2 tall 16x32 bob lookup in tall_ofs[code >> 1]
        move.w  2(sp),d3                ; d3 = h
        cmp.w   #2,d3
        bne     .multi_y

        move.w  4(sp),d1                ; y0
        sub.w   #16,d1                  ; d1 = py_top = y0 - 16
        cmp.w   #248,d1
        bge.w   .next_col
        cmp.w   #-24,d1                 ; py_top + 32 <= 8
        ble.w   .next_col

        move.w  2(a0),d4                ; spr[offs + 1]
        and.w   #$07FE,d4               ; even code = (code >> 1) * 2
        add.w   #4096,d4                ; offset into tall_ofs at +4096(a2)
        moveq   #0,d5
        move.w  (a2,d4.w),d5            ; eidx
        cmp.w   #$FFFF,d5
        beq     .multi_y                ; fallback to two 16x16 cells

        ; Lookup want_key in entries + (eidx << 2) for 16x32 tall bob
        cmp.w   #MAX_LIVE_BOBS,d6
        bhs.w   .next_col
        lsl.l   #2,d5
        move.l  a0,-(sp)                ; save spr ptr
        move.l  a4,-(sp)                ; save end_ptr (use a4 as best ptr)
        lea     (a3,d5.l),a0
        move.l  a0,a4                   ; best = e
.t_scan:
        move.b  (a0),d0                 ; k = e[0]
        move.b  d0,d2
        and.b   #$3F,d2
        cmp.b   d7,d2
        beq.s   .t_exact
        and.b   #3,d2
        move.b  d7,d0
        and.b   #3,d0
        cmp.b   d0,d2
        bne.s   .t_more
        move.l  a0,a4                   ; best = e (flip match)
.t_more:
        tst.b   (a0)                    ; bit 7 (last)?
        bmi.s   .t_emit
        addq.l  #4,a0
        bra.s   .t_scan
.t_exact:
        move.l  a0,a4
.t_emit:
        ; Emit 16x32 tall bob from best (a4): bit6 of [0]=ty>>4, [1]=(tx<<4)|(ty&15), [2..3]=bid
        moveq   #0,d0
        move.b  1(a4),d0                ; tx_ty
        move.w  d0,d2
        lsr.w   #4,d2                   ; tx (0..15)
        add.w   14(sp),d2               ; + px_col (6+8=14)
        add.w   a5,d2                   ; + cam_x
        move.w  d2,(a1)+                ; dst[0] = wx

        and.w   #15,d0                  ; ty & 15
        btst    #6,(a4)                 ; ty >= 16?
        beq.s   .t_tylo
        add.w   #16,d0
.t_tylo:
        add.w   d1,d0                   ; + py_top (y0 - 16)
        add.w   a6,d0                   ; + base_y
        move.w  d0,(a1)+                ; dst[1] = wy

        move.w  2(a4),(a1)+             ; dst[2] = bid
        addq.w  #1,d6

        move.l  (sp)+,a4
        move.l  (sp)+,a0
        bra.w   .next_col

.multi_y:
        ; General path: h cells of 16x16
        move.w  2(a0),d5                ; code = spr[offs + 1] & $1FFF
        and.w   #$1FFF,d5
        move.w  d3,d4                   ; h
        subq.w  #1,d4                   ; h - 1
        not.w   d4
        and.w   d4,d5                   ; code &= ~(h - 1)
        not.w   d4                      ; d4 = h - 1
        btst    #1,d7                   ; fy?
        bne.s   .fy_set
        add.w   d4,d5                   ; fy == 0: start at code + h - 1, step -1
        moveq   #-1,d4                  ; d4 = step_code = -1
        bra.s   .y_start
.fy_set:
        moveq   #1,d4                   ; fy == 1: start at code, step +1
.y_start:
        move.w  4(sp),d1                ; d1 = py = y0
        ; d3 = remaining y count (h), d5 = current code, d4 = code step
.y_loop:
        cmp.w   #248,d1
        bge     .y_next
        cmp.w   #-8,d1                  ; py + 16 <= 8
        ble     .y_next

        move.w  d5,d0
        and.w   #$07FF,d0
        add.w   d0,d0
        moveq   #0,d2
        move.w  (a2,d0.w),d2            ; eidx = code_ofs[cd]
        cmp.w   #$FFFF,d2
        bne.s   .cell_found
        addq.l  #1,_sprites_missing
        bra     .y_next

.cell_found:
        cmp.w   #MAX_LIVE_BOBS,d6
        bhs     .y_next

        ; Scan entries at a3 + (eidx << 2)
        lsl.l   #2,d2
        move.l  a0,-(sp)                ; save spr ptr
        move.l  a4,-(sp)                ; save end_ptr (use a4 as best ptr)
        lea     (a3,d2.l),a0
        move.l  a0,a4                   ; best = e
        move.b  d7,d2
        and.b   #3,d2                   ; d2.b = want_key & 3
.c_scan:
        move.b  (a0),d0                 ; k = e[0]
        move.b  d0,d2
        and.b   #$3F,d2
        cmp.b   d7,d2
        beq.s   .c_exact
        and.b   #3,d2
        move.b  d7,d0
        and.b   #3,d0
        cmp.b   d0,d2
        bne.s   .c_more
        move.l  a0,a4                   ; best = e (flip match)
.c_more:
        tst.b   (a0)                    ; bit 7 (last)?
        bmi.s   .c_emit
        addq.l  #4,a0
        bra.s   .c_scan
.c_exact:
        move.l  a0,a4
.c_emit:
        ; Emit bob from best (a4): [1]=tx_ty, [2..3]=bid
        moveq   #0,d0
        move.b  1(a4),d0                ; tx_ty
        move.w  d0,d2
        lsr.w   #4,d2                   ; tx (0..15)
        add.w   14(sp),d2               ; + px_col (6+8=14 because 2 longs pushed)
        add.w   a5,d2                   ; + cam_x
        move.w  d2,(a1)+                ; dst[0] = wx

        and.w   #15,d0                  ; ty (0..15)
        add.w   d1,d0                   ; + py
        add.w   a6,d0                   ; + base_y
        move.w  d0,(a1)+                ; dst[1] = wy

        move.w  2(a4),(a1)+             ; dst[2] = bid
        addq.w  #1,d6

        move.l  (sp)+,a4
        move.l  (sp)+,a0

.y_next:
        add.w   d4,d5                   ; code += step_code
        sub.w   #16,d1                  ; py -= 16
        subq.w  #1,d3
        bne     .y_loop

.next_col:
        addq.l  #8,a0                   ; offs += 4 words (8 bytes)
        sub.w   #16,6(sp)               ; px_col -= 16
        subq.w  #1,0(sp)                ; w_rem--
        bne.w   .col_loop
        bra.w   .outer

.done:
        add.l   #12,sp                  ; pop 8B frame + 4B sprbuf_end
        move.w  d6,d0
        movem.l (sp)+,d2-d7/a2-a6
        rts

.ret_zero:
        moveq   #0,d0
        movem.l (sp)+,d2-d7/a2-a6
        rts


; ------------------------------------------------------------------
; void hud_sync_reset(void)
; ------------------------------------------------------------------
_hud_sync_reset:
        lea     hud_prev_raw,a0
        moveq   #-1,d0
        move.w  #(HUD_CELLS/2)-1,d1
.rs1:   move.l  d0,(a0)+
        dbra    d1,.rs1
        lea     hud_prev_pal,a0
        moveq   #16-1,d1
.rs2:   move.l  d0,(a0)+
        dbra    d1,.rs2
        rts

; ------------------------------------------------------------------
; void hud_sync_ram(__reg("a0") const uint8_t *ram)
; Fast longword-comparing sync of arcade text_ram ($2000) & text pal ($3A00)
; into Amiga HUD strip. Takes ~3-5 raster lines when mostly unchanged.
; ------------------------------------------------------------------
_hud_sync_ram:
        movem.l d2-d5/a2-a5,-(sp)
        move.l  a0,a5                   ; a5 = oscar_ram

        ; 1) Strip rows 0 & 1 (cells 0..63 <- ram + $2080, 32 contiguous longs!)
        lea     $2080(a5),a2
        lea     hud_prev_raw,a3
        moveq   #0,d4                   ; cell index
        moveq   #32-1,d5
        bsr     .sync_span

        ; 2) Strip row 2 cols 0..3 (cells 64..67: 64=$26C0, 65=$2702, 66=$2704, 67=$26C6)
        lea     hud_prev_raw+128,a3
        move.w  $26C0(a5),d1
        moveq   #64,d0
        bsr     .sync_one
        move.w  $2702(a5),d1
        moveq   #65,d0
        bsr     .sync_one
        move.w  $2704(a5),d1
        moveq   #66,d0
        bsr     .sync_one
        move.w  $26C6(a5),d1
        moveq   #67,d0
        bsr     .sync_one

        ; 3) Strip row 2 cols 4..31 (cells 68..95 <- ram + $26C8, 14 contiguous longs!)
        lea     $26C8(a5),a2
        moveq   #68,d4
        moveq   #14-1,d5
        bsr     .sync_span

        ; 4) Strip row 3 cols 0..3 (cells 96..99: 96=$2700, 97=$2742, 98=$2744, 99=$2706)
        move.w  $2700(a5),d1
        moveq   #96,d0
        bsr     .sync_one
        move.w  $2742(a5),d1
        moveq   #97,d0
        bsr     .sync_one
        move.w  $2744(a5),d1
        moveq   #98,d0
        bsr     .sync_one
        move.w  $2706(a5),d1
        moveq   #99,d0
        bsr     .sync_one

        ; 5) Strip row 3 cols 4..31 (cells 100..127 <- ram + $2708, 14 contiguous longs!)
        lea     $2708(a5),a2
        moveq   #100,d4
        moveq   #14-1,d5
        bsr     .sync_span

        ; 6) Text palette ($3A00..$3A3F = 32 words = 16 longs)
        lea     $3A00(a5),a2
        lea     hud_prev_pal,a3
        lea     _hud_colours,a4
        moveq   #0,d4                   ; colour index 0..31
        moveq   #16-1,d5
.pal_lp:
        cmpm.l  (a2)+,(a3)+
        beq.s   .pal_same
        ; At least one of the 2 palette words changed: re-check both
        subq.l  #4,a2
        subq.l  #4,a3
        bsr.s   .pal_one
        addq.w  #1,d4
        bsr.s   .pal_one
        addq.w  #1,d4
        dbra    d5,.pal_lp
        bra.s   .hud_done
.pal_same:
        addq.w  #2,d4
        dbra    d5,.pal_lp

.hud_done:
        movem.l (sp)+,d2-d5/a2-a5
        rts

; Helper: sync a contiguous span of (d5+1) longs from (a2) vs (a3), starting at cell d4
.sync_span:
.sp_lp:
        cmpm.l  (a2)+,(a3)+
        beq.s   .sp_same
        subq.l  #4,a2
        subq.l  #4,a3
        move.w  (a2)+,d1
        move.w  d4,d0
        bsr.s   .sync_one
        move.w  (a2)+,d1
        move.w  d4,d0
        addq.w  #1,d0
        bsr.s   .sync_one
.sp_same:
        addq.w  #2,d4
        dbra    d5,.sp_lp
        rts

; Helper: check single word d1 against (a3)+ for cell d0, calling _hud_put if changed
.sync_one:
        cmp.w   (a3),d1
        beq.s   .so_same
        move.w  d1,(a3)+
        move.w  d1,d2
        and.w   #$0FFF,d2
        bne.s   .so_put
        moveq   #0,d1
.so_put:
        jmp     _hud_put                ; tail-call _hud_put(d0=cell, d1=word)
.so_same:
        addq.l  #2,a3
        rts

; Helper: check single palette word (a2)+ vs (a3)+ at index d4, updating _hud_colours
.pal_one:
        move.w  (a2)+,d0
        cmp.w   (a3),d0
        beq.s   .po_same
        move.w  d0,(a3)+
        move.w  d4,d2
        and.w   #7,d2                   ; skip indices 0, 8, 16, 24 (transparent)
        beq.s   .po_ret
        ; Convert arcade 12-bit BGR ($0BGR) -> Amiga 12-bit RGB ($0RGB)
        move.w  d0,d1
        and.w   #$0F00,d1
        lsr.w   #8,d1                   ; B -> bits 3..0
        move.w  d0,d2
        and.w   #$00F0,d2
        or.w    d2,d1                   ; G -> bits 7..4
        and.w   #$000F,d0
        lsl.w   #8,d0
        or.w    d0,d1                   ; R -> bits 11..8
        move.w  d4,d2
        add.w   d2,d2
        cmp.w   (a4,d2.w),d1
        beq.s   .po_ret
        move.w  d1,(a4,d2.w)
        st      _hud_colours_changed
.po_ret:
        rts
.po_same:
        addq.l  #2,a3
        rts

        section bss,bss
        cnop    0,4
_live_recs:
        ds.w    MAX_LIVE_BOBS*3
_sprites_missing:
        ds.l    1
hud_prev_raw:
        ds.w    HUD_CELLS
hud_prev_pal:
        ds.w    32
