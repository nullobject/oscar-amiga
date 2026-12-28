#!/usr/bin/env python3
"""Automated pixel-accuracy and completeness verifier for Oscar Amiga live stages.

usage: verify_live_sprites.py <romdir> <stagepal.pkl> <amiga_build_dir> [stages...]

For each stage (1..8), decodes bobs.bank + bobs.tab + spr.lut (including runtime H-flip
bit 14 = 0x4000), runs every stage enemy's main-CPU draw routine across all animation
frames and both facing directions, every stage enemy shot across all phases, plus player
weapons/grenades/explosions, and compares the rendered Amiga composite pixel-for-pixel
against the quantized arcade reference. Exits non-zero if any regression is detected.
"""
import sys, os, re, struct, pickle
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
sys.path.insert(0, HERE)
from oscar_emu import Oscar, W_RGB
import annotate as A, dis6809 as D
from build_stage_sprites import call_main_draw
from enemy_spec import ALL_SWEPT_TYPES, ENEMY_SHOTS, get_stage_types, iter_enemy_states

HFLIP_BIT = 0x4000
FLOPPY_CHIP_LIMIT = 333000  # real 1 MB floppy chip_display (~337.5 KB) minus ~4.5 KB DOS/OFS headroom


def load_scene_flip_config():
    """Parse FLIP_POOL_BYTES and FLIP_SLOTS directly from amiga/src/scene.c so
    the verifier and the Amiga runtime can never drift out of sync."""
    scene_c = open(os.path.join(HERE, '..', 'src', 'scene.c')).read()
    m_bytes = re.search(r'#define\s+FLIP_POOL_BYTES\s+\((\d+)U?\s*\*\s*1024U?\)', scene_c)
    m_slots = re.search(r'#define\s+FLIP_SLOTS\s+(\d+)', scene_c)
    if not m_bytes or not m_slots:
        raise RuntimeError('Failed to parse FLIP_POOL_BYTES / FLIP_SLOTS from amiga/src/scene.c')
    return int(m_bytes.group(1)) * 1024, int(m_slots.group(1))


FLIP_POOL_BYTES, FLIP_SLOTS = load_scene_flip_config()


class SceneFlipCacheSim:
    """Bit-exact Python model of scene.c's runtime H-flip cache (pre-mark,
    forward gap-scan, compaction, and multi-batch overflow split)."""

    def __init__(self, num_bobs, tab_data, pool_bytes=FLIP_POOL_BYTES, slots=FLIP_SLOTS):
        self.num_bobs = num_bobs
        self.tab_data = tab_data
        self.pool_bytes = pool_bytes
        self.slots = slots
        self.reset()
        self.total_fails = 0
        self.total_splits = 0
        self.total_compacts = 0
        self.peak_frame_bytes = 0
        self.peak_frame_slots = 0

    def reset(self):
        self.flip_slot = [-1] * self.num_bobs
        self.meta = [{'owner': -1, 'off': 0, 'sz': 0, 'stamp': 0} for _ in range(self.slots)]
        self.next_slot = 0
        self.pool_ofs = 0
        self.frame = 1

    def bob_bytes(self, sid):
        ww, bh, _ = struct.unpack('>HHI', self.tab_data[sid * 8:(sid + 1) * 8])
        return ww * 2 * 5 * bh * 2

    def _try_alloc(self, sid, stamp):
        if sid >= self.num_bobs:
            return -1
        cid = self.flip_slot[sid]
        if cid >= 0:
            self.meta[cid - self.num_bobs]['stamp'] = stamp
            return cid
        need = self.bob_bytes(sid)
        if need == 0 or need > self.pool_bytes:
            return -1
        slot = self.slots
        for k in range(self.slots):
            cand = (self.next_slot + k) % self.slots
            if self.meta[cand]['owner'] < 0 or self.meta[cand]['stamp'] != stamp:
                slot = cand
                break
        if slot >= self.slots:
            return -1
        ofs = self.pool_ofs
        wrapped = False
        if ofs + need > self.pool_bytes:
            ofs = 0
            wrapped = True
        limit_ofs = self.pool_ofs if wrapped else self.pool_bytes
        for _ in range(self.slots + 2):
            if ofs + need > self.pool_bytes:
                if wrapped:
                    return -1
                ofs = 0
                wrapped = True
                limit_ofs = self.pool_ofs
            if wrapped and ofs >= limit_ofs:
                return -1
            end = ofs + need
            blocker_end = 0
            for s in range(self.slots):
                mt = self.meta[s]
                if mt['owner'] >= 0 and mt['stamp'] == stamp:
                    mend = mt['off'] + mt['sz']
                    if mt['off'] < end and mend > ofs and mend > blocker_end:
                        blocker_end = mend
            if blocker_end == 0:
                for s in range(self.slots):
                    mt = self.meta[s]
                    if mt['owner'] >= 0 and (s == slot or (mt['off'] < end and mt['off'] + mt['sz'] > ofs)):
                        self.flip_slot[mt['owner']] = -1
                        mt['owner'] = -1
                        mt['sz'] = 0
                new_cid = self.num_bobs + slot
                self.flip_slot[sid] = new_cid
                self.meta[slot] = {'owner': sid, 'off': ofs, 'sz': need, 'stamp': stamp}
                self.pool_ofs = end
                self.next_slot = (slot + 1) % self.slots
                return new_cid
            ofs = blocker_end
        return -1

    def resolve_frame(self, bids):
        """Resolve a frame's bob ID list; returns list of resolved (raw_id, is_flipped)."""
        uniq = {b & 0x3FFF for b in bids if b & HFLIP_BIT}
        if uniq:
            fbytes = sum(self.bob_bytes(sid) for sid in uniq)
            if fbytes > self.peak_frame_bytes:
                self.peak_frame_bytes = fbytes
            if len(uniq) > self.peak_frame_slots:
                self.peak_frame_slots = len(uniq)
        out = [None] * len(bids)
        batch_start = 0
        n = len(bids)
        while batch_start < n:
            self.frame = (self.frame + 1) & 0xFFFF
            if self.frame == 0:
                for mt in self.meta:
                    mt['stamp'] = 0
                self.frame = 1
            stamp = self.frame
            any_flip = False
            any_miss = False
            for i in range(batch_start, n):
                raw = bids[i]
                if not (raw & HFLIP_BIT):
                    continue
                any_flip = True
                sid = raw & 0x3FFF
                if sid < self.num_bobs:
                    cid = self.flip_slot[sid]
                    if cid >= 0:
                        self.meta[cid - self.num_bobs]['stamp'] = stamp
                    else:
                        any_miss = True
            if not any_flip:
                for i in range(batch_start, n):
                    out[i] = (bids[i] & 0x3FFF, False)
                break
            batch_end = n
            if any_miss:
                compacted = False
                i = batch_start
                while i < n:
                    raw = bids[i]
                    if raw & HFLIP_BIT:
                        sid = raw & 0x3FFF
                        if sid < self.num_bobs and self.flip_slot[sid] < 0:
                            if self._try_alloc(sid, stamp) < 0:
                                if not compacted:
                                    self.reset()
                                    stamp = self.frame
                                    compacted = True
                                    self.total_compacts += 1
                                    i = batch_start
                                    continue
                                if i > batch_start:
                                    batch_end = i
                                    self.total_splits += 1
                                    break
                                self.total_fails += 1
                    i += 1
            for i in range(batch_start, batch_end):
                raw = bids[i]
                if not (raw & HFLIP_BIT):
                    out[i] = (raw & 0x3FFF, False)
                else:
                    sid = raw & 0x3FFF
                    ok = (sid < self.num_bobs and self.flip_slot[sid] >= 0)
                    out[i] = (sid, ok)
            if batch_end < n:
                self.reset()
            batch_start = batch_end
        return out


def collect_player_test_frames(m, play0_path, blob):
    """Capture a reusable set of player/weapon/PCU/recoil/death/pickup/popup
    sprbuf frames once to replay against every stage pack."""
    if not os.path.exists(play0_path):
        return []
    play0_blob = open(play0_path, 'rb').read()
    frames = []
    for pat in range(3):
        m.restore(play0_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
        for k in range(16): m.ram[0x02D6 + 30 * k] = 0
        m.ram[0x6A] = 0xFF
        if pat == 0:
            for sl in (5, 2, 2, 4, 4, 4):
                m.ram[0x9B] = 0; m.ram[0x91] = sl; m.ram[0x69] = 0
                for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
        elif pat == 1:
            for sl in (5, 5, 3, 3, 4, 4, 4):
                m.ram[0x9B] = 0; m.ram[0x91] = sl; m.ram[0x69] = 1
                for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
        else:
            m.ram[0x9B] = 1; m.ram[0x91] = 5
            for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
            for sl in (4, 4, 4):
                m.ram[0x91] = sl; m.ram[0x69] = 2
                for f in range(4): m.in0 = 0xFF ^ (0x40 if f < 2 else 0); m.run_frame()
        for f in range(80):
            for k in range(16): m.ram[0x02D6 + 30 * k] = 0
            if f < 25: bits = 0x08 | (0x10 if f % 4 < 2 else 0) | (0x20 if f < 8 else 0)
            elif f < 40: bits = 0x02 | (0x10 if f % 4 < 2 else 0)
            elif f < 65: bits = 0x04 | (0x10 if f % 4 < 2 else 0) | (0x20 if 40 <= f < 48 else 0)
            else: bits = 0x02 | (0x10 if f % 4 < 2 else 0)
            m.in0 = 0xFF ^ bits; m.run_frame()
            if f % 2 == 0:
                frames.append((f'player pat={pat} f={f}', bytes(m.sprbuf), int(m.ram[0x40])))
    # Player post-hit recoil poses (standing/crouching/armored, L & R)
    for armor, crouch, face_l in ((0, 0, 0), (0, 0, 1), (0, 1, 0), (0, 1, 1), (4, 0, 1)):
        m.restore(play0_blob); m.dsw1 = 0xFF; m.ram[0x15] = 0x80
        for k in range(16): m.ram[0x02D6 + 30 * k] = 0
        m.ram[0x6A] = 0xFF
        if armor: m.ram[0x96] = 4; m.ram[0x97] = 2
        if face_l:
            for _ in range(4): m.in0 = 0xFF ^ 0x04; m.run_frame()
        m.ram[0x7B] |= 0x08; m.ram[0x43] = 32
        for f in range(6):
            m.in0 = 0xFF ^ (0x02 if crouch else 0); m.run_frame()
            if f in (0, 2, 4):
                frames.append((f'recoil a={armor} c={crouch} l={face_l} f={f}', bytes(m.sprbuf), int(m.ram[0x40])))
    # Player death animation
    m.restore(play0_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
    for k in range(16): m.ram[0x02D6 + 30 * k] = 0
    m.ram[0x7B] |= 0x80; m.ram[0x28] = 0
    for f in range(60):
        m.in0 = 0xFF; m.run_frame()
        if f % 2 == 0:
            frames.append((f'player death f={f}', bytes(m.sprbuf), int(m.ram[0x40])))
    # All 8 pickups (1..8) + all 10 bonus score popups (0..9)
    for pk in range(1, 9):
        m.restore(play0_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
        for k in range(16): m.ram[0x02D6 + 30 * k] = 0
        pb = 0x02D6 + 30 * 16
        for j in range(30): m.ram[pb + j] = 0
        m.ram[pb] = 0x84; m.ram[pb + 2] = pk
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 64
        m.ram[pb + 3], m.ram[pb + 4] = (y >> 8) & 255, y & 255
        m.ram[pb + 6], m.ram[pb + 7] = (x >> 8) & 255, x & 255
        for f in range(4):
            m.in0 = 0xFF; m.run_frame()
            if f in (0, 2):
                frames.append((f'pickup {pk} f={f}', bytes(m.sprbuf), int(m.ram[0x40])))
    for val in range(10):
        m.restore(play0_blob); m.dsw1 = 0xBF; m.ram[0x15] = 0x80
        for k in range(16): m.ram[0x02D6 + 30 * k] = 0
        pb = 0x02D6 + 30 * 16
        for j in range(30): m.ram[pb + j] = 0
        m.ram[pb] = 0x84; m.ram[pb + 2] = 4; m.ram[pb + 24] = 0xFF; m.ram[pb + 27] = val
        y = ((m.ram[0x1E] << 8) | m.ram[0x1F]) + 16
        x = ((m.ram[0x21] << 8) | m.ram[0x22]) + 64
        m.ram[pb + 3], m.ram[pb + 4] = (y >> 8) & 255, y & 255
        m.ram[pb + 6], m.ram[pb + 7] = (x >> 8) & 255, x & 255
        m.in0 = 0xFF; m.run_frame()
        frames.append((f'bonus popup val={val}', bytes(m.sprbuf), int(m.ram[0x40])))
    return frames


def verify_stage(m, sp_res, smem, mmem, sub_syms, main_syms, build_dir, stage, player_frames):
    d = os.path.join(build_dir, f'live_stage{stage + 1}')
    lut_data = open(os.path.join(d, 'spr.lut'), 'rb').read()
    tab_data = open(os.path.join(d, 'bobs.tab'), 'rb').read()
    bank_data = open(os.path.join(d, 'bobs.bank'), 'rb').read()
    amiga = struct.unpack('>32H', open(os.path.join(d, 'stage.pal'), 'rb').read())

    # Check 1 MB Chip-only floppy budget (~337.5KB free after display/HUD/audio, minus
    # 16KB reserved for flip cache + ending code headroom, ~48KB any_mem, ~9KB stage_mem, ~4.5KB DOS/OFS)
    fixed = os.path.getsize(os.path.join(d, 'stage.bank')) + os.path.getsize(os.path.join(d, 'front.bank'))
    bobs_sz = len(bank_data)
    budget = max(120000, 337500 - fixed - 61500 - 16 * 1024)
    flip_sim = SceneFlipCacheSim(len(tab_data) // 8, tab_data)

    code_ofs = struct.unpack('>2048H', lut_data[0:4096])
    tall_ofs = struct.unpack('>1024H', lut_data[4096:6144])
    wide_ofs = struct.unpack('>1024H', lut_data[6144:8192])
    wide_byte_ofs, = struct.unpack('>I', lut_data[8192:8196])
    entries = lut_data[8196:wide_byte_ofs]
    wentries = lut_data[wide_byte_ofs:]

    # Build nearest-colour lookup matching build_stage_sprites.py
    pal_raw = np.frombuffer(sp_res[stage]['pal'], '>u2').astype(np.int32) & 0xFFF
    amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:32]], np.float32)
    wts = np.array([0.30, 0.59, 0.11], np.float32)
    dac = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)
    pal_lut = np.zeros((16, 16), np.uint8)
    for col in range(16):
        for p in range(1, 16):
            c12 = int(pal_raw[col * 16 + p])
            rgb = np.array([dac(c12 & 15), dac((c12 >> 4) & 15), dac((c12 >> 8) & 15)], np.float32)
            pal_lut[col, p] = int((((amiga_rgb[1:] - rgb) ** 2) * wts).sum(axis=1).argmin()) + 1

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

        # 2. Amiga spr.lut + bobs.bank (mirroring sprites_asm.s + scene.c H-flip cache)
        draw_list = []

        def emit(bid, sx, sy):
            draw_list.append((bid, sx, sy))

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
                                emit(bid, xl + tx, y0 - 16 + ty)
                            offs += 8; continue
            for xi in range(w):
                if offs < 0x400:
                    code = int(spr[offs + 1]) & 0x1FFF
                    if h == 2:
                        cd0 = (code & ~1) % 2048
                        if tall_ofs[cd0 >> 1] != 0xFFFF:
                            k, txty, bid = lookup_list(tall_ofs[cd0 >> 1], want)
                            tx = txty >> 4; ty = (txty & 15) + (16 if k & 0x40 else 0)
                            emit(bid, x0 - 16 * xi + tx, y0 - 16 + ty)
                        else:
                            for cd in (cd0, (cd0 + 1) % 2048):
                                if m.sprites[cd].any():
                                    if code_ofs[cd] < 0xFFFE:
                                        k, txty, bid = lookup_list(code_ofs[cd], want)
                                        emit(bid, x0 - 16 * xi + (txty >> 4), y0 - (16 if cd == cd0 else 0) + (txty & 15))
                                    else:
                                        missing.append(hex(cd))
                    else:
                        code &= ~(h - 1)
                        incy = -1 if fy else 1
                        if not fy: code += h - 1
                        for yi in range(h):
                            cd = (code - yi * incy) % 2048
                            if m.sprites[cd].any():
                                if code_ofs[cd] < 0xFFFE:
                                    k, txty, bid = lookup_list(code_ofs[cd], want)
                                    emit(bid, x0 - 16 * xi + (txty >> 4), y0 - 16 * yi + (txty & 15))
                                else:
                                    missing.append(hex(cd))
                offs += 4

        resolved = flip_sim.resolve_frame([bid for bid, _, _ in draw_list])
        for (_, sx, sy), (sid, is_fl) in zip(draw_list, resolved):
            b = decode_bob(sid | (HFLIP_BIT if is_fl else 0))
            bh, bw = b.shape
            xa, xb = max(sx, 0), min(sx + bw, 256)
            ya, yb = max(sy, 0), min(sy + bh, 256)
            if xa < xb and ya < yb:
                sub = b[ya - sy:yb - sy, xa - sx:xb - sx]
                dst = ami[ya:yb, xa:xb]
                dst[sub != 0] = sub[sub != 0]

        union = int(np.count_nonzero((ref != 0) | (ami != 0)))
        diff = int(np.count_nonzero(ref != ami))
        pct = (100.0 * diff / union) if union else 0.0
        return missing, pct, [bid for bid, _, _ in draw_list]

    # Collect stage enemy types (shared single source of truth with build_stage_sprites.py)
    stage_types, _ = get_stage_types(smem, sub_syms, stage)

    m.restore(sp_res[stage]['state'])
    failures = []
    worst_enemy = (0.0, '')
    worst_shot = (0.0, '')
    checked = 0

    if bobs_sz > budget:
        failures.append(f'Chip RAM over budget: bobs.bank={bobs_sz}B > {budget}B')

    # Gate 0: Binary & HFLIP_BIT structural invariants (bounds, pool size, tx==0 for runtime H-flips)
    num_bobs = len(tab_data) // 8
    for raw in range(num_bobs):
        ww, bh, ofs = struct.unpack('>HHI', tab_data[raw * 8:(raw + 1) * 8])
        bsz = ww * 2 * 5 * bh * 2
        if ww not in (1, 2) or bh == 0 or ofs + bsz > bobs_sz:
            failures.append(f'bobs.tab[{raw}] corrupt: ww={ww} h={bh} ofs={ofs} sz={bsz} bank={bobs_sz}')
        if bsz > FLIP_POOL_BYTES:
            failures.append(f'bobs.tab[{raw}] exceeds FLIP_POOL_BYTES: {bsz}B > {FLIP_POOL_BYTES}B')
    for pos in range(0, len(entries), 4):
        k, txty, bid = struct.unpack('>BBH', entries[pos:pos + 4])
        raw = bid & 0x3FFF
        if raw >= num_bobs:
            failures.append(f'spr.lut entry@{pos}: bob_id {raw} >= {num_bobs}')
        if (bid & HFLIP_BIT) and (txty >> 4) != 0:
            failures.append(f'spr.lut entry@{pos}: HFLIP_BIT set with non-zero tx={txty >> 4}')
    for pos in range(0, len(wentries), 6):
        _, k, txty, bid = struct.unpack('>HBBH', wentries[pos:pos + 6])
        raw = bid & 0x3FFF
        if raw >= num_bobs:
            failures.append(f'spr.lut wide@{pos}: bob_id {raw} >= {num_bobs}')
        if (bid & HFLIP_BIT) and (txty >> 4) != 0:
            failures.append(f'spr.lut wide@{pos}: HFLIP_BIT set with non-zero tx={txty >> 4}')

    # Gate 4: Exact 1 MB floppy total Chip RAM footprint check (chip_mem + any_mem + stage_mem + flip_pool)
    pak_path = os.path.join(build_dir, f'live{stage + 1}.pak')
    if os.path.exists(pak_path):
        pak = open(pak_path, 'rb').read(60)
        _, pver, _, pw, ph, _, pnf, pnb, _ = struct.unpack('>IHHHHHHHH', pak[:20])
        if pver != 5:
            failures.append(f'Pack version mismatch: got v{pver}, expected v5 (run make clean && make)')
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

    # Gate 2: Exhaustive pixel-accuracy + runtime H-flip cache + hit-flash check across 100% of stage enemy/boss states
    b = 0x02D6
    edge_tested = False
    heaviest_boss_bids = (0, [])
    boss_anim_frames = []
    dir10_enemy_frames = {}
    for ty in sorted(stage_types):
        if ty >= 44 or ty not in ALL_SWEPT_TYPES: continue
        drw = mmem.w(main_syms['enemy_draw_tab'] + 2 * ty)
        if drw < 0x8000: continue
        for lbl, dir_b in iter_enemy_states(m, ty, stage, b, compact_verify=False):
            call_main_draw(m, drw, b)
            miss, pct, bids = render_both()
            checked += 1
            if miss: failures.append(f'{lbl}: missing {miss}')
            if pct > worst_enemy[0]: worst_enemy = (pct, lbl)
            hbytes = sum(flip_sim.bob_bytes(bid & 0x3FFF) for bid in {x & 0x3FFF for x in bids if x & HFLIP_BIT})
            if hbytes > heaviest_boss_bids[0]:
                heaviest_boss_bids = (hbytes, list(bids))
            if dir_b == 0x10 and hbytes > 0:
                dir10_enemy_frames.setdefault(ty, []).append(list(bids))
                if ty in (0x0F, 0x20, 0x21, 0x23, 0x24, 0x25) and len(boss_anim_frames) < 24:
                    boss_anim_frames.append(list(bids))
            # Stage 8 Boss Rush permits gentle same-family merges (<25%); Stages 1-7 must be 0.0% exact!
            limit = 0.0 if stage < 7 else 25.0
            if pct > limit:
                failures.append(f'{lbl}: pixel diff {pct:.1f}% > {limit:.1f}%')
            # Gate 2b: Verify hit-flash (col=12) wide->tall->code fallback preserves exact (fx, fy) orientation
            spr_fl = np.frombuffer(m.sprbuf, '>u2')
            lim_fl = int(m.ram[0x40]) << 2
            if lim_fl == 0 or lim_fl > 0x400: lim_fl = 0x400
            ofl = 0
            while ofl < lim_fl:
                d0f = int(spr_fl[ofl]); d2f = int(spr_fl[ofl + 2])
                if not (d0f & 0x8000): ofl += 4; continue
                colf = d2f >> 12
                fxf, fyf = (d0f >> 13) & 1, (d0f >> 14) & 1
                want_fl = (12 << 2) | (fyf << 1) | fxf
                hf = 1 << ((d0f & 0x1800) >> 11); wf = 1 << ((d0f & 0x0600) >> 9)
                if wf == 1 and hf == 2 and ofl + 4 < lim_fl and int(spr_fl[ofl + 4]) == d0f:
                    d2bf = int(spr_fl[ofl + 6])
                    dxf = ((d2bf & 0x1FF) - (d2f & 0x1FF)) & 0x1FF
                    if (d2bf >> 12) == colf and dxf in (16, 496):
                        c0f = (int(spr_fl[ofl + 1]) & 0x7FE) % 2048 if dxf == 16 else (int(spr_fl[ofl + 5]) & 0x7FE) % 2048
                        c1f = (int(spr_fl[ofl + 5]) & 0x7FE) % 2048 if dxf == 16 else (int(spr_fl[ofl + 1]) & 0x7FE) % 2048
                        if wide_ofs[c0f >> 1] != 0xFFFF:
                            ii = wide_ofs[c0f >> 1]; matched_w = None
                            while True:
                                wc1, kk, _, _ = struct.unpack('>HBBH', wentries[ii:ii + 6])
                                if wc1 == c1f:
                                    if (kk & 0x3F) == want_fl: matched_w = kk; break
                                    if (kk & 3) == (want_fl & 3): matched_w = kk
                                if kk & 0x80: break
                                ii += 6
                            if matched_w is not None:
                                ofl += 8; continue
                for _ in range(wf):
                    if ofl < 0x400:
                        cdf = int(spr_fl[ofl + 1]) & 0x1FFF
                        if hf == 2 and tall_ofs[((cdf & ~1) % 2048) >> 1] != 0xFFFF:
                            ii = tall_ofs[((cdf & ~1) % 2048) >> 1]; best_k = None
                            while True:
                                kk = entries[ii]
                                if best_k is None or (kk & 3) == (want_fl & 3): best_k = kk
                                if (kk & 0x3F) == want_fl: best_k = kk; break
                                if kk & 0x80: break
                                ii += 4
                            if (best_k & 3) != (want_fl & 3):
                                failures.append(f'{lbl} hit-flash tall cd={cdf:04X}: flip mismatch got={best_k & 3} want={want_fl & 3}')
                        elif hf != 2:
                            cbase = cdf & ~(hf - 1)
                            incy_f = -1 if fyf else 1
                            if not fyf: cbase += hf - 1
                            for yif in range(hf):
                                cd1 = (cbase - yif * incy_f) % 2048
                                if m.sprites[cd1].any() and code_ofs[cd1] < 0xFFFE:
                                    ii = code_ofs[cd1]; best_k = None
                                    while True:
                                        kk = entries[ii]
                                        if best_k is None or (kk & 3) == (want_fl & 3): best_k = kk
                                        if (kk & 0x3F) == want_fl: best_k = kk; break
                                        if kk & 0x80: break
                                        ii += 4
                                    if (best_k & 3) != (want_fl & 3):
                                        failures.append(f'{lbl} hit-flash cell cd={cd1:04X}: flip mismatch got={best_k & 3} want={want_fl & 3}')
                    ofl += 4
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
                miss, pct, _ = render_both()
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
                        miss, pct, _ = render_both()
                        checked += 1
                        lbl = f'shot_{st:02X} fl={fl_s:02X} dir={dir_s} b22={b22:02X} ph={phase}'
                        if miss: failures.append(f'{lbl}: missing {miss}')
                        if pct > worst_shot[0]: worst_shot = (pct, lbl)
                        # Stages 1-7 must be 0.0% exact on all shots; Stage 8 must be 0.0% exact on all fy=0 shots
                        spr_s = np.frombuffer(m.sprbuf, '>u2')
                        lim_s = int(m.ram[0x40]) << 2
                        if lim_s == 0 or lim_s > 0x400: lim_s = 0x400
                        has_fy1 = any((int(spr_s[oo]) & 0xC000) == 0xC000 for oo in range(0, lim_s, 4))
                        if pct > 0.0 and (stage < 7 or not has_fy1):
                            failures.append(f'{lbl}: pixel diff {pct:.1f}%')

    # Gate 5: Player/weapon/PCU/death/explosion frames + lifts + combined boss+player flip-cache stress test
    heaviest_player_bids = (0, [])
    for plbl, pspr, plim in player_frames:
        m.sprbuf = pspr
        m.ram[0x40] = plim
        miss, pct, pbids = render_both()
        checked += 1
        if miss: failures.append(f'{plbl}: missing {miss}')
        # All 8 stages must be 0.0% exact for all player/helper/death/explosion frames
        if pct > 0.0:
            failures.append(f'{plbl}: pixel diff {pct:.1f}%')
        hbytes = sum(flip_sim.bob_bytes(bid & 0x3FFF) for bid in {x & 0x3FFF for x in pbids if x & HFLIP_BIT})
        if hbytes > heaviest_player_bids[0]:
            heaviest_player_bids = (hbytes, list(pbids))
    # Explicitly verify all 8 explosion quadrant codes (0x0264..0x026B) across all 4 (fx, fy) orientations
    def check_exact_tile(cd, col_want, fx_w, fy_w, tag):
        nonlocal checked
        if code_ofs[cd] >= 0xFFFE:
            failures.append(f'{tag} {cd:04X}: missing')
            return
        want_e = (col_want << 2) | (fy_w << 1) | fx_w
        i = code_ofs[cd]
        best_e = None
        while True:
            k, txty, bid = struct.unpack('>BBH', entries[i:i + 4])
            if best_e is None or (k & 3) == (want_e & 3): best_e = (k, txty, bid)
            if (k & 0x3F) == want_e: best_e = (k, txty, bid); break
            if k & 0x80: break
            i += 4
        k, txty, bid = best_e
        col_e = (k >> 2) & 15
        t = m.sprites[cd]
        if fx_w: t = t[:, ::-1]
        if fy_w: t = t[::-1, :]
        ref_q = pal_lut[col_e][t]
        ami_q = np.zeros((16, 16), np.uint8)
        bm = decode_bob(bid)
        tx, ty = txty >> 4, txty & 15
        cw = min(bm.shape[1], 16 - tx)
        if cw < bm.shape[1] and bm[:, cw:].any():
            failures.append(f'{tag} {cd:04X}: non-zero pixels past 16px edge!')
        ami_q[ty:ty + bm.shape[0], tx:tx + cw] = bm[:, :cw]
        if not np.array_equal(ref_q, ami_q):
            failures.append(f'{tag} {cd:04X} fx={fx_w} fy={fy_w}: pixels differ from arcade!')
        checked += 1

    for cd in range(0x0264, 0x026C):
        for fy_e in (0, 1):
            for fx_e in (0, 1):
                check_exact_tile(cd, 3, fx_e, fy_e, 'explosion')
    # Verify PCU helper death/spawn frames (0x5E..0x63) and vertical missile (0x3F UP/DOWN)
    for cd in range(0x5E, 0x64):
        if m.sprites[cd].any():
            check_exact_tile(cd, 0, 0, 0, 'pcu_fx')
    for fy_m in (0, 1):
        check_exact_tile(0x3F, 0, 0, fy_m, 'vert_missile')
    if stage >= 4:
        for cd in (0x026C, 0x026D):
            check_exact_tile(cd, 5, 0, 0, 'lift')

    # Gate 6: Multi-frame animated boss+player AND dense multi-enemy strip H-flip cache stress test
    if heaviest_boss_bids[1] and heaviest_player_bids[1]:
        combo = heaviest_boss_bids[1] + heaviest_player_bids[1]
        for _ in range(4):
            flip_sim.resolve_frame(combo)
    if boss_anim_frames and heaviest_player_bids[1]:
        for bf in boss_anim_frames:
            flip_sim.resolve_frame(bf + heaviest_player_bids[1])
    if flip_sim.total_splits > 0:
        failures.append(f'Runtime H-flip cache overflowed pool ({flip_sim.total_splits} batch splits; '
                        f'peak={flip_sim.peak_frame_bytes}B/{FLIP_POOL_BYTES}B, '
                        f'slots={flip_sim.peak_frame_slots}/{FLIP_SLOTS})')
    # Dense multi-enemy combat stress (e.g. Stage 8 strips with 0x06 + 0x08 + 0x09 + 0x0C facing right simultaneously):
    # even if >12KB forces a batch split, total_fails MUST stay strictly 0 (zero unflipped tiles EVER!).
    non_boss_hfl = [ty for ty in sorted(dir10_enemy_frames) if ty not in (0x0F, 0x20, 0x21, 0x23, 0x24, 0x25)]
    if len(non_boss_hfl) >= 2:
        for step in range(12):
            crowd = list(heaviest_player_bids[1])
            for ty in non_boss_hfl[:4]:
                flist = dir10_enemy_frames[ty]
                crowd.extend(flist[step % len(flist)])
            flip_sim.resolve_frame(crowd)

    if flip_sim.total_fails > 0:
        failures.append(f'Runtime H-flip cache failed {flip_sim.total_fails} times (unflipped sprites!)')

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
          f'hflip_peak={flip_sim.peak_frame_bytes}B/{FLIP_POOL_BYTES}B ({flip_sim.peak_frame_slots}/{FLIP_SLOTS} slots, '
          f'compacts={flip_sim.total_compacts}, splits={flip_sim.total_splits}) | '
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
    play0_path = os.path.join(HERE, '..', '..', 'out', 'frames', 'play0.state')
    player_frames = collect_player_test_frames(m, play0_path, sp_res[0]['state'])
    ok = True
    for st in stages:
        if not verify_stage(m, sp_res, smem, mmem, sub_syms, main_syms, build_dir, st, player_frames):
            ok = False
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
