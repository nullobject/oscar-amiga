; Oscar OCS prototype: the HUD's cells (see hud.h, and hud.c for the variables).
;
; A cell is 8x8 pixels in five interleaved planes. Planes 0-2 are the
; character's three planes. Planes 3 and 4 are bits 0 and 1 of the colour group
; wherever the character has a pixel, so each is the character's mask or empty.
; A plane that is empty before and after is not written: a digit that changes
; in colour group 0 is 24 byte moves, not 40.

HUD_CELLS       equ     32*4
HUD_ROW_BYTES   equ     34              ; one plane row (copper.h: FETCH_BYTES)
HUD_LINE_BYTES  equ     HUD_ROW_BYTES*5 ; one interleaved line
FONT_MASK       equ     24              ; a character: 8 rows of 3 planes, then 8 mask bytes
FONT_SHIFT      equ     5               ; 32 bytes

        include "build/hudfont.inc"

        xref    _hud_want
        xref    _hud_have
        xref    _hud_listed
        xref    _hud_list
        xref    _hud_list_top
        xref    _hud_cell_off
        xref    _hud_buf
        xref    _hud_back
        xref    _hud_drawn
        xref    _hud_font
        xref    _hud_colours
        xref    _hud_colours_changed
        xdef    _hud_put
        xdef    _hud_update
        xdef    _hud_draw
        xdef    _hud_draw_limit

        section code,code

; void hud_put(d0.w cell, d1.w word): note what the cell should show, and put it
; on both buffers' lists unless it is there already.
_hud_put:
        move.w  d0,a1                   ; cell
        add.w   d0,d0
        lea     _hud_want,a0
        cmp.w   (a0,d0.w),d1
        beq.s   .done
        move.w  d1,(a0,d0.w)
        move.w  a1,d0
        lea     _hud_listed,a0
        tst.b   (a0,d0.w)
        bne.s   .second
        st      (a0,d0.w)
        move.l  _hud_list_top,a1
        move.w  d0,(a1)+
        move.l  a1,_hud_list_top
.second lea     HUD_CELLS(a0),a0
        tst.b   (a0,d0.w)
        bne.s   .done
        st      (a0,d0.w)
        move.l  _hud_list_top+4,a1
        move.w  d0,(a1)+
        move.l  a1,_hud_list_top+4
.done   rts

; const uint16_t *hud_update(a0 list): a batch of changes. The list is a cell
; count and a colour count, then that many (cell, word) pairs and that many
; (colour index, 12-bit colour) pairs. Returns the address after it.
_hud_update:
        tst.l   (a0)                    ; nothing in it, as in most frames
        bne.s   .some
        addq.l  #4,a0
        move.l  a0,d0
        rts
.some   movem.l d2-d3/a2,-(sp)
        move.l  a0,a2
        move.w  (a2)+,d2
        move.w  (a2)+,d3
        bra.s   .cells
.cell   move.w  (a2)+,d0
        move.w  (a2)+,d1
        bsr.s   _hud_put
.cells  dbra    d2,.cell
        lea     _hud_colours,a0
        bra.s   .cols
.col    move.w  (a2)+,d0
        add.w   d0,d0
        move.w  (a2)+,d1
        cmp.w   (a0,d0.w),d1
        beq.s   .cols
        move.w  d1,(a0,d0.w)
        st      _hud_colours_changed
.cols   dbra    d3,.col
        move.l  a2,d0
        movem.l (sp)+,d2-d3/a2
        rts

; One plane of one cell row. \1 = byte offset of the row in the cell,
; \2 = plane, \3 = what to do: 0 leave it, 1 clear it, 2 write the mask.
MASKPLANE macro
        ifeq    \3-1
        move.b  d1,\1+\2*HUD_ROW_BYTES(a1)
        endc
        ifeq    \3-2
        move.b  d0,\1+\2*HUD_ROW_BYTES(a1)
        endc
        endm

; One cell: a0 = character, a2 = its mask, a1 = cell in the buffer, d1 = 0.
; \1, \2 = what to do with planes 3 and 4.
HUDCELL macro
ROWOFF  set     0
        rept    8
        move.b  (a0)+,ROWOFF(a1)
        move.b  (a0)+,ROWOFF+HUD_ROW_BYTES(a1)
        move.b  (a0)+,ROWOFF+2*HUD_ROW_BYTES(a1)
        ifeq    (\1-2)*(\2-2)           ; either plane wants the mask
        move.b  (a2)+,d0
        endc
        MASKPLANE ROWOFF,3,\1
        MASKPLANE ROWOFF,4,\2
ROWOFF  set     ROWOFF+HUD_LINE_BYTES
        endr
        bra.w   hud_next
        endm

; void hud_draw(void): bring the back buffer up to date with hud_want (all queued cells).
; void hud_draw_limit(d0.w max_cells): draw at most max_cells queued cells (0 = unlimited),
; deferring any remainder on the back buffer's list to the next picture to prevent spikes.
_hud_draw:
        moveq   #0,d0
_hud_draw_limit:
        lea     _hud_list,a0            ; nothing on the back buffer's list, as in most pictures?
        lea     _hud_list_top,a1
        tst.w   _hud_back
        beq.s   .which
        lea     HUD_CELLS*2(a0),a0
        addq.l  #4,a1
.which  cmp.l   (a1),a0
        bne.s   .some
        rts
.some   movem.l d2-d5/a2-a6,-(sp)
        move.w  d0,d5                   ; d5.w = budget (0 = unlimited)
        bne.s   .has_lim
        move.w  #HUD_CELLS,d5
.has_lim:
        lea     _hud_list,a3            ; a3 = list base
        lea     _hud_listed,a5
        lea     _hud_have,a6
        lea     _hud_list_top,a0
        move.l  _hud_buf,d4
        tst.w   _hud_back
        beq.s   .first
        lea     HUD_CELLS*2(a3),a3
        lea     HUD_CELLS(a5),a5
        lea     HUD_CELLS*2(a6),a6
        addq.l  #4,a0
        move.l  _hud_buf+4,d4
.first  move.l  (a0),a4                 ; a4 = list top (we pop from -(a4)!)
        move.l  a0,-(sp)                ; save &hud_list_top[back]
        moveq   #0,d1
        bra.w   hud_next

hud_cell:
        move.w  -(a4),d0                ; pop cell from top of list
        sf      (a5,d0.w)
        add.w   d0,d0
        lea     _hud_want,a0
        move.w  (a0,d0.w),d2            ; what it should show
        move.w  (a6,d0.w),d3            ; what this buffer shows
        cmp.w   d2,d3
        beq.w   hud_next
        move.w  d2,(a6,d0.w)
        addq.l  #1,_hud_drawn
        subq.w  #1,d5                   ; consume 1 cell of draw budget
        lea     _hud_cell_off,a0
        move.l  d4,a1
        add.w   (a0,d0.w),a1
        rol.w   #2,d3                   ; the old colour group, times four,
        and.w   #3,d3
        add.w   d3,d3
        add.w   d3,d3
        move.w  d2,d0
        rol.w   #2,d0                   ; plus the new one
        and.w   #3,d0
        add.w   d0,d3
        add.w   d3,d3
        add.w   d3,d3
        and.w   #HUD_CHARS-1,d2
        lsl.w   #FONT_SHIFT,d2
        lea     _hud_font,a0
        add.w   d2,a0
        lea     FONT_MASK(a0),a2
        jmp     .how(pc,d3.w)
; By old and new colour group: a plane gets the mask if the new group has its
; bit, is cleared if only the old one had it, and is left alone otherwise.
.how    bra.w   hud_cell_00             ; 0 -> 0
        bra.w   hud_cell_20             ; 0 -> 1
        bra.w   hud_cell_02             ; 0 -> 2
        bra.w   hud_cell_22             ; 0 -> 3
        bra.w   hud_cell_10             ; 1 -> 0
        bra.w   hud_cell_20             ; 1 -> 1
        bra.w   hud_cell_12             ; 1 -> 2
        bra.w   hud_cell_22             ; 1 -> 3
        bra.w   hud_cell_01             ; 2 -> 0
        bra.w   hud_cell_21             ; 2 -> 1
        bra.w   hud_cell_02             ; 2 -> 2
        bra.w   hud_cell_22             ; 2 -> 3
        bra.w   hud_cell_11             ; 3 -> 0
        bra.w   hud_cell_21             ; 3 -> 1
        bra.w   hud_cell_12             ; 3 -> 2
        bra.w   hud_cell_22             ; 3 -> 3

hud_next:
        cmp.l   a3,a4                   ; any cells left?
        beq.s   .hud_done
        tst.w   d5                      ; budget left?
        bne.w   hud_cell
.hud_done:
        move.l  (sp)+,a0
        move.l  a4,(a0)                 ; save updated hud_list_top[back]
        movem.l (sp)+,d2-d5/a2-a6
        rts

hud_cell_00:    HUDCELL 0,0
hud_cell_01:    HUDCELL 0,1
hud_cell_02:    HUDCELL 0,2
hud_cell_10:    HUDCELL 1,0
hud_cell_11:    HUDCELL 1,1
hud_cell_12:    HUDCELL 1,2
hud_cell_20:    HUDCELL 2,0
hud_cell_21:    HUDCELL 2,1
hud_cell_22:    HUDCELL 2,2
