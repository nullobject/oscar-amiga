; Runtime support for transcoded 6809->68000 Psycho-Nics Oscar game logic.
;
; Shared 6809 register convention:
;   d0.b = A, d1.b = B, d3.w = X, d4.w = Y, d5.w = U
;   d2, d6, d7 = scratch; a0, a1 = scratch
;   a2 = active ROM 64B page offset table base (adjusted for direct (a2,d2.w))
;   a3 = 6809 S data stack pointer (inside _oscar_ram)
;   a4 = _oscar_ram ($0000-$3FFF)
;   a5 = active packed ROM data base (_oscar_main_rom or _oscar_sub_rom)
;   a6 = active ed09 bank base - $4000 (main CPU $4000-$7FFF)

        section code,code

        xdef    _oscar_rd_a0_m
        xdef    _oscar_rd_a0_s
        xdef    _rd_rom_page
        xdef    _oscar_daa
        xdef    _oscar_sprite_dma
        xdef    _oscar_push_sound
        xdef    _oscar_set_bank
        xdef    _oscar_sub_phase1
        xdef    _oscar_sub_phase2
        xdef    _oscar_sub_both
        xdef    _oscar_sub_command
        xdef    _oscar_main_irq
        xdef    _oscar_vblank_hook
        xdef    _oscar_sub_boot
        xdef    _oscar_run_frame
        xdef    _oscar_init_1p
        xdef    _oscar_init_attract_stage
        xdef    _oscar_stage_vars_init_c
        xdef    _oscar_stage_advance_c
        xdef    _oscar_apply_bank

        xref    _oscar_main_rom
        xref    _oscar_main_ptab
        xref    _oscar_sub_rom
        xref    _oscar_sub_ptab
        xref    _oscar_m_clear_all
        xref    _oscar_m_game_init
        xref    _oscar_m_stage_vars_init
        xref    _oscar_m_stage_advance
        xref    _oscar_m_timer_tick
        xref    _oscar_m_frame
        xref    _oscar_m_irq_handler
        xref    _oscar_s_boot_copy
        xref    _oscar_s_phase1
        xref    _oscar_s_phase2
        xref    _oscar_s_irq_command

; ------------------------------------------------------------------
; Resolve 16-bit 6809 virtual address in d2.w -> 32-bit pointer in a0.
; Uses 64-byte paged ROM data (a5 = packed data, a2 = adjusted page table).
; Preserves X flag and d0, d1, d3, d4, d5, d6, d7, a2-a6.
; ------------------------------------------------------------------
_oscar_rd_a0_m:
        tst.w   d2
        bmi.s   _rd_rom_page
        cmp.w   #$4000,d2
        bge.s   .bank
        lea     (a4,d2.w),a0
        rts
.bank:
        lea     (a6,d2.w),a0
        rts

_oscar_rd_a0_s:
        tst.w   d2
        bmi.s   _rd_rom_page
        cmp.w   #$4000,d2
        bge.s   _rd_rom_page
        lea     (a4,d2.w),a0
        rts
_rd_rom_page:
        movea.w d2,a1                   ; save original ea (preserves X)
        ror.w   #5,d2                   ; bits 15..6 -> bits 10..1 (preserves X)
        and.w   #$07FE,d2               ; page * 2 (preserves X)
        move.w  (a2,d2.w),d2            ; packed page offset in a5 (preserves X)
        lea     (a5,d2.w),a0
        move.w  a1,d2
        and.w   #63,d2                  ; byte offset within 64B page (preserves X)
        adda.w  d2,a0                   ; preserves X
        rts

; ------------------------------------------------------------------
; Exact 6809 DAA on d0.b.
; Incoming 6809 C is in 68000 X flag; incoming H is in _oscar_h ($10 or 0).
; Sets N, Z, V=0, C, X identically to tools/m6809.py.
; ------------------------------------------------------------------
_oscar_daa:
        move.l  d3,-(sp)
        moveq   #0,d7
        roxl.b  #1,d7                   ; d7 = incoming C (0 or 1)
        moveq   #0,d3                   ; d3 = cf (correction factor)
        move.b  d0,d2
        andi.b  #$0F,d2                 ; d2 = lsn
        move.b  d0,d6
        lsr.b   #4,d6                   ; d6 = msn
        cmpi.b  #9,d2
        bhi.s   .add06
        tst.b   _oscar_h
        beq.s   .chk_hi
.add06:
        ori.b   #$06,d3
.chk_hi:
        cmpi.b  #9,d6
        bhi.s   .add60
        tst.b   d7
        bne.s   .add60
        cmpi.b  #8,d6
        bls.s   .do_add
        cmpi.b  #9,d2
        bls.s   .do_add
.add60:
        ori.b   #$60,d3
.do_add:
        add.b   d3,d0                   ; r = a + cf; C=1 if > $FF
        scs     d2
        andi.b  #1,d2
        or.b    d2,d7                   ; d7 = final C (0 or 1)
        clr.b   _oscar_h
        move.l  (sp)+,d3
        tst.b   d0                      ; sets N, Z, V=0, C=0
        tst.b   d7
        beq.s   .clr_cx
        tst.b   d0                      ; restore N, Z, V=0
        ori     #$11,ccr                ; C=1, X=1
        rts
.clr_cx:
        tst.b   d0                      ; restore N, Z, V=0
        andi    #$EE,ccr                ; C=0, X=0
        rts

; ------------------------------------------------------------------
; SPRITE_DMA ($3C80): copy $3000-$37FF (2KB) -> _oscar_sprbuf.
; Skipped if _oscar_skip_sprdma != 0 (tick 1) or _oscar_live_nocopy != 0 (live play reads $3000 directly).
; Preserves all 6809 registers and CCR.
; ------------------------------------------------------------------
        ifnd    LIVE_GAME
_oscar_sprite_dma:
        move.w  sr,-(sp)
        tst.b   _oscar_skip_sprdma
        bne.s   .sd_done
        tst.b   _oscar_live_nocopy
        bne.s   .sd_done
        movem.l d2/a0-a1,-(sp)
        lea     $3000(a4),a0
        lea     _oscar_sprbuf,a1
        move.w  #512-1,d2
.cpy:   move.l  (a0)+,(a1)+
        dbra    d2,.cpy
        movem.l (sp)+,d2/a0-a1
.sd_done:
        move.w  (sp)+,ccr
        rts
        else
_oscar_sprite_dma:
        rts
        endc

; ------------------------------------------------------------------
; SOUND_LATCH ($3D80): store d2.b in _oscar_last_sound and push into
; 16-byte ring buffer _oscar_snd_q for Paula audio. Preserves all regs & CCR.
; ------------------------------------------------------------------
_oscar_push_sound:
        move.w  sr,-(sp)
        move.b  d2,_oscar_last_sound
        movem.l d6/a0,-(sp)
        moveq   #0,d6
        move.b  _oscar_snd_wr,d6
        lea     _oscar_snd_q,a0
        move.b  d2,(a0,d6.w)
        addq.b  #1,d6
        andi.b  #15,d6
        move.b  d6,_oscar_snd_wr
        movem.l (sp)+,d6/a0
        move.w  (sp)+,ccr
        rts

; ------------------------------------------------------------------
; BANK ($3D00): set active 16KB ed09 bank from d2.b (bits 0-1).
; If _oscar_stage_bank != 0, points directly to that 16KB stage bank.
; Otherwise indexes into _oscar_bank_table (64KB full ed09).
; ------------------------------------------------------------------
_oscar_set_bank:
        move.w  sr,-(sp)
        andi.w  #3,d2
        move.b  d2,_oscar_bank
        move.l  _oscar_stage_bank,a6
        cmpa.w  #0,a6
        bne.s   .sb_have
        lsl.w   #7,d2
        lsl.w   #7,d2
        and.l   #$FFFF,d2
        move.l  _oscar_bank_all,a6
        add.l   d2,a6
.sb_have:
        suba.w  #$4000,a6               ; so $4000(a6) = bank[0]
        move.w  (sp)+,ccr
        rts

; Helper: reload main's a5 (packed main ROM), a2 (page table - $400), a6 (ed09 bank)
_load_main_bases:
        lea     _oscar_main_rom,a5
        lea     _oscar_main_ptab,a2
        suba.w  #$400,a2                ; $8000 -> page*2 = $400 -> ptab[0]
        move.l  _oscar_stage_bank,a6
        cmpa.w  #0,a6
        bne.s   .lm_have
        moveq   #0,d2
        move.b  _oscar_bank,d2
        lsl.w   #7,d2
        lsl.w   #7,d2
        and.l   #$FFFF,d2
        move.l  _oscar_bank_all,a6
        add.l   d2,a6
.lm_have:
        suba.w  #$4000,a6
        rts

; Helper: load sub's a5 (packed sub ROM), a2 (page table - $200), a3/d5
_load_sub_bases:
        lea     _oscar_sub_rom,a5
        lea     _oscar_sub_ptab,a2
        suba.w  #$200,a2                ; $4000 -> page*2 = $200 -> ptab[0]
        lea     $0FFF(a4),a3            ; sub S stack
        move.w  #$0F7F,d5               ; sub U frame
        rts

; ------------------------------------------------------------------
; Sub CPU synchronous invocations from main CPU
; ------------------------------------------------------------------
_oscar_sub_both:
        move.w  sr,-(sp)
        movem.l d0-d7/a0-a3/a5-a6,-(sp)
        tst.w   _oscar_idle_sub_override
        bmi.s   .sb_no_ov
        move.b  _oscar_idle_sub_override+1,$1D(a4)
.sb_no_ov:
        bsr.s   _load_sub_bases
        jsr     _oscar_s_phase1
        lea     $0FFF(a4),a3
        move.w  #$0F7F,d5
        jsr     _oscar_s_phase2
        movem.l (sp)+,d0-d7/a0-a3/a5-a6
        move.w  (sp)+,ccr
        rts

_oscar_sub_phase1:
        move.w  sr,-(sp)
        movem.l d0-d7/a0-a3/a5-a6,-(sp)
        tst.w   _oscar_idle_sub_override
        bmi.s   .sp1_no_ov
        move.b  _oscar_idle_sub_override+1,$1D(a4)
.sp1_no_ov:
        bsr     _load_sub_bases
        jsr     _oscar_s_phase1
        movem.l (sp)+,d0-d7/a0-a3/a5-a6
        move.w  (sp)+,ccr
        rts

_oscar_sub_phase2:
        move.w  sr,-(sp)
        movem.l d0-d7/a0-a3/a5-a6,-(sp)
        bsr     _load_sub_bases
        jsr     _oscar_s_phase2
        movem.l (sp)+,d0-d7/a0-a3/a5-a6
        move.w  (sp)+,ccr
        rts

_oscar_sub_command:
        move.w  sr,-(sp)
        movem.l d0-d7/a0-a3/a5-a6,-(sp)
        bsr     _load_sub_bases
        move.b  $11(a4),d0              ; A = sub_cmd (expected by irq_command!)
        jsr     _oscar_s_irq_command
        movem.l (sp)+,d0-d7/a0-a3/a5-a6
        move.w  (sp)+,ccr
        rts

; ------------------------------------------------------------------
; Main IRQ invoked from sub CPU ($3E82: sound_latch or score_add!)
; ------------------------------------------------------------------
_oscar_main_irq:
        move.w  sr,-(sp)
        movem.l d0-d7/a0-a3/a5-a6,-(sp)
        bsr     _load_main_bases
        lea     $0EBF(a4),a3            ; scratch S inside main's stack area
        move.w  #$0E7F,d5
        jsr     _oscar_m_irq_handler
        movem.l (sp)+,d0-d7/a0-a3/a5-a6
        move.w  (sp)+,ccr
        rts

; ------------------------------------------------------------------
; Hook at vblank_wait ($EE28): syncs idle_count when _oscar_idle_override >= 0.
; ------------------------------------------------------------------
_oscar_vblank_hook:
        move.w  sr,-(sp)
        tst.w   _oscar_idle_override
        bmi.s   .vh_done
        move.b  _oscar_idle_override+1,$1D(a4)
.vh_done:
        move.w  (sp)+,ccr
        rts

; ------------------------------------------------------------------
; C-callable entry points (standard Amiga C ABI: preserve d2-d7/a2-a6)
; ------------------------------------------------------------------
_oscar_sub_boot:
        movem.l d2-d7/a2-a6,-(sp)
        lea     _oscar_ram,a4
        bsr     _load_sub_bases
        jsr     _oscar_s_boot_copy
        movem.l (sp)+,d2-d7/a2-a6
        rts

_oscar_apply_bank:
        movem.l d2-d7/a2-a6,-(sp)
        bsr     _load_main_bases
        movem.l (sp)+,d2-d7/a2-a6
        rts

; Run one gameplay tick: timer_tick + frame (main + sub in lockstep)
_oscar_run_frame:
        movem.l d2-d7/a2-a6,-(sp)
        lea     _oscar_ram,a4
        bsr     _load_main_bases
        lea     $0EFF(a4),a3
        move.w  #$0E7F,d5
        jsr     _oscar_m_timer_tick
        jsr     _oscar_m_frame
        movem.l (sp)+,d2-d7/a2-a6
        rts

; Initialize a 1-player Stage 1 game from scratch (sub boot + clear_all + game_init + stage_vars_init)
_oscar_init_1p:
        moveq   #-1,d0                  ; negative = 1P Stage 1 ($80 game_mode)
        ; fall through into shared boot/init

; Initialize an arcade attract-mode demo for stage_idx in d0.b (0, 2, 4, or 6 -> Stages 1, 3, 5, 7),
; or 1P Stage 1 when d0.b < 0.
_oscar_init_attract_stage:
        movem.l d2-d7/a2-a6,-(sp)
        move.w  d0,-(sp)
        lea     _oscar_ram,a4
        move.l  a4,a0
        move.w  #4096-1,d2
.clr:   clr.l   (a0)+
        dbra    d2,.clr
        bsr     _load_sub_bases
        jsr     _oscar_s_boot_copy
        clr.b   _oscar_bank
        bsr     _load_main_bases
        lea     $0EFF(a4),a3
        move.w  #$0E7F,d5
        jsr     _oscar_m_clear_all
        move.w  (sp),d0
        tst.b   d0
        bmi.s   .init_1p
        clr.b   $15(a4)                 ; game_mode = 0 (attract mode, bit 7 clear)
        clr.b   $0C(a4)                 ; credits = 0
        bra.s   .init_go
.init_1p:
        move.b  #$80,$15(a4)            ; game_mode = playing 1P
.init_go:
        jsr     _oscar_m_game_init
        move.w  (sp)+,d0
        tst.b   d0
        bmi.s   .init_vars
        move.b  d0,$7F(a4)              ; stage (0, 2, 4, 6)
        add.b   d0,d0
        move.b  d0,$80(a4)              ; area = stage * 2 (0, 4, 8, 12)
.init_vars:
        jsr     _oscar_m_stage_vars_init
        movem.l (sp)+,d2-d7/a2-a6
        rts

_oscar_stage_vars_init_c:
        movem.l d2-d7/a2-a6,-(sp)
        lea     _oscar_ram,a4
        bsr     _load_main_bases
        lea     $0EFF(a4),a3
        move.w  #$0E7F,d5
        jsr     _oscar_m_stage_vars_init
        movem.l (sp)+,d2-d7/a2-a6
        rts

; Advance to the next stage (after ram[$7F]=stage, ram[$80]=area updated),
; keeping score, lives, energy, weapons, and helpers (main sub_8785).
_oscar_stage_advance_c:
        movem.l d2-d7/a2-a6,-(sp)
        lea     _oscar_ram,a4
        bsr     _load_main_bases
        lea     $0EFF(a4),a3
        move.w  #$0E7F,d5
        jsr     _oscar_m_stage_advance
        movem.l (sp)+,d2-d7/a2-a6
        rts

        ifd     LIVE_GAME
        xdef    _audio_vbl_isr
        xdef    _audio_get_vbr
        xdef    _audio_vbl_count
        xref    _audio_update_vbl

; 50 Hz Level-3 VERTB interrupt handler: ticks Paula BGM/SFX with crystal-locked timing.
_audio_vbl_isr:
        movem.l d0-d1/a0-a1,-(sp)
        lea     $dff000,a0
        move.w  $01e(a0),d0             ; INTREQR (16-bit word read)
        and.w   #$0020,d0               ; INTF_VERTB?
        beq.s   .vbl_ret
        move.w  #$0020,$09c(a0)         ; clear VERTB in INTREQ
        move.w  #$0020,$09c(a0)         ; safe on fast CPUs
        addq.l  #1,_audio_vbl_count
        jsr     _audio_update_vbl
.vbl_ret:
        movem.l (sp)+,d0-d1/a0-a1
        rte

; -DPCPROF (play_main.c): the CIA-B timer's level 6 handler stores the interrupted
; program counter.
        xdef    _pcprof_isr
        xdef    _pcprof_ptr
        xdef    _pcprof_end
_pcprof_isr:
        move.l  a0,-(sp)
        tst.b   $bfdd00                 ; acknowledge the CIA
        move.l  _pcprof_ptr,a0
        cmp.l   _pcprof_end,a0
        beq.s   .full
        move.l  6(sp),(a0)+
        move.l  a0,_pcprof_ptr
.full:  move.w  #$2000,$dff09c
        move.w  #$2000,$dff09c
        move.l  (sp)+,a0
        rte
_pcprof_ptr: dc.l 0
_pcprof_end: dc.l 0

; Supervisor helper to read VBR on 68010+ CPUs (only called if AFF_68010 is set).
_audio_get_vbr:
        dc.w    $4e7a,$0801             ; movec vbr,d0
        rte
        endc

; ------------------------------------------------------------------
; Virtual RAM & I/O state
; ------------------------------------------------------------------
        section bss,bss
        cnop    0,4
        xdef    _oscar_ram
_oscar_ram:
        ds.b    16384                   ; $0000-$3FFF
        ifnd    LIVE_GAME
        xdef    _oscar_sprbuf
_oscar_sprbuf:
        ds.b    2048                    ; latched $3000-$37FF (verify harness only)
        endc

        section data,data
        cnop    0,4
        xdef    _oscar_in0
        xdef    _oscar_in1
        xdef    _oscar_in2
        xdef    _oscar_vblank
        xdef    _oscar_dsw0
        xdef    _oscar_dsw1
        xdef    _oscar_ctrl
        xdef    _oscar_scroll_x
        xdef    _oscar_scroll_y
        xdef    _oscar_last_sound
        xdef    _oscar_snd_q
        xdef    _oscar_snd_wr
        xdef    _oscar_bank
        xdef    _oscar_h
        xdef    _oscar_idle_override
        xdef    _oscar_idle_sub_override
        xdef    _oscar_skip_sprdma
        xdef    _oscar_live_nocopy
        xdef    _oscar_pal_dirty
        xdef    _oscar_hud_dirty
        xdef    _oscar_stage_bank
        xdef    _oscar_bank_all

_oscar_in0:               dc.b    $FF
_oscar_in1:               dc.b    $FF
_oscar_in2:               dc.b    $7F
_oscar_vblank:            dc.b    $00
_oscar_dsw0:              dc.b    $7F
_oscar_dsw1:              dc.b    $FF
_oscar_last_sound:        dc.b    $00
_oscar_snd_wr:            dc.b    $00
_oscar_snd_q:             dcb.b   16,0
_oscar_bank:              dc.b    $00
_oscar_h:                 dc.b    $00
_oscar_skip_sprdma:       dc.b    $00
_oscar_live_nocopy:       dc.b    $00
_oscar_pal_dirty:         dc.b    $01
_oscar_hud_dirty:         dc.b    $01
        cnop    0,2
_oscar_ctrl:              dc.b    0,0,0,0
_oscar_scroll_x:          dc.w    0
_oscar_scroll_y:          dc.w    0
_oscar_idle_override:     dc.w    -1
_oscar_idle_sub_override: dc.w    -1
_oscar_stage_bank:        dc.l    0
_oscar_bank_all:          dc.l    0
        ifd     LIVE_GAME
_audio_vbl_count:         dc.l    0
        endc
