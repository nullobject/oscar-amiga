; The 32-bit multiplication and division that GCC calls on a 68000: its own are in
; libgcc, which the build does without. Arguments in d0 and d1; only d0, d1, a0 and
; a1 may change. Not linked in vbcc builds.

        xdef    @__mulsi3
        xdef    @__udivmodsi4
        xdef    @__divmodsi4

        section code,code

; d0 = d0 * d1
@__mulsi3:
        move.l  d2,a0
        move.l  d3,a1
        move.l  d0,d2
        swap    d2
        mulu.w  d1,d2                   ; high word of d0 * low word of d1
        move.l  d1,d3
        swap    d3
        mulu.w  d0,d3                   ; low word of d0 * high word of d1
        add.w   d3,d2
        swap    d2
        clr.w   d2
        mulu.w  d1,d0
        add.l   d2,d0
        move.l  a1,d3
        move.l  a0,d2
        rts

; d0 = d0 / d1, d1 = d0 % d1, unsigned
@__udivmodsi4:
        move.l  d2,a0
        move.l  d3,a1
        move.l  d0,d2
        clr.w   d2
        swap    d2                      ; d2 = high word of the dividend
        cmp.l   #$10000,d1
        bhs.s   .long
        divu.w  d1,d2                   ; high quotient, and its remainder in the high word
        move.w  d2,d3
        move.w  d0,d2
        divu.w  d1,d2                   ; the remainder and the low word: low quotient
        move.w  d3,d0
        swap    d0
        move.w  d2,d0
        clr.w   d2
        swap    d2
        move.l  d2,d1
        move.l  a1,d3
        move.l  a0,d2
        rts
; A divisor of 2^16 or more: the quotient has 16 bits at most. d2 = remainder,
; d0 = the dividend's bits still to come, and the quotient behind them.
.long:  swap    d0
        clr.w   d0
        moveq   #15,d3
.bit:   add.l   d0,d0
        addx.l  d2,d2
        cmp.l   d1,d2
        blo.s   .next
        sub.l   d1,d2
        addq.w  #1,d0
.next:  dbra    d3,.bit
        move.l  d2,d1
        move.l  a1,d3
        move.l  a0,d2
        rts

; d0 = d0 / d1, d1 = d0 % d1, signed: rounds to zero, the remainder has the dividend's sign
@__divmodsi4:
        tst.l   d0
        bpl.s   .pos
        neg.l   d0
        tst.l   d1
        bpl.s   .minus_plus
        neg.l   d1
        bsr.s   @__udivmodsi4
        neg.l   d1
        rts
.minus_plus:
        bsr.s   @__udivmodsi4
        neg.l   d0
        neg.l   d1
        rts
.pos:   tst.l   d1
        bpl.s   @__udivmodsi4
        neg.l   d1
        bsr.s   @__udivmodsi4
        neg.l   d0
        rts
