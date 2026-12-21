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
                         uint16 code_ofs[2048]  (entry index into entries[], or 0xFFFF)
                         entries[]: { uint8 key (bit7=last, bits5..2=col, bit1=fy, bit0=fx),
                                      uint8 tx_ty ((tx<<4)|ty),
                                      uint16 bob_id }
  <outdir>/spr.json    summary counts
  Also updates ../hud.font, ../hudfont.h, ../hudfont.inc via hudconv.
"""
import sys, os, struct, json, pickle
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
from oscar_emu import Oscar, W_RGB
import annotate as A, dis6809 as D
sys.path.insert(0, HERE)
from hudconv import HudRecorder
import numpy as np

def collect_sprbuf(m, cells_set, tall_set, codes_by_col):
    spr = np.frombuffer(m.sprbuf, '>u2')
    offs = 0
    while offs < 0x400:
        d0 = int(spr[offs]); d2 = int(spr[offs + 2])
        if not d0 & 0x8000:
            offs += 4; continue
        col = d2 >> 12
        fx, fy = (1 if d0 & 0x2000 else 0), (1 if d0 & 0x4000 else 0)
        h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
        for x in range(w):
            if offs < 0x400:
                code = int(spr[offs + 1]) & 0x1FFF
                if h == 2:
                    cd0 = (code & ~1) % 2048
                    cd1 = (cd0 + 1) % 2048
                    if m.sprites[cd0].any() or m.sprites[cd1].any():
                        tall_set.add((cd0, col, fx, fy))
                        codes_by_col.add((cd0, col))
                else:
                    code &= ~(h - 1)
                    incy = -1 if fy else 1
                    if not fy: code += h - 1
                    for y in range(h):
                        cd = (code - y * incy) % 2048
                        if m.sprites[cd].any():
                            cells_set.add((cd, col, fx, fy))
                            codes_by_col.add((cd, col))
            offs += 4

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
    # Write HUD font & headers if missing so `make live-assets && make play` works standalone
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

    cells = set()         # (code, col, fx, fy) for h != 2 (16x16)
    tall_cells = set()    # (even_code, col, fx, fy) for h == 2 (16x32)
    codes_by_col = set()  # (code, col)

    # 1. Full autopilot playthrough of the stage (multiple patterns + weapons + helpers + shield)
    for pat in range(4):
        m.restore(blob); m.dsw1 = 0xBF
        if pat == 1:
            m.ram[0x94] = 1  # weapon kind 1
            m.ram[0x95] = 2  # 2 helpers
            m.ram[0x96] = 4  # shield
            m.ram[0x97] = 5
        elif pat == 2:
            m.ram[0x94] = 2  # weapon kind 2
            m.ram[0x95] = 3  # 3 helpers
        elif pat == 3:
            m.ram[0x94] = 0
            # also crouch, walk left, jump, fire
        nfr = 1400 if pat == 0 else 500
        for i in range(nfr):
            if pat == 3:
                bits = (0x04 if (i // 40) % 2 else 0x08) | (0x02 if (i % 50) < 10 else 0) | (0x10 if i % 4 < 2 else 0) | (0x20 if i % 45 < 10 else 0)
            elif stage >= 5:
                bits = (0x04 if (i // 80) % 2 else 0x08) | 0x01 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 40 < 12 else 0)
            else:
                bits = 0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0)
            m.in0 = 0xFF ^ bits
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, codes_by_col)

    # 2. Spawn every enemy type that appears on this stage (spawn_lists + spawn_timed + boss special) + pickups + death anims!
    spaces = A.load_syms(os.path.join(HERE, '..', '..', 'disasm', 'oscar.sym'))
    sub_syms = {s.name: a for a, s in spaces['sub'].items()}
    smem = D.build(romdir, 'sub')
    stage_types = set()
    first_fl = {}
    strips = smem.w(sub_syms['spawn_lists'] + 2 * stage)
    for strip in range(8):
        p = smem.w(strips + 2 * strip)
        if 0x4000 <= p and not smem.b(p) & 0x80:
            for k in range(smem.b(p)):
                fl, ty = smem.b(p + 3 + 4 * k), smem.b(p + 4 + 4 * k)
                stage_types.add(ty & 0x7F)
                first_fl.setdefault(ty & 0x7F, fl)
    # Also include spawn_timed enemy types for this stage (sub D_D91F / D_D9AF)
    timed_tbl = smem.w(0xD91F + 2 * stage)
    for i in range(16):
        b0 = smem.b(timed_tbl + 2 * i)
        b1 = smem.b(timed_tbl + 2 * i + 1)
        if b0 < 0x80:
            tp = 0xD9AF + b1 * 8
            for k in range(4):
                ty = smem.b(tp + 2 * k)
                if ty < 44:
                    stage_types.add(ty)
    # Stage end bosses (from sub spawn_stage_special_tab $5FB2)
    BOSS_TYPES = {0: {0x20}, 1: {0x21}, 2: {0x24}, 3: {0x23}, 4: {0x21}, 5: {0x0E}, 6: {0x25}, 7: {0x0F}}
    stage_types |= BOSS_TYPES.get(stage, set())
    # Lifts on Stages 5-8 (idx 4..7): sprites_lifts draws 16x16 codes $026C, $026D in colour 5
    if stage >= 4:
        for cd in (0x026C, 0x026D):
            if m.sprites[cd].any():
                cells.add((cd, 5, 0, 0))
                codes_by_col.add((cd, 5))

    for ty in sorted(stage_types):
        if ty >= 44: continue
        # Live run of enemy type
        m.restore(blob); m.dsw1 = 0xBF
        b = 0x02D6 + 30 * 16
        for j in range(30): m.ram[b + j] = 0
        fl = first_fl.get(ty, 0x80)
        m.ram[b] = (fl & 0xF0) | 0x80; m.ram[b + 1] = ty; m.ram[b + 2] = fl & 0x0F
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 32
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 72
        m.ram[b + 3], m.ram[b + 4] = (y >> 8) & 255, y & 255
        m.ram[b + 6], m.ram[b + 7] = (x >> 8) & 255, x & 255
        for i in range(90):
            m.in0 = 0xFF ^ (0x10 if i % 8 < 4 else 0)
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, codes_by_col)
        # Dying anim of enemy type
        m.restore(blob); m.dsw1 = 0xBF
        for j in range(30): m.ram[b + j] = 0
        m.ram[b] = 0xC0; m.ram[b + 1] = ty; m.ram[b + 22] = 1
        m.ram[b + 3], m.ram[b + 4] = (y >> 8) & 255, y & 255
        m.ram[b + 6], m.ram[b + 7] = (x >> 8) & 255, x & 255
        for i in range(40):
            m.in0 = 0xFF
            m.run_frame()
            collect_sprbuf(m, cells, tall_cells, codes_by_col)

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
            collect_sprbuf(m, cells, tall_cells, codes_by_col)

    # 4. Player death animation
    m.restore(blob); m.dsw1 = 0xBF
    m.ram[0x7B] |= 0x80
    for i in range(90):
        m.in0 = 0xFF
        m.run_frame()
        collect_sprbuf(m, cells, tall_cells, codes_by_col)

    # 4b. Stage end boss arena warp (triggers spawn_stage_special_tab with flags=0x81)
    BOSS_ARENA = {
        # stage: (scroll_x, scroll_y, player_x, player_y, area)
        0: (0x0700, 0x0068, 0x0740, 0x00B0, 1),
        1: (0x0700, 0x0000, 0x0740, 0x0090, 3),
        2: (0x06F0, 0x0010, 0x0730, 0x00A0, 5),
        3: (0x06C0, 0x0000, 0x0710, 0x0080, 7),
        4: (0x0640, 0x0000, 0x06A0, 0x00C0, 9),
        5: (0x0000, 0x0600, 0x0080, 0x06A0, 11),
        6: (0x0040, 0x0050, 0x0090, 0x00A0, 13),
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
            collect_sprbuf(m, cells, tall_cells, codes_by_col)
    if stage == 0:
        # Ensure all 46 static enemy_20 sprite codes ($280..$2AD) in normal colour 5 are present
        for cd in range(0x280, 0x2AE, 2):
            if m.sprites[cd].any() or m.sprites[cd + 1].any():
                tall_cells.add((cd, 5, 0, 0))
                codes_by_col.add((cd, 5))

    # 5. Mirror flipx ONLY for directional player/enemy sprites (not explosions, sparks, pickups, or large bosses)
    #    Only mirror codes < 0x100 (regular enemies/player) that were seen with fy==0.
    mirrored = set(cells)
    for cd, col, fx, fy in cells:
        if cd < 0x100 and fy == 0:
            mirrored.add((cd, col, 1 - fx, fy))
    cells = mirrored
    mirrored_tall = set(tall_cells)
    for cd, col, fx, fy in tall_cells:
        if cd < 0x100 and fy == 0:
            mirrored_tall.add((cd, col, 1 - fx, fy))
    tall_cells = mirrored_tall

    # 6. Convert each 16x16 cell and 16x32 tall pair to trimmed 16px-wide Amiga bobs, deduplicating by image
    bobs = []       # list of (piece_array)
    bob_index = {}  # (shape, bytes) -> bob_id
    by_code = {}    # code -> list of (col, fx, fy, tx, ty, bob_id)
    by_tall = {}    # even_code -> list of (col, fx, fy, tx, ty, bob_id)

    def add_bob_img(t, col, fx, fy):
        if fx: t = t[:, ::-1]
        if fy: t = t[::-1, :]
        lut = np.array([0] + [nearest(int(pal_raw[col * 16 + p])) for p in range(1, 16)], np.uint8)
        img = lut[t]
        if not img.any(): return None
        ys = np.nonzero(img.any(axis=1))[0]
        xs = np.nonzero(img.any(axis=0))[0]
        tx, ty = int(xs[0]), int(ys[0])
        piece = img[ty:int(ys[-1]) + 1, tx:int(xs[-1]) + 1]
        padw = 16 - piece.shape[1]
        if padw > 0:
            piece = np.pad(piece, ((0, 0), (0, padw)))
        k = (piece.shape, piece.tobytes())
        if k not in bob_index:
            bob_index[k] = len(bobs)
            bobs.append(piece.copy())
        return (tx, ty, bob_index[k])

    for cd, col, fx, fy in sorted(cells):
        res = add_bob_img(m.sprites[cd], col, fx, fy)
        if res is not None:
            tx, ty, bid = res
            by_code.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))

    for cd, col, fx, fy in sorted(tall_cells):
        t32 = np.vstack([m.sprites[cd], m.sprites[(cd + 1) % 2048]])
        res = add_bob_img(t32, col, fx, fy)
        if res is not None:
            tx, ty, bid = res
            by_tall.setdefault(cd, []).append((col, fx, fy, tx, ty, bid))

    # Encode bobs.bank and bobs.tab
    bank = bytearray(); tab = bytearray()
    for b in bobs:
        h, wpx = b.shape; ww = wpx // 16
        assert ww == 1
        tab += struct.pack('>HHI', ww, h, len(bank))
        for mask in (False, True):
            for y in range(h):
                for p in range(BPP):
                    v = 0
                    for x in range(16):
                        px = int(b[y, x])
                        bit = (1 if px else 0) if mask else (px >> p) & 1
                        v = (v << 1) | bit
                    bank += struct.pack('>H', v)

    # Encode spr.lut v2: uint16 code_ofs[2048] + uint16 tall_ofs[1024] + entries[] (4 bytes each)
    code_ofs = [0xFFFF] * 2048
    tall_ofs = [0xFFFF] * 1024
    entries = bytearray()
    n_ents = 0
    for cd in sorted(by_code):
        code_ofs[cd] = n_ents
        lst = by_code[cd]
        for idx_i, (col, fx, fy, tx, ty, bid) in enumerate(lst):
            key = ((col & 15) << 2) | ((fy & 1) << 1) | (fx & 1)
            if idx_i == len(lst) - 1:
                key |= 0x80
            tx_ty = ((tx & 15) << 4) | (ty & 15)
            entries += struct.pack('>BBH', key, tx_ty, bid)
            n_ents += 1
    for cd in sorted(by_tall):
        tall_ofs[cd >> 1] = n_ents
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
    lut_bin = struct.pack('>2048H', *code_ofs) + struct.pack('>1024H', *tall_ofs) + bytes(entries)

    open(os.path.join(outdir, 'bobs.bank'), 'wb').write(bank)
    open(os.path.join(outdir, 'bobs.tab'), 'wb').write(tab)
    open(os.path.join(outdir, 'spr.lut'), 'wb').write(lut_bin)
    # Write the active stage's 16KB ed09 bank so the exe doesn't need all 64KB linked in
    bank_idx = stage // 2
    bank_data = m.bankrom[bank_idx * 0x4000:(bank_idx + 1) * 0x4000]
    open(os.path.join(outdir, 'bank.bin'), 'wb').write(bank_data)
    json.dump(dict(stage=stage, codes=len(by_code), tall_codes=len(by_tall), entries=n_ents, bobs=len(bobs),
                   bank_bytes=len(bank), lut_bytes=len(lut_bin), bpp=BPP),
              open(os.path.join(outdir, 'spr.json'), 'w'))
    print(f'stage {stage+1} live sprites ({BPP}bpp): {len(by_code)} 16x16 + {len(by_tall)} 16x32 codes, {n_ents} variants, '
          f'{len(bobs)} unique bobs, bobs.bank={len(bank)}B ({len(bank)//1024}KB chip), spr.lut={len(lut_bin)}B, bank.bin=16KB')

if __name__ == '__main__':
    main()
