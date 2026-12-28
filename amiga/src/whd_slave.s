; Psycho-Nics Oscar -- Native WHDLoad v17 Slave (no Kickstart ROM required).
;
; Single-hunk, 100% PC-relative slave that boots data/oscar-whd directly on
; bare Amiga hardware under WHDLoad:
;   - 1 MB Chip RAM (BaseMem $000000-$0FFFFF, zeroed)
;   - Optional 512 KB Fast RAM (ExpMem); falls back cleanly to 1 MB Chip-only
;   - PRELOAD support via resload_LoadFile / resload_LoadFileOffset
;   - Splash options: Invincibility (Custom1) and Start Stage (Custom2)
;   - Clean QuitKey (ws_keyexit, default F10) and Esc/LMB exit to Workbench
;
; Assemble with:
;   vasmm68k_mot -quiet -nosym -Fhunkexe -o build/PsychoNicsOscar.slave src/whd_slave.s

; WHDLoad ABI constants (public binary interface)
WHDLF_NoError           equ     $0002
WHDLF_NoKbd             equ     $0040
WHDLF_ClearMem          equ     $1000

TDREASON_OK             equ     -1
TDREASON_MUSTPAL        equ     14

PAL_MONITOR_ID          equ     $00021000

TAG_DONE                equ     0
WHDLTAG_MONITOR_GET     equ     $88000002
WHDLTAG_CUSTOM1_GET     equ     $88000007
WHDLTAG_CUSTOM2_GET     equ     $88000008
WHDLTAG_CHIPPTR         equ     $88100000
WHDLTAG_ALIGN           equ     $88100002

WCPUF_Base_WT           equ     $0002
WCPUF_Exp_CB            equ     $000C
WCPUF_IC                equ     $0100
WCPUF_Mask              equ     $030F   ; Base | Exp | IC | DC

resload_Abort           equ     $04
resload_LoadFile        equ     $08
resload_Control         equ     $34
resload_Relocate        equ     $50
resload_SetCPU          equ     $60

BASE_MEM_SIZE           equ     $00100000       ; 1 MB Chip RAM
EXP_MEM_SIZE            equ     $00080000       ; 512 KB optional Fast RAM
CHIP_BASE               equ     $00002000       ; keep vectors ($0-$3FF) & CEND ($1000)
CHIP_END                equ     $000FC000       ; leave 16 KB stack at top of BaseMem

        section code,code

_base:
        moveq   #-1,d0                          ; ws_Security
        rts
        dc.b    "WHDLOADS"                      ; ws_ID
        dc.w    17                              ; ws_Version
        dc.w    WHDLF_NoError|WHDLF_ClearMem|WHDLF_NoKbd ; ws_Flags
        dc.l    BASE_MEM_SIZE                   ; ws_BaseMemSize
        dc.l    0                               ; ws_ExecInstall
        dc.w    _start-_base                    ; ws_GameLoader
        dc.w    _data-_base                     ; ws_CurrentDir
        dc.w    0                               ; ws_DontCache
_keydebug:
        dc.b    0                               ; ws_keydebug
_keyexit:
        dc.b    $59                             ; ws_keyexit (F10)
_expmem:
        dc.l    -EXP_MEM_SIZE                   ; ws_ExpMem (negative = optional)
        dc.w    _name-_base                     ; ws_name
        dc.w    _copy-_base                     ; ws_copy
        dc.w    _info-_base                     ; ws_info
        dc.w    0                               ; ws_kickname
        dc.l    0                               ; ws_kicksize
        dc.w    0                               ; ws_kickcrc
        dc.w    _config-_base                   ; ws_config

_data:
        dc.b    "data",0
_name:
        dc.b    "Psycho-Nics Oscar",0
_copy:
        dc.b    "1987 Data East / 2026 Amiga OCS Port",0
_info:
        dc.b    "Native 68000 OCS Port (All 8 Stages)",10
        dc.b    "4-Channel Paula SFX + BGM",0
_config:
        dc.b    "C1:B:Invincibility;"
        dc.b    "C2:L:Start Stage:Title Screen,"
        dc.b    "Stage 1,Stage 2,Stage 3,Stage 4,"
        dc.b    "Stage 5,Stage 6,Stage 7,Stage 8",0
_exe_name:
        dc.b    "oscar-whd",0
        cnop    0,2

_start:
        lea     _resload(pc),a1
        move.l  a0,(a1)
        move.l  a0,a2                           ; a2 = resload base

        ; Query monitor mode + Custom1 (Invincibility) + Custom2 (Start Stage)
        clr.l   -(sp)                           ; +24: TAG_DONE
        clr.l   -(sp)                           ; +20: custom2
        pea     WHDLTAG_CUSTOM2_GET             ; +16
        clr.l   -(sp)                           ; +12: custom1
        pea     WHDLTAG_CUSTOM1_GET             ; +8
        clr.l   -(sp)                           ; +4:  monitor_id
        pea     WHDLTAG_MONITOR_GET             ; +0
        move.l  sp,a0
        jsr     resload_Control(a2)
        move.l  4(sp),d0                        ; monitor_id
        move.l  12(sp),d6                       ; custom1
        move.l  20(sp),d7                       ; custom2
        lea     28(sp),sp

        ; 256-line PAL display requires 50 Hz PAL timing (wait_line(300))
        cmp.l   #PAL_MONITOR_ID,d0
        beq.s   .pal_ok
        pea     TDREASON_MUSTPAL
        jmp     resload_Abort(a2)
.pal_ok:

        ; Enable instruction cache (safe: no self-modifying code), keep DC off
        ; on BaseMem so Blitter writes remain coherent on 68030 without MMU.
        move.l  #WCPUF_Base_WT|WCPUF_Exp_CB|WCPUF_IC,d0
        move.l  #WCPUF_Mask,d1
        jsr     resload_SetCPU(a2)

        ; Load and relocate data/oscar-whd into ExpMem (if present) or BaseMem.
        move.l  _expmem(pc),d4                  ; d4 = ExpMem base (0 if unavailable)
        beq.s   .load_chip_only

        ; --- Fast RAM path: code/data/bss in ExpMem, CHIP hunks at CHIP_BASE ---
        lea     _exe_name(pc),a0
        move.l  d4,a1
        jsr     resload_LoadFile(a2)

        clr.l   -(sp)                           ; +16: TAG_DONE
        pea     CHIP_BASE                       ; +12: CHIPPTR (replaced by chip size)
        pea     WHDLTAG_CHIPPTR                 ; +8
        pea     8                               ; +4:  8-byte hunk alignment
        pea     WHDLTAG_ALIGN                   ; +0
        move.l  sp,a1
        move.l  d4,a0
        jsr     resload_Relocate(a2)
        move.l  12(sp),d5                       ; d5 = relocated chip hunk bytes
        lea     20(sp),sp

        ; fast_start = align8(expmem + d0), fast_end = expmem + EXP_MEM_SIZE
        add.l   d4,d0
        addq.l  #7,d0
        and.l   #$FFFFFFF8,d0
        move.l  d0,d2                           ; d2 = fast_start
        move.l  d4,d3
        add.l   #EXP_MEM_SIZE,d3                ; d3 = fast_end

        ; chip_start = align8(CHIP_BASE + chip_used)
        move.l  #CHIP_BASE,d0
        add.l   d5,d0
        addq.l  #7,d0
        and.l   #$FFFFFFF8,d0                          ; d0 = chip_start
        move.l  d4,a3                           ; a3 = entry point (expmem)
        bra.s   .launch

.load_chip_only:
        ; --- 1 MB Chip-only fallback: all hunks relocated in-place at CHIP_BASE ---
        lea     _exe_name(pc),a0
        lea     CHIP_BASE,a1
        jsr     resload_LoadFile(a2)

        clr.l   -(sp)                           ; +8: TAG_DONE
        pea     8                               ; +4: 8-byte hunk alignment
        pea     WHDLTAG_ALIGN                   ; +0
        move.l  sp,a1
        lea     CHIP_BASE,a0
        jsr     resload_Relocate(a2)
        lea     12(sp),sp

        add.l   #CHIP_BASE,d0
        addq.l  #7,d0
        and.l   #$FFFFFFF8,d0                          ; d0 = chip_start
        moveq   #0,d2                           ; fast_start = 0
        moveq   #0,d3                           ; fast_end = 0
        lea     CHIP_BASE,a3                    ; a3 = entry point

.launch:
        ; Populate struct WhdEnv and enter oscar-whd (a0 = &WhdEnv)
        lea     _env(pc),a0
        move.l  a2,(a0)                         ; resload
        move.l  d0,4(a0)                        ; chip_start
        move.l  #CHIP_END,8(a0)                 ; chip_end
        move.l  d2,12(a0)                       ; fast_start
        move.l  d3,16(a0)                       ; fast_end
        move.l  d6,20(a0)                       ; custom1
        move.l  d7,24(a0)                       ; custom2
        moveq   #0,d1
        move.b  _keyexit(pc),d1
        lsl.l   #8,d1
        swap    d1                              ; byte 28 = quit_key, 29..31 = 0
        move.l  d1,28(a0)

        jsr     (a3)

        ; Clean exit back to Workbench
        pea     TDREASON_OK
        move.l  _resload(pc),a2
        jmp     resload_Abort(a2)

        cnop    0,4
_resload:
        dc.l    0
_env:
        ds.l    8                               ; struct WhdEnv (32 bytes)
