; The HUD's font, converted from the arcade ROMs by tools/convert_sprites.py. It
; is the same for every stage; everything else is in the stages' pack files.
        xdef    _hud_font

        section font,data
_hud_font:
        incbin  "build/hud.font"
