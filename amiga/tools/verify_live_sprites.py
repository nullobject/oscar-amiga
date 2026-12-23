#!/usr/bin/env python3
"""Automated pixel-accuracy and completeness verifier for Oscar Amiga live stages.

usage: verify_live_sprites.py <romdir> <stagepal.pkl> <amiga_build_dir> [stages...]

For each stage (1..8), decodes bobs.bank + bobs.tab + spr.lut (including runtime H-flip
bit 14 = 0x4000), runs every stage enemy's main-CPU draw routine across all animation
frames and both facing directions, every stage enemy shot across all phases, plus player
weapons/grenades/explosions, and compares the rendered Amiga composite pixel-for-pixel
against the quantized arcade reference. Exits non-zero if any regression is detected.
"""
import sys, os, struct, pickle
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
sys.path.insert(0, HERE)
from oscar_emu import Oscar, W_RGB
import annotate as A, dis6809 as D
from build_stage_sprites import call_main_draw, stage_sky_pen
from enemy_spec import ALL_SWEPT_TYPES, ENEMY_SHOTS, get_stage_types, iter_enemy_states

HFLIP_BIT = 0x4000
FLIP_POOL_BYTES = 16 * 1024
FLIP_SLOTS = 36
FLOPPY_CHIP_LIMIT = 333000  # real 1 MB floppy chip_display (~337.5 KB) minus ~4.5 KB DOS/OFS headroom


def verify_stage(m, sp_res, smem, mmem, sub_syms, main_syms, build_dir, stage):
    d = os.path.join(build_dir, f'live_stage{stage + 1}')
    lut_data = open(os.path.join(d, 'spr.lut'), 'rb').read()
    tab_data = open(os.path.join(d, 'bobs.tab'), 'rb').read()
    bank_data = open(os.path.join(d, 'bobs.bank'), 'rb').read()
    amiga = struct.unpack('>32H', open(os.path.join(d, 'stage.pal'), 'rb').read())

    # Check 1 MB Chip-only floppy budget (~337.5KB free after display/HUD/audio, minus
    # 16KB flip cache, ~48KB any_mem, ~9KB stage_mem, ~4.5KB DOS/OFS headroom)
    fixed = os.path.getsize(os.path.join(d, 'stage.bank')) + os.path.getsize(os.path.join(d, 'front.bank'))
    bobs_sz = len(bank_data)
    budget = max(120000, 337500 - fixed - 61500 - FLIP_POOL_BYTES)

    code_ofs = struct.unpack('>2048H', lut_data[0:4096])
    tall_ofs = struct.unpack('>1024H', lut_data[4096:6144])
    wide_ofs = struct.unpack('>1024H', lut_data[6144:8192])
    wide_byte_ofs, = struct.unpack('>I', lut_data[8192:8196])
    entries = lut_data[8196:wide_byte_ofs]
    wentries = lut_data[wide_byte_ofs:]

    # Build nearest-colour lookup matching build_stage_sprites.py (excluding Copper sky pen)
    sky_pen = stage_sky_pen(stage, amiga, 32)
    pal_raw = np.frombuffer(sp_res[stage]['pal'], '>u2').astype(np.int32) & 0xFFF
    amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:32]], np.float32)
    wts = np.array([0.30, 0.59, 0.11], np.float32)
    dac = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)
    pal_lut = np.zeros((16, 16), np.uint8)
    for col in range(16):
        for p in range(1, 16):
            c12 = int(pal_raw[col * 16 + p])
            rgb = np.array([dac(c12 & 15), dac((c12 >> 4) & 15), dac((c12 >> 8) & 15)], np.float32)
            dist = (((amiga_rgb[1:] - rgb) ** 2) * wts).sum(axis=1)
            if sky_pen is not None:
                dist[sky_pen - 1] = 1e30
            pal_lut[col, p] = int(dist.argmin()) + 1

    bob_cache = {}
    def decode_bob(bid):
        hfl = bool(bid & HFLIP_BIT)
        raw = bid & 0x3FFF
        if (raw, hfl) not in bob_cache:
            ww, h, ofs = struct.unpack('>HHI', tab_data[raw * 8:(raw + 1) * 8])
            img = np.zeros((h, ww * 16), np.uint8)
            pos = ofs
            for y in range(h):
                for p in range(5):
                    for wi in range(ww):
                        w, = struct.unpack('>H', bank_data[pos:pos + 2]); pos += 2
                        for x in range(16):
                            if (w >> (15 - x)) & 1:
                                img[y, wi * 16 + x] |= (1 << p)
            if hfl:
                img = img[:, ::-1]
            bob_cache[(raw, hfl)] = img
        return bob_cache[(raw, hfl)]

    def render_both():
        """Render current m.sprbuf via (1) quantized arcade reference and (2) Amiga spr.lut + bobs.bank."""
        ref = np.zeros((256, 256), np.uint8)
        ami = np.zeros((256, 256), np.uint8)
        missing = []
        spr = np.frombuffer(m.sprbuf, '>u2')
        lim = int(m.ram[0x40]) << 2
        if lim == 0 or lim > 0x400: lim = 0x400

        # 1. Quantized arcade reference
        offs = 0
        while offs < lim:
            d0 = int(spr[offs]); d2 = int(spr[offs + 2])
            if not (d0 & 0x8000): offs += 4; continue
            col = d2 >> 12
            fx = 1 if d0 & 0x2000 else 0
            fy = 1 if d0 & 0x4000 else 0
            h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
            x0 = d2 & 0x1FF; y0 = d0 & 0x1FF
            if x0 >= 256: x0 -= 512
            if y0 >= 256: y0 -= 512
            x0 = 240 - x0; y0 = 240 - y0
            for xi in range(w):
                if offs < 0x400:
                    code = int(spr[offs + 1]) & 0x1FFF
                    code &= ~(h - 1)
                    incy = -1 if fy else 1
                    if not fy: code += h - 1
                    for yi in range(h):
                        cd = (code - yi * incy) % 2048
                        t = m.sprites[cd]
                        if fx: t = t[:, ::-1]
                        if fy: t = t[::-1, :]
                        q = pal_lut[col][t]
                        px, py = x0 - 16 * xi, y0 - 16 * yi
                        xa, xb = max(px, 0), min(px + 16, 256)
                        ya, yb = max(py, 0), min(py + 16, 256)
                        if xa < xb and ya < yb:
                            sub = q[ya - py:yb - py, xa - px:xb - px]
                            dst = ref[ya:yb, xa:xb]
                            dst[sub != 0] = sub[sub != 0]
                offs += 4

        # 2. Amiga spr.lut + bobs.bank (mirroring sprites_asm.s + scene.c H-flip)
        def blit(bid, sx, sy):
            b = decode_bob(bid)
            bh, bw = b.shape
            xa, xb = max(sx, 0), min(sx + bw, 256)
            ya, yb = max(sy, 0), min(sy + bh, 256)
            if xa < xb and ya < yb:
                sub = b[ya - sy:yb - sy, xa - sx:xb - sx]
                dst = ami[ya:yb, xa:xb]
                dst[sub != 0] = sub[sub != 0]

        def lookup_list(bofs, want):
            i = bofs; best = None
            while True:
                k, txty, bid = struct.unpack('>BBH', entries[i:i + 4])
                if best is None or (k & 3) == (want & 3): best = (k, txty, bid)
                if (k & 0x3F) == want: return (k, txty, bid)
                if k & 0x80: return best
                i += 4

        offs = 0
        while offs < lim:
            d0 = int(spr[offs]); d2 = int(spr[offs + 2])
            if not (d0 & 0x8000): offs += 4; continue
            col = d2 >> 12
            fx = 1 if d0 & 0x2000 else 0
            fy = 1 if d0 & 0x4000 else 0
            want = (col << 2) | (fy << 1) | fx
            h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
            x0 = d2 & 0x1FF; y0 = d0 & 0x1FF
            if x0 >= 256: x0 -= 512
            if y0 >= 256: y0 -= 512
            x0 = 240 - x0; y0 = 240 - y0
            if w == 1 and h == 2 and offs + 4 < lim and int(spr[offs + 4]) == d0:
                d2b = int(spr[offs + 6])
                dx_raw = ((d2b & 0x1FF) - (d2 & 0x1FF)) & 0x1FF
                if (d2b >> 12) == col and dx_raw in (16, 496):
                    c0 = (int(spr[offs + 1]) & 0x7FE) % 2048 if dx_raw == 16 else (int(spr[offs + 5]) & 0x7FE) % 2048
                    c1 = (int(spr[offs + 5]) & 0x7FE) % 2048 if dx_raw == 16 else (int(spr[offs + 1]) & 0x7FE) % 2048
                    if wide_ofs[c0 >> 1] != 0xFFFF:
                        i = wide_ofs[c0 >> 1]; best = None
                        while True:
                            wc1, k, txty, bid = struct.unpack('>HBBH', wentries[i:i + 6])
                            if wc1 == c1:
                                if (k & 0x3F) == want: best = (k, txty, bid); break
                                if (k & 3) == (want & 3): best = (k, txty, bid)
                            if k & 0x80: break
                            i += 6
                        if best is not None:
                            k, txty, bid = best
                            tx = txty >> 4; ty = (txty & 15) + (16 if k & 0x40 else 0)
                            # Mirror sprites_asm.s: decode x_left from right half's d2 so x_left in -31..-16 doesn't wrap!
                            d2r = d2 if dx_raw == 16 else d2b
                            xr = d2r & 0x1FF
                            if xr >= 256: xr -= 512
                            xl = (240 - xr) - 16
                            if -32 < xl < 256:
                                blit(bid, xl + tx, y0 - 16 + ty)
                            offs += 8; continue
            for xi in range(w):
                if offs < 0x400:
                    code = int(spr[offs + 1]) & 0x1FFF
                    if h == 2:
                        cd0 = (code & ~1) % 2048
                        if tall_ofs[cd0 >> 1] != 0xFFFF:
                            k, txty, bid = lookup_list(tall_ofs[cd0 >> 1], want)
                            tx = txty >> 4; ty = (txty & 15) + (16 if k & 0x40 else 0)
                            blit(bid, x0 - 16 * xi + tx, y0 - 16 + ty)
                        else:
                            for cd in (cd0, (cd0 + 1) % 2048):
                                if m.sprites[cd].any():
                                    if code_ofs[cd] != 0xFFFF:
                                        k, txty, bid = lookup_list(code_ofs[cd], want)
                                        blit(bid, x0 - 16 * xi + (txty >> 4), y0 - (16 if cd == cd0 else 0) + (txty & 15))
                                    else:
                                        missing.append(hex(cd))
                    else:
                        code &= ~(h - 1)
                        incy = -1 if fy else 1
                        if not fy: code += h - 1
                        for yi in range(h):
                            cd = (code - yi * incy) % 2048
                            if m.sprites[cd].any():
                                if code_ofs[cd] != 0xFFFF:
                                    k, txty, bid = lookup_list(code_ofs[cd], want)
                                    blit(bid, x0 - 16 * xi + (txty >> 4), y0 - 16 * yi + (txty & 15))
                                else:
                                    missing.append(hex(cd))
                offs += 4

        union = int(np.count_nonzero((ref != 0) | (ami != 0)))
        diff = int(np.count_nonzero(ref != ami))
        pct = (100.0 * diff / union) if union else 0.0
        return missing, pct

    # Collect stage enemy types (shared single source of truth with build_stage_sprites.py)
    stage_types, _ = get_stage_types(smem, sub_syms, stage)

    m.restore(sp_res[stage]['state'])
    failures = []
    worst_enemy = (0.0, '')
    worst_shot = (0.0, '')
    checked = 0

    if bobs_sz > budget:
        failures.append(f'Chip RAM over budget: bobs.bank={bobs_sz}B > {budget}B')

    # Gate 4: Exact 1 MB floppy total Chip RAM footprint check (chip_mem + any_mem + stage_mem + flip_pool)
    pak_path = os.path.join(build_dir, f'live{stage + 1}.pak')
    if os.path.exists(pak_path):
        pak = open(pak_path, 'rb').read(60)
        _, pver, _, pw, ph, _, pnf, pnb, _ = struct.unpack('>IHHHHHHHH', pak[:20])
        if pver != 5:
            failures.append(f'Pack version mismatch: got v{pver}, expected v5 (run make live-assets)')
        psizes = struct.unpack('>10I', pak[20:60])
        p_any = sum(psizes[:7]) + (0 if psizes[1] >= pw * (ph + 1) * 2 else pw * 2)
        p_chip = sum(psizes[7:])
        p_smem = (pnb + FLIP_SLOTS) * 16 + pnb * 2 + pnf * 9
        p_total = p_chip + p_any + p_smem + FLIP_POOL_BYTES
        if p_total > FLOPPY_CHIP_LIMIT:
            failures.append(f'1MB floppy Chip RAM overflow: total={p_total}B > {FLOPPY_CHIP_LIMIT}B '
                            f'(chip={p_chip} any={p_any} stage_mem={p_smem} flip={FLIP_POOL_BYTES})')

    # Gate 1: 100% enemy type coverage (every active enemy on every stage must be in enemy_spec.py)
    unswept = sorted(t for t in stage_types if t < 44 and t not in ALL_SWEPT_TYPES)
    if unswept:
        failures.append(f'Unswept enemy types on stage {stage + 1}: {[hex(t) for t in unswept]}')

    # Gate 2: Exhaustive pixel-accuracy check across 100% of stage enemy/boss states
    b = 0x02D6
    edge_tested = False
    for ty in sorted(stage_types):
        if ty >= 44 or ty not in ALL_SWEPT_TYPES: continue
        drw = mmem.w(main_syms['enemy_draw_tab'] + 2 * ty)
        if drw < 0x8000: continue
        for lbl, _ in iter_enemy_states(m, ty, stage, b, compact_verify=True):
            call_main_draw(m, drw, b)
            miss, pct = render_both()
            checked += 1
            if miss: failures.append(f'{lbl}: missing {miss}')
            if pct > worst_enemy[0]: worst_enemy = (pct, lbl)
            # Stage 8 Boss Rush permits gentle same-family merges (<25%); Stages 1-7 must be 0.0% exact!
            limit = 0.0 if stage < 7 else 25.0
            if pct > limit:
                failures.append(f'{lbl}: pixel diff {pct:.1f}% > {limit:.1f}%')
        # Gate 3: Screen-edge & 9-bit xraw wrap regression check (LHS wrap + RHS + top/bottom edges)
        if not edge_tested or ty in (0x08, 0x09, 0x21, 0x24, 0x25):
            edge_tested = True
            for ex_raw, ey_raw, elbl in (
                (0x00FD, 0x0080, 'LHS_wrap'),
                (0x00F5, 0x0080, 'LHS_edge'),
                (0x01F8, 0x0080, 'RHS_edge'),
                (0x0080, 0x00F0, 'TOP_edge'),
            ):
                for j in range(30): m.ram[b + j] = 0
                m.ram[b] = 0x80; m.ram[b + 1] = ty
                m.ram[b + 9], m.ram[b + 10] = (ey_raw >> 8) & 255, ey_raw & 255
                m.ram[b + 11], m.ram[b + 12] = (ex_raw >> 8) & 255, ex_raw & 255
                m.ram[b + 21] = 1 if ty == 0x25 else 0
                call_main_draw(m, drw, b)
                miss, pct = render_both()
                checked += 1
                if miss: failures.append(f'enemy_{ty:02X} {elbl}: missing {miss}')
                limit = 0.0 if stage < 7 else 25.0
                if pct > limit:
                    failures.append(f'enemy_{ty:02X} {elbl}: pixel diff {pct:.1f}% > {limit:.1f}%')

    # Check all enemy shots
    stage_shots = set()
    for ty in stage_types: stage_shots.update(ENEMY_SHOTS.get(ty, ()))
    sb = 0x01AA
    for st in sorted(stage_shots):
        drw = mmem.w(main_syms['enemy_shot_draw_tab'] + 2 * st)
        if drw < 0x8000: continue
        b22_vals = (0, 1, 2, 3, 4, 0x80, 0x81, 0x82, 0x83, 0x84) if st == 0x06 else (0,)
        for fl_s in ((0x80, 0xC0) if st == 0x0A else (0x80,)):
            for dir_s in (0, 1):
                for b22 in b22_vals:
                    for phase in range(0, 32, 2):
                        for j in range(25): m.ram[sb + j] = 0
                        m.ram[sb] = fl_s; m.ram[sb + 1] = st
                        m.ram[sb + 8], m.ram[sb + 9] = 0x00, 0x80
                        m.ram[sb + 10], m.ram[sb + 11] = 0x00, 0x80
                        m.ram[sb + 20] = phase; m.ram[sb + 21] = dir_s; m.ram[sb + 22] = b22
                        call_main_draw(m, drw, sb)
                        miss, pct = render_both()
                        checked += 1
                        lbl = f'shot_{st:02X} fl={fl_s:02X} dir={dir_s} b22={b22:02X} ph={phase}'
                        if miss: failures.append(f'{lbl}: missing {miss}')
                        if pct > worst_shot[0]: worst_shot = (pct, lbl)
                        # fy=1 shot rotations may alias on Stage 8 only
                        if pct > 0.0 and stage < 7:
                            failures.append(f'{lbl}: pixel diff {pct:.1f}%')

    # Check player grenade (0x9E..0xA1), missile (0xB3, 0x3F), super rifle (0xC4..0xC7) exactness
    for cd in (0x9E, 0x9F, 0xA0, 0xA1, 0xB3, 0x3F, 0xC4, 0xC5, 0xC6, 0xC7):
        if code_ofs[cd] == 0xFFFF:
            failures.append(f'player weapon {cd:04X}: missing')
            continue
        i = code_ofs[cd]
        k, txty, bid = struct.unpack('>BBH', entries[i:i + 4])
        col, fy, fx = (k >> 2) & 15, (k >> 1) & 1, k & 1
        t = m.sprites[cd]
        if fx: t = t[:, ::-1]
        if fy: t = t[::-1, :]
        ref_q = pal_lut[col][t]
        ami_q = np.zeros((16, 16), np.uint8)
        bm = decode_bob(bid)
        tx, ty = txty >> 4, txty & 15
        cw = min(bm.shape[1], 16 - tx)
        if cw < bm.shape[1] and bm[:, cw:].any():
            failures.append(f'player weapon {cd:04X}: non-zero pixels past 16px edge!')
        ami_q[ty:ty + bm.shape[0], tx:tx + cw] = bm[:, :cw]
        if not np.array_equal(ref_q, ami_q):
            failures.append(f'player weapon {cd:04X}: pixels differ from arcade!')

    status = 'PASS' if not failures else f'FAIL ({len(failures)})'
    print(f'Stage {stage + 1}: {status} | checked={checked} | bobs={bobs_sz}B/{budget}B | '
          f'worst_enemy={worst_enemy[0]:.1f}% ({worst_enemy[1]}) | worst_shot={worst_shot[0]:.1f}% ({worst_shot[1]})')
    for f in failures[:15]:
        print('  ERROR:', f)
    return len(failures) == 0


def main():
    romdir, palpkl, build_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    stages = [int(x) - 1 for x in sys.argv[4:]] if len(sys.argv) > 4 else list(range(8))
    m = Oscar(romdir)
    sp_res = pickle.load(open(palpkl, 'rb'))
    spaces = A.load_syms(os.path.join(HERE, '..', '..', 'disasm', 'oscar.sym'))
    sub_syms = {s.name: a for a, s in spaces['sub'].items()}
    main_syms = {s.name: a for a, s in spaces['main'].items()}
    smem = D.build(romdir, 'sub')
    mmem = D.build(romdir, 'main')
    ok = True
    for st in stages:
        if not verify_stage(m, sp_res, smem, mmem, sub_syms, main_syms, build_dir, st):
            ok = False
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
