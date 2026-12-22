"""Shared exhaustive enemy/boss/shot sprite specification for Oscar Amiga.

Single source of truth imported by both build_stage_sprites.py and
verify_live_sprites.py so the builder and verifier can never drift out of sync.
Covers 100% of active enemy types across all 8 stages (41/41 types; 0x12, 0x16,
and 0x22 are unused in the arcade ROM).
"""

BOSS_TYPES = {
    0: {0x20},
    1: {0x21},
    2: {0x24},
    3: {0x23},
    4: {0x21},
    5: {0x0E},
    6: {0x25},
    7: {0x0F},
}

# Dynamically spawned child enemies (verified by scanning all writes to 0,Y/1,Y in sub ROM $6300..$C8E0)
SUB_SPAWNS = {
    0x0E: {0x1F, 0x29},
    0x0F: {0x13},
    0x15: {0x14},
    0x17: {0x10},
    0x21: {0x0A},
    0x25: {0x29},
}

# Enemy types whose draw routine indexes solely by (21,Y) in 0..n-1 (+ facing bit 4 in 0,Y)
ENEMY_FRAMES = {
    0x00: 5, 0x01: 5, 0x02: 6, 0x03: 3, 0x04: 9, 0x05: 10, 0x06: 5,
    0x07: 6, 0x08: 9, 0x09: 5, 0x0B: 6, 0x0C: 6, 0x0D: 5, 0x0E: 5,
    0x10: 8, 0x14: 5, 0x21: 5, 0x25: 17,
}

# All 41 active enemy types across Stages 1-8 (must cover 100% of get_stage_types())
CUSTOM_TYPES = {
    0x0A, 0x0F, 0x11, 0x13, 0x15, 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1D,
    0x1E, 0x1F, 0x20, 0x23, 0x24, 0x26, 0x27, 0x28, 0x29, 0x2A, 0x2B,
}
ALL_SWEPT_TYPES = set(ENEMY_FRAMES.keys()) | CUSTOM_TYPES

# Enemy shot types spawned by each enemy type (verified against sub-CPU ROM)
ENEMY_SHOTS = {
    0x01: (0,), 0x02: (0,), 0x03: (8,), 0x04: (0x0B,), 0x05: (2,),
    0x06: (1,), 0x07: (8,), 0x09: (1,), 0x0B: (7,), 0x0C: (0, 1),
    0x0D: (1,), 0x0E: (1,), 0x0F: (0,), 0x10: (0,), 0x11: (3,),
    0x18: (0,), 0x19: (5, 2), 0x1A: (6, 2), 0x1B: (6, 2), 0x1F: (2,),
    0x20: (0, 2), 0x21: (1,), 0x23: (0, 8), 0x24: (4, 0x0A),
    0x25: (0,), 0x26: (2, 0x0A), 0x28: (0,), 0x29: (0,), 0x2B: (0,),
}


def get_stage_types(smem, sub_syms, stage):
    """Return the complete set of enemy types reachable on @p stage (0..7)."""
    stage_types = set()
    fls_by_ty = {}
    strips = smem.w(sub_syms['spawn_lists'] + 2 * stage)
    for strip in range(8):
        p = smem.w(strips + 2 * strip)
        if 0x4000 <= p and not smem.b(p) & 0x80:
            for k in range(smem.b(p)):
                fl, ty = smem.b(p + 3 + 4 * k), smem.b(p + 4 + 4 * k)
                stage_types.add(ty & 0x7F)
                fls_by_ty.setdefault(ty & 0x7F, set()).add(fl)
    # spawn_timed enemy types (sub $D91F: 8 strip pairs of (enemy_type, timing_idx))
    timed_tbl = smem.w(0xD91F + 2 * stage)
    for i in range(8):
        b0 = smem.b(timed_tbl + 2 * i)
        if b0 < 0x80 and b0 < 44:
            stage_types.add(b0)
    stage_types |= BOSS_TYPES.get(stage, set())
    # Transitive closure of dynamic sub-spawns
    changed = True
    while changed:
        changed = False
        for sp_ty, children in SUB_SPAWNS.items():
            if sp_ty in stage_types and not children.issubset(stage_types):
                stage_types |= children
                changed = True
    return stage_types, fls_by_ty


def _init_slot(m, b, ty, dir_b=0x00, y=0x0080, x=0x0080):
    for j in range(30):
        m.ram[b + j] = 0
    m.ram[b] = 0x80 | dir_b
    m.ram[b + 1] = ty
    m.ram[b + 6], m.ram[b + 7] = 0x01, 0x00
    m.ram[b + 9], m.ram[b + 10] = (y >> 8) & 255, y & 255
    m.ram[b + 11], m.ram[b + 12] = (x >> 8) & 255, x & 255


def iter_enemy_states(m, ty, stage, b=0x02D6, compact_verify=False):
    """Yield (label, dir_b) after configuring m.ram for every valid draw state of @p ty.

    Raises KeyError if @p ty is not in ALL_SWEPT_TYPES (enforces 100% coverage).
    """
    if ty in ENEMY_FRAMES:
        for dir_b in (0x00, 0x10):
            for fr in range(ENEMY_FRAMES[ty]):
                _init_slot(m, b, ty, dir_b)
                m.ram[b + 21] = fr
                if ty == 0x08 and fr in (6, 8):
                    mc = 0x05A5
                    for j in range(15):
                        m.ram[mc + j] = 0
                    m.ram[mc] = 0x80
                    mx = 0x00C0 if dir_b == 0x00 else 0x0140
                    m.ram[mc + 4], m.ram[mc + 5] = (mx >> 8) & 255, mx & 255
                    m.ram[mc + 7], m.ram[mc + 8] = 0x00, 0x80
                    m.ram[mc + 9], m.ram[mc + 10] = 0x00, 0x80
                    m.ram[b + 26], m.ram[b + 27] = (mc >> 8) & 255, mc & 255
                if ty == 0x21 and fr == 1:
                    for blink in range(0, 64, 8):
                        m.ram[b + 25] = blink
                        yield f'enemy_{ty:02X} fr={fr} bl={blink} dir={dir_b:02X}', dir_b
                else:
                    yield f'enemy_{ty:02X} fr={fr} dir={dir_b:02X}', dir_b
        return

    if ty in (0x0A, 0x13):
        for fr in (0, 1):
            _init_slot(m, b, ty)
            m.ram[b + 21] = fr
            yield f'enemy_{ty:02X} fr={fr}', 0x00
    elif ty == 0x0F:
        # Stage 8 final boss: 24,Y in 0..4 (torso/core frames $0354..$0372), faces left & right
        for dir_b in (0x00, 0x10):
            for b24 in range(5):
                _init_slot(m, b, ty, dir_b)
                m.ram[b + 24] = b24
                yield f'boss_0F b24={b24} dir={dir_b:02X}', dir_b
    elif ty in (0x11, 0x1C):
        for dir_b in (0x00, 0x10):
            _init_slot(m, b, ty, dir_b)
            yield f'enemy_{ty:02X} dir={dir_b:02X}', dir_b
    elif ty in (0x15, 0x1E):
        for ph in (0, 4):
            _init_slot(m, b, ty)
            m.ram[0x1C] = ph
            yield f'enemy_{ty:02X} ph={ph}', 0x00
    elif ty == 0x17:
        _init_slot(m, b, ty)
        m.ram[0x7F] = stage
        yield f'enemy_17 st={stage}', 0x00
    elif ty in (0x18, 0x19, 0x1A, 0x1B):
        for orient in range(4):
            _init_slot(m, b, ty)
            if ty in (0x1A, 0x1B):
                m.ram[b + 3], m.ram[b + 4] = 0x00, 0x40
            if ty == 0x1B:
                m.ram[b + 13], m.ram[b + 14] = 0x00, 0x80  # extended stem ($0238)
            m.ram[b + 27] = orient
            yield f'turret_{ty:02X} orient={orient}', 0x00
    elif ty == 0x1D:
        _init_slot(m, b, ty)
        yield 'enemy_1D', 0x00
    elif ty == 0x1F:
        for b25 in (0, 1, 2, 3, 4, 0x80, 0x81, 0x82, 0x83, 0x84):
            for b24 in (0, 8):
                _init_slot(m, b, ty)
                m.ram[b + 24] = b24
                m.ram[b + 25] = b25
                yield f'enemy_1F b25={b25:02X} b24={b24}', 0x00
    elif ty == 0x20:
        for ph in (0, 4, 8, 12):
            _init_slot(m, b, ty)
            m.ram[0x1C] = ph
            yield f'boss_20 ph={ph}', 0x00
    elif ty == 0x23:
        # Stage 4 3-segment boss: 24,Y in (0, 1, 2), 21,Y in (0..3 for b24<2; 0..4 for b24==2), L/R
        for dir_b in (0x00, 0x10):
            for b24 in (0, 1, 2):
                for b21 in range(5 if b24 == 2 else 4):
                    _init_slot(m, b, ty, dir_b)
                    m.ram[b + 21] = b21
                    m.ram[b + 24] = b24
                    yield f'boss_23 b24={b24} b21={b21} dir={dir_b:02X}', dir_b
    elif ty == 0x24:
        # Dragon boss (Stages 3 & 8): L/R, 6 wing phases, 3 body/leg poses (21,Y), 4 neck poses (26,Y)
        if compact_verify:
            combos = [(w, b21, b26) for b21 in range(3)
                      for w, b26 in ((0, 0), (4, 1), (8, 2), (12, 3), (16, 0), (20, 1))]
        else:
            combos = [(w, b21, b26) for w in range(0, 24, 4) for b21 in range(3) for b26 in range(4)]
        for dir_b in (0x00, 0x10):
            for w, b21, b26 in combos:
                _init_slot(m, b, ty, dir_b)
                m.ram[0x1C] = w
                m.ram[b + 21] = b21
                m.ram[b + 26] = b26
                yield f'dragon_24 b21={b21} w={w} b26={b26} dir={dir_b:02X}', dir_b
    elif ty in (0x26, 0x28):
        for b26 in (0, 1):
            _init_slot(m, b, ty)
            m.ram[b + 26] = b26
            yield f'enemy_{ty:02X} b26={b26}', 0x00
    elif ty == 0x27:
        for b24 in (0, 8, 16, 24):
            _init_slot(m, b, ty)
            m.ram[b + 24] = b24
            yield f'enemy_27 b24={b24}', 0x00
    elif ty == 0x29:
        for phase in range(8):
            _init_slot(m, b, ty)
            m.ram[b + 25] = phase * 2
            yield f'enemy_29 ph={phase}', 0x00
    elif ty == 0x2A:
        for b23, b13 in ((0, 0), (1, 0), (1, 0x80)):
            for b24 in (0, 4):
                _init_slot(m, b, ty)
                m.ram[b + 13] = b13
                m.ram[b + 23] = b23
                m.ram[b + 24] = b24
                yield f'enemy_2A b23={b23} b13={b13:02X} b24={b24}', 0x00
    elif ty == 0x2B:
        for b24 in (0, 4):
            _init_slot(m, b, ty)
            m.ram[b + 24] = b24
            yield f'enemy_2B b24={b24}', 0x00
    else:
        raise KeyError(f'Enemy type 0x{ty:02X} missing from enemy_spec.py!')
