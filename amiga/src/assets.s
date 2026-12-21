; Assets converted from the arcade ROMs by tools/convert_stage.py and tools/convert_sprites.py.
        xdef    _stage_bank
        xdef    _stage_map
        xdef    _stage_pal

        xdef    _bobs_bank
        xdef    _stage_front
        xdef    _front_tab
        xdef    _front_bank
        xdef    _bobs_tab
        xdef    _replay_data
        xdef    _hud_font
        xdef    _hud_replay

        section tiles,data_c
_stage_bank:
        incbin  "build/stage.bank"

        section level,data
_stage_map:
        incbin  "build/stage.map"
_stage_pal:
        incbin  "build/stage.pal"
_stage_front:
        incbin  "build/stage.front"
_front_tab:
        incbin  "build/front.tab"
_bobs_tab:
        incbin  "build/bobs.tab"
_replay_data:
        incbin  "build/replay.bin"
_hud_font:
        incbin  "build/hud.font"
_hud_replay:
        incbin  "build/hudplay.bin"

        section bobs,data_c
_bobs_bank:
        incbin  "build/bobs.bank"

        section front,data_c
_front_bank:
        incbin  "build/front.bank"
