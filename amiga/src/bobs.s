; Oscar OCS prototype: the per-bob hot paths, by hand. The C these replace spent
; more time computing each blit than the blitter spent doing it.
;
; Everything here works on the back buffer described by the bd_* variables that
; scene_begin() sets (see scene.c), and on 16-byte rect records:
;   0 dst.l   4 dmod.w   6 bltsize.w   8 y.w   10 h.w   12 word.w   14 words.w
; -DNOBLIT=1 starts no blits (profiling: leaves the CPU's share of the work).

        include "build/stage.inc"

BUF_WORDS       equ     19
BUF_STRIDE      equ     BUF_WORDS*2
BUF_LINES       equ     LEVEL_H*16
TILE_ROWS       equ     16*NB_BPP

; rect record
RC_DST          equ     0
RC_DMOD         equ     4
RC_SIZE         equ     6
RC_Y            equ     8
RC_H            equ     10
RC_WORD         equ     12
RC_WORDS        equ     14
RC_SIZEOF       equ     16

; bob_info record (built by scene_init)
BI_IMG          equ     0
BI_MSK          equ     4
BI_W            equ     8       ; words
BI_H            equ     10      ; pixel rows
BI_ROWBYTES     equ     12      ; bytes of image per pixel row (w * NB_BPP * 2)
BI_SIZEOF       equ     16

; custom chip registers, from $dff000
DMACONR         equ     $002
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
BLITWAIT        macro
.bw1\@          btst    #6,DMACONR(a5)
                bne.s   .bw1\@
.bw2\@          btst    #6,DMACONR(a5)
                bne.s   .bw2\@
                endm

; Start a blit of the given size (dropped when profiling).
BLITGO          macro
                ifnd    NOBLIT
                move.w  \1,BLTSIZE(a5)
                endc
                endm

        xdef    _bobs_draw
        xdef    _bobs_erase
        xdef    _front_mark
        xdef    _front_draw

        xref    _bd_base
        xref    _bd_org_x
        xref    _bd_lo
        xref    _bd_rect
        xref    _bd_rect_end
        xref    _bob_info
        xref    _line_off
        xref    _scene_dropped
        xref    _front_next
        xref    _front_end
        xref    _front_stamp
        xref    _front_stamp_val
        xref    _front_row
        xref    _front_ptrs

        section code,code

;------------------------------------------------------------------------------
; void bobs_draw(a0 = records, d0.w = count)
; A record is world x.w, world y.w, bob id.w. Each bob is one cookie-cut blit
; into the back buffer, clipped to the window; its rect is appended at bd_rect.
_bobs_draw:
        movem.l d2-d7/a2-a6,-(sp)
        lea     $dff000,a5
        lea     _line_off,a4
        lea     _bob_info,a3
        move.l  _bd_rect,a2
        move.l  _bd_base,a6
        subq.w  #1,d0
        bmi     .done
        move.w  d0,-(sp)                ; bobs left - 1

.bob:   move.w  (a0)+,d0                ; world x
        move.w  (a0)+,d1                ; world y
        move.w  (a0)+,d2                ; bob id
        sub.w   _bd_org_x,d0            ; x within the window
        bmi     .next
        move.w  d0,d3
        and.w   #15,d3                  ; d3 = shift
        lsr.w   #4,d0                   ; d0 = first word
        cmp.w   #BUF_WORDS,d0
        bhs     .next
        lsl.w   #4,d2                   ; * BI_SIZEOF
        lea     (a3,d2.w),a1            ; a1 = bob info
        move.w  BI_W(a1),d4             ; d4 = bob width in words
        move.w  d4,d5                   ; d5 = words blitted
        tst.w   d3
        beq.s   .ns
        addq.w  #1,d5                   ; the shifted-out pixels need a trailing word
.ns:    moveq   #BUF_WORDS,d6
        sub.w   d0,d6                   ; words left in the window
        cmp.w   d6,d5
        ble.s   .fit
        move.w  d6,d5                   ; clipped at the right edge
.fit:
        move.w  BI_H(a1),d6             ; d6 = rows
        moveq   #0,d2                   ; d2 = bytes of source skipped
        tst.w   d1
        bpl.s   .ytop
        move.w  d1,d2                   ; rare: starts above the buffer
        neg.w   d2
        mulu.w  BI_ROWBYTES(a1),d2
        add.w   d1,d6
        moveq   #0,d1
.ytop:  move.w  #BUF_LINES,d7
        sub.w   d1,d7
        cmp.w   d7,d6
        ble.s   .ybot
        move.w  d7,d6                   ; clipped at the bottom
.ybot:  tst.w   d6
        ble     .next
        cmp.l   _bd_rect_end,a2
        bhs     .drop

        move.w  d1,RC_Y(a2)
        move.w  d6,RC_H(a2)
        move.w  d0,RC_WORD(a2)
        move.w  d5,RC_WORDS(a2)
        move.w  d1,d7
        add.w   d7,d7
        add.w   d7,d7
        move.l  (a4,d7.w),d7            ; line offset
        add.l   a6,d7
        add.w   d0,d0
        ext.l   d0
        add.l   d0,d7                   ; d7 = destination
        move.l  d7,RC_DST(a2)
        move.w  d6,d1
        lsl.w   #2,d1
        if      NB_BPP=5
        add.w   d6,d1                   ; rows * 5 planes
        endc
        lsl.w   #6,d1
        or.w    d5,d1                   ; d1 = bltsize
        move.w  d1,RC_SIZE(a2)
        moveq   #BUF_STRIDE,d0
        sub.w   d5,d0
        sub.w   d5,d0                   ; d0 = destination modulo
        move.w  d0,RC_DMOD(a2)
        lea     RC_SIZEOF(a2),a2

        ; A trailing word beyond the bob's own takes no new mask bits; a clipped
        ; last word must drop the bits that would carry into the next plane row.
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
        move.w  d3,BLTCON1(a5)
        or.w    #$0fca,d3               ; A mask, B image, C and D the buffer
        move.w  d3,BLTCON0(a5)
        move.w  #$ffff,BLTAFWM(a5)
        move.w  d6,BLTALWM(a5)
        move.l  d7,BLTCPT(a5)
        move.l  d2,BLTBPT(a5)
        move.l  d5,BLTAPT(a5)
        move.l  d7,BLTDPT(a5)
        move.w  d0,BLTCMOD(a5)
        move.w  d4,BLTBMOD(a5)
        move.w  d4,BLTAMOD(a5)
        move.w  d0,BLTDMOD(a5)
        BLITGO  d1

.next:  subq.w  #1,(sp)
        bcc     .bob
        addq.l  #2,sp
.done:  move.l  a2,_bd_rect
        movem.l (sp)+,d2-d7/a2-a6
        rts

.drop:  addq.w  #1,_scene_dropped
        bra.s   .next

;------------------------------------------------------------------------------
; void bobs_erase(a0 = first rect, a1 = one past the last, d0.l = clean - back)
; Copies each rect back from the bob-free buffer.
_bobs_erase:
        move.l  a5,-(sp)
        lea     $dff000,a5
        cmp.l   a1,a0
        bhs.s   .done
        BLITWAIT
        move.w  #$09f0,BLTCON0(a5)      ; D = A
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
.rect:  move.l  RC_DST(a0),d1
        BLITWAIT
        move.l  d1,BLTDPT(a5)
        add.l   d0,d1
        move.l  d1,BLTAPT(a5)
        move.w  RC_DMOD(a0),d1
        move.w  d1,BLTAMOD(a5)
        move.w  d1,BLTDMOD(a5)
        BLITGO  RC_SIZE(a0)
        lea     RC_SIZEOF(a0),a0
        cmp.l   a1,a0
        blo.s   .rect
.done:  move.l  (sp)+,a5
        rts

;------------------------------------------------------------------------------
; void front_mark(a0 = first rect, a1 = one past the last)
; Lists every map cell under the rects that has tile pixels in front of the
; sprites, once each (front_stamp remembers the cells already listed).
; A list entry is dst.l, front id.w.
_front_mark:
        movem.l d2-d7/a2-a6,-(sp)
        move.l  _front_next,a2
        lea     _line_off,a4
        move.l  _bd_base,a6
        move.b  _front_stamp_val,d7
        bra     .test

.rect:  move.w  RC_Y(a0),d0
        move.w  d0,d1
        add.w   RC_H(a0),d1
        subq.w  #1,d1
        lsr.w   #4,d0                   ; d0 = tile row
        lsr.w   #4,d1
        sub.w   d0,d1                   ; d1 = rows - 1
        move.w  RC_WORD(a0),d2          ; d2 = first window word
        move.w  RC_WORDS(a0),d3
        subq.w  #1,d3                   ; d3 = words - 1

.row:   move.w  d0,d4
        lsl.w   #5,d4
        add.w   d2,d4
        lea     _front_stamp,a3
        add.w   d4,a3                   ; a3 = this cell's stamp
        move.w  d0,d4
        lsl.w   #2,d4
        lea     _front_row,a5
        move.l  (a5,d4.w),a5            ; the row of the front map
        move.w  _bd_lo,d5
        add.w   d2,d5                   ; d5 = map column
        move.w  d5,d4
        add.w   d4,d4
        add.w   d4,a5                   ; a5 = this cell's front id
        move.w  d3,d6

.cell:  cmp.w   #LEVEL_W,d5
        bhs.s   .skip                   ; off the map (or left of it)
        move.w  (a5),d4
        beq.s   .skip                   ; nothing in front here
        cmp.b   (a3),d7
        beq.s   .skip                   ; already listed
        cmp.l   _front_end,a2
        bhs.s   .skip
        move.b  d7,(a3)
        move.w  d4,4(a2)
        move.w  d0,d4
        lsl.w   #6,d4                   ; row * 16 lines * 4
        move.l  (a4,d4.w),d4
        add.l   a6,d4
        move.l  d4,(a2)
        move.w  d5,d4
        sub.w   _bd_lo,d4
        add.w   d4,d4
        ext.l   d4
        add.l   d4,(a2)                 ; the cell in the back buffer
        addq.l  #6,a2
.skip:  addq.l  #2,a5
        addq.l  #1,a3
        addq.w  #1,d5
        dbra    d6,.cell

        addq.w  #1,d0
        dbra    d1,.row
        lea     RC_SIZEOF(a0),a0
.test:  cmp.l   a1,a0
        blo     .rect
        move.l  a2,_front_next
        movem.l (sp)+,d2-d7/a2-a6
        rts

;------------------------------------------------------------------------------
; void front_draw(a0 = first list entry, a1 = one past the last)
; Blits each listed cell's tile back through its front mask.
_front_draw:
        movem.l a2/a5,-(sp)
        lea     $dff000,a5
        lea     _front_ptrs,a2
        cmp.l   a1,a0
        bhs.s   .done
        BLITWAIT
        move.w  #$0fca,BLTCON0(a5)      ; A mask, B tile, C and D the buffer
        clr.w   BLTCON1(a5)
        move.l  #$ffffffff,BLTAFWM(a5)
        clr.w   BLTAMOD(a5)
        clr.w   BLTBMOD(a5)
        move.w  #BUF_STRIDE-2,BLTCMOD(a5)
        move.w  #BUF_STRIDE-2,BLTDMOD(a5)
.cell:  move.l  (a0)+,d0
        move.w  (a0)+,d1
        lsl.w   #3,d1
        BLITWAIT
        move.l  (a2,d1.w),BLTAPT(a5)
        move.l  4(a2,d1.w),BLTBPT(a5)
        move.l  d0,BLTCPT(a5)
        move.l  d0,BLTDPT(a5)
        BLITGO  #(TILE_ROWS<<6)|1
        cmp.l   a1,a0
        blo.s   .cell
.done:  movem.l (sp)+,a2/a5
        rts
