; Oscar OCS prototype: the per-bob hot paths, by hand. The C these replace spent
; more time computing each blit than the blitter spent doing it.
;
; Everything here works on the back buffer described by the bd_* variables that
; scene_begin() sets (see scene.c), and on 8-byte rect records, the areas to
; erase before the buffer's next picture:
;   0 y.w   2 h.w   4 word.w   6 words.w
; -DNOBLIT=1 starts no blits (profiling: leaves the CPU's share of the work).
;
; The blitter is the bottleneck in a busy picture, and it loses a quarter of
; its speed to a CPU that is running, so: whatever the CPU has to work out for
; a blit is worked out while the blit before it runs, and when all that is left
; is to wait, the wait gives the blitter priority (see BLITWAIT).

        include "build/config.inc"

BUF_WORDS       equ     19
BUF_STRIDE      equ     BUF_WORDS*2
TILE_ROWS       equ     16*NB_BPP
FRONT_ROWB      equ     16                      ; bytes in a row of front_any / front_solid
TILE_BYTES      equ     TILE_ROWS*2

; rect record
RC_Y            equ     0       ; buffer line
RC_H            equ     2
RC_WORD         equ     4       ; window word
RC_WORDS        equ     6
RC_SIZEOF       equ     8
MERGE_MAX_H     equ     1023/NB_BPP     ; one blit's worth of lines
MERGE_CREDIT    equ     8       ; area worth paying to save one erase blit

; bob_info record (built by scene_init)
BI_IMG          equ     0
BI_MSK          equ     4
BI_W            equ     8       ; words
BI_H            equ     10      ; pixel rows
BI_ROWBYTES     equ     12      ; bytes of image per pixel row (w * NB_BPP * 2)
BI_SLACK        equ     14      ; transparent pixel columns at the right of the last word
BI_SIZEOF       equ     16

; custom chip registers, from $dff000
DMACONR         equ     $002
DMACON          equ     $096
BLTCON0         equ     $040
BLTCON1         equ     $042
BLTAFWM         equ     $044
BLTALWM         equ     $046
BLTCPT          equ     $048
BLTBPT          equ     $04c
BLTAPT          equ     $050
BLTDPT          equ     $054
BLTSIZE         equ     $058
BLTCMOD         equ     $060
BLTBMOD         equ     $062
BLTAMOD         equ     $064
BLTDMOD         equ     $066

; Wait for the blitter. Twice: the first read can be stale on the original Agnus.
; While it waits the CPU has nothing to do, so the blitter gets priority
; (BLTPRI): otherwise the polling loop takes every fourth bus cycle from it.
; -DNOPRI=1 leaves the priority alone, for comparison.
BLITWAIT        macro
                btst    #6,DMACONR(a5)
                ifnd    NOPRI
                beq.s   .bw2\@
                move.w  #$8400,DMACON(a5)
                endc
.bw1\@          btst    #6,DMACONR(a5)
                bne.s   .bw1\@
                ifnd    NOPRI
                move.w  #$0400,DMACON(a5)
                endc
.bw2\@          btst    #6,DMACONR(a5)
                bne.s   .bw2\@
                endm

; Multiply a tile row by FRONT_ROWB.
ROWOFS          macro
                lsl.w   #4,\1
                endm

; Start a blit of the given size (dropped when profiling).
BLITGO          macro
                ifnd    NOBLIT
                move.w  \1,BLTSIZE(a5)
                endc
                endm

        xdef    _bobs_draw
        xdef    _bobs_erase
        xdef    _front_draw
        xdef    _tiles_run
        xdef    _buf_copy
        xdef    _blits_finish
        xdef    _bob_hflip_into
        xdef    _hw_spr_promote

        xref    _scene_dropped
        xref    _scene_hw_sprites
        xref    _front_row
        xref    _front_any
        xref    _front_solid
        xref    _front_ones
        xref    _front_ptrs

; The variables the routines share with scene.c (which describes them), in
; front of the table of buffer line offsets: bobs_draw and scan_rect keep the
; table's address in a4 and reach them all from it.
BUF_LINES       equ     32*16

        xdef    _bd_base
        xdef    _bd_org_x
        xdef    _bd_lo
        xdef    _bd_win_y
        xdef    _bd_win_lines
        xdef    _bd_top
        xdef    _bd_row0
        xdef    _bd_rect
        xdef    _bd_rect_end
        xdef    _bd_rect_first
        xdef    _bob_info
        xdef    _front_next
        xdef    _front_end
        xdef    _front_last_col
        xdef    _front_row_bytes
        xdef    _line_off
        xdef    _bob_hw_ok
        xdef    _hw_pf_top
        xdef    _hw_diw_left

        section vars,bss
_bd_base:       ds.l    1
_bd_rect:       ds.l    1
_bd_rect_end:   ds.l    1
_bd_rect_first: ds.l    1
_bob_info:      ds.l    1
_front_next:    ds.l    1
_front_end:     ds.l    1
_front_row_bytes: ds.l  1
_bd_org_x:      ds.w    1
_bd_lo:         ds.w    1
_bd_win_y:      ds.w    1
_bd_win_lines:  ds.w    1
_bd_top:        ds.w    1
_bd_row0:       ds.w    1
_front_last_col: ds.w   1
                ds.w    1
_line_off:      ds.l    BUF_LINES
_bob_hw_ok:     ds.l    1
_hw_pf_top:     ds.w    1
_hw_diw_left:   ds.w    1

V_BD_BASE          equ     _bd_base-_line_off
V_BD_ORG_X         equ     _bd_org_x-_line_off
V_BD_LO            equ     _bd_lo-_line_off
V_BD_WIN_Y         equ     _bd_win_y-_line_off
V_BD_WIN_LINES     equ     _bd_win_lines-_line_off
V_BD_TOP           equ     _bd_top-_line_off
V_BD_ROW0          equ     _bd_row0-_line_off
V_BD_RECT          equ     _bd_rect-_line_off
V_BD_RECT_END      equ     _bd_rect_end-_line_off
V_BD_RECT_FIRST    equ     _bd_rect_first-_line_off
V_BOB_INFO         equ     _bob_info-_line_off
V_FRONT_NEXT       equ     _front_next-_line_off
V_FRONT_END        equ     _front_end-_line_off
V_FRONT_LAST_COL   equ     _front_last_col-_line_off
V_FRONT_ROW_BYTES  equ     _front_row_bytes-_line_off

        section code,code

;------------------------------------------------------------------------------
; void bobs_draw(a0 = records, d0.w = count)
; A record is world x.w, world y.w, bob id.w. Each bob is one cookie-cut blit
; into the back buffer, clipped to the window (its 19 columns and its lines: a
; bob never reaches the ring's other copy of a row) and to the solid front tiles that
; hide it (scan_rect, which also lists the front cells to redraw); its rect goes
; on the erase list at bd_rect.
_bobs_draw:
        movem.l d2-d7/a2-a6,-(sp)
        lea     $dff000,a5
        lea     _line_off,a4
        move.l  V_BOB_INFO(a4),a3
        move.l  V_BD_RECT(a4),a2
        move.l  V_BD_BASE(a4),a6
        subq.w  #1,d0
        bmi     .done
        move.w  d0,-(sp)                ; bobs left - 1 (BLTAFWM is always $ffff)

.bob:   move.w  (a0)+,d0                ; world x
        move.w  (a0)+,d1                ; world y
        move.w  (a0)+,d2                ; bob id
        sub.w   V_BD_ORG_X(a4),d0            ; x within the window
        bmi     .next
        move.w  d0,d3
        and.w   #15,d3                  ; d3 = shift
        lsr.w   #4,d0                   ; d0 = first word
        cmp.w   #BUF_WORDS,d0
        bhs     .next
        bclr    #15,d2                  ; bit 15 = hit-flash flag (read back from -2(a0))
        lsl.w   #4,d2                   ; * BI_SIZEOF
        lea     (a3,d2.w),a1            ; a1 = bob info
        move.w  BI_W(a1),d4             ; d4 = bob width in words
        move.w  d4,d5                   ; d5 = words blitted
        cmp.w   BI_SLACK(a1),d3
        bls.s   .ns                     ; the shifted image still fits its own words
        addq.w  #1,d5                   ; the shifted-out pixels need a trailing word
.ns:    moveq   #BUF_WORDS,d6
        sub.w   d0,d6                   ; words left in the window
        cmp.w   d6,d5
        ble.s   .fit
        move.w  d6,d5                   ; clipped at the right edge
.fit:
        move.w  BI_H(a1),d6             ; d6 = rows
        moveq   #0,d2                   ; d2 = bytes of source skipped
        sub.w   V_BD_WIN_Y(a4),d1            ; d1 = line within the window
        bpl.s   .ytop
        move.w  d1,d2                   ; starts above the window
        neg.w   d2
        mulu.w  BI_ROWBYTES(a1),d2
        add.w   d1,d6
        moveq   #0,d1
.ytop:  move.w  V_BD_WIN_LINES(a4),d7
        sub.w   d1,d7
        cmp.w   d7,d6
        ble.s   .ybot
        move.w  d7,d6                   ; clipped at the bottom
.ybot:  tst.w   d6
        ble     .next
        cmp.l   V_BD_RECT_END(a4),a2
        bhs     .drop

        add.w   V_BD_TOP(a4),d1              ; the window's first line in the buffer
        move.w  d1,RC_Y(a2)
        move.w  d6,RC_H(a2)
        move.w  d0,RC_WORD(a2)
        move.w  d5,RC_WORDS(a2)
        movem.l d2-d5/a1,-(sp)
        bsr     scan_rect               ; may shorten the rect, or find it hidden (preserves a5)
        movem.l (sp)+,d2-d5/a1
        move.l  V_BOB_INFO(a4),a3
        tst.w   d7
        bmi     .next                   ; wholly behind solid tiles: nothing to draw
        beq.s   .whole
        mulu.w  BI_ROWBYTES(a1),d7      ; lines taken off the top
        add.l   d7,d2
.whole: move.w  RC_WORD(a2),d0
        move.w  RC_Y(a2),d1
        move.w  RC_H(a2),d6
        move.w  d1,d7
        add.w   d7,d7
        add.w   d7,d7
        move.l  (a4,d7.w),d7            ; line offset
        add.l   a6,d7
        add.w   d0,d0
        ext.l   d0
        add.l   d0,d7                   ; d7 = destination
        move.w  d6,d1
        lsl.w   #2,d1
        if      NB_BPP=5
        add.w   d6,d1                   ; rows * 5 planes
        endc
        lsl.w   #6,d1
        or.w    d5,d1                   ; d1 = bltsize
        moveq   #BUF_STRIDE,d0
        sub.w   d5,d0
        sub.w   d5,d0                   ; d0 = destination modulo

        ; A trailing word beyond the bob's own takes no new mask bits; without
        ; one, the last word must drop the bits that would carry into the next
        ; plane row (none are set unless the bob is clipped at the right edge).
        moveq   #0,d6
        cmp.w   d4,d5
        bgt.s   .lw
        moveq   #-1,d6
        lsl.w   d3,d6                   ; d6 = last word mask
.lw:    sub.w   d5,d4
        add.w   d4,d4                   ; d4 = source modulo
        ror.w   #4,d3                   ; shift into the top nibble
        move.l  BI_MSK(a1),d5
        add.l   d2,d5                   ; d5 = mask
        add.l   BI_IMG(a1),d2           ; d2 = image

        BLITWAIT
        tst.w   -2(a0)                  ; bit 15 of bob id set = solid-white hit flash?
        bmi.s   .flash
        move.w  d3,BLTCON1(a5)
        or.w    #$0fca,d3               ; A mask, B image, C and D the buffer
        move.w  d3,BLTCON0(a5)
        move.w  d6,BLTALWM(a5)          ; (the first word mask is all ones: every blit here leaves it so)
        move.l  d7,BLTCPT(a5)
        move.l  d2,BLTBPT(a5)
        move.l  d5,BLTAPT(a5)
        move.l  d7,BLTDPT(a5)
        move.w  d0,BLTCMOD(a5)
        move.w  d4,BLTBMOD(a5)
        move.w  d4,BLTAMOD(a5)
        move.w  d0,BLTDMOD(a5)
        BLITGO  d1
        bra     .after_blit

        ; Zero-Chip-RAM solid-white hit flash (arcade col 12):
        ; In 5bpp (live v6 packs), white is COLOR31 (0b11111) so a single 5-plane
        ; D = A | C blit stamps solid white in half the blitter time.
        ; In 4bpp, white is index 1 (0b00001): Pass 1 clears silhouette, Pass 2 sets plane 0.
.flash: clr.w   BLTCON1(a5)
        if      NB_BPP=5
        or.w    #$0bfa,d3               ; A mask, C and D the buffer, D = A | C
        move.w  d3,BLTCON0(a5)
        move.w  d6,BLTALWM(a5)
        move.l  d7,BLTCPT(a5)
        move.l  d5,BLTAPT(a5)
        move.l  d7,BLTDPT(a5)
        move.w  d0,BLTCMOD(a5)
        move.w  d4,BLTAMOD(a5)
        move.w  d0,BLTDMOD(a5)
        BLITGO  d1
        bra     .after_blit
        else
        move.w  d3,d2
        or.w    #$0b0a,d2               ; A mask, C and D the buffer, D = ~A & C
        move.w  d2,BLTCON0(a5)
        move.w  d6,BLTALWM(a5)
        move.l  d7,BLTCPT(a5)
        move.l  d5,BLTAPT(a5)
        move.l  d7,BLTDPT(a5)
        move.w  d0,BLTCMOD(a5)
        move.w  d4,BLTAMOD(a5)
        move.w  d0,BLTDMOD(a5)
        BLITGO  d1

        ; Set up Pass 2 while Pass 1 runs on the blitter
        move.w  RC_H(a2),d1
        lsl.w   #6,d1
        or.w    RC_WORDS(a2),d1         ; 1 plane only
        add.w   #(NB_BPP-1)*BUF_STRIDE,d0
        move.w  BI_W(a1),d2
        add.w   d2,d2                   ; BI_W * 2 bytes per plane row
        move.w  d2,d6
        add.w   d2,d2
        add.w   d6,d2                   ; * 3 skipped mask planes (4bpp)
        add.w   d2,d4
        or.w    #$0bfa,d3               ; A mask, C and D the buffer, D = A | C

        BLITWAIT
        move.w  d3,BLTCON0(a5)
        move.l  d7,BLTCPT(a5)
        move.l  d5,BLTAPT(a5)
        move.l  d7,BLTDPT(a5)
        move.w  d0,BLTCMOD(a5)
        move.w  d4,BLTAMOD(a5)
        move.w  d0,BLTDMOD(a5)
        BLITGO  d1
        endc

.after_blit:

        ; While that blit runs, its rect joins the erase list. If it and the rect before it
        ; (usually a neighbour: the arcade lists an object's sprites together)
        ; touch, and fit a bounding box that is no more to copy than the two
        ; apart, the box replaces them: overlapping bobs are erased once, not each.
        cmp.l   V_BD_RECT_FIRST(a4),a2
        beq     .keep
        lea     -RC_SIZEOF(a2),a1       ; a1 = the rect before
        move.w  RC_Y(a2),d2
        move.w  d2,d3
        add.w   RC_H(a2),d3             ; d2, d3 = first line, one past the last
        move.w  RC_Y(a1),d4
        move.w  d4,d5
        add.w   RC_H(a1),d5             ; d4, d5 = the same for the rect before
        cmp.w   d5,d2
        bgt.s   .keep                   ; apart: a box would only add area
        cmp.w   d3,d4
        bgt.s   .keep
        move.w  RC_WORD(a2),d0
        move.w  d0,d1
        add.w   RC_WORDS(a2),d1         ; d0, d1 = first word, one past the last
        move.w  RC_WORD(a1),d6
        move.w  d6,d7
        add.w   RC_WORDS(a1),d7         ; d6, d7 = the same for the rect before
        cmp.w   d7,d0
        bgt.s   .keep
        cmp.w   d1,d6
        bgt.s   .keep
        cmp.w   d4,d2
        ble.s   .y0
        move.w  d4,d2
.y0:    cmp.w   d5,d3
        bge.s   .y1
        move.w  d5,d3
.y1:    sub.w   d2,d3                   ; d3 = the box's lines
        cmp.w   #MERGE_MAX_H,d3
        bhi.s   .keep
        cmp.w   d6,d0
        ble.s   .x0
        move.w  d6,d0
.x0:    cmp.w   d7,d1
        bge.s   .x1
        move.w  d7,d1
.x1:    sub.w   d0,d1                   ; d1 = the box's words
        move.w  d1,d4
        mulu.w  d3,d4                   ; d4 = the box's area
        move.w  RC_WORDS(a2),d6
        mulu.w  RC_H(a2),d6
        move.w  RC_WORDS(a1),d7
        mulu.w  RC_H(a1),d7
        add.w   d7,d6
        addq.w  #MERGE_CREDIT,d6
        cmp.w   d6,d4
        bhi.s   .keep
        move.w  d2,RC_Y(a1)
        move.w  d3,RC_H(a1)
        move.w  d0,RC_WORD(a1)
        move.w  d1,RC_WORDS(a1)
        bra.s   .next
.keep:  lea     RC_SIZEOF(a2),a2

.next:  subq.w  #1,(sp)
        bcc     .bob
        addq.l  #2,sp
.done:  move.l  a2,V_BD_RECT(a4)
        movem.l (sp)+,d2-d7/a2-a6
        rts

.drop:  addq.w  #1,_scene_dropped
        bra.s   .next

;------------------------------------------------------------------------------
; void bobs_erase(a0 = first rect, a1 = one past the last, d0.l = clean - back,
;                 a2 = the buffer's window word 0 when the rects were made)
; Copies each rect back from the bob-free buffer.
_bobs_erase:
        movem.l d2-d3/a4-a5,-(sp)
        lea     $dff000,a5
        lea     _line_off,a4
        cmp.l   a1,a0
        bhs     .done
        BLITWAIT
        move.w  #$09f0,BLTCON0(a5)      ; D = A
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
.rect:  move.w  (a0)+,d1                ; y
        add.w   d1,d1
        add.w   d1,d1
        move.l  (a4,d1.w),d1
        add.l   a2,d1
        move.w  (a0)+,d2                ; h
        move.w  d2,d3
        lsl.w   #2,d2
        if      NB_BPP=5
        add.w   d3,d2
        endc
        lsl.w   #6,d2
        move.w  (a0)+,d3                ; word
        add.w   d3,d3
        ext.l   d3
        add.l   d3,d1                   ; d1 = destination
        move.w  (a0)+,d3                ; words
        or.w    d3,d2                   ; d2 = bltsize
        add.w   d3,d3
        neg.w   d3
        add.w   #BUF_STRIDE,d3          ; d3 = modulo
        BLITWAIT
        move.l  d1,BLTDPT(a5)
        add.l   d0,d1
        move.l  d1,BLTAPT(a5)
        move.w  d3,BLTAMOD(a5)
        move.w  d3,BLTDMOD(a5)
        BLITGO  d2
        cmp.l   a1,a0
        blo.s   .rect
.done:  movem.l (sp)+,d2-d3/a4-a5
        rts

;------------------------------------------------------------------------------
; scan_rect: a2 = rect (y, h, word, words set), a4 = line_off, a6 = bd_base.
; Returns d7.w: lines taken off the top of the rect, or negative if nothing of
; it is left. Trashes d0-d6/a1/a3/a5.
;
; The rect is in buffer lines; buffer tile row 0 is map row bd_row0.
; Looks at the map cells under a bob's rect, in front_map: 0 for a cell with no
; tile pixels in front of the sprites, else its front id, with bit 15 set if the
; whole tile is in front ("solid"). front_any and front_solid hold the same two
; facts as one bit per cell, FRONT_ROWB bytes per map row, so that the usual
; rect, with nothing in front of it, costs a few instructions per tile row.
; - Tile rows at the bottom and the top of the rect whose cells are all solid
;   hide that part of the bob: the rect is shortened (y, h), and a bob with no
;   row left is not drawn at all. (Not tried for a rect that reaches off the map.)
; - Every front cell under what remains is listed for front_draw, once per
;   picture: a list entry is dst.l, the cell's front_map value.w, its address
;   in front_map.l. A listed cell is marked there so that later rects pass it
;   by (zeroed, or bit 14 set if solid); front_draw puts the value back.
; bobs_draw calls this while the bob before is still being blitted.
scan_masks: dc.w    $8000,$c000,$e000,$f000,$f800,$fc00,$fe00,$ff00
        dc.w    $ff80,$ffc0,$ffe0,$fff0,$fff8,$fffc,$fffe,$ffff
scan_rect:
        move.w  RC_WORD(a2),d2
        move.w  RC_WORDS(a2),d3
        add.w   V_BD_LO(a4),d2               ; d2 = first map column
        add.w   d2,d3
        subq.w  #1,d3                   ; d3 = last map column
        move.w  RC_Y(a2),d0
        move.w  d0,d1
        add.w   RC_H(a2),d1
        subq.w  #1,d1
        lsr.w   #4,d0                   ; d0 = first tile row (in the buffer)
        lsr.w   #4,d1                   ; d1 = last tile row
        moveq   #0,d6                   ; d6 = set if the rect reaches off the map
        tst.w   d2
        bpl.s   .c0
        moveq   #0,d2
        moveq   #1,d6
.c0:    cmp.w   V_FRONT_LAST_COL(a4),d3
        ble.s   .c1
        move.w  V_FRONT_LAST_COL(a4),d3
        moveq   #1,d6
.c1:    moveq   #0,d7
        sub.w   d2,d3                   ; d3 = columns - 1
        bmi     .out
        cmp.w   #15,d3
        bhi     .wide

        ; d5 = the rect's columns as bits of the long at byte d4 of a row of
        ; front_solid or front_any (bit 31 is the first column of that word).
        move.w  d3,d4
        add.w   d4,d4
        moveq   #0,d5
        move.w  scan_masks(pc,d4.w),d5
        swap    d5
        moveq   #15,d4
        and.w   d2,d4
        lsr.l   d4,d5
        move.w  d2,d4
        lsr.w   #4,d4
        add.w   d4,d4
        swap    d6                      ; (keep the off-the-map flag)
        move.w  d0,d6
        add.w   V_BD_ROW0(a4),d6             ; the map row
        ROWOFS  d6
        add.w   d6,d4                   ; d4 = the first row's offset in the bit rows

        lea     _front_any,a3           ; the usual case first: no front cell
        add.w   d4,a3                   ; under the rect at all (a5 untouched!)
        move.l  a3,a1
        move.w  d1,d6
        sub.w   d0,d6
.any:   move.l  (a3),d7
        and.l   d5,d7
        bne.s   .some
        lea     FRONT_ROWB(a3),a3
        dbra    d6,.any
        moveq   #0,d7
        rts
.some:  move.l  a5,-(sp)                ; preserve a5 ($dff000) only when front tiles hit!
        move.l  a1,a5
        moveq   #0,d7
        swap    d6
        tst.w   d6
        bne     .mark2

        move.w  d1,d6                   ; is the last row all solid?
        sub.w   d0,d6
        ROWOFS  d6
        add.w   d4,d6
        lea     _front_solid,a3
        add.w   d6,a3
.bot:   move.l  (a3),d6
        and.l   d5,d6
        cmp.l   d5,d6
        bne.s   .top                    ; no: the rect ends in this row
        subq.w  #1,d1
        lea     -FRONT_ROWB(a3),a3
        cmp.w   d0,d1
        bge.s   .bot
        moveq   #-1,d7                  ; every row is: the bob is hidden
        move.l  (sp)+,a5
        rts
.top:   lea     _front_solid,a3         ; and the first? (the last is not, so this ends)
        add.w   d4,a3
.topl:  move.l  (a3),d6
        and.l   d5,d6
        cmp.l   d5,d6
        bne.s   .cut
        addq.w  #1,d0
        lea     FRONT_ROWB(a3),a3
        lea     FRONT_ROWB(a5),a5
        bra.s   .topl

.cut:   move.w  d0,d6
        lsl.w   #4,d6                   ; the first line of the first row kept
        sub.w   RC_Y(a2),d6
        ble.s   .cut1
        move.w  d6,d7                   ; d7 = lines off the top
        add.w   d6,RC_Y(a2)
        sub.w   d6,RC_H(a2)
.cut1:  move.w  d1,d6
        addq.w  #1,d6
        lsl.w   #4,d6                   ; the line after the last row kept
        sub.w   RC_Y(a2),d6
        cmp.w   RC_H(a2),d6
        bge.s   .mark2
        move.w  d6,RC_H(a2)             ; lines off the bottom

.mark2: move.w  d7,-(sp)                ; a5 = the first row's bits in front_any
        sub.w   d0,d1                   ; d1 = rows - 1
        move.w  d2,d7
        sub.w   V_BD_LO(a4),d7
        add.w   d7,d7                   ; d7 = first window word * 2
        move.w  d0,d4
        add.w   V_BD_ROW0(a4),d4             ; the map row
        add.w   d4,d4
        add.w   d4,d4
        lea     _front_row,a3
        add.w   d2,d2
        ext.l   d2
        add.l   (a3,d4.w),d2            ; d2 = the first row's first cell in front_map
        move.l  V_FRONT_NEXT(a4),a1

.row:   move.l  (a5),d4
        and.l   d5,d4
        beq.s   .rowend                 ; no front cells in this row
        move.l  d2,a3
        move.w  d3,d6
.cell:  move.w  (a3)+,d4
        dbne    d6,.cell
        beq.s   .rowend                 ; no more, or they are listed

        btst    #14,d4                  ; a front cell: d6 cells follow it
        bne.s   .skip                   ; solid, and listed already
        cmp.l   V_FRONT_END(a4),a1
        bhs.s   .skip
        move.l  d5,-(sp)
        move.w  d3,d5
        sub.w   d6,d5
        add.w   d5,d5
        add.w   d7,d5                   ; d5 = window word * 2
        ext.l   d5
        add.l   a6,d5
        swap    d4                      ; (keep the value)
        move.w  d0,d4
        lsl.w   #6,d4                   ; row * 16 lines * 4
        add.l   (a4,d4.w),d5
        move.l  d5,(a1)+                ; the cell in the back buffer
        swap    d4
        move.w  d4,(a1)+
        subq.l  #2,a3
        move.l  a3,(a1)+
        tst.w   d4
        bmi.s   .solid
        clr.w   (a3)                    ; listed
        bra.s   .adv
.solid: bset    #6,(a3)                 ; listed (bit 14)
.adv:   addq.l  #2,a3
        move.l  (sp)+,d5
.skip:  dbra    d6,.cell

.rowend: add.l  V_FRONT_ROW_BYTES(a4),d2
        lea     FRONT_ROWB(a5),a5
        addq.w  #1,d0
        dbra    d1,.row
        move.l  a1,V_FRONT_NEXT(a4)
        move.w  (sp)+,d7
        move.l  (sp)+,a5
.out:   rts

.wide:  move.l  a5,-(sp)
        lea     _front_ones,a5          ; more columns than one long of bits holds:
        moveq   #-1,d5                  ; look at every cell, shorten nothing
        moveq   #0,d7
        bra     .mark2

;------------------------------------------------------------------------------
; void front_draw(a0 = first list entry, a1 = one past the last)
; Redraws each listed cell's front pixels from its tile: through the front mask,
; or a plain copy if the whole tile is in front. Puts the cell's value back in
; front_map (scan_rect marked it).
_front_draw:
        movem.l a2-a3/a5,-(sp)
        lea     $dff000,a5
        move.l  _front_ptrs,a2
        cmp.l   a1,a0
        bhs     .done
        BLITWAIT
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
        clr.w   BLTAMOD(a5)
        clr.w   BLTBMOD(a5)
        move.w  #BUF_STRIDE-2,BLTCMOD(a5)
        move.w  #BUF_STRIDE-2,BLTDMOD(a5)
.cell:  move.l  (a0)+,d0
        move.w  (a0)+,d1
        move.l  (a0)+,a3
        move.w  d1,(a3)
        bmi.s   .solid
        lsl.w   #3,d1
        BLITWAIT
        move.w  #$0fca,BLTCON0(a5)      ; A mask, B tile, C and D the buffer
        move.l  (a2,d1.w),BLTAPT(a5)
        move.l  4(a2,d1.w),BLTBPT(a5)
        move.l  d0,BLTCPT(a5)
        move.l  d0,BLTDPT(a5)
        BLITGO  #(TILE_ROWS<<6)|1
        cmp.l   a1,a0
        blo.s   .cell
        bra.s   .done
.solid: and.w   #$3fff,d1
        lsl.w   #3,d1
        BLITWAIT
        move.w  #$09f0,BLTCON0(a5)      ; D = A, the tile
        move.l  4(a2,d1.w),BLTAPT(a5)
        move.l  d0,BLTDPT(a5)
        BLITGO  #(TILE_ROWS<<6)|1
        cmp.l   a1,a0
        blo     .cell
.done:  movem.l (sp)+,a2-a3/a5
        rts

;------------------------------------------------------------------------------
; void tiles_run(a0 = first map cell, a1 = its place in a buffer, a2 = tile bank,
;                d0.w = tiles, d1.l = bytes from one cell to the next,
;                d2.l = bytes from one place to the next)
; Blits a run of map tiles into a buffer: part of a column (the steps are a map
; row and a tile's height) or of a row (a cell and a word).
_tiles_run:
        movem.l d2-d4/a5,-(sp)
        lea     $dff000,a5
        move.w  d0,d3
        subq.w  #1,d3
        bmi     .done
        BLITWAIT
        move.w  #$09f0,BLTCON0(a5)      ; D = A
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
        clr.w   BLTAMOD(a5)
        move.w  #BUF_STRIDE-2,BLTDMOD(a5)
.tile:  moveq   #0,d0
        move.w  (a0),d0
        lsl.l   #5,d0                   ; tile * TILE_BYTES (32 a plane)
        if      NB_BPP=5
        move.l  d0,d4
        add.l   d0,d0
        add.l   d0,d0
        add.l   d4,d0
        else
        lsl.l   #2,d0
        endc
        add.l   a2,d0
        BLITWAIT
        move.l  d0,BLTAPT(a5)
        move.l  a1,BLTDPT(a5)
        BLITGO  #(TILE_ROWS<<6)|1
        add.l   d1,a0
        add.l   d2,a1
        dbra    d3,.tile
.done:  movem.l (sp)+,d2-d4/a5
        rts

;------------------------------------------------------------------------------
; void buf_copy(a0 = source, a1 = destination, d0.w = words, d1.w = plane rows)
; Copies a block that many words wide from one place in a buffer to the same
; columns of another place, or of another buffer: new tiles go from the
; bob-free buffer to a display buffer, and from a row to its second copy, in a
; few big blits where drawing them took one per tile.
_buf_copy:
        movem.l d2/a5,-(sp)
        lea     $dff000,a5
        moveq   #BUF_STRIDE,d2
        sub.w   d0,d2
        sub.w   d0,d2                   ; d2 = modulo
        BLITWAIT
        move.w  #$09f0,BLTCON0(a5)      ; D = A
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
        move.w  d2,BLTAMOD(a5)
        move.w  d2,BLTDMOD(a5)
        move.l  a0,BLTAPT(a5)           ; the pointers run on from blit to blit
        move.l  a1,BLTDPT(a5)
.more:  cmp.w   #1024,d1                ; a blit does 1024 rows at most
        bls.s   .last
        BLITWAIT
        BLITGO  d0                      ; (a height of 0 is 1024 rows)
        sub.w   #1024,d1
        bra.s   .more
.last:  and.w   #1023,d1
        lsl.w   #6,d1
        or.w    d0,d1
        BLITWAIT
        BLITGO  d1
        movem.l (sp)+,d2/a5
        rts

;------------------------------------------------------------------------------
; void blits_finish(void)
; Waits for the last blit of the picture, with the blitter given priority like
; every other wait here.
_blits_finish:
        move.l  a5,-(sp)
        lea     $dff000,a5
        BLITWAIT
        move.l  (sp)+,a5
        rts

;------------------------------------------------------------------------------
; void bob_hflip_into(a0 = src BobInfo, a1 = dst BobInfo, a2 = chip_dst)
; Horizontally flips a 1- or 2-word bob (image + mask) into chip_dst and fills
; dst BobInfo (including BI_SLACK). Used by the on-demand H-flip cache.
_bob_hflip_into:
        movem.l d2-d7/a2-a4,-(sp)
        move.w  BI_W(a0),d2
        move.w  BI_H(a0),d5
        move.w  BI_ROWBYTES(a0),d4
        move.w  d5,d3
        mulu.w  d4,d3                   ; d3.l = image byte size
        move.l  a2,BI_IMG(a1)
        lea     (a2,d3.l),a3
        move.l  a3,BI_MSK(a1)
        move.w  d2,BI_W(a1)
        move.w  d5,BI_H(a1)
        move.w  d4,BI_ROWBYTES(a1)

        lea     bitrev_tab(pc),a3
        move.l  BI_IMG(a0),a4
        move.w  d5,d6
        lsl.w   #2,d6
        if      NB_BPP=5
        add.w   d5,d6                   ; d6 = h * NB_BPP
        endc
        subq.w  #1,d6
        cmp.w   #1,d2
        bne.s   .w2_img

        ; --- w = 1 (16px wide): byte-direct bit reversal (zero shifts!) ---
        moveq   #0,d0
        moveq   #0,d1
.w1_img:
        move.b  (a4)+,d0                ; src hi byte -> dst lo byte
        move.b  (a4)+,d1                ; src lo byte -> dst hi byte
        move.b  (a3,d1.w),(a2)+
        move.b  (a3,d0.w),(a2)+
        dbra    d6,.w1_img

        move.l  BI_MSK(a0),a4
        moveq   #0,d7                   ; OR of rightmost mask words
        move.w  d5,d6
        subq.w  #1,d6
.w1_msk:
        move.b  (a4),d0                 ; src hi -> dst lo
        move.b  1(a4),d1                ; src lo -> dst hi
        adda.w  d4,a4
        move.b  (a3,d1.w),d2
        lsl.w   #8,d2
        move.b  (a3,d0.w),d2
        or.w    d2,d7
        move.w  d2,(a2)+
        move.w  d2,(a2)+
        move.w  d2,(a2)+
        move.w  d2,(a2)+
        if      NB_BPP=5
        move.w  d2,(a2)+
        endc
        dbra    d6,.w1_msk
        bra.s   .calc_slack

        ; --- w = 2 (32px wide): byte-direct bit reversal (zero shifts!) ---
.w2_img:
        moveq   #0,d0
        moveq   #0,d1
        moveq   #0,d2
        moveq   #0,d3
.w2_ilp:
        move.b  (a4)+,d0                ; b0 -> out[3]
        move.b  (a4)+,d1                ; b1 -> out[2]
        move.b  (a4)+,d2                ; b2 -> out[1]
        move.b  (a4)+,d3                ; b3 -> out[0]
        move.b  (a3,d3.w),(a2)+
        move.b  (a3,d2.w),(a2)+
        move.b  (a3,d1.w),(a2)+
        move.b  (a3,d0.w),(a2)+
        dbra    d6,.w2_ilp

        move.l  BI_MSK(a0),a4
        moveq   #0,d7
        move.w  d5,d6
        subq.w  #1,d6
        moveq   #0,d0
        moveq   #0,d1
.w2_msk:
        move.b  2(a4),d0                ; right word hi -> left word lo
        move.b  3(a4),d1                ; right word lo -> left word hi
        move.b  (a3,d1.w),d2
        lsl.w   #8,d2
        move.b  (a3,d0.w),d2
        swap    d2                      ; d2 high word = rev(right mask)
        move.b  (a4),d0                 ; left word hi -> right word lo
        move.b  1(a4),d1                ; left word lo -> right word hi
        adda.w  d4,a4
        move.b  (a3,d1.w),d2
        lsl.w   #8,d2
        move.b  (a3,d0.w),d2            ; d2 low word = rev(left mask)
        or.w    d2,d7
        move.l  d2,(a2)+
        move.l  d2,(a2)+
        move.l  d2,(a2)+
        move.l  d2,(a2)+
        if      NB_BPP=5
        move.l  d2,(a2)+
        endc
        dbra    d6,.w2_msk

.calc_slack:
        moveq   #0,d0
.sl_lp:
        btst    d0,d7
        bne.s   .sl_done
        addq.w  #1,d0
        cmp.w   #15,d0
        blo.s   .sl_lp
.sl_done:
        move.w  d0,BI_SLACK(a1)
        movem.l (sp)+,d2-d7/a2-a4
        rts

; ------------------------------------------------------------------------------
; Single-pass OCS 15-colour attached hardware sprite promoter & DMA builder.
;   4 attached pairs (SPR0+1..SPR6+7), 64 words (128 B) per channel.
HW_CHAN_WORDS   equ     64
HW_CHAN_BYTES   equ     128
HW_USABLE_WORDS equ     HW_CHAN_WORDS-2         ; reserve 2 words for (0,0) terminator

; uint16_t hw_spr_promote(a0 = recs, d0.w = count, a1 = hw_buf, d1.w = cam_x, d2.w = cam_y)
; Promotes eligible ww=1 COLOR17..31 bobs (not flashing, not touching front_any)
; directly into the 4 attached OCS pairs in hw_buf, compacting remaining/overflow
; bobs in-place in recs[], and zero-terminates all 8 channels.
; Returns remaining Blitter bob count in d0.w.
_hw_spr_promote:
        movem.l d2-d7/a2-a6,-(sp)

        ; Compute recs_end = recs + count * 6
        move.w  d0,d3
        add.w   d3,d3                   ; *2
        move.w  d3,d4
        add.w   d3,d3                   ; *4
        add.w   d4,d3                   ; *6
        lea     (a0,d3.w),a4            ; a4 = recs_end

        ; Stack frame (60 bytes):
        ;   0..31(sp)   pair_ptrs[4] = (ev_ptr.l, od_ptr.l)
        ;   32..39(sp)  pair_vstop[4].w (init 0; vstart >= 36 so empty pairs always pass >)
        ;   40..47(sp)  pair_rem[4].w   (init HW_USABLE_WORDS = 62)
        ;   48(sp)      cam_x.w
        ;   50(sp)      cam_y.w
        ;   52(sp)      blt_n.w
        ;   54(sp)      prom_n.w
        ;   56(sp)      recs_end.l
        move.l  a4,-(sp)                ; 56: recs_end
        clr.l   -(sp)                   ; 52: blt_n=0, 54: prom_n=0
        move.w  d2,-(sp)                ; 50: cam_y
        move.w  d1,-(sp)                ; 48: cam_x
        move.l  #(HW_USABLE_WORDS<<16)|HW_USABLE_WORDS,-(sp) ; 44..47: pair_rem[2..3]
        move.l  #(HW_USABLE_WORDS<<16)|HW_USABLE_WORDS,-(sp) ; 40..43: pair_rem[0..1]
        clr.l   -(sp)                   ; 36..39: pair_vstop[2..3] = 0
        clr.l   -(sp)                   ; 32..35: pair_vstop[0..1] = 0
        lea     7*HW_CHAN_BYTES(a1),a4
        move.l  a4,-(sp)                ; 28: pair 3 odd
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ; 24: pair 3 even
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ; 20: pair 2 odd
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ; 16: pair 2 even
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ; 12: pair 1 odd
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ;  8: pair 1 even
        lea     -HW_CHAN_BYTES(a4),a4
        move.l  a4,-(sp)                ;  4: pair 0 odd
        move.l  a1,-(sp)                ;  0: pair 0 even

        tst.w   d0
        beq.w   .hp_term
        move.l  _bob_hw_ok,d3
        beq.w   .hp_pass_all
        move.l  d3,a3                   ; a3 = bob_hw_ok[]
        move.l  _bob_info,a2            ; a2 = bob_info[]
        lea     _front_any,a5           ; a5 = front_any bitmap (16 B/row)
        move.l  a0,a1                   ; a1 = compacted Blitter output ptr

.hp_lp: cmpa.l  56(sp),a0
        bhs.w   .hp_term
        move.w  (a0)+,d4                ; d4 = bx
        move.w  (a0)+,d5                ; d5 = by
        move.w  (a0)+,d6                ; d6 = raw id
        move.w  d6,d7
        and.w   #$c000,d7               ; hit-flash or unresolved H-flip?
        bne.w   .hp_blt
        tst.b   (a3,d6.w)               ; bob_hw_ok[id]?
        beq.w   .hp_blt

        ; Screen visibility check
        move.w  d4,d1
        sub.w   48(sp),d1               ; d1 = sx = bx - cam_x
        cmp.w   #-16,d1
        ble.s   .hp_lp                  ; offscreen left -> drop
        cmp.w   #256,d1
        bge.s   .hp_lp                  ; offscreen right -> drop

        move.w  d6,d7
        lsl.w   #4,d7
        lea     (a2,d7.w),a6            ; a6 = &bob_info[id]
        move.w  BI_H(a6),d7             ; d7 = h
        move.w  d5,d2
        sub.w   50(sp),d2               ; d2 = sy = by - cam_y
        cmp.w   #240,d2
        bge.s   .hp_lp                  ; offscreen bottom -> drop
        move.w  d2,d0
        add.w   d7,d0
        ble.s   .hp_lp                  ; offscreen top -> drop

        ; Fast front_any check (world bx, by >= 0 for normal on-screen sprites; fallback if < 0)
        tst.w   d4
        bmi.w   .hp_blt
        tst.w   d5
        bmi.w   .hp_blt
        move.w  d5,d0
        and.w   #$fff0,d0               ; ty0 * 16 (since FRONT_ROWB = 16!)
        lea     (a5,d0.w),a4            ; a4 = &front_any[ty0 * 16]
        move.w  d5,d3
        add.w   d7,d3
        subq.w  #1,d3
        and.w   #$fff0,d3               ; ty1 * 16
        sub.w   d0,d3                   ; (ty1 - ty0) * 16 (0, 16, or 32)
        lsr.w   #4,d3                   ; rows - 1 (0..2)

        ; Clean fast 2-column front_any test (uses only d0, d3, d7, a4):
        move.w  d4,d0
        lsr.w   #4,d0                   ; tx0 = bx >> 4
        move.w  d0,d7
        lsr.w   #3,d7                   ; byte0 = tx0 >> 3
        not.w   d0
        and.w   #7,d0                   ; bit0 = 7 - (tx0 & 7)
.ft_r1: btst    d0,(a4,d7.w)
        bne.w   .hp_blt
        move.w  d4,d0
        and.w   #15,d0
        beq.s   .ft_n1                  ; aligned to 16px tile -> only 1 column!
        move.w  d4,d0
        lsr.w   #4,d0
        addq.w  #1,d0                   ; tx1 = tx0 + 1
        move.w  d0,d7
        lsr.w   #3,d7
        not.w   d0
        and.w   #7,d0
        btst    d0,(a4,d7.w)
        bne.w   .hp_blt
        ; reload bit0/byte0 only if more rows
        tst.w   d3
        beq.s   .ft_dn
        move.w  d4,d0
        lsr.w   #4,d0
        move.w  d0,d7
        lsr.w   #3,d7
        not.w   d0
        and.w   #7,d0
.ft_n1: lea     16(a4),a4
        dbra    d3,.ft_r1
.ft_dn:

        ; Clip vertically to [_hw_pf_top, _hw_pf_top + 240]
        moveq   #0,d7                   ; d7 = skip_top
        tst.w   d2
        bpl.s   .hc_nt
        move.w  d2,d7
        neg.w   d7
.hc_nt: move.w  _hw_pf_top,d0
        add.w   d2,d0                   ; d0 = pf_top + sy
        move.w  d0,d2
        add.w   d7,d2                   ; d2 = vstart = pf_top + sy + skip_top
        add.w   BI_H(a6),d0             ; d0 = vstop = pf_top + sy + h
        move.w  _hw_pf_top,d3
        add.w   #240,d3
        cmp.w   d3,d0
        ble.s   .hc_nb
        move.w  d3,d0
.hc_nb: move.w  d0,d3
        sub.w   d2,d3                   ; d3 = vis_h = vstop - vstart
        ble.w   .hp_lp

        ; need_w = 2 + vis_h * 2 -> try pairs 0..3 directly (1-pass!)
        move.w  d3,-(sp)                ; save vis_h on stack (shifts sp by +2!)
        add.w   d3,d3
        addq.w  #2,d3                   ; d3 = need_w
        moveq   #0,d6                   ; d6 = pair * 2 (0, 2, 4, 6)
.pk_p:  cmp.w   34(sp,d6.w),d2          ; vstart > pair_vstop[p]? (32+2=34)
        ble.s   .pk_np
        cmp.w   42(sp,d6.w),d3          ; need_w <= pair_rem[p]? (40+2=42)
        ble.s   .pk_ok
.pk_np: addq.w  #2,d6
        cmp.w   #8,d6
        blt.s   .pk_p

        ; Overflow: all 4 pairs busy at this scanline -> Blitter fallback
        addq.l  #2,sp                   ; drop saved vis_h
        move.w  -2(a0),d6               ; reload raw id (fast!)
        bra.w   .hp_blt

.pk_ok: ; Fits in pair p (d6 = p*2)! Update pair_vstop & pair_rem
        move.w  d0,34(sp,d6.w)          ; pair_vstop[p] = vstop
        sub.w   d3,42(sp,d6.w)          ; pair_rem[p] -= need_w

        ; Compute OCS SPRxPOS (d4) & SPRxCTL (d5): hpos = _hw_diw_left + sx (d1)
        add.w   _hw_diw_left,d1         ; d1 = hpos
        move.w  d2,d4
        lsl.w   #8,d4                   ; (vstart & $FF) << 8
        move.w  d1,d3
        lsr.w   #1,d3
        and.w   #$00ff,d3
        or.w    d3,d4                   ; d4 = wpos
        move.w  d0,d5
        lsl.w   #8,d5                   ; (vstop & $FF) << 8
        btst    #8,d2
        beq.s   .pk_n8s
        or.w    #4,d5                   ; E8
.pk_n8s:
        btst    #8,d0
        beq.s   .pk_n8e
        or.w    #2,d5                   ; L8
.pk_n8e:
        and.w   #1,d1
        or.w    d1,d5                   ; d5 = wctl (even)

        ; Src img ptr = BI_IMG(a6) + skip_top * 10
        move.l  BI_IMG(a6),a4
        tst.w   d7
        beq.s   .pk_ns
        add.w   d7,d7                   ; *2
        move.w  d7,d1
        lsl.w   #2,d7                   ; *8
        add.w   d1,d7                   ; *10
        adda.w  d7,a4
.pk_ns:
        ; Emit header + vis_h rows straight into hw_buf even & odd channels!
        move.w  (sp)+,d0                ; pop vis_h (sp back to base!)
        lsl.w   #2,d6                   ; d6 = p * 8 (0, 8, 16, 24)
        move.l  (sp,d6.w),a6            ; a6 = ev_ptr
        move.l  4(sp,d6.w),d1           ; temp od_ptr
        exg     a3,d1                   ; a3 = od_ptr, d1 = saved bob_hw_ok
        move.w  d4,(a6)+
        move.w  d5,(a6)+
        move.w  d4,(a3)+
        or.w    #$0080,d5               ; ATTACH bit (15-colour pair)
        move.w  d5,(a3)+
        subq.w  #1,d0
.em_r:  move.l  (a4)+,(a6)+             ; plane 0 + plane 1 -> even sprite
        move.l  (a4)+,(a3)+             ; plane 2 + plane 3 -> odd sprite
        addq.l  #2,a4                   ; skip plane 4
        dbra    d0,.em_r
        move.l  a6,(sp,d6.w)
        move.l  a3,4(sp,d6.w)
        move.l  d1,a3                   ; restore bob_hw_ok
        addq.w  #1,54(sp)               ; prom_n++
        bra.w   .hp_lp

.hp_blt:
        move.w  d4,(a1)+
        move.w  d5,(a1)+
        move.w  d6,(a1)+
        addq.w  #1,52(sp)               ; blt_n++
        bra.w   .hp_lp

.hp_pass_all:
        move.w  d0,52(sp)

.hp_term:
        ; Zero-terminate all 8 sprite DMA channels
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        move.l  (sp)+,a4
        clr.l   (a4)
        lea     20(sp),sp               ; skip pair_vstop[4], pair_rem[4], cam_x, cam_y
        move.w  (sp)+,d0                ; d0 = blt_n
        moveq   #0,d1
        move.w  (sp)+,d1                ; d1 = prom_n
        add.l   d1,_scene_hw_sprites
        addq.l  #4,sp                   ; skip recs_end
        movem.l (sp)+,d2-d7/a2-a6
        rts

bitrev_tab:
        dc.b $00,$80,$40,$c0,$20,$a0,$60,$e0,$10,$90,$50,$d0,$30,$b0,$70,$f0
        dc.b $08,$88,$48,$c8,$28,$a8,$68,$e8,$18,$98,$58,$d8,$38,$b8,$78,$f8
        dc.b $04,$84,$44,$c4,$24,$a4,$64,$e4,$14,$94,$54,$d4,$34,$b4,$74,$f4
        dc.b $0c,$8c,$4c,$cc,$2c,$ac,$6c,$ec,$1c,$9c,$5c,$dc,$3c,$bc,$7c,$fc
        dc.b $02,$82,$42,$c2,$22,$a2,$62,$e2,$12,$92,$52,$d2,$32,$b2,$72,$f2
        dc.b $0a,$8a,$4a,$ca,$2a,$aa,$6a,$ea,$1a,$9a,$5a,$da,$3a,$ba,$7a,$fa
        dc.b $06,$86,$46,$c6,$26,$a6,$66,$e6,$16,$96,$56,$d6,$36,$b6,$76,$f6
        dc.b $0e,$8e,$4e,$ce,$2e,$ae,$6e,$ee,$1e,$9e,$5e,$de,$3e,$be,$7e,$fe
        dc.b $01,$81,$41,$c1,$21,$a1,$61,$e1,$11,$91,$51,$d1,$31,$b1,$71,$f1
        dc.b $09,$89,$49,$c9,$29,$a9,$69,$e9,$19,$99,$59,$d9,$39,$b9,$79,$f9
        dc.b $05,$85,$45,$c5,$25,$a5,$65,$e5,$15,$95,$55,$d5,$35,$b5,$75,$f5
        dc.b $0d,$8d,$4d,$cd,$2d,$ad,$6d,$ed,$1d,$9d,$5d,$dd,$3d,$bd,$7d,$fd
        dc.b $03,$83,$43,$c3,$23,$a3,$63,$e3,$13,$93,$53,$d3,$33,$b3,$73,$f3
        dc.b $0b,$8b,$4b,$cb,$2b,$ab,$6b,$eb,$1b,$9b,$5b,$db,$3b,$bb,$7b,$fb
        dc.b $07,$87,$47,$c7,$27,$a7,$67,$e7,$17,$97,$57,$d7,$37,$b7,$77,$f7
        dc.b $0f,$8f,$4f,$cf,$2f,$af,$6f,$ef,$1f,$9f,$5f,$df,$3f,$bf,$7f,$ff
