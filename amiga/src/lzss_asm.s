; Fast byte-flagged LZSS decompressor for Amiga 68000 (supports in-place decompression).
;
; void lzss_decompress(__reg("a0") const uint8_t *src,
;                      __reg("a1") uint8_t *dst,
;                      __reg("d0") uint32_t dst_len);
;
; Stream format:
;   Flags byte (8 tokens, LSB first):
;     bit = 0: 1 literal byte copied from (a0)+ to (a1)+
;     bit = 1: 2-byte big-endian match token (hi, lo):
;              dist = ((hi << 4) | (lo >> 4)) + 1   (1..4096)
;              len  = (lo & 15) + 3                 (3..18)
        xdef    _lzss_decompress
        section code,code

_lzss_decompress:
        movem.l d2-d4/a2-a3,-(sp)
        lea     (a1,d0.l),a2            ; a2 = dst_end
        cmpa.l  a2,a1
        bhs.s   .done

.flags: moveq   #0,d1
        move.b  (a0)+,d1                ; flags byte
        moveq   #7,d2                   ; 8 tokens per flags byte
.bit:   cmpa.l  a2,a1
        bhs.s   .done
        lsr.b   #1,d1
        bcs.s   .match
        move.b  (a0)+,(a1)+             ; literal byte
        dbra    d2,.bit
        bra.s   .flags

.match: moveq   #0,d3
        move.b  (a0)+,d3                ; hi byte
        lsl.w   #8,d3
        move.b  (a0)+,d3                ; d3 = ((dist - 1) << 4) | (len - 3)
        move.w  d3,d4
        and.w   #$000F,d4               ; len - 3
        addq.w  #2,d4                   ; len - 1 (for dbra)
        lsr.w   #4,d3
        addq.w  #1,d3                   ; dist (1..4096)
        movea.l a1,a3
        suba.w  d3,a3                   ; a3 = dst - dist
.cp:    move.b  (a3)+,(a1)+
        dbra    d4,.cp
        dbra    d2,.bit
        bra.s   .flags

.done:  movem.l (sp)+,d2-d4/a2-a3
        rts
