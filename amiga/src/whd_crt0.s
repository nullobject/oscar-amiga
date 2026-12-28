; Entry point and WHDLoad resload bridges for data/oscar-whd.
; Linked FIRST so offset 0 of hunk 0 is _whd_entry (called by whd_slave.s with a0 = &WhdEnv).

resload_GetFileSize     equ     $24
resload_LoadFileOffset  equ     $4C

        xdef    _whd_entry
        xdef    _whd_env
        xdef    _whd_get_file_size
        xdef    _whd_load_file_offset
        xdef    _custom

        xref    _whd_rt_init
        xref    _main

_custom equ     $dff000

        section .text,code

_whd_entry:
        movem.l d2-d7/a2-a6,-(sp)
        move.l  a0,_whd_env
        jsr     _whd_rt_init
        jsr     _main
        movem.l (sp)+,d2-d7/a2-a6
        rts

; uint32_t whd_get_file_size(REG("a0", const char *name));
_whd_get_file_size:
        movem.l d2-d7/a2-a6,-(sp)
        move.l  _whd_env,a1
        move.l  (a1),a2                         ; a2 = resload
        jsr     resload_GetFileSize(a2)
        movem.l (sp)+,d2-d7/a2-a6
        rts

; uint32_t whd_load_file_offset(REG("d0", uint32_t size),
;                               REG("d1", uint32_t offset),
;                               REG("a0", const char *name),
;                               REG("a1", void *dst));
_whd_load_file_offset:
        movem.l d2-d7/a2-a6,-(sp)
        move.l  _whd_env,a3
        move.l  (a3),a2                         ; a2 = resload
        jsr     resload_LoadFileOffset(a2)
        movem.l (sp)+,d2-d7/a2-a6
        rts

        section data,data
        cnop    0,4
_whd_env:
        dc.l    0
