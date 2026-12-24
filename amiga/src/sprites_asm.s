; Fast 68000 live MXC06 sprite_ram -> Amiga bob translator + live HUD sync.
;
; spr.lut v4 layout (built by amiga/tools/build_stage_sprites.py):
;   0..4095:    uint16_t code_ofs[2048]     (byte offset into entries[], or $FFFF)
;   4096..6143: uint16_t tall_ofs[1024]     (byte offset into entries[], or $FFFF)
;   6144..8191: uint16_t wide_ofs[1024]     (byte offset into wide_entries[], or $FFFF)
;   8192..8195: uint32_t wide_ents_byte_ofs (offset from spr_lut to wide_entries[])
;   8196..:     entries[], 4 bytes each:
;                 [0] key = bit7(last) | bit6(ty>>4) | (col<<2) | (fy<<1) | fx
;                 [1] tx_ty = (tx<<4) | (ty & 15)
;                 [2..3] uint16_t bob_id
;   wide_ents_byte_ofs..: wide_entries[], 6 bytes each:
;                 [0..1] uint16_t c1 (left half even code)
;                 [2]    key = bit7(last) | bit6(ty>>4) | (col<<2) | (fy<<1) | fx
;                 [3]    tx_ty = (tx<<4) | (ty & 15)
;                 [4..5] uint16_t bob_id

MAX_LIVE_BOBS   equ     128
HUD_CELLS       equ     128

; Decode 9-bit signed MXC06 coordinate in \1 -> (\2 - sign_ext9(\1 & $1FF))
MXC_COORD       macro
                and.w   #$01FF,\1
                btst    #8,\1
                beq.s   .mc\@
                sub.w   #$0200,\1
.mc\@:          neg.w   \1
                add.w   #\2,\1
                endm

        xref    _hud_put
        xref    _hud_colours
        xref    _hud_colours_changed
        xref    _oscar_pal_dirty
        xref    _oscar_hud_dirty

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

        ; a2 = code_ofs (tall_ofs at +4096, wide_ofs at +6144, wide_ents_off at +8192)
        ; a3 = entries (spr_lut + 8196)
        move.l  a0,a2
        lea     8196(a0),a3

        ; a0 = sprbuf (current entry), a4 = end_ptr (limit), stack = sprbuf_end
        move.l  a1,a0
        lea     2048(a1),a4
        move.l  a4,-(sp)                ; 8(sp) = sprbuf_end (hard 2KB cap)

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
        ; Bit 15 of d7.w is set when col == 12 (arcade solid-white hit flash)
        move.w  d2,d7
        rol.w   #6,d7                   ; bits 15..12 -> bits 5..2
        and.w   #$003C,d7
        cmp.w   #$0030,d7               ; col == 12 (solid-white hit flash)?
        bne.s   .no_fl
        or.w    #$8000,d7
.no_fl: move.w  d0,d3
        rol.w   #3,d3                   ; bits 14..13 -> bits 1..0
        and.w   #3,d3
        or.b    d3,d7                   ; d7.b = want_key (0..63), d7.w bit 15 = flash

        ; ---- FAST PATH 1: 16x16 (w=1, h=1) with zero stack spills! ----
        move.w  d0,d3
        and.w   #$1E00,d3
        beq.w   .fast_16x16

        ; ---- FAST PATH 2: w=1, h=2 (32x32 horizontal pair OR 16x32 tall bob) ----
        cmp.w   #$0800,d3
        bne.w   .decode_general
        lea     8(a0),a3                ; temporarily peek next entry (reload a3 if fallback!)
        cmpa.l  a4,a3
        bhs.w   .try_fast_tall
        cmp.w   (a3),d0                 ; exact same enable|fy|fx|h|w|y0?
        bne.w   .try_fast_tall
        move.w  4(a3),d3                ; d2b = spr[offs+6]
        move.w  d3,d4
        eor.w   d2,d4
        and.w   #$F000,d4               ; same colour?
        bne.w   .try_fast_tall
        sub.w   d2,d3
        and.w   #$01FF,d3
        cmp.w   #16,d3                  ; raw x1 - x0 == 16 (entry 0 right, entry 1 left)?
        beq.s   .w_right_first
        cmp.w   #496,d3                 ; raw x1 - x0 == -16 (entry 0 left, entry 1 right)?
        bne.w   .try_fast_tall

        ; Left-first pair (dx = -16): entry 0 is left (c1), entry 1 is right (c0).
        ; Keep right half's d2 in d1 (never wraps in visible x_left = -31..+255!).
        move.w  4(a3),d1                ; d1 = d2 of right half (entry 1)
        move.w  2(a3),d4                ; c0 (right half)
        move.w  2(a0),d3                ; c1 (left half)
        bra.s   .w_lookup

.w_right_first:
        ; Right-first pair (dx = +16): entry 0 is right (c0), entry 1 is left (c1).
        move.w  d2,d1                   ; d1 = d2 of right half (entry 0)
        move.w  2(a0),d4                ; c0 (right half)
        move.w  2(a3),d3                ; c1 (left half)

.w_lookup:
        ; Cull off-screen 32x32 pairs BEFORE wide_ofs / wide_entries lookup!
        ; Decode x_left from right half's d2 (in d1): x_left = (240 - sign_ext9(d2_right)) - 16.
        ; Using the right half avoids the 9-bit sign wrap at x_left = -16 (xraw = 256).
        MXC_COORD d1,240-16             ; d1 = x_left
        cmp.w   #256,d1
        bge.w   .w_skip_pair
        cmp.w   #-32,d1
        ble.w   .w_skip_pair

        move.w  d0,d2                   ; keep d0 intact for .try_fast_tall fallback!
        MXC_COORD d2,240-16             ; d2 = py_top = y0 - 16
        cmp.w   #248,d2
        bge.w   .w_skip_pair
        cmp.w   #-24,d2
        ble.w   .w_skip_pair

        cmp.w   #MAX_LIVE_BOBS,d6
        bhs.w   .w_skip_pair

        ; Look up wide_ofs[c0 >> 1] at 6144(a2) (direct byte offset into wide_entries[]!)
        and.w   #$07FE,d4
        add.w   #6144,d4
        moveq   #0,d5
        move.w  (a2,d4.w),d5            ; byte offset in wide_entries[]
        cmp.w   #$FFFF,d5
        beq.w   .try_fast_tall_reload

        and.w   #$07FE,d3               ; d3 = c1 (left half even code)
        add.l   8192(a2),d5             ; + wide_ents_byte_ofs
        lea     (a2,d5.l),a3            ; a3 = wide_entry ptr (6 bytes each)

        ; Inline fast check on entry 0 (95%+ hit rate, zero stack traffic!)
        cmp.w   (a3),d3
        bne.s   .w_slow_scan
        move.b  2(a3),d4
        and.b   #$3F,d4
        cmp.b   d7,d4
        beq.s   .w_emit_a3

.w_slow_scan:
        ; Scan wide_entries matching c1 (word) and (key & $3F) == want_key (or flip fallback)
        move.l  a4,-(sp)                ; save end_ptr
        suba.l  a4,a4                   ; best = NULL
        move.b  d7,d5
        and.b   #3,d5                   ; hoisted want flip bits
.w_scan:
        cmp.w   (a3),d3                 ; c1 match?
        bne.s   .w_more
        move.b  2(a3),d4
        and.b   #$3F,d4
        cmp.b   d7,d4
        beq.s   .w_exact
        and.b   #3,d4
        cmp.b   d5,d4
        bne.s   .w_more
        move.l  a3,a4                   ; best = flip match
.w_more:
        tst.b   2(a3)                   ; bit 7 (last)?
        bmi.s   .w_done_scan
        addq.l  #6,a3
        bra.s   .w_scan
.w_exact:
        move.l  a3,a4
.w_done_scan:
        move.l  a4,d5                   ; found match?
        beq.s   .w_no_match
        movea.l a4,a3                   ; a3 = matched wide_entry
        move.l  (sp)+,a4                ; restore end_ptr immediately!

.w_emit_a3:
        ; Emit 32x32 bob from matched (a3): [2]=key, [3]=tx_ty, [4..5]=bid; d1=x_left, d2=py_top
        moveq   #0,d0
        move.b  3(a3),d0                ; tx_ty
        move.w  d0,d3
        lsr.w   #4,d3                   ; tx (0..15)
        add.w   d1,d3                   ; + x_left
        add.w   a5,d3                   ; + cam_x
        move.w  d3,(a1)+                ; dst[0] = wx

        and.w   #15,d0                  ; ty & 15
        btst    #6,2(a3)                ; ty >= 16?
        beq.s   .w_tylo
        add.w   #16,d0
.w_tylo:
        add.w   d2,d0                   ; + py_top
        add.w   a6,d0                   ; + base_y
        move.w  d0,(a1)+                ; dst[1] = wy

        move.w  4(a3),d0                ; bid
        tst.w   d7
        bpl.s   .w_nf
        or.w    #$8000,d0               ; flag solid-white hit flash for bobs_draw
.w_nf:  move.w  d0,(a1)+                ; dst[2] = bid
        addq.w  #1,d6

.w_skip_pair:
        lea     8196(a2),a3             ; restore entries ptr
        add.w   #16,a0                  ; consumed BOTH entries!
        bra.w   .outer

.w_no_match:
        move.l  (sp)+,a4                ; restore end_ptr
.try_fast_tall_reload:
        move.w  4(a0),d2                ; restore d2 = spr[offs + 2]
.try_fast_tall:
        ; Unpaired w=1, h=2 tall 16x32 bob fast path (zero stack spills!)
        move.w  2(a0),d4
        and.w   #$07FE,d4
        add.w   #4096,d4
        moveq   #0,d5
        move.w  (a2,d4.w),d5            ; byte offset in entries[] = tall_ofs[code >> 1]
        cmp.w   #$FFFF,d5
        beq.w   .reload_a3_general      ; fallback to two 16x16 cells

        MXC_COORD d2,240                ; d2 = x0
        cmp.w   #256,d2
        bge.s   .ft_skip
        cmp.w   #-16,d2
        ble.s   .ft_skip

        MXC_COORD d0,240-16             ; d0 = py_top = y0 - 16
        cmp.w   #248,d0
        bge.s   .ft_skip
        cmp.w   #-24,d0
        ble.s   .ft_skip

        cmp.w   #MAX_LIVE_BOBS,d6
        bhs.s   .ft_skip

        lea     8196(a2),a3
        adda.l  d5,a3                   ; a3 = entry ptr (direct byte offset!)
        move.b  (a3),d4
        move.b  d4,d5
        and.b   #$3F,d5
        cmp.b   d7,d5
        beq.s   .ft_emit
        tst.b   d4
        bmi.s   .ft_emit
        move.l  a3,d3                   ; d3 = best ptr
        move.b  d7,d1
        and.b   #3,d1
.ft_sc:
        and.b   #3,d5
        cmp.b   d1,d5
        bne.s   .ft_sm
        move.l  a3,d3
.ft_sm:
        addq.l  #4,a3
        move.b  (a3),d4
        move.b  d4,d5
        and.b   #$3F,d5
        cmp.b   d7,d5
        beq.s   .ft_emit
        tst.b   d4
        bpl.s   .ft_sc
        and.b   #3,d5
        cmp.b   d1,d5
        beq.s   .ft_emit
        movea.l d3,a3
.ft_emit:
        moveq   #0,d4
        move.b  1(a3),d4                ; tx_ty
        move.w  d4,d5
        lsr.w   #4,d5                   ; tx
        add.w   d2,d5                   ; + x0
        add.w   a5,d5                   ; + cam_x
        move.w  d5,(a1)+                ; dst[0] = wx

        and.w   #15,d4                  ; ty & 15
        btst    #6,(a3)                 ; ty >= 16?
        beq.s   .ft_tylo
        add.w   #16,d4
.ft_tylo:
        add.w   d0,d4                   ; + py_top
        add.w   a6,d4                   ; + base_y
        move.w  d4,(a1)+                ; dst[1] = wy

        move.w  2(a3),d4                ; bid
        tst.w   d7
        bpl.s   .ft_nf
        or.w    #$8000,d4
.ft_nf: move.w  d4,(a1)+                ; dst[2] = bid
        addq.w  #1,d6
.ft_skip:
        lea     8196(a2),a3             ; restore entries ptr
        addq.l  #8,a0
        bra.w   .outer

.fast_16x16:
        ; Fast path for w=1, h=1 (16x16): zero stack traffic!
        MXC_COORD d2,240                ; d2 = x0
        cmp.w   #256,d2
        bge.s   .f16_next
        cmp.w   #-16,d2
        ble.s   .f16_next

        MXC_COORD d0,240                ; d0 = y0
        cmp.w   #248,d0
        bge.s   .f16_next
        cmp.w   #-8,d0
        ble.s   .f16_next

        move.w  2(a0),d4
        and.w   #$07FF,d4
        add.w   d4,d4
        moveq   #0,d5
        move.w  (a2,d4.w),d5            ; byte offset in entries[] = code_ofs[cd]
        cmp.w   #$FFFE,d5               ; $FFFF not in the pack, $FFFE a blank tile
        bhs.s   .f16_miss
        cmp.w   #MAX_LIVE_BOBS,d6
        bhs.s   .f16_next

        adda.l  d5,a3                   ; a3 = entry ptr (direct byte offset!)
        move.b  (a3),d4
        move.b  d4,d5
        and.b   #$3F,d5
        cmp.b   d7,d5
        beq.s   .f16_emit
        tst.b   d4
        bmi.s   .f16_emit
        move.l  a3,d3                   ; d3 = best ptr
        move.b  d7,d1
        and.b   #3,d1
.f16_sc:
        and.b   #3,d5
        cmp.b   d1,d5
        bne.s   .f16_sm
        move.l  a3,d3
.f16_sm:
        addq.l  #4,a3
        move.b  (a3),d4
        move.b  d4,d5
        and.b   #$3F,d5
        cmp.b   d7,d5
        beq.s   .f16_emit
        tst.b   d4
        bpl.s   .f16_sc
        and.b   #3,d5
        cmp.b   d1,d5
        beq.s   .f16_emit
        movea.l d3,a3
.f16_emit:
        moveq   #0,d4
        move.b  1(a3),d4                ; tx_ty
        move.w  d4,d5
        lsr.w   #4,d5                   ; tx
        add.w   d2,d5                   ; + x0
        add.w   a5,d5                   ; + cam_x
        move.w  d5,(a1)+                ; dst[0] = wx

        and.w   #15,d4                  ; ty
        add.w   d0,d4                   ; + y0
        add.w   a6,d4                   ; + base_y
        move.w  d4,(a1)+                ; dst[1] = wy

        move.w  2(a3),d4                ; bid
        tst.w   d7
        bpl.s   .f16_nf
        or.w    #$8000,d4
.f16_nf:
        move.w  d4,(a1)+                ; dst[2] = bid
        addq.w  #1,d6
        lea     8196(a2),a3             ; restore entries ptr
.f16_next:
        addq.l  #8,a0
        bra.w   .outer
.f16_miss:
        beq.s   .f16_next               ; blank tile: nothing to draw
        addq.l  #1,_sprites_missing
        addq.l  #8,a0
        bra.w   .outer

.reload_a3_general:
        lea     8196(a2),a3             ; restore entries ptr

.decode_general:
        ; x0 = 240 - sign_ext9(d2 & $1FF) -> 6(sp)
        MXC_COORD d2,240
        move.w  d2,6(sp)

        ; y0 = 240 - sign_ext9(d0 & $1FF) -> 4(sp)
        move.w  d0,d1
        MXC_COORD d1,240
        move.w  d1,4(sp)

        ; h = 1 << ((d0 >> 11) & 3) -> 2(sp)
        move.w  d0,d4
        rol.w   #5,d4
        and.w   #3,d4
        moveq   #1,d3
        lsl.w   d4,d3
        move.w  d3,2(sp)

        ; w = 1 << ((d0 >> 9) & 3) -> 0(sp)
        move.w  d0,d4
        rol.w   #7,d4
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

        ; Lookup want_key in entries + d5 (direct byte offset) for 16x32 tall bob
        cmp.w   #MAX_LIVE_BOBS,d6
        bhs.w   .next_col
        move.l  a0,-(sp)                ; save spr ptr
        move.l  a4,-(sp)                ; save end_ptr (use a4 as best ptr)
        lea     (a3,d5.l),a0
        move.l  a0,a4                   ; best = e
        move.b  d7,d4
        and.b   #3,d4                   ; hoisted want flip bits
.t_scan:
        move.b  (a0),d0                 ; k = e[0]
        move.b  d0,d2
        and.b   #$3F,d2
        cmp.b   d7,d2
        beq.s   .t_exact
        and.b   #3,d2
        cmp.b   d4,d2
        bne.s   .t_more
        move.l  a0,a4                   ; best = e (flip match)
.t_more:
        tst.b   d0                      ; bit 7 (last)?
        bmi.s   .t_emit
        addq.l  #4,a0
        bra.s   .t_scan
.t_exact:
        move.l  a0,a4
.t_emit:
        ; Emit 16x32 tall bob from best (a4)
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

        move.w  2(a4),d0                ; bid
        tst.w   d7
        bpl.s   .t_nf
        or.w    #$8000,d0               ; flag solid-white hit flash for bobs_draw
.t_nf:  move.w  d0,(a1)+                ; dst[2] = bid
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
        cmp.w   #$FFFE,d2               ; $FFFF not in the pack, $FFFE a blank tile
        blo.s   .cell_found
        beq     .y_next                 ; blank tile: nothing to draw
        addq.l  #1,_sprites_missing
        bra     .y_next

.cell_found:
        cmp.w   #MAX_LIVE_BOBS,d6
        bhs     .y_next

        ; Scan entries at a3 + d2 (direct byte offset)
        move.l  a0,-(sp)                ; save spr ptr
        move.l  a4,-(sp)                ; save end_ptr (use a4 as best ptr)
        lea     (a3,d2.l),a0
        move.l  a0,a4                   ; best = e
        move.w  d3,-(sp)                ; save y_rem (d3) to hoist want flip bits
        move.b  d7,d3
        and.b   #3,d3
.c_scan:
        move.b  (a0),d0                 ; k = e[0]
        move.b  d0,d2
        and.b   #$3F,d2
        cmp.b   d7,d2
        beq.s   .c_exact
        and.b   #3,d2
        cmp.b   d3,d2
        bne.s   .c_more
        move.l  a0,a4                   ; best = e (flip match)
.c_more:
        tst.b   d0                      ; bit 7 (last)?
        bmi.s   .c_emit
        addq.l  #4,a0
        bra.s   .c_scan
.c_exact:
        move.l  a0,a4
.c_emit:
        move.w  (sp)+,d3                ; restore y_rem
        ; Emit bob from best (a4): [1]=tx_ty, [2..3]=bid
        moveq   #0,d0
        move.b  1(a4),d0                ; tx_ty
        move.w  d0,d2
        lsr.w   #4,d2                   ; tx (0..15)
        add.w   14(sp),d2               ; + px_col (6+8=14)
        add.w   a5,d2                   ; + cam_x
        move.w  d2,(a1)+                ; dst[0] = wx

        and.w   #15,d0                  ; ty (0..15)
        add.w   d1,d0                   ; + py
        add.w   a6,d0                   ; + base_y
        move.w  d0,(a1)+                ; dst[1] = wy

        move.w  2(a4),d0                ; bid
        tst.w   d7
        bpl.s   .c_nf
        or.w    #$8000,d0               ; flag solid-white hit flash for bobs_draw
.c_nf:  move.w  d0,(a1)+                ; dst[2] = bid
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
        st      _oscar_pal_dirty
        st      _oscar_hud_dirty
        rts

; ------------------------------------------------------------------
; void hud_sync_ram(__reg("a0") const uint8_t *ram)
; Fast tight cmpm.l + dbne scan of arcade text_ram ($2000) & text pal ($3A00).
; Skips text_ram scan completely when _oscar_hud_dirty == 0 (~70%+ of frames!).
; ------------------------------------------------------------------
_hud_sync_ram:
        tst.b   _oscar_hud_dirty
        bne.s   .hud_run
        tst.b   _oscar_pal_dirty
        bne.s   .hud_run
        rts
.hud_run:
        movem.l d2-d5/a2-a5,-(sp)
        move.l  a0,a5                   ; a5 = oscar_ram
        tst.b   _oscar_hud_dirty
        beq.w   .hud_pal_chk
        clr.b   _oscar_hud_dirty

        ; 1) Strip rows 0 & 1 (cells 0..63 <- ram + $2080, 32 contiguous longs!)
        lea     $2080(a5),a2
        lea     hud_prev_raw,a3
        moveq   #0,d4                   ; base cell index
        moveq   #32-1,d5
        bsr     .sync_span

        ; 2) Strip row 2 cols 0..3 (cells 64..67)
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

        ; 4) Strip row 3 cols 0..3 (cells 96..99)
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

        ; 6) Text palette ($3A00..$3A3F = 32 words = 16 longs): skip completely unless dirty!
.hud_pal_chk:
        tst.b   _oscar_pal_dirty
        beq.s   .hud_done
        clr.b   _oscar_pal_dirty
        lea     $3A00(a5),a2
        lea     hud_prev_pal,a3
        lea     _hud_colours,a4
        moveq   #0,d4                   ; colour index 0..31
        moveq   #16-1,d5
.pal_lp:
        cmpm.l  (a2)+,(a3)+
        beq.s   .pal_same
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

; Helper: tight dbne scan of (d5+1) longs from (a2) vs (a3), base cell d4.
; Runs at ~30 cycles/long when unchanged!
.sync_span:
        move.w  d5,d3                   ; save initial count (n-1)
.sp_fast:
        cmpm.l  (a2)+,(a3)+
        dbne    d5,.sp_fast             ; loops while equal and d5 != -1!
        beq.s   .sp_ret                 ; all equal -> done!
        ; Mismatch at index (d3 - d5): compute cell = d4 + (d3 - d5) * 2
        subq.l  #4,a2
        subq.l  #4,a3
        move.w  d3,d0
        sub.w   d5,d0
        add.w   d0,d0
        add.w   d4,d0                   ; cell index of first word in this long
        move.w  d0,-(sp)
        move.w  (a2)+,d1
        bsr.s   .sync_one
        move.w  (sp)+,d0
        addq.w  #1,d0
        move.w  (a2)+,d1
        bsr.s   .sync_one
        dbra    d5,.sp_fast
.sp_ret:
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
        and.w   #7,d2
        beq.s   .po_ret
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
