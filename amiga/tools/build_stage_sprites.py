#!/usr/bin/env python3
"""Build a complete live-playable Amiga sprite bank + lookup table for an Oscar stage.

usage: build_stage_sprites.py <romdir> <stagepal.pkl> <state> <stage> <outdir>

Unlike convert_sprites.py (which only captures one recorded replay), this script
exhaustively exercises the stage's player states (all weapons, helpers, shield,
jumping, crouching, firing, dying), pickups, sparks, enemy shots, and all enemy
types placed or spawned on that stage, plus mirrors flipx variants so live
gameplay never hits a missing sprite.

Reads:  <outdir>/stage.pal, <outdir>/stage.json
Writes:
  <outdir>/bobs.bank   Chip RAM: unique trimmed 16x16 bobs (image + mask, interleaved planes)
  <outdir>/bobs.tab    per bob: uint16 w_words, uint16 h_px, uint32 offset
  <outdir>/spr.lut     live MXC06 lookup table:
                         uint16 code_ofs[2048]  (byte offset into entries[], 0xFFFF if not in the pack, 0xFFFE if the tile is blank)
                         entries[]: { uint8 key (bit7=last, bits5..2=col, bit1=fy, bit0=fx),
                                      uint8 tx_ty ((tx<<4)|ty),
                                      uint16 bob_id }
  <outdir>/spr.json    summary counts
  Also updates ../hud.font, ../hudfont.h, ../hudfont.inc via hudconv.
"""
import sys, os, struct, json, pickle
from collections import Counter
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
from oscar_emu import Oscar, W_RGB
import annotate as A, dis6809 as D
sys.path.insert(0, HERE)
from hudconv import HudRecorder
from enemy_spec import ENEMY_SHOTS, get_stage_types, iter_enemy_states
import numpy as np

def collect_sprbuf(m, cells_set, tall_set, wide_set, codes_by_col, counts=None):
    spr = np.frombuffer(m.sprbuf, '>u2')
    lim = int(m.ram[0x40]) << 2
    if lim == 0 or lim > 0x400: lim = 0x400
    offs = 0
    while offs < lim:
        d0 = int(spr[offs]); d2 = int(spr[offs + 2])
        if not d0 & 0x8000:
            offs += 4; continue
        col = d2 >> 12
        fx, fy = (1 if d0 & 0x2000 else 0), (1 if d0 & 0x4000 else 0)
        h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
        # Detect consecutive w=1, h=2 horizontal pairs in EITHER order:
        #   dx_raw == 16  -> entry 0 right (c0), entry 1 left (c1)
        #   dx_raw == 496 -> entry 0 left (c1), entry 1 right (c0)
        if w == 1 and h == 2 and offs + 4 < lim:
            d0b = int(spr[offs + 4])
            if d0b == d0:
                d2b = int(spr[offs + 6])
                dx_raw = ((d2b & 0x1FF) - (d2 & 0x1FF)) & 0x1FF
                if (d2b >> 12) == col and dx_raw in (16, 496):
                    if dx_raw == 16:
                        c0 = (int(spr[offs + 1]) & 0x7FE) % 2048
                        c1 = (int(spr[offs + 5]) & 0x7FE) % 2048
                    else:
                        c1 = (int(spr[offs + 1]) & 0x7FE) % 2048
                        c0 = (int(spr[offs + 5]) & 0x7FE) % 2048
                    if (m.sprites[c0].any() or m.sprites[(c0 + 1) % 2048].any() or
                            m.sprites[c1].any() or m.sprites[(c1 + 1) % 2048].any()):
                        item = (c0, c1, col, fx, fy)
                        wide_set.add(item)
                        if counts is not None: counts[('w', item)] += 1
                        codes_by_col.add((c0, col))
                        codes_by_col.add((c1, col))
                    offs += 8
                    continue
        for x in range(w):
            if offs < 0x400:
                code = int(spr[offs + 1]) & 0x1FFF
                if h == 2:
                    cd0 = (code & ~1) % 2048
                    cd1 = (cd0 + 1) % 2048
                    if m.sprites[cd0].any() or m.sprites[cd1].any():
                        item = (cd0, col, fx, fy)
                        tall_set.add(item)
                        if counts is not None: counts[('t', item)] += 1
                        codes_by_col.add((cd0, col))
                else:
                    code &= ~(h - 1)
                    incy = -1 if fy else 1
                    if not fy: code += h - 1
                    for y in range(h):
                        cd = (code - y * incy) % 2048
                        if m.sprites[cd].any():
                            item = (cd, col, fx, fy)
                            cells_set.add(item)
                            if counts is not None: counts[('c', item)] += 1
                            codes_by_col.add((cd, col))
            offs += 4

def call_main_draw(m, addr, y_ptr):
    """Run an arcade main-CPU sprite draw routine directly into m.sprbuf."""
    cpu = m.main
    m.ram[0x3000:0x3800] = bytes(0x800)
    m.ram[0x41] = 0
    cpu.x = 0x3000
    cpu.y = y_ptr
    cpu.u = 0x0E00
    cpu.s = 0x0E80
    cpu.dp = 0x00
    cpu.cc = 0x50  # mask IRQ & FIRQ
    m.ram[0x0E03] = (y_ptr >> 8) & 255
    m.ram[0x0E04] = y_ptr & 255
    sentinel = 0x0000
    cpu.pushs16(sentinel)
    cpu.pc = addr
    for _ in range(2000):
        if cpu.pc == sentinel:
            break
        op = cpu.rd(cpu.pc)
        cpu.pc = (cpu.pc + 1) & 0xFFFF
        cpu.ops[op]()
    m.sprbuf = bytes(m.ram[0x3000:0x3800])
    m.ram[0x40] = m.ram[0x41]

def main():
    romdir, palpkl, statef, stage, outdir = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
    shared = os.path.join(outdir, '..')
    st_json = json.load(open(os.path.join(outdir, 'stage.json')))
    BPP = st_json['bpp']
    NCOL = 1 << BPP
    amiga = struct.unpack('>32H', open(os.path.join(outdir, 'stage.pal'), 'rb').read())
    amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:NCOL]], np.float32)
    wts = np.array([0.30, 0.59, 0.11], np.float32)
    dac = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)

    # Load stage arcade sprite palette (entries 0..255) from stagepal.pkl
    sp_res = pickle.load(open(palpkl, 'rb'))
    pal_raw = np.frombuffer(sp_res[stage]['pal'], '>u2').astype(np.int32) & 0xFFF
    near_cache = {}
    def nearest(c12):
        if c12 not in near_cache:
            rgb = np.array([dac(c12 & 15), dac((c12 >> 4) & 15), dac((c12 >> 8) & 15)], np.float32)
            near_cache[c12] = int((((amiga_rgb[1:] - rgb) ** 2) * wts).sum(axis=1).argmin()) + 1
        return near_cache[c12]

    m = Oscar(romdir)
    # Write HUD font & headers if missing so standalone stage sprite builds work
    if not os.path.exists(os.path.join(shared, 'hud.font')):
        hud = HudRecorder(m, dac)
        font = bytearray()
        for t in hud.chars:
            for y in range(8):
                for p in range(3):
                    font.append(sum(((int(t[y, x]) >> p) & 1) << (7 - x) for x in range(8)))
            for y in range(8):
                font.append(sum((1 if t[y, x] else 0) << (7 - x) for x in range(8)))
        open(os.path.join(shared, 'hud.font'), 'wb').write(font)
        open(os.path.join(shared, 'hudfont.h'), 'w').write('#define HUD_CHARS %d\n' % hud.nchars)
        open(os.path.join(shared, 'hudfont.inc'), 'w').write('HUD_CHARS equ %d\n' % hud.nchars)
    blob = sp_res[stage]['state'] if statef in ('pkl', '-') else open(statef, 'rb').read()
    # Use play0.state (true 1P playable start, ram[0x15]=0x80) for Stage 1 start and for weapon/PCU cataloguing!
    play0_path = os.path.join(HERE, '..', '..', 'out', 'frames', 'play0.state')
    play0_blob = open(play0_path, 'rb').read() if os.path.exists(play0_path) else blob
    start_blob = play0_blob if stage == 0 else blob

    cells = set()         # (code, col, fx, fy) for h != 2 (16x16)
    tall_cells = set()    # (even_code, col, fx, fy) for unpaired h == 2 (16x32)
    wide_cells = set()    # (c0_right, c1_left, col, fx, fy) for paired h == 2 (32x32)
    codes_by_col = set()  # (code, col)
    counts = Counter()    # ('c'|'t'|'w', item) -> observation count (keeps true colour over 1-frame hit flashes)
    boss_dir10_c, boss_dir10_t, boss_dir10_w = set(), set(), set()

    # 1. Full autopilot playthrough of the stage + authentic weapon-bar activation of ALL 5 slots:
    #    Slot 1: JUMP (x3), Slot 2: GRENADE (x2), Slot 3: MISSILE (x2),
    #    Slot 4: PCU Types 0, 1, 2 (x3 helpers each + helper shots + helper death/explosions),
    #    Slot 5: MAIN POWER UP, SUPER RIFLE, ARMOR GET (ram[0x9B]=1), plus pure crouch left & right!
    def pick_slot(slot, pcu_t=0, opt=None):
        if opt is not None: m.ram[0x9B] = opt
        m.ram[0x91] = slot
        m.ram[0x69] = pcu_t
        for f in range(4):
            m.in0 = 0xFF ^ (0x40 if f < 2 else 0)
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)

    for pat in range(4):
        m.restore(start_blob if pat == 0 else play0_blob); m.dsw1 = 0xBF
        if pat >= 1:
            m.ram[0x15] = 0x80  # ensure playing 1P mode so weapon bar Select works on every stage
            if stage > 0:
                # Keep pat 1..3 purely player/weapons/PCU on Stages 2-8 (don't pull Stage 1 enemies into Chip RAM!)
                for k in range(16): m.ram[0x02D6 + 30 * k] = 0
                m.ram[0x6A] = 0xFF
        if pat == 1:
            pick_slot(5, opt=0)        # MAIN POWER UP (weapon_kind=1)
            pick_slot(2); pick_slot(2) # dual GRENADE
            pick_slot(4, 0); pick_slot(4, 0); pick_slot(4, 0) # 3x PCU Type 0
        elif pat == 2:
            pick_slot(5, opt=0); pick_slot(5, opt=0) # SUPER RIFLE (weapon_kind=2)
            pick_slot(3); pick_slot(3) # dual MISSILE
            pick_slot(4, 1); pick_slot(4, 1); pick_slot(4, 1) # 3x PCU Type 1
        elif pat == 3:
            pick_slot(5, opt=1)        # ARMOR GET (shield)
            pick_slot(1); pick_slot(1); pick_slot(1) # JUMP x3
            pick_slot(4, 2); pick_slot(4, 2); pick_slot(4, 2) # 3x PCU Type 2
        nfr = 1800 if pat == 0 else 420
        for i in range(nfr):
            if pat >= 1:
                if stage > 0:
                    for k in range(16): m.ram[0x02D6 + 30 * k] = 0
                # Alternate facing right & left, include pure crouch (no jump/walk!) and firing/jumping
                phase = i % 105
                if phase < 30:
                    bits = 0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if phase < 10 else 0)
                elif phase < 45:
                    bits = 0x02 | (0x10 if i % 6 < 3 else 0)  # pure crouch facing right + fire
                elif phase < 75:
                    bits = 0x04 | (0x10 if i % 6 < 3 else 0) | (0x20 if 45 <= phase < 55 else 0)
                elif phase < 90:
                    bits = 0x02 | (0x10 if i % 6 < 3 else 0)  # pure crouch facing left + fire
                else:
                    bits = 0x08 | (0x10 if i % 6 < 3 else 0)
            elif stage >= 5:
                bits = (0x04 if (i // 80) % 2 else 0x08) | 0x01 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 40 < 12 else 0)
            else:
                bits = 0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0)
            m.in0 = 0xFF ^ bits
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)
        if pat == 3:
            # Capture PCU helper dying/spawning animation (B385: 0x5E..0x63) & vertical missile (0x3F UP/DOWN)
            for cd in range(0x5E, 0x64):
                if m.sprites[cd].any():
                    cells.add((cd, 0, 0, 0)); counts[('c', (cd, 0, 0, 0))] += 10
                    codes_by_col.add((cd, 0))
            if m.sprites[0x3F].any():
                # 0x3F = vertical ground-crawling missile: dir=3 -> fy=0 (UP), dir=4 -> fy=1 (DOWN)
                for fy_m in (0, 1):
                    cells.add((0x3F, 0, 0, fy_m)); counts[('c', (0x3F, 0, 0, fy_m))] += 10
                codes_by_col.add((0x3F, 0))
            m.ram[0x9F] |= 0x40
            m.ram[0x162] |= 0x40
            for i in range(40):
                if stage > 0:
                    for k in range(16): m.ram[0x02D6 + 30 * k] = 0
                m.in0 = 0xFF ^ (0x10 if i % 6 < 3 else 0)
                m.run_frame()
                collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)

    # 2. Spawn every enemy type that appears on this stage (spawn_lists + spawn_timed + boss special) + pickups + death anims!
    spaces = A.load_syms(os.path.join(HERE, '..', '..', 'disasm', 'oscar.sym'))
    sub_syms = {s.name: a for a, s in spaces['sub'].items()}
    main_syms = {s.name: a for a, s in spaces['main'].items()}
    smem = D.build(romdir, 'sub')
    mmem = D.build(romdir, 'main')
    stage_types, fls_by_ty = get_stage_types(smem, sub_syms, stage)
    # Ensure enemy_05 (grenade thrower) kneeling/aiming frame 5 (BBF7[5]=0x15A / BC01[5]=0x158) is always present L & R!
    if 5 in stage_types:
        for pair in ((0x15A, 0x158, 1, 0, 0), (0x158, 0x15A, 1, 1, 0)):
            wide_cells.add(pair)
            counts[('w', pair)] += 10
        codes_by_col.add((0x15A, 1)); codes_by_col.add((0x158, 1))
    # Lifts on Stages 5-8 (idx 4..7): sprites_lifts draws 16x16 codes $026C, $026D in colour 5
    if stage >= 4:
        for cd in (0x026C, 0x026D):
            if m.sprites[cd].any():
                cells.add((cd, 5, 0, 0))
                codes_by_col.add((cd, 5))

    GIANT_BOSSES = {0x0F, 0x20, 0x21, 0x24, 0x25}
    # 1- and 2-column enemy types whose draw routine checks facing bit 4 (symmetric L/R mirroring).
    # Do NOT include 3-column bosses (0x0E, 0x21): their h=2 rows pair (col0, col1) + unpaired col2,
    # so mirroring wide pairs (c0,c1)->(c1,c0) synthesizes bogus pairs and hides col2 from tall_ofs;
    # step 2b already sweeps both dir_b=0x00 and dir_b=0x10 directly for them.
    DIRECTIONAL_TYPES = {0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09,
                         0x0B, 0x0C, 0x0D, 0x10, 0x11, 0x14, 0x1C}
    dir_mirror_c, dir_mirror_t, dir_mirror_w = set(), set(), set()
    enemy_dir10_c, enemy_dir10_t, enemy_dir10_w = set(), set(), set()
    for ty in sorted(stage_types):
        if ty >= 44: continue
        # Live run of enemy type with player centered at sx+128 and enemy spawned on BOTH sides
        # (right/left, plus above/below for wall guns & ceiling turrets) across all stage fl variants!
        ty_fls = sorted(fls_by_ty.get(ty, {0x80}))
        for fl_idx, fl_base in enumerate(ty_fls):
            # Primary fl gets all 4 quadrants (right, left, above-right, below-left); extra fls get right & left
            spawns = [(+64, 0, 0x00), (-64, 0, 0x10), (+48, -48, 0x00), (-48, +48, 0x10)] if fl_idx == 0 else [(+64, 0, 0x00), (-64, 0, 0x10)]
            for dx_e, dy_e, dir_b in spawns:
                m.restore(blob); m.dsw1 = 0xBF
                for j in range(16): m.ram[0x02D6 + 30 * j] = 0
                sx_cur = (m.ram[0x87] << 8) | m.ram[0x88]
                px_c = sx_cur + 128
                py_c = (m.ram[0x1E] << 8) | m.ram[0x1F]
                m.ram[0x21], m.ram[0x22] = (px_c >> 8) & 255, px_c & 255
                b = 0x02D6 + 30 * 15
                for j in range(30): m.ram[b + j] = 0
                fl = (fl_base & 0xE0) | dir_b | 0x80
                m.ram[b] = fl; m.ram[b + 1] = ty; m.ram[b + 2] = fl_base & 0x0F
                ex = px_c + dx_e
                ey = max(16, py_c + dy_e)
                m.ram[b + 3], m.ram[b + 4] = (ey >> 8) & 255, ey & 255
                m.ram[b + 6], m.ram[b + 7] = (ex >> 8) & 255, ex & 255
                nfr = 90 if fl_idx == 0 and dy_e == 0 else 45
                tc, tt, tw = set(), set(), set()
                for i in range(nfr):
                    m.in0 = 0xFF ^ (0x10 if i % 12 < 4 else 0)
                    m.run_frame()
                    collect_sprbuf(m, tc, tt, tw, codes_by_col, counts)
                if ty in DIRECTIONAL_TYPES:
                    # Track enemy-specific sprites (code >= 0xC0, not player) for guaranteed L/R mirroring
                    dir_mirror_c |= {it for it in tc if it[0] >= 0xC0 and it[3] == 0}
                    dir_mirror_t |= {it for it in tt if it[0] >= 0xC0 and it[3] == 0}
                    dir_mirror_w |= {it for it in tw if it[0] >= 0xC0 and it[1] >= 0xC0 and it[4] == 0}
                if dir_b == 0x10:
                    nc, nt, nw = tc - cells, tt - tall_cells, tw - wide_cells
                    if ty in GIANT_BOSSES:
                        boss_dir10_c |= nc; boss_dir10_t |= nt; boss_dir10_w |= nw
                    else:
                        enemy_dir10_c |= nc; enemy_dir10_t |= nt; enemy_dir10_w |= nw
                cells |= tc; tall_cells |= tt; wide_cells |= tw
        # Dying anim of enemy type
        m.restore(blob); m.dsw1 = 0xBF
        b = 0x02D6 + 30 * 16
        for j in range(30): m.ram[b + j] = 0
        m.ram[b] = 0xC0; m.ram[b + 1] = ty; m.ram[b + 22] = 1
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 72
        m.ram[b + 3], m.ram[b + 4] = (y >> 8) & 255, y & 255
        m.ram[b + 6], m.ram[b + 7] = (x >> 8) & 255, x & 255
        for i in range(40):
            m.in0 = 0xFF
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)

    # 2b. Exhaustively invoke EVERY stage enemy's arcade main-CPU draw routine across 100% of
    #     its valid states (via shared enemy_spec.py: all 41 active enemy/boss types + shots)
    #     so rare/RNG-gated poses are NEVER missing!
    m.restore(blob)
    b = 0x02D6
    for ty in sorted(stage_types):
        if ty >= 44: continue
        drw = mmem.w(main_syms['enemy_draw_tab'] + 2 * ty)
        if drw < 0x8000: continue
        tc0, tt0, tw0 = set(), set(), set()
        tc1, tt1, tw1 = set(), set(), set()
        for _, dir_b in iter_enemy_states(m, ty, stage, b):
            call_main_draw(m, drw, b)
            if dir_b == 0x10:
                collect_sprbuf(m, tc1, tt1, tw1, codes_by_col, counts)
            else:
                collect_sprbuf(m, tc0, tt0, tw0, codes_by_col, counts)
        for tc, tt, tw, dir_b in ((tc0, tt0, tw0, 0x00), (tc1, tt1, tw1, 0x10)):
            for it in tc: counts[('c', it)] += 10
            for it in tt: counts[('t', it)] += 10
            for it in tw: counts[('w', it)] += 10
            if ty in DIRECTIONAL_TYPES:
                dir_mirror_c |= {it for it in tc if it[0] >= 0xC0 and it[3] == 0}
                dir_mirror_t |= {it for it in tt if it[0] >= 0xC0 and it[3] == 0}
                dir_mirror_w |= {it for it in tw if it[0] >= 0xC0 and it[1] >= 0xC0 and it[4] == 0}
            if dir_b == 0x10:
                nc, nt, nw = tc - cells, tt - tall_cells, tw - wide_cells
                enemy_dir10_c |= nc; enemy_dir10_t |= nt; enemy_dir10_w |= nw
            cells |= tc; tall_cells |= tt; wide_cells |= tw

    stage_shots = set()
    for ty in stage_types:
        stage_shots.update(ENEMY_SHOTS.get(ty, ()))
    sb = 0x01AA
    for st in sorted(stage_shots):
        drw = mmem.w(main_syms['enemy_shot_draw_tab'] + 2 * st)
        if drw < 0x8000: continue
        tc, tt, tw = set(), set(), set()
        b22_vals = (0, 1, 2, 3, 4, 0x80, 0x81, 0x82, 0x83, 0x84) if st == 0x06 else (0,)
        for fl_s in ((0x80, 0xC0) if st == 0x0A else (0x80,)):
            for dir_s in (0, 1):
                for b22 in b22_vals:
                    for phase in range(0, 32):
                        for j in range(25): m.ram[sb + j] = 0
                        m.ram[sb] = fl_s
                        m.ram[sb + 1] = st
                        m.ram[sb + 8], m.ram[sb + 9] = 0x00, 0x80
                        m.ram[sb + 10], m.ram[sb + 11] = 0x00, 0x80
                        m.ram[sb + 20] = phase
                        m.ram[sb + 21] = dir_s
                        m.ram[sb + 22] = b22
                        call_main_draw(m, drw, sb)
                        collect_sprbuf(m, tc, tt, tw, codes_by_col, counts)
        for it in tc: counts[('c', it)] += 10
        cells |= tc; tall_cells |= tt; wide_cells |= tw

    # 3. All 8 pickups (flags = 0x84, byte 2 = 1..8)
    for pk in range(1, 9):
        m.restore(blob); m.dsw1 = 0xBF
        b = 0x02D6 + 30 * 16
        for j in range(30): m.ram[b + j] = 0
        m.ram[b] = 0x84; m.ram[b + 1] = 0; m.ram[b + 2] = pk
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 64
        m.ram[b + 3], m.ram[b + 4] = (y >> 8) & 255, y & 255
        m.ram[b + 6], m.ram[b + 7] = (x >> 8) & 255, x & 255
        for i in range(16):
            m.in0 = 0xFF
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)
    # 3b. The points popup of a collected bonus (pickup 4): byte 24 set, byte 27 = 0..9 picks one of
    #     four graphics ($4DA/$4DC/$4DE/$4E0 and the code after each), shown for 64 frames.
    for val in range(10):
        m.restore(blob); m.dsw1 = 0xBF
        b = 0x02D6 + 30 * 16
        for j in range(30): m.ram[b + j] = 0
        m.ram[b] = 0x84; m.ram[b + 2] = 4; m.ram[b + 24] = 0xFF; m.ram[b + 27] = val
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 64
        m.ram[b + 3], m.ram[b + 4] = (y >> 8) & 255, y & 255
        m.ram[b + 6], m.ram[b + 7] = (x >> 8) & 255, x & 255
        for i in range(4):
            m.in0 = 0xFF
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)

    # 4. Player death animation + post-hit damage/recoil poses (0x4C6..0x4CC standing/crouching L/R, armored L/R)
    m.restore(blob); m.dsw1 = 0xBF
    m.ram[0x7B] |= 0x80
    m.ram[0x28] = 0  # dying_timer: stage 4's saved state has a dead player with the animation already over
    for i in range(90):
        m.in0 = 0xFF
        m.run_frame()
        collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)
    for armor, crouch, face_l in [(0, 0, 0), (0, 0, 1), (0, 1, 0), (0, 1, 1), (4, 0, 1)]:
        m.restore(play0_blob); m.dsw1 = 0xFF
        m.ram[0x15] = 0x80
        for k in range(16): m.ram[0x02D6 + 30 * k] = 0
        m.ram[0x6A] = 0xFF
        if armor: m.ram[0x96] = 4; m.ram[0x97] = 2
        if face_l:
            for _ in range(4): m.in0 = 0xFF ^ 0x04; m.run_frame()
        # Trigger post-hit recoil & invulnerability directly (no enemy sprite needed)
        m.ram[0x7B] |= 0x08
        m.ram[0x43] = 32
        for i in range(12):
            m.in0 = 0xFF ^ (0x02 if crouch else 0)
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)

    # 4b. Stage end boss arena warp (triggers spawn_stage_special_tab with flags=0x81)
    BOSS_ARENA = {
        # stage: (scroll_x, scroll_y, player_x, player_y, area)
        0: (0x0700, 0x0068, 0x0740, 0x00B0, 1),
        1: (0x0700, 0x0000, 0x0740, 0x0090, 3),
        2: (0x06F0, 0x0010, 0x0730, 0x00A0, 5),
        3: (0x06C0, 0x0000, 0x0710, 0x0080, 7),
        4: (0x0640, 0x0000, 0x06A0, 0x00C0, 9),
        5: (0x0000, 0x0600, 0x0080, 0x06A0, 11),
        6: (0x0100, 0x0000, 0x01B0, 0x00B0, 13),
        7: (0x0080, 0x0080, 0x00E8, 0x00B0, 14),
    }
    if stage in BOSS_ARENA:
        sx, sy, px, py, ar = BOSS_ARENA[stage]
        m.restore(blob); m.dsw1 = 0xBF
        m.ram[0x87], m.ram[0x88] = (sx >> 8) & 255, sx & 255
        m.ram[0x84], m.ram[0x85] = (sy >> 8) & 255, sy & 255
        m.ram[0x21], m.ram[0x22] = (px >> 8) & 255, px & 255
        m.ram[0x1E], m.ram[0x1F] = (py >> 8) & 255, py & 255
        m.ram[0x80] = ar
        m.ram[0x70] &= 0x7F
        for i in range(360):
            m.ram[0x42] = 3
            m.in0 = 0xFF ^ (0x10 if i % 4 < 2 else 0) ^ (0x20 if i % 35 < 10 else 0)
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, wide_cells, codes_by_col, counts)
    if stage == 0:
        # Ensure any static enemy_20 sprite codes ($280..$2AD) not already covered by wide_cells are present
        wide_covered = set()
        for c0, c1, col, fx, fy in wide_cells:
            wide_covered.add((c0, col, fx, fy))
            wide_covered.add((c1, col, fx, fy))
        for cd in range(0x280, 0x2AE, 2):
            if (cd, 5, 0, 0) not in wide_covered and (m.sprites[cd].any() or m.sprites[cd + 1].any()):
                tall_cells.add((cd, 5, 0, 0))
                codes_by_col.add((cd, 5))

    # 5. Keep all genuinely observed sprites (both directions already exercised in steps 1-2!).
    #    Mirror flipx ONLY for player/basic sprites (cd < 0x80) and only if not already covered by wide_cells.
    #    Never drop genuinely observed unpaired tall_cells so reversed-order / dying sprites never disappear!
    #    Also deduplicate redundant secondary colour-flash variants on non-pickup sprites if needed to keep Chip RAM compact.
    mirrored = set(cells)
    for cd, col, fx, fy in cells:
        if (cd < 0x80 and fy == 0) or ((cd, col, fx, fy) in dir_mirror_c):
            mirrored.add((cd, col, 1 - fx, fy))
    cells = mirrored
    mirrored_wide = set(wide_cells)
    for c0, c1, col, fx, fy in wide_cells:
        if (c0 < 0x80 and c1 < 0x80 and fy == 0) or ((c0, c1, col, fx, fy) in dir_mirror_w):
            mirrored_wide.add((c1, c0, col, 1 - fx, fy))
    wide_cells = mirrored_wide
    # Drop tall_cells whose (code, fx, fy) is already covered by wide_cells (both pair orders now match wide_ofs!)
    wide_cov = set()
    for c0, c1, col, fx, fy in wide_cells:
        wide_cov.add((c0, fx, fy))
        wide_cov.add((c1, fx, fy))
    mirrored_tall = set()
    for cd, col, fx, fy in tall_cells:
        if (cd, fx, fy) not in wide_cov:
            mirrored_tall.add((cd, col, fx, fy))
        if ((cd < 0x80 and fy == 0) or ((cd, col, fx, fy) in dir_mirror_t)) and (cd, 1 - fx, fy) not in wide_cov:
            mirrored_tall.add((cd, col, 1 - fx, fy))
    tall_cells = mirrored_tall

    # Keep the MOST FREQUENT primary colour per (code, fx, fy) for enemy/effect sprites (discarding 1-frame hit flashes)
    # while sprites_asm.s falls back cleanly to the matching (fx, fy) orientation!
    def prune_flash_cols(s, kind):
        seen = {}
        out = set()
        for item in sorted(s, key=lambda it: (-counts.get((kind, it), 0), it)):
            if kind == 'w':
                c0, c1, col, fx, fy = item
                key = (c0, c1, fx, fy)
                if c0 < 0x60 or key not in seen:
                    seen[key] = col
                    out.add(item)
            else:
                cd, col, fx, fy = item
                key = (cd, fx, fy)
                if cd < 0xC0 or key not in seen:
                    seen[key] = col
                    out.add(item)
        return out

    cells = prune_flash_cols(cells, 'c')
    tall_cells = prune_flash_cols(tall_cells, 't')
    wide_cells = prune_flash_cols(wide_cells, 'w')

    # 6. Convert each 16x16 cell, 16x32 tall pair, and 32x32 wide pair to Amiga bobs.
    #    Deduplicate horizontal mirrors via HFLIP_BIT (0x4000) in spr.lut, resolved at runtime
    #    by scene.c's 16 KB Chip-RAM H-flip cache (bob_hflip_into in bobs.s). After budget-fitting,
    #    hot H-flip bobs are pre-baked directly into bobs.bank up to BOB_BUDGET so Stages 1-7
    #    rarely hit the runtime cache, and non-HFLIP bobs are horizontally left-aligned (tx in
    #    spr.lut) to maximize BI_SLACK and drop trailing blitter words!
    #    Check 1 MB Chip-only floppy budget (~337.5KB free after display/HUD/audio, minus
    #    16KB flip cache, ~48KB any_mem, ~9KB stage_mem, ~4.5KB DOS/OFS headroom = 259.6KB total chip).
    FLIP_CACHE_CHIP = 16 * 1024
    HFLIP_BIT = 0x4000
    fixed_chip = 0
    for fn in ('stage.bank', 'front.bank'):
        fp = os.path.join(outdir, fn)
        if os.path.exists(fp): fixed_chip += os.path.getsize(fp)
    BOB_BUDGET = max(120000, 337500 - fixed_chip - 61500 - FLIP_CACHE_CHIP)

    def build_bobs(alias_fy1=False, prune_dup_cols=False, split_asym_wide=False):
        bobs = []       # list of (piece_array)
        bob_index = {}  # (shape, bytes) -> bob_id
        by_code = {}    # code -> list of (col, fx, fy, tx, ty, bob_id)
        by_tall = {}    # even_code -> list of (col, fx, fy, tx, ty, bob_id)
        by_wide = {}    # c0 -> list of (c1, col, fx, fy, tx, ty, bob_id)

        eff_tall = set(tall_cells)
        eff_wide = set(wide_cells)
        if split_asym_wide:
            # 3-column bosses pair (col1, col0) facing left and (col1, col2) facing right:
            # those pairs are NOT horizontal mirrors of each other, doubling Chip RAM!
            # Splitting unmirrored wide pairs into 16x32 tall bobs lets HFLIP_BIT share
            # every column across L & R with 0.0% pixel loss (~35KB saved on Stage 8).
            w_keys = {(c0, c1, fx, fy) for c0, c1, _, fx, fy in eff_wide}
            kept_wide = set()
            for item in eff_wide:
                c0, c1, col, fx, fy = item
                if (c1, c0, 1 - fx, fy) not in w_keys:
                    eff_tall.add((c0, col, fx, fy))
                    eff_tall.add((c1, col, fx, fy))
                else:
                    kept_wide.add(item)
            eff_wide = kept_wide

        def add_bob_img(t, col, fx, fy, pre_flipped=False):
            if not pre_flipped:
                if fx: t = t[:, ::-1]
                if fy: t = t[::-1, :]
            lut = np.array([0] + [nearest(int(pal_raw[col * 16 + p])) for p in range(1, 16)], np.uint8)
            img = lut[t]
            if not img.any(): return None
            ys = np.nonzero(img.any(axis=1))[0]
            ty = int(ys[0])
            # Keep full tile width (16px or 32px, tx=0) so horizontal mirror is an exact bit-reverse
            # of the 1- or 2-word rows at runtime with tx=0!
            piece = img[ty:int(ys[-1]) + 1, :]
            assert piece.shape[1] in (16, 32)
            k = (piece.shape, piece.tobytes())
            if k in bob_index:
                return (0, ty, bob_index[k])
            km = (piece.shape, piece[:, ::-1].tobytes())
            if km in bob_index:
                return (0, ty, bob_index[km] | HFLIP_BIT)
            bob_index[k] = len(bobs)
            bobs.append(piece.copy())
            return (0, ty, bob_index[k])

        # NEVER alias fx=1 -> fx=0 on directional enemies OR bosses: horizontal mirrors are
        # deduplicated losslessly via HFLIP_BIT (0x4000) and flipped bit-exact at runtime!
        c_res = {}
        for cd, col, fx, fy in sorted(cells, key=lambda it: (it[3], it[2], -counts.get(('c', it), 0), it)):
            if prune_dup_cols and (cd, fx, fy) in c_res:
                tx, ty, bid = c_res[(cd, fx, fy)]
                by_code.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))
                continue
            if alias_fy1 and fy == 1 and cd not in (0x3F, 0x41B, 0x41E) and not (0x264 <= cd <= 0x26B) and (cd, fx, 0) in c_res:
                tx, ty, bid = c_res[(cd, fx, 0)]
                by_code.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))
                continue
            res = add_bob_img(m.sprites[cd], col, fx, fy)
            if res is not None:
                tx, ty, bid = res
                c_res.setdefault((cd, fx, fy), res)
                by_code.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))

        t_res = {}
        for cd, col, fx, fy in sorted(eff_tall, key=lambda it: (it[3], it[2], it)):
            if alias_fy1 and fy == 1 and (cd, fx, 0) in t_res:
                tx, ty, bid = t_res[(cd, fx, 0)]
                by_tall.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))
                continue
            t32 = np.vstack([m.sprites[cd], m.sprites[(cd + 1) % 2048]])
            res = add_bob_img(t32, col, fx, fy)
            if res is not None:
                tx, ty, bid = res
                t_res.setdefault((cd, fx, fy), res)
                by_tall.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))

        w_res = {}
        for c0, c1, col, fx, fy in sorted(eff_wide, key=lambda it: (it[4], it[3], -counts.get(('w', it), 0), it)):
            if prune_dup_cols and (c0, c1, fx, fy) in w_res:
                tx, ty, bid = w_res[(c0, c1, fx, fy)]
                by_wide.setdefault(c0, []).append((c1, col, fx, fy, tx, ty, bid))
                continue
            if alias_fy1 and fy == 1 and (c0, c1, fx, 0) in w_res:
                tx, ty, bid = w_res[(c0, c1, fx, 0)]
                by_wide.setdefault(c0, []).append((c1, col, fx, fy, tx, ty, bid))
                continue
            r32 = np.vstack([m.sprites[c0], m.sprites[(c0 + 1) % 2048]])
            l32 = np.vstack([m.sprites[c1], m.sprites[(c1 + 1) % 2048]])
            if fx:
                r32 = r32[:, ::-1]; l32 = l32[:, ::-1]
            if fy:
                r32 = r32[::-1, :]; l32 = l32[::-1, :]
            w32 = np.hstack([l32, r32])
            res = add_bob_img(w32, col, fx, fy, pre_flipped=True)
            if res is not None:
                tx, ty, bid = res
                w_res.setdefault((c0, c1, fx, fy), res)
                by_wide.setdefault(c0, []).append((c1, col, fx, fy, tx, ty, bid))

        bank_sz = sum((b.shape[1] // 16) * 2 * BPP * b.shape[0] * 2 for b in bobs)
        return bobs, by_code, by_tall, by_wide, bank_sz

    bobs, by_code, by_tall, by_wide, bank_sz = build_bobs(False, False, False)
    if bank_sz > BOB_BUDGET:
        bobs, by_code, by_tall, by_wide, bank_sz = build_bobs(False, False, True)
    if bank_sz > BOB_BUDGET:
        bobs, by_code, by_tall, by_wide, bank_sz = build_bobs(True, False, True)
    if bank_sz > BOB_BUDGET:
        bobs, by_code, by_tall, by_wide, bank_sz = build_bobs(True, True, True)

    # Surgical budget fallback (only needed on Stage 8 Boss Rush if slightly over BOB_BUDGET):
    # Merge the most visually similar SAME-KIND enemy/boss animation frames on full untrimmed canvases
    # (preserving HFLIP_BIT cleanly and never touching player, weapons, grenades, enemy shots,
    # explosions, pickups, turrets, mace/chain, or armor!).
    merged_n = 0
    merged_cross = 0
    max_diff_pct = 0.0
    if bank_sz > BOB_BUDGET:
        protected = set()
        bob_kind = {}
        bob_code = {}
        bob_col = {}
        bob_txty = {}
        def is_protected_code(cd):
            return (cd < 0x40 or (0x5E <= cd <= 0x63) or (0x82 <= cd <= 0xC7) or
                    (0x100 <= cd <= 0x143) or (0x1B0 <= cd < 0x1C0) or
                    (0x230 <= cd <= 0x26F) or (0x326 <= cd <= 0x327) or
                    (0x34A <= cd <= 0x359) or (0x38E <= cd <= 0x39A) or
                    (0x4B0 <= cd < 0x5A0))
        for cd, lst in by_code.items():
            for col, fx, fy, tx, ty, bid in lst:
                raw = bid & 0x3FFF
                bob_kind[raw] = bob_kind.get(raw, 0) | 1
                bob_code.setdefault(raw, cd)
                bob_col.setdefault(raw, col)
                bob_txty.setdefault(raw, (tx, ty))
                if is_protected_code(cd):
                    protected.add(raw)
        for cd, lst in by_tall.items():
            for col, fx, fy, tx, ty, bid in lst:
                raw = bid & 0x3FFF
                bob_kind[raw] = bob_kind.get(raw, 0) | 2
                bob_code.setdefault(raw, cd)
                bob_col.setdefault(raw, col)
                bob_txty.setdefault(raw, (tx, ty))
                if is_protected_code(cd):
                    protected.add(raw)
        for c0, lst in by_wide.items():
            for c1, col, fx, fy, tx, ty, bid in lst:
                raw = bid & 0x3FFF
                bob_kind[raw] = bob_kind.get(raw, 0) | 4
                bob_code.setdefault(raw, c0)
                bob_col.setdefault(raw, col)
                bob_txty.setdefault(raw, (tx, ty))
                if is_protected_code(c0) or is_protected_code(c1):
                    protected.add(raw)

        def bob_bytes(b):
            return (b.shape[1] // 16) * 2 * BPP * b.shape[0] * 2

        full_canvas = {}
        for bid in range(len(bobs)):
            if bid in protected:
                continue
            kd = bob_kind.get(bid, 0)
            if kd not in (1, 2, 4):
                protected.add(bid)
                continue
            ch, cw = (16, 16) if kd == 1 else ((32, 16) if kd == 2 else (32, 32))
            tx, ty = bob_txty.get(bid, (0, 0))
            b = bobs[bid]
            cv = np.zeros((ch, cw), np.uint8)
            bh = min(b.shape[0], ch - ty)
            bw = min(b.shape[1], cw - tx)
            if bh > 0 and bw > 0:
                cv[ty:ty + bh, tx:tx + bw] = b[:bh, :bw]
            full_canvas[bid] = cv

        def canvas_diff_ratio(a, b):
            ca, cb = full_canvas[a], full_canvas[b]
            union = int(np.count_nonzero((ca != 0) | (cb != 0)))
            if union == 0:
                return 0.0
            return int(np.count_nonzero(ca != cb)) / float(union)

        remap = {i: i for i in range(len(bobs))}
        alive = [i for i in range(len(bobs)) if i not in protected]
        pairs = []
        for idx_i, a in enumerate(alive):
            kda = bob_kind.get(a, 0)
            cda, cola = bob_code.get(a, -999), bob_col.get(a, -1)
            for b in alive[idx_i + 1:]:
                if bob_kind.get(b, 0) != kda:
                    continue
                ratio = canvas_diff_ratio(a, b)
                same_fam = (bob_col.get(b, -2) == cola) and (abs(bob_code.get(b, -999) - cda) <= 0x38)
                score = ratio * (1.35 if kda == 1 else 1.0)
                pairs.append((0 if same_fam else 1, round(score, 3), -bob_bytes(bobs[b]), a, b, ratio, same_fam))
        pairs.sort()
        removed = set()
        for max_drift in (0.08, 1.0):
            if bank_sz <= BOB_BUDGET:
                break
            for _, _, _, a, b, orig_ratio, same_fam in pairs:
                if bank_sz <= BOB_BUDGET:
                    break
                while remap[a] != a: a = remap[a]
                while remap[b] != b: b = remap[b]
                if a == b or a in removed or b in removed:
                    continue
                cur_ratio = canvas_diff_ratio(a, b)
                if cur_ratio > orig_ratio + max_drift:
                    continue
                keep, drop = (a, b) if bob_bytes(bobs[a]) >= bob_bytes(bobs[b]) else (b, a)
                remap[drop] = keep
                removed.add(drop)
                bank_sz -= bob_bytes(bobs[drop])
                merged_n += 1
                if not same_fam:
                    merged_cross += 1
                if cur_ratio * 100.0 > max_diff_pct:
                    max_diff_pct = cur_ratio * 100.0

        if removed:
            new_bobs = []
            old_to_new = {}
            for i in range(len(bobs)):
                if i not in removed:
                    old_to_new[i] = len(new_bobs)
                    new_bobs.append(bobs[i])
            def resolve(bid, tx, ty):
                hfl = bid & HFLIP_BIT
                orig = bid & 0x3FFF
                cur = orig
                while remap[cur] != cur: cur = remap[cur]
                if cur != orig and cur in bob_txty:
                    tx, ty = bob_txty[cur]
                return tx, ty, old_to_new[cur] | hfl
            by_code = {k: [(col, fx, fy, *resolve(bid, tx, ty)) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_code.items()}
            by_tall = {k: [(col, fx, fy, *resolve(bid, tx, ty)) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_tall.items()}
            by_wide = {k: [(c1, col, fx, fy, *resolve(bid, tx, ty)) for c1, col, fx, fy, tx, ty, bid in lst] for k, lst in by_wide.items()}
            bobs = new_bobs

    # 6b. Pre-bake hottest HFLIP_BIT bobs into unused stage Chip RAM budget so busy combat
    #     rarely triggers runtime CPU H-flips (keeps >= 6 KB safety headroom below BOB_BUDGET).
    prebaked_n = 0
    PREBAKE_BUDGET = BOB_BUDGET - 6144
    if bank_sz < PREBAKE_BUDGET:
        hflip_weight = Counter()
        for cd, lst in by_code.items():
            for col, fx, fy, tx, ty, bid in lst:
                if bid & HFLIP_BIT:
                    raw = bid & 0x3FFF
                    w = max(1, counts.get(('c', (cd, col, fx, fy)), 1))
                    hflip_weight[raw] += w + (100000 if cd < 0xC0 else 0)
        for cd, lst in by_tall.items():
            for col, fx, fy, tx, ty, bid in lst:
                if bid & HFLIP_BIT:
                    raw = bid & 0x3FFF
                    w = max(1, counts.get(('t', (cd, col, fx, fy)), 1)) * 2
                    hflip_weight[raw] += w + (100000 if cd < 0xC0 else 0)
        for c0, lst in by_wide.items():
            for c1, col, fx, fy, tx, ty, bid in lst:
                if bid & HFLIP_BIT:
                    raw = bid & 0x3FFF
                    w = max(1, counts.get(('w', (c0, c1, col, fx, fy)), 1)) * 4
                    hflip_weight[raw] += w + (100000 if (c0 < 0xC0 or c1 < 0xC0) else 0)
        materialized = {}
        for raw, _ in hflip_weight.most_common():
            src_b = bobs[raw]
            cost = (src_b.shape[1] // 16) * 2 * BPP * src_b.shape[0] * 2 + 18
            if bank_sz + cost > PREBAKE_BUDGET:
                continue
            materialized[raw] = len(bobs)
            bobs.append(src_b[:, ::-1].copy())
            bank_sz += cost
            prebaked_n += 1
        if materialized:
            def unflip_bid(bid):
                if bid & HFLIP_BIT:
                    raw = bid & 0x3FFF
                    if raw in materialized:
                        return materialized[raw]
                return bid
            by_code = {k: [(col, fx, fy, tx, ty, unflip_bid(bid)) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_code.items()}
            by_tall = {k: [(col, fx, fy, tx, ty, unflip_bid(bid)) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_tall.items()}
            by_wide = {k: [(c1, col, fx, fy, tx, ty, unflip_bid(bid)) for c1, col, fx, fy, tx, ty, bid in lst] for k, lst in by_wide.items()}

    # 6c. Horizontally left-align (and shrink 32px -> 16px when possible) all bobs NOT
    #     referenced by any remaining HFLIP_BIT entry, maximizing BI_SLACK so shifted blits
    #     drop the extra trailing word (33-50% fewer blitter words!).
    hflip_refs = set()
    for lst in by_code.values():
        for _, _, _, _, _, bid in lst:
            if bid & HFLIP_BIT: hflip_refs.add(bid & 0x3FFF)
    for lst in by_tall.values():
        for _, _, _, _, _, bid in lst:
            if bid & HFLIP_BIT: hflip_refs.add(bid & 0x3FFF)
    for lst in by_wide.values():
        for _, _, _, _, _, _, bid in lst:
            if bid & HFLIP_BIT: hflip_refs.add(bid & 0x3FFF)
    dx_by_bob = {}
    for bid in range(len(bobs)):
        if bid in hflip_refs:
            continue
        b = bobs[bid]
        xs = np.nonzero(b.any(axis=0))[0]
        if len(xs) == 0:
            continue
        x0, x1 = int(xs[0]), int(xs[-1])
        dx = min(x0, 15)
        new_w = 16 if (x1 - dx < 16) else 32
        if dx > 0 or new_w < b.shape[1]:
            trimmed = np.zeros((b.shape[0], new_w), np.uint8)
            span = min(b.shape[1] - dx, new_w)
            trimmed[:, :span] = b[:, dx:dx + span]
            bobs[bid] = trimmed
            dx_by_bob[bid] = dx
    if dx_by_bob:
        def adj_tx(tx, bid):
            if bid & HFLIP_BIT:
                return tx
            dx = dx_by_bob.get(bid, 0)
            assert tx + dx <= 15
            return tx + dx
        by_code = {k: [(col, fx, fy, adj_tx(tx, bid), ty, bid) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_code.items()}
        by_tall = {k: [(col, fx, fy, adj_tx(tx, bid), ty, bid) for col, fx, fy, tx, ty, bid in lst] for k, lst in by_tall.items()}
        by_wide = {k: [(c1, col, fx, fy, adj_tx(tx, bid), ty, bid) for c1, col, fx, fy, tx, ty, bid in lst] for k, lst in by_wide.items()}

    # Encode bobs.bank and bobs.tab (supports both ww=1 and ww=2!)
    bank = bytearray(); tab = bytearray()
    for b in bobs:
        h, wpx = b.shape; ww = wpx // 16
        assert ww in (1, 2)
        tab += struct.pack('>HHI', ww, h, len(bank))
        for mask in (False, True):
            for y in range(h):
                for p in range(BPP):
                    for wi in range(ww):
                        v = 0
                        for x in range(16):
                            px = int(b[y, wi * 16 + x])
                            bit = (1 if px else 0) if mask else (px >> p) & 1
                            v = (v << 1) | bit
                        bank += struct.pack('>H', v)

    # Encode spr.lut v4 (direct byte offsets in code_ofs/tall_ofs/wide_ofs — zero runtime *4/*6!):
    #   0..4095:    uint16 code_ofs[2048]  (byte offset into entries[], 0xFFFF not in the pack, 0xFFFE blank tile)
    #   4096..6143: uint16 tall_ofs[1024]  (byte offset into entries[], or 0xFFFF)
    #   6144..8191: uint16 wide_ofs[1024]  (byte offset into wide_entries[], or 0xFFFF)
    #   8192..8195: uint32 wide_ents_byte_ofs
    #   8196..    : entries[] (4B each), then wide_entries[] (6B each)
    # $FFFE marks a code whose tile is blank in the ROM: nothing to draw, and not a missing sprite
    code_ofs = [0xFFFF if m.sprites[cd].any() else 0xFFFE for cd in range(2048)]
    tall_ofs = [0xFFFF] * 1024
    wide_ofs = [0xFFFF] * 1024
    entries = bytearray()
    n_ents = 0
    for cd in sorted(by_code):
        assert len(entries) < 0xFFFE
        code_ofs[cd] = len(entries)
        lst = by_code[cd]
        for idx_i, (col, fx, fy, tx, ty, bid) in enumerate(lst):
            key = ((col & 15) << 2) | ((fy & 1) << 1) | (fx & 1)
            if idx_i == len(lst) - 1:
                key |= 0x80
            tx_ty = ((tx & 15) << 4) | (ty & 15)
            entries += struct.pack('>BBH', key, tx_ty, bid)
            n_ents += 1
    for cd in sorted(by_tall):
        assert len(entries) < 0xFFFE
        tall_ofs[cd >> 1] = len(entries)
        lst = by_tall[cd]
        for idx_i, (col, fx, fy, tx, ty, bid) in enumerate(lst):
            key = ((col & 15) << 2) | ((fy & 1) << 1) | (fx & 1)
            if ty >= 16:
                key |= 0x40
            if idx_i == len(lst) - 1:
                key |= 0x80
            tx_ty = ((tx & 15) << 4) | (ty & 15)
            entries += struct.pack('>BBH', key, tx_ty, bid)
            n_ents += 1
    wide_entries = bytearray()
    n_wents = 0
    for c0 in sorted(by_wide):
        assert len(wide_entries) < 0xFFFE
        wide_ofs[c0 >> 1] = len(wide_entries)
        lst = by_wide[c0]
        for idx_i, (c1, col, fx, fy, tx, ty, bid) in enumerate(lst):
            key = ((col & 15) << 2) | ((fy & 1) << 1) | (fx & 1)
            if ty >= 16:
                key |= 0x40
            if idx_i == len(lst) - 1:
                key |= 0x80
            tx_ty = ((tx & 15) << 4) | (ty & 15)
            wide_entries += struct.pack('>HBBH', c1, key, tx_ty, bid)
            n_wents += 1
    wide_ents_byte_ofs = 8196 + len(entries)
    lut_bin = (struct.pack('>2048H', *code_ofs) + struct.pack('>1024H', *tall_ofs) +
               struct.pack('>1024H', *wide_ofs) + struct.pack('>I', wide_ents_byte_ofs) +
               bytes(entries) + bytes(wide_entries))

    open(os.path.join(outdir, 'bobs.bank'), 'wb').write(bank)
    open(os.path.join(outdir, 'bobs.tab'), 'wb').write(tab)
    open(os.path.join(outdir, 'spr.lut'), 'wb').write(lut_bin)
    # Write the active stage's 16KB ed09 bank so the exe doesn't need all 64KB linked in
    bank_idx = stage // 2
    bank_data = m.bankrom[bank_idx * 0x4000:(bank_idx + 1) * 0x4000]
    open(os.path.join(outdir, 'bank.bin'), 'wb').write(bank_data)
    json.dump(dict(stage=stage, codes=len(by_code), tall_codes=len(by_tall), wide_codes=len(by_wide),
                   entries=n_ents, wide_entries=n_wents, bobs=len(bobs),
                   bank_bytes=len(bank), lut_bytes=len(lut_bin), bpp=BPP),
              open(os.path.join(outdir, 'spr.json'), 'w'))
    print(f'stage {stage+1} live sprites ({BPP}bpp): {len(by_code)} 16x16 + {len(by_tall)} 16x32 + {len(by_wide)} 32x32 codes, '
          f'{n_ents}+{n_wents} variants, {len(bobs)} unique bobs (prebaked={prebaked_n}, hflip_rem={len(hflip_refs)}, left_aligned={len(dx_by_bob)}), '
          f'bobs.bank={len(bank)}B/{BOB_BUDGET}B ({len(bank)//1024}KB chip, merged={merged_n}, cross={merged_cross}, maxdiff={max_diff_pct:.1f}%), spr.lut={len(lut_bin)}B')

if __name__ == '__main__':
    main()
