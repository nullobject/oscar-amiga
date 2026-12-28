#!/usr/bin/env python3
"""Generate Arcade-vs-Amiga visual inspection atlases for Oscar Amiga stages.

usage: atlas.py <romdir> <stagepal.pkl> <amiga_build_dir> <outdir> [stages...]

Reads built stage assets in <amiga_build_dir>/live_stage1..8/ and writes PNG
atlases into <outdir> (typically ../out/atlas, which is gitignored):
  - atlas-sprites-s<N>.png : 2x side-by-side (LEFT = ARCADE | RIGHT = AMIGA)
                             bosses, enemies, shots, pickups, lifts, explosions,
                             and player/armor/PCU sprites with pixel-diff stats.
  - atlas-tiles-s<N>.png   : 2x stage.bank unique 16x16 tiles, 32-colour palette
                             swatches, and front.bank foreground-priority masks.
  - atlas-stages.png       : All 8 stages in-context gameplay (ARCADE | AMIGA)
                             with palette swatches and mean RGB error.
"""
import json
import os
import pickle
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
sys.path.insert(0, HERE)
import annotate as A
import dis6809 as D
from oscar_emu import Oscar, W_RGB
from build_stage_sprites import call_main_draw
from enemy_spec import ALL_SWEPT_TYPES, ENEMY_SHOTS, get_stage_types, iter_enemy_states

HFLIP_BIT = 0x4000
BG_CARD = (26, 28, 36)
BG_PAGE = (18, 20, 26)
HDR_BG = (38, 44, 58)
BORDER = (58, 64, 80)
BOSS_SET = {0x0E, 0x0F, 0x20, 0x21, 0x23, 0x24, 0x25, 0x26}


def dac(v):
    return W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)


def decode_tiles_bank(bank_data, n_tiles, bpp):
    """Decode stage.bank interleaved bitplanes -> (n_tiles, 16, 16) uint8."""
    raw = np.frombuffer(bank_data, '>u2').reshape(n_tiles, 16, bpp)
    bits = ((raw[:, :, :, None] >> np.arange(15, -1, -1, dtype=np.uint16)) & 1).astype(np.uint8)
    weights = (1 << np.arange(bpp, dtype=np.uint8))[None, None, :, None]
    return (bits * weights).sum(axis=2, dtype=np.uint8)


def decode_front_masks(fbank_data, n_fronts, bpp):
    """Decode front.bank repeated row masks -> (n_fronts, 16, 16) bool."""
    raw = np.frombuffer(fbank_data, '>u2').reshape(n_fronts, 16, bpp)[:, :, 0]
    bits = (raw[:, :, None] >> np.arange(15, -1, -1, dtype=np.uint16)) & 1
    return bits.astype(bool)


class StageAssets:
    """Decoded Amiga assets + arcade palette LUTs for one stage."""

    def __init__(self, build_dir, sp_res, stage):
        self.stage = stage
        self.dir = os.path.join(build_dir, f'live_stage{stage + 1}')
        st_json = json.load(open(os.path.join(self.dir, 'stage.json')))
        self.w = st_json['w']
        self.h = st_json['h']
        self.bpp = st_json['bpp']
        self.ncol = 1 << self.bpp
        self.n_tiles = st_json['tiles']
        self.n_fronts = st_json['fronts']

        self.amiga_words = struct.unpack('>32H', open(os.path.join(self.dir, 'stage.pal'), 'rb').read())
        self.amiga_rgb = np.array(
            [[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in self.amiga_words[:self.ncol]],
            np.uint8,
        )

        pal_raw = np.frombuffer(sp_res[stage]['pal'], '>u2').astype(np.int32) & 0xFFF
        self.arc_pal_rgb = np.stack(
            [dac(pal_raw & 15), dac((pal_raw >> 4) & 15), dac((pal_raw >> 8) & 15)], axis=1
        ).astype(np.uint8)

        # Quantized arcade -> Amiga index LUT (for pixel-exact diff % matching verify_live_sprites.py)
        amiga_f = self.amiga_rgb[1:].astype(np.float32)
        wts = np.array([0.30, 0.59, 0.11], np.float32)
        self.pal_lut = np.zeros((16, 16), np.uint8)
        for col in range(16):
            for p in range(1, 16):
                rgb = self.arc_pal_rgb[col * 16 + p].astype(np.float32)
                self.pal_lut[col, p] = int((((amiga_f - rgb) ** 2) * wts).sum(axis=1).argmin()) + 1

        self.lut_data = open(os.path.join(self.dir, 'spr.lut'), 'rb').read()
        self.tab_data = open(os.path.join(self.dir, 'bobs.tab'), 'rb').read()
        self.bank_data = open(os.path.join(self.dir, 'bobs.bank'), 'rb').read()
        self.code_ofs = struct.unpack('>2048H', self.lut_data[0:4096])
        self.tall_ofs = struct.unpack('>1024H', self.lut_data[4096:6144])
        self.wide_ofs = struct.unpack('>1024H', self.lut_data[6144:8192])
        self.wide_byte_ofs, = struct.unpack('>I', self.lut_data[8192:8196])
        self.entries = self.lut_data[8196:self.wide_byte_ofs]
        self.wentries = self.lut_data[self.wide_byte_ofs:]
        self.num_bobs = len(self.tab_data) // 8
        self._bob_cache = {}

    def decode_bob(self, bid):
        hfl = bool(bid & HFLIP_BIT)
        raw = bid & 0x3FFF
        key = (raw, hfl)
        if key not in self._bob_cache:
            ww, bh, ofs = struct.unpack('>HHI', self.tab_data[raw * 8:(raw + 1) * 8])
            plane_words = np.frombuffer(
                self.bank_data, '>u2', count=bh * self.bpp * ww, offset=ofs
            ).reshape(bh, self.bpp, ww)
            bits = ((plane_words[:, :, :, None] >> np.arange(15, -1, -1, dtype=np.uint16)) & 1).astype(np.uint8)
            weights = (1 << np.arange(self.bpp, dtype=np.uint8))[None, :, None, None]
            img = (bits * weights).sum(axis=1, dtype=np.uint8).reshape(bh, ww * 16)
            if hfl:
                img = img[:, ::-1]
            self._bob_cache[key] = img
        return self._bob_cache[key]

    def lookup_list(self, bofs, want):
        i = bofs
        best = None
        while True:
            k, txty, bid = struct.unpack('>BBH', self.entries[i:i + 4])
            if best is None or (k & 3) == (want & 3):
                best = (k, txty, bid)
            if (k & 0x3F) == want:
                return (k, txty, bid)
            if k & 0x80:
                return best
            i += 4

    def render_sprbuf_pair(self, m):
        """Render current m.sprbuf to:
        - arc_rgb (256, 256, 3) + arc_mask (256, 256) bool (true 12-bit arcade RGB)
        - ref_q (256, 256) uint8 (quantized arcade indices, for diff %)
        - ami_idx (256, 256) uint8 (Amiga decoded indices)
        """
        arc_rgb = np.zeros((256, 256, 3), np.uint8)
        arc_mask = np.zeros((256, 256), bool)
        ref_q = np.zeros((256, 256), np.uint8)
        ami_idx = np.zeros((256, 256), np.uint8)

        spr = np.frombuffer(m.sprbuf, '>u2')
        lim = int(m.ram[0x40]) << 2
        if lim == 0 or lim > 0x400:
            lim = 0x400

        # 1. Arcade reference (true RGB + quantized indices)
        offs = 0
        while offs < lim:
            d0 = int(spr[offs]); d2 = int(spr[offs + 2])
            if not (d0 & 0x8000):
                offs += 4; continue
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
                    code = (int(spr[offs + 1]) & 0x1FFF) & ~(h - 1)
                    incy = -1 if fy else 1
                    if not fy:
                        code += h - 1
                    for yi in range(h):
                        cd = (code - yi * incy) % 2048
                        t = m.sprites[cd]
                        if fx: t = t[:, ::-1]
                        if fy: t = t[::-1, :]
                        px, py = x0 - 16 * xi, y0 - 16 * yi
                        xa, xb = max(px, 0), min(px + 16, 256)
                        ya, yb = max(py, 0), min(py + 16, 256)
                        if xa < xb and ya < yb:
                            sub_t = t[ya - py:yb - py, xa - px:xb - px]
                            nz = sub_t != 0
                            if nz.any():
                                arc_rgb[ya:yb, xa:xb][nz] = self.arc_pal_rgb[col * 16 + sub_t[nz]]
                                arc_mask[ya:yb, xa:xb][nz] = True
                                ref_q[ya:yb, xa:xb][nz] = self.pal_lut[col][sub_t[nz]]
                offs += 4

        # 2. Amiga spr.lut + bobs.bank
        def blit(bid, sx, sy):
            b = self.decode_bob(bid)
            bh, bw = b.shape
            xa, xb = max(sx, 0), min(sx + bw, 256)
            ya, yb = max(sy, 0), min(sy + bh, 256)
            if xa < xb and ya < yb:
                sub = b[ya - sy:yb - sy, xa - sx:xb - sx]
                nz = sub != 0
                if nz.any():
                    ami_idx[ya:yb, xa:xb][nz] = sub[nz]

        offs = 0
        while offs < lim:
            d0 = int(spr[offs]); d2 = int(spr[offs + 2])
            if not (d0 & 0x8000):
                offs += 4; continue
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
                    if self.wide_ofs[c0 >> 1] != 0xFFFF:
                        i = self.wide_ofs[c0 >> 1]; best = None
                        while True:
                            wc1, k, txty, bid = struct.unpack('>HBBH', self.wentries[i:i + 6])
                            if wc1 == c1:
                                if (k & 0x3F) == want: best = (k, txty, bid); break
                                if (k & 3) == (want & 3): best = (k, txty, bid)
                            if k & 0x80: break
                            i += 6
                        if best is not None:
                            k, txty, bid = best
                            tx = txty >> 4; ty = (txty & 15) + (16 if k & 0x40 else 0)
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
                        if self.tall_ofs[cd0 >> 1] != 0xFFFF:
                            k, txty, bid = self.lookup_list(self.tall_ofs[cd0 >> 1], want)
                            tx = txty >> 4; ty = (txty & 15) + (16 if k & 0x40 else 0)
                            blit(bid, x0 - 16 * xi + tx, y0 - 16 + ty)
                        else:
                            for cd in (cd0, (cd0 + 1) % 2048):
                                if m.sprites[cd].any() and self.code_ofs[cd] < 0xFFFE:
                                    k, txty, bid = self.lookup_list(self.code_ofs[cd], want)
                                    blit(bid, x0 - 16 * xi + (txty >> 4), y0 - (16 if cd == cd0 else 0) + (txty & 15))
                    else:
                        code &= ~(h - 1); incy = -1 if fy else 1
                        if not fy: code += h - 1
                        for yi in range(h):
                            cd = (code - yi * incy) % 2048
                            if m.sprites[cd].any() and self.code_ofs[cd] < 0xFFFE:
                                k, txty, bid = self.lookup_list(self.code_ofs[cd], want)
                                blit(bid, x0 - 16 * xi + (txty >> 4), y0 - 16 * yi + (txty & 15))
                offs += 4

        union = int(np.count_nonzero((ref_q != 0) | (ami_idx != 0)))
        diff = int(np.count_nonzero(ref_q != ami_idx))
        diff_pct = (100.0 * diff / union) if union else 0.0
        return arc_rgb, arc_mask, ami_idx, diff_pct


def draw_palette_strip(dr, amiga_rgb, x0, y0, sw=12, sh=12):
    for i, c in enumerate(amiga_rgb):
        x = x0 + i * (sw + 1)
        dr.rectangle([x, y0, x + sw - 1, y0 + sh - 1], fill=tuple(int(v) for v in c), outline=(12, 14, 18))


def crop_pair(arc_rgb, arc_mask, ami_idx, amiga_rgb, pad=2):
    ami_mask = ami_idx != 0
    both = arc_mask | ami_mask
    ys, xs = np.nonzero(both)
    if len(ys) == 0:
        z = np.full((16, 16, 3), BG_CARD, np.uint8)
        return z, z
    y0, y1 = max(0, int(ys.min()) - pad), min(256, int(ys.max()) + 1 + pad)
    x0, x1 = max(0, int(xs.min()) - pad), min(256, int(xs.max()) + 1 + pad)
    h, w = y1 - y0, x1 - x0
    a = np.full((h, w, 3), BG_CARD, np.uint8)
    am = arc_mask[y0:y1, x0:x1]
    a[am] = arc_rgb[y0:y1, x0:x1][am]
    o = np.full((h, w, 3), BG_CARD, np.uint8)
    om = ami_mask[y0:y1, x0:x1]
    o[om] = amiga_rgb[ami_idx[y0:y1, x0:x1][om]]
    return a, o


def make_sprite_atlas(m, sp_res, smem, mmem, sub_syms, main_syms, assets, play0_blob, out_path):
    """Build 2x side-by-side (ARCADE | AMIGA) sprite atlas for one stage."""
    stage = assets.stage
    stage_types, _ = get_stage_types(smem, sub_syms, stage)
    m.restore(sp_res[stage]['state'])
    b = 0x02D6

    bosses, enemies, others = [], [], []

    for ty in sorted(stage_types):
        if ty >= 44 or ty not in ALL_SWEPT_TYPES:
            continue
        drw = mmem.w(main_syms['enemy_draw_tab'] + 2 * ty)
        if drw < 0x8000:
            continue
        best = (-1, None)
        worst = (-1.0, None)
        for lbl, dir_b in iter_enemy_states(m, ty, stage, b, compact_verify=True):
            if dir_b != 0x00:
                continue
            call_main_draw(m, drw, b)
            arc_rgb, arc_mask, ami_idx, pct = assets.render_sprbuf_pair(m)
            nz = int(arc_mask.sum())
            if nz > best[0]:
                best = (nz, (arc_rgb, arc_mask, ami_idx, pct))
            if pct > worst[0]:
                worst = (pct, (arc_rgb, arc_mask, ami_idx, pct))
        if best[1] is None:
            continue
        chosen = worst[1] if worst[0] >= 5.0 else best[1]
        a_im, o_im = crop_pair(chosen[0], chosen[1], chosen[2], assets.amiga_rgb)
        pct = chosen[3]
        cat_list = bosses if ty in BOSS_SET else enemies
        tag = 'BOSS' if ty in BOSS_SET else 'ENEMY'
        lbl = f'{tag} 0x{ty:02X}' + (f'  diff={pct:.1f}%' if pct > 0.0 else '  0%')
        cat_list.append((lbl, a_im, o_im, pct))

    # Enemy shots
    stage_shots = set()
    for ty in stage_types:
        stage_shots.update(ENEMY_SHOTS.get(ty, ()))
    sb = 0x01AA
    for st in sorted(stage_shots):
        drw = mmem.w(main_syms['enemy_shot_draw_tab'] + 2 * st)
        if drw < 0x8000:
            continue
        best = (-1, None)
        for ph in (0, 4, 8, 12):
            for j in range(25): m.ram[sb + j] = 0
            m.ram[sb] = 0x80; m.ram[sb + 1] = st
            m.ram[sb + 8], m.ram[sb + 9] = 0x00, 0x80
            m.ram[sb + 10], m.ram[sb + 11] = 0x00, 0x80
            m.ram[sb + 20] = ph
            call_main_draw(m, drw, sb)
            arc_rgb, arc_mask, ami_idx, pct = assets.render_sprbuf_pair(m)
            nz = int(arc_mask.sum())
            if nz > best[0]:
                best = (nz, (arc_rgb, arc_mask, ami_idx, pct))
        if best[1] is not None:
            a_im, o_im = crop_pair(best[1][0], best[1][1], best[1][2], assets.amiga_rgb)
            pct = best[1][3]
            others.append((f'SHOT 0x{st:02X}' + (f' {pct:.0f}%' if pct > 0 else ' 0%'), a_im, o_im, pct))

    # Pickups 1..8 (spawn on clean play0 state and keep only pickup codes so lifts/edges on Stages 6-7 never interfere)
    pk_blob = play0_blob if play0_blob is not None else sp_res[stage]['state']
    for pk in range(1, 9):
        m.restore(pk_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
        for j in range(16): m.ram[0x02D6 + 30 * j] = 0
        pb = 0x02D6 + 30 * 16
        for j in range(30): m.ram[pb + j] = 0
        m.ram[pb] = 0x84; m.ram[pb + 2] = pk
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 64
        m.ram[pb + 3], m.ram[pb + 4] = (y >> 8) & 255, y & 255
        m.ram[pb + 6], m.ram[pb + 7] = (x >> 8) & 255, x & 255
        m.in0 = 0xFF
        m.run_frame()
        spr = bytearray(m.sprbuf)
        for k in range(256):
            d0 = (spr[k * 8] << 8) | spr[k * 8 + 1]
            cd = ((spr[k * 8 + 2] << 8) | spr[k * 8 + 3]) & 0x1FFF
            if (d0 & 0x8000) and not (0x4C8 <= cd <= 0x4E5):
                spr[k * 8] &= 0x7F
        m.sprbuf = bytes(spr)
        arc_rgb, arc_mask, ami_idx, pct = assets.render_sprbuf_pair(m)
        a_im, o_im = crop_pair(arc_rgb, arc_mask, ami_idx, assets.amiga_rgb)
        others.append((f'PICKUP {pk} {pct:.0f}%', a_im, o_im, pct))

    # Lift (Stages 5-8)
    if stage >= 4:
        a_lift = np.full((16, 32, 3), BG_CARD, np.uint8)
        o_lift = np.full((16, 32, 3), BG_CARD, np.uint8)
        for idx_l, cd in enumerate((0x026C, 0x026D)):
            t = m.sprites[cd]
            nz = t != 0
            a_lift[:, idx_l * 16:(idx_l + 1) * 16][nz] = assets.arc_pal_rgb[5 * 16 + t[nz]]
            if assets.code_ofs[cd] < 0xFFFE:
                _, txty, bid = assets.lookup_list(assets.code_ofs[cd], 5 << 2)
                bm = assets.decode_bob(bid)
                tx, ty = txty >> 4, txty & 15
                cw = min(bm.shape[1], 16 - tx)
                sub = bm[:, :cw]
                on = sub != 0
                o_lift[ty:ty + bm.shape[0], idx_l * 16 + tx:idx_l * 16 + tx + cw][on] = assets.amiga_rgb[sub[on]]
        others.append(('LIFT', a_lift, o_lift, 0.0))

    # 4-quadrant explosion (0x0267)
    a_exp = np.full((32, 32, 3), BG_CARD, np.uint8)
    o_exp = np.full((32, 32, 3), BG_CARD, np.uint8)
    ref_e = np.zeros((32, 32), np.uint8)
    ami_e = np.zeros((32, 32), np.uint8)
    for qx, fx in ((0, 0), (16, 1)):
        for qy, fy in ((0, 0), (16, 1)):
            t = m.sprites[0x0267]
            if fx: t = t[:, ::-1]
            if fy: t = t[::-1, :]
            nz = t != 0
            a_exp[qy:qy + 16, qx:qx + 16][nz] = assets.arc_pal_rgb[3 * 16 + t[nz]]
            ref_e[qy:qy + 16, qx:qx + 16][nz] = assets.pal_lut[3][t[nz]]
            want = (3 << 2) | (fy << 1) | fx
            _, txty, bid = assets.lookup_list(assets.code_ofs[0x0267], want)
            bm = assets.decode_bob(bid)
            tx, ty = txty >> 4, txty & 15
            cw = min(bm.shape[1], 16 - tx)
            sub = bm[:, :cw]
            on = sub != 0
            o_exp[qy + ty:qy + ty + bm.shape[0], qx + tx:qx + tx + cw][on] = assets.amiga_rgb[sub[on]]
            ami_e[qy + ty:qy + ty + bm.shape[0], qx + tx:qx + tx + cw][on] = sub[on]
    eu = int(np.count_nonzero((ref_e != 0) | (ami_e != 0)))
    epct = (100.0 * int(np.count_nonzero(ref_e != ami_e)) / eu) if eu else 0.0
    others.append((f'EXPLOSION {epct:.0f}%', a_exp, o_exp, epct))

    # Player & Armor + PCU
    if play0_blob is not None:
        for plbl, armor, pcu in (('PLAYER', False, False), ('ARMOR+PCU', True, True)):
            m.restore(play0_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
            for k in range(16): m.ram[0x02D6 + 30 * k] = 0
            m.ram[0x6A] = 0xFF
            if armor:
                m.ram[0x9B] = 1; m.ram[0x91] = 5
                for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
            if pcu:
                m.ram[0x91] = 4; m.ram[0x69] = 0
                for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
            for f in range(4): m.in0 = 0xFF; m.run_frame()
            arc_rgb, arc_mask, ami_idx, pct = assets.render_sprbuf_pair(m)
            a_im, o_im = crop_pair(arc_rgb, arc_mask, ami_idx, assets.amiga_rgb)
            others.append((plbl, a_im, o_im, pct))

    def render_section(group, cell_w, cell_h, cols, title):
        if not group:
            return None
        rows = (len(group) + cols - 1) // cols
        hdr = 26; lbl_h = 20
        W = cols * cell_w
        H = hdr + rows * (cell_h + lbl_h)
        im = Image.new('RGB', (W, H), BG_PAGE)
        dr = ImageDraw.Draw(im)
        dr.rectangle([0, 0, W, hdr - 1], fill=HDR_BG)
        dr.text((10, 7), title, fill=(238, 242, 255))
        half_w = (cell_w - 14) // 2
        for i, (lbl, a_im, o_im, pct) in enumerate(group):
            r, c = divmod(i, cols)
            x0 = c * cell_w; y0 = hdr + r * (cell_h + lbl_h)
            outline = (200, 90, 90) if pct >= 25.0 else BORDER
            dr.rectangle([x0 + 2, y0 + 2, x0 + cell_w - 3, y0 + cell_h + lbl_h - 3],
                         fill=BG_CARD, outline=outline)
            # Subtle divider between ARCADE (left) and AMIGA (right)
            mid_x = x0 + cell_w // 2
            dr.line([(mid_x, y0 + 6), (mid_x, y0 + cell_h - 4)], fill=(44, 48, 60))
            s = 2
            while (a_im.shape[1] * s > half_w - 4 or a_im.shape[0] * s > cell_h - 10) and s > 1:
                s -= 1
            for slot, arr in enumerate((a_im, o_im)):
                sp = Image.fromarray(arr).resize((arr.shape[1] * s, arr.shape[0] * s), Image.NEAREST)
                sx = x0 + 5 + slot * (half_w + 4) + (half_w - sp.width) // 2
                sy = y0 + (cell_h - sp.height) // 2
                im.paste(sp, (sx, sy))
            txt_col = (255, 160, 140) if pct >= 25.0 else (220, 228, 240)
            dr.text((x0 + 8, y0 + cell_h + 2), lbl, fill=txt_col)
        return im

    boss_cols = min(max(len(bosses), 1), 2)
    page_w = 1280
    secs = []
    if bosses:
        secs.append(render_section(bosses, page_w // boss_cols, 190, boss_cols,
                                   'BOSSES  (LEFT = ARCADE  |  RIGHT = AMIGA)'))
    if enemies:
        secs.append(render_section(enemies, page_w // 6, 108, 6,
                                   f'ENEMIES  ({len(enemies)} types,  LEFT = ARCADE  |  RIGHT = AMIGA)'))
    if others:
        secs.append(render_section(others, page_w // 6, 92, 6,
                                   'SHOTS, PICKUPS, LIFTS, EXPLOSION & PLAYER  (LEFT = ARCADE  |  RIGHT = AMIGA)'))

    top_h = 42
    total_h = top_h + sum(s.height for s in secs)
    page = Image.new('RGB', (page_w, total_h), BG_PAGE)
    dr = ImageDraw.Draw(page)
    dr.rectangle([0, 0, page_w, top_h - 1], fill=(28, 32, 44))
    dr.text((10, 6),
            f'OSCAR STAGE {stage + 1} SPRITE ATLAS  ({assets.num_bobs} unique bobs, '
            f'{len(assets.bank_data) // 1024} KB chip, {assets.bpp}bpp)',
            fill=(245, 248, 255))
    draw_palette_strip(dr, assets.amiga_rgb, 10, 23, sw=12, sh=12)
    y = top_h
    for s in secs:
        page.paste(s, (0, y))
        y += s.height
    page.save(out_path)


def make_tile_atlas(assets, out_path):
    """Build 2x stage.bank tile sheet + front.bank foreground-mask sheet."""
    tiles = decode_tiles_bank(
        open(os.path.join(assets.dir, 'stage.bank'), 'rb').read(),
        assets.n_tiles,
        assets.bpp,
    )
    fmasks = decode_front_masks(
        open(os.path.join(assets.dir, 'front.bank'), 'rb').read(),
        assets.n_fronts,
        assets.bpp,
    )
    ftab = struct.unpack(f'>{assets.n_fronts}H', open(os.path.join(assets.dir, 'front.tab'), 'rb').read())

    cols = 16
    cell = 40  # 32x32 tile (2x) + 8px padding
    lbl_h = 12
    W = cols * cell + 16

    # Section 1: stage.bank tiles (skip blank id 0? Keep id 0..N-1 so indices match stage.map!)
    t_rows = (assets.n_tiles + cols - 1) // cols
    t_h = 26 + t_rows * (cell + lbl_h) + 8

    # Section 2: front.bank priority masks (ids 1..n_fronts-1)
    n_f = max(0, assets.n_fronts - 1)
    f_rows = (n_f + cols - 1) // cols if n_f else 0
    f_h = (26 + f_rows * (cell + lbl_h) + 8) if n_f else 0

    top_h = 44
    page = Image.new('RGB', (W, top_h + t_h + f_h), BG_PAGE)
    dr = ImageDraw.Draw(page)
    dr.rectangle([0, 0, W, top_h - 1], fill=(28, 32, 44))
    dr.text((10, 6),
            f'OSCAR STAGE {assets.stage + 1} TILE & FRONT-MASK ATLAS  '
            f'({assets.n_tiles} tiles = {assets.n_tiles * 16 * assets.bpp * 2 // 1024} KB, '
            f'{n_f} front masks = {assets.n_fronts * 16 * assets.bpp * 2 // 1024} KB)',
            fill=(245, 248, 255))
    draw_palette_strip(dr, assets.amiga_rgb, 10, 24, sw=12, sh=12)

    # Tiles section
    y = top_h
    dr.rectangle([0, y, W, y + 23], fill=HDR_BG)
    dr.text((10, y + 6), f'STAGE.BANK TILES (2x, 0..{assets.n_tiles - 1})', fill=(238, 242, 255))
    y += 26
    for i in range(assets.n_tiles):
        r, c = divmod(i, cols)
        x0 = 8 + c * cell
        y0 = y + r * (cell + lbl_h)
        rgb = assets.amiga_rgb[tiles[i]]
        sp = Image.fromarray(rgb).resize((32, 32), Image.NEAREST)
        dr.rectangle([x0 + 3, y0 + 1, x0 + 36, y0 + 34], outline=BORDER)
        page.paste(sp, (x0 + 4, y0 + 2))
        dr.text((x0 + 4, y0 + 36), f'{i:03d}', fill=(165, 175, 195))

    # Front masks section
    if n_f:
        y = top_h + t_h
        dr.rectangle([0, y, W, y + 23], fill=HDR_BG)
        dr.text((10, y + 6),
                f'FRONT.BANK FOREGROUND-PRIORITY MASKS (2x, bright = in front of sprites, dimmed = behind)',
                fill=(238, 242, 255))
        y += 26
        for idx in range(n_f):
            fid = idx + 1
            r, c = divmod(idx, cols)
            x0 = 8 + c * cell
            y0 = y + r * (cell + lbl_h)
            tid = ftab[fid]
            rgb = assets.amiga_rgb[tiles[tid]].astype(np.float32)
            fm = fmasks[fid]
            solid = bool(fm.all())
            # Dim background pixels and gently tint them blue-slate so front pixels pop clearly
            vis = np.where(fm[:, :, None], rgb, rgb * 0.25 + np.array([12.0, 18.0, 32.0]))
            sp = Image.fromarray(np.clip(vis, 0, 255).astype(np.uint8)).resize((32, 32), Image.NEAREST)
            outline = (90, 200, 140) if solid else (90, 165, 240)
            dr.rectangle([x0 + 3, y0 + 1, x0 + 36, y0 + 34], outline=outline)
            page.paste(sp, (x0 + 4, y0 + 2))
            dr.text((x0 + 4, y0 + 36), f'F{fid:02d}{"S" if solid else ""}', fill=outline)

    page.save(out_path)


def make_stages_overview(m, sp_res, build_dir, out_path):
    """Render all 8 stages side-by-side (LEFT = ARCADE | RIGHT = AMIGA)."""
    cards = []
    for st in range(8):
        assets = StageAssets(build_dir, sp_res, st)
        tiles = decode_tiles_bank(
            open(os.path.join(assets.dir, 'stage.bank'), 'rb').read(),
            assets.n_tiles,
            assets.bpp,
        )
        fmasks = decode_front_masks(
            open(os.path.join(assets.dir, 'front.bank'), 'rb').read(),
            assets.n_fronts,
            assets.bpp,
        )
        smap = np.frombuffer(open(os.path.join(assets.dir, 'stage.map'), 'rb').read(), '>u2').reshape(assets.h, assets.w)
        sfront = np.frombuffer(open(os.path.join(assets.dir, 'stage.front'), 'rb').read(), '>u2').reshape(assets.h, assets.w)

        # Advance briefly into the stage so enemies & player are active in-frame
        # (clear attract/death flags so Stage 4's saved state stays on Stage 4)
        m.restore(sp_res[st]['state'])
        m.dsw1 = 0xBF
        m.ram[0x15] = 0x80
        m.ram[0x7B] &= 0x7F
        m.ram[0x28] = 0
        for i in range(25):
            bits = (0x08 if st < 5 else 0x04) | (0x10 if i % 6 < 3 else 0)
            m.in0 = 0xFF ^ bits
            m.run_frame()

        arc_full = m.frame_rgb(layers=('bg', 'spr', 'fg'))[0]  # (240, 256, 3) = img[8:248]
        sx = (int(m.ram[0x87]) << 8) | int(m.ram[0x88])
        sy = (int(m.ram[0x84]) << 8) | int(m.ram[0x85])

        # Render Amiga playfield (background tiles -> sprites -> front tile pixels)
        ami_pf = np.zeros((256, 256), np.uint8)
        for py in range(256):
            wy = sy + py
            tr = (wy >> 4) % assets.h
            ly = wy & 15
            for c_off in range(17):
                wx0 = (sx & ~15) + c_off * 16
                tc = (wx0 >> 4) % assets.w
                dx = wx0 - sx
                xa, xb = max(dx, 0), min(dx + 16, 256)
                if xa < xb:
                    ami_pf[py, xa:xb] = tiles[smap[tr, tc], ly, xa - dx:xb - dx]

        _, _, ami_spr, _ = assets.render_sprbuf_pair(m)
        sm = ami_spr != 0
        ami_pf[sm] = ami_spr[sm]

        # Re-apply foreground priority tile pixels over sprites
        for py in range(256):
            wy = sy + py
            tr = (wy >> 4) % assets.h
            ly = wy & 15
            for c_off in range(17):
                wx0 = (sx & ~15) + c_off * 16
                tc = (wx0 >> 4) % assets.w
                fid = int(sfront[tr, tc])
                if fid == 0:
                    continue
                dx = wx0 - sx
                xa, xb = max(dx, 0), min(dx + 16, 256)
                if xa < xb:
                    fm = fmasks[fid, ly, xa - dx:xb - dx]
                    if fm.any():
                        ami_pf[py, xa:xb][fm] = tiles[smap[tr, tc], ly, xa - dx:xb - dx][fm]

        # Crop playfield rows matching Amiga split-HUD playfield (lines 16..224 of vis[0:240])
        y0, y1 = 16, 224
        arc_crop = arc_full[y0:y1]
        ami_crop = assets.amiga_rgb[ami_pf[8:248][y0:y1]]
        err = float(np.abs(arc_crop.astype(np.float32) - ami_crop.astype(np.float32)).mean())

        strip = np.hstack([arc_crop, ami_crop])
        card = Image.new('RGB', (strip.shape[1], strip.shape[0] + 34), (24, 26, 34))
        card.paste(Image.fromarray(strip), (0, 34))
        dr = ImageDraw.Draw(card)
        dr.rectangle([0, 0, card.width, 33], fill=HDR_BG)
        dr.text((8, 4),
                f'Stage {st + 1}   LEFT = ARCADE  |  RIGHT = AMIGA   mean RGB err = {err:.2f}/255',
                fill=(235, 240, 250))
        draw_palette_strip(dr, assets.amiga_rgb, 8, 18, sw=11, sh=11)
        cards.append((st + 1, err, card))

    cols = 2
    cw, ch = cards[0][2].size
    rows = (len(cards) + cols - 1) // cols
    im = Image.new('RGB', (cols * cw + 12, rows * (ch + 6) + 6), BG_PAGE)
    for i, (_, _, card) in enumerate(cards):
        im.paste(card, (4 + (i % cols) * (cw + 4), 4 + (i // cols) * (ch + 6)))
    im.save(out_path)
    mean_err = sum(e for _, e, _ in cards) / len(cards)
    print(f'stages:  {len(cards)} stages -> {out_path} (mean RGB err={mean_err:.2f}/255)')


def main():
    if len(sys.argv) < 5:
        sys.exit('usage: atlas.py <romdir> <stagepal.pkl> <amiga_build_dir> <outdir> [stages...]')
    romdir, palpkl, build_dir, outdir = sys.argv[1:5]
    stages = [int(x) - 1 for x in sys.argv[5:]] if len(sys.argv) > 5 else list(range(8))
    os.makedirs(outdir, exist_ok=True)

    m = Oscar(romdir)
    sp_res = pickle.load(open(palpkl, 'rb'))
    spaces = A.load_syms(os.path.join(HERE, '..', '..', 'disasm', 'oscar.sym'))
    sub_syms = {s.name: a for a, s in spaces['sub'].items()}
    main_syms = {s.name: a for a, s in spaces['main'].items()}
    smem = D.build(romdir, 'sub')
    mmem = D.build(romdir, 'main')
    play0_path = os.path.join(HERE, '..', '..', 'out', 'frames', 'play0.state')
    play0_blob = open(play0_path, 'rb').read() if os.path.exists(play0_path) else None

    for st in stages:
        assets = StageAssets(build_dir, sp_res, st)
        spr_png = os.path.join(outdir, f'atlas-sprites-s{st + 1}.png')
        tile_png = os.path.join(outdir, f'atlas-tiles-s{st + 1}.png')
        make_sprite_atlas(m, sp_res, smem, mmem, sub_syms, main_syms, assets, play0_blob, spr_png)
        make_tile_atlas(assets, tile_png)
        print(f'stage {st + 1}: {spr_png}, {tile_png}')

    if len(stages) == 8:
        make_stages_overview(m, sp_res, build_dir, os.path.join(outdir, 'atlas-stages.png'))


if __name__ == '__main__':
    main()
