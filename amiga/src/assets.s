; The HUD's font, converted from the arcade ROMs by tools/convert_sprites.py. It
; is the same for every stage; everything else is in the stages' pack files.
        xdef    _hud_font
        xdef    _copper_list_mem
        xdef    _copper_sky_mem

        section font,data
_hud_font:
        incbin  "build/hud.font"

; Copper lists must reside in Chip RAM (HUNKB_CHIP) on machines with Fast RAM.
; Placed in an explicit bss_c hunk here because GCC's __chip emits .bsschip,
; which vlink does not tag as MEMF_CHIP.
        section copper,bss_c
        cnop    0,4
_copper_list_mem:
        ds.w    316
_copper_sky_mem:
        ds.w    12
