; Stage assets converted from the arcade ROMs by tools/convert_stage.py.
        xdef    _stage_bank
        xdef    _stage_map
        xdef    _stage_pal

        xdef    _bobs_bank
        xdef    _bobs_tab
        xdef    _replay_data

        section tiles,data_c
_stage_bank:
        incbin  "build/stage.bank"

        section level,data
_stage_map:
        incbin  "build/stage.map"
_stage_pal:
        incbin  "build/stage.pal"
_bobs_tab:
        incbin  "build/bobs.tab"
_replay_data:
        incbin  "build/replay.bin"

        section bobs,data_c
_bobs_bank:
        incbin  "build/bobs.bank"
