"""Minimal Psycho-Nics Oscar machine: two 6809s, shared RAM, BAC06 + MXC06 renderer. No sound CPU."""
import os, sys, pickle
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from m6809 import CPU

LINES, CYC_PER_LINE = 272, 96
W_RGB = (0x0E, 0x1F, 0x43, 0x8F)


def decode16(roms):
    """4 x 64K planes (MSB first) -> [2048,16,16] pen array"""
    n = len(roms[0]) // 32
    out = np.zeros((n, 16, 16), np.uint8)
    for p, rom in enumerate(roms):
        a = np.frombuffer(rom, np.uint8).reshape(n, 2, 16)      # [tile, half, row]; half 0 = right 8 px, 1 = left
        bits = np.unpackbits(a, axis=2).reshape(n, 2, 16, 8)
        out[:, :, 0:8] |= bits[:, 1] << (3 - p)
        out[:, :, 8:16] |= bits[:, 0] << (3 - p)
    return out


def decode8(rom):
    n = 0x1000 // 8
    out = np.zeros((n, 8, 8), np.uint8)
    for p, off in enumerate((0x3000, 0x2000, 0x1000)):
        a = np.frombuffer(rom[off:off + 0x1000], np.uint8).reshape(n, 8)
        out |= np.unpackbits(a, axis=1).reshape(n, 8, 8) << (2 - p)
    return out


class Oscar:
    def __init__(self, romdir):
        rd = lambda f: open(os.path.join(romdir, f), 'rb').read()
        self.ram = bytearray(0x4000)
        self.spriv = bytearray(0x100)
        self.mrom = bytearray(0x10000)
        self.mrom[0x8000:] = rd('du10')
        self.bankrom = rd('ed09')
        self.srom = bytearray(rd('du11'))
        self.bank = 0
        self.mrom[0x4000:0x8000] = self.bankrom[0:0x4000]
        self.chars = decode8(rd('ed08'))
        # MAME: planes {3/4,2/4,1/4,0} MSB first; region order ed01,ed03,ed00,ed02 -> MSB plane = ed02
        self.tiles = decode16([rd('ed02'), rd('ed00'), rd('ed03'), rd('ed01')])
        self.sprites = decode16([rd('ed07'), rd('ed06'), rd('ed05'), rd('ed04')])
        self.ctrl = [0, 0, 0, 0]
        self.scroll = bytearray(16)
        self.sprbuf = bytes(0x800)
        self.in0 = self.in1 = 0xFF
        self.in2 = 0x7F
        self.dsw0, self.dsw1 = 0x7F, 0xFF
        self.vblank = 0
        self.frame = 0
        self.sound_log = []
        self.io_log = []
        self.stats = []
        self.main = CPU(self.m_rd, self.m_wr, 'main')
        self.sub = CPU(self.s_rd, self.s_wr, 'sub')
        self.main.reset(); self.sub.reset()

    # ---- main CPU bus
    def m_rd(self, a):
        if a >= 0x4000: return self.mrom[a]
        if a < 0x3C00: return self.ram[a]
        if a == 0x3C00: return self.in0
        if a == 0x3C01: return self.in1
        if a == 0x3C02: return self.in2 | (0x80 if self.vblank else 0)
        if a == 0x3C03: return self.dsw0
        if a == 0x3C04: return self.dsw1
        return 0xFF

    def m_wr(self, a, v):
        if a < 0x3C00:
            self.ram[a] = v
        elif a >= 0x4000:
            pass
        elif a < 0x3C08:
            self.ctrl[(a & 7) >> 1] = v
        elif 0x3C10 <= a < 0x3C20:
            self.scroll[a & 15] = v
        elif a == 0x3C80:
            self.sprbuf = bytes(self.ram[0x3000:0x3800])
        elif a == 0x3D00:
            self.bank = v & 3
            self.mrom[0x4000:0x8000] = self.bankrom[self.bank * 0x4000:(self.bank + 1) * 0x4000]
        elif a == 0x3D80:
            self.sound_log.append((self.frame, v))
        elif a == 0x3E00:
            self.main.nmi = False
        else:
            self.common_wr(a)

    def common_wr(self, a):
        if a == 0x3E80: self.sub.irq = True
        elif a == 0x3E81: self.main.irq = False
        elif a == 0x3E82: self.main.irq = True
        elif a == 0x3E83: self.sub.irq = False

    # ---- sub CPU bus
    def s_rd(self, a):
        if a >= 0x4000: return self.srom[a]
        if a < 0x2000:
            if 0x0F00 <= a < 0x1000: return self.spriv[a - 0x0F00]
            return self.ram[a]
        return 0xFF

    def s_wr(self, a, v):
        if a < 0x2000:
            if 0x0F00 <= a < 0x1000: self.spriv[a - 0x0F00] = v
            else: self.ram[a] = v
        elif a < 0x4000:
            self.common_wr(a)

    # ---- timing
    def run_frame(self):
        m, s = self.main, self.sub
        for line in range(LINES):
            self.vblank = 1 if (line < 8 or line >= 248) else 0
            m.run(CYC_PER_LINE)
            s.run(CYC_PER_LINE)
        self.frame += 1

    def coin(self):
        self.in2 &= ~0x02
        self.main.nmi = True

    # ---- video
    def palette(self):
        raw = np.frombuffer(bytes(self.ram[0x3800:0x3C00]), '>u2').astype(np.int32)
        def ch(v):
            return (W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1))
        rgb = np.stack([ch(raw & 15), ch((raw >> 4) & 15), ch((raw >> 8) & 15)], axis=1).astype(np.uint8)
        return raw & 0xFFF, rgb

    def bg_index(self, col, row):
        shape = self.ctrl[3] & 3
        if shape == 3: shape = 1
        if shape == 0:
            return (col & 0xF) + ((row & 0xF) << 4) + ((col & 0x1F0) << 4), 64, 16
        if shape == 1:
            return (col & 0xF) + ((row & 0x1F) << 4) + ((col & 0xF0) << 5), 32, 32
        return (col & 0xF) + ((row & 0x3F) << 4) + ((col & 0x70) << 6), 16, 64

    def render(self, layers=('bg', 'spr', 'fg', 'text')):
        """returns (index image 256x256 of palette indices, info dict)"""
        ram = self.ram
        img = np.zeros((256, 256), np.int16)
        vram = np.frombuffer(bytes(ram[0x2800:0x3000]), '>u2')
        _, cols, rows = self.bg_index(0, 0)
        # full tilemap pixmap
        pm = np.zeros((rows * 16, cols * 16), np.int16)
        front = np.zeros((rows * 16, cols * 16), bool)
        used_tiles = set()
        for r in range(rows):
            for c in range(cols):
                idx, _, _ = self.bg_index(c, r)
                w = int(vram[idx & 0x3FF])
                t = self.tiles[(w & 0xFFF) % len(self.tiles)]
                col = w >> 12
                pm[r * 16:r * 16 + 16, c * 16:c * 16 + 16] = 384 + (col & 7) * 16 + t.astype(np.int16)
                if col & 8:
                    front[r * 16:r * 16 + 16, c * 16:c * 16 + 16] = t >= 8
        sx = (self.scroll[0] << 8) | self.scroll[1]
        sy = (self.scroll[2] << 8) | self.scroll[3]
        ys = (np.arange(256) + sy) % (rows * 16)
        xs = (np.arange(256) + sx) % (cols * 16)
        bgv = pm[np.ix_(ys, xs)]
        frv = front[np.ix_(ys, xs)]
        for r in sorted(set(ys[8:248] // 16)):
            for c in sorted(set(xs // 16)):
                idx, _, _ = self.bg_index(int(c), int(r))
                used_tiles.add(int(vram[idx & 0x3FF]))
        if 'bg' in layers:
            img[:] = bgv
        # sprites
        spr = np.frombuffer(self.sprbuf, '>u2')
        nspr = 0
        spr_cells = []
        offs = 0
        while offs < 0x400:
            d0 = int(spr[offs]); d2 = int(spr[offs + 2])
            colour = d2 >> 12
            flipx = d0 & 0x2000; flipy = d0 & 0x4000
            h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
            x0 = d2 & 0x1FF; y0 = d0 & 0x1FF
            if x0 >= 256: x0 -= 512
            if y0 >= 256: y0 -= 512
            x0 = 240 - x0; y0 = 240 - y0
            if not d0 & 0x8000:
                offs += 4; continue
            for x in range(w):
                if offs < 0x400:
                    code = int(spr[offs + 1]) & 0x1FFF
                    code &= ~(h - 1)
                    if flipy: incy = -1
                    else:
                        code += h - 1; incy = 1
                    for y in range(h):
                        cd = (code - y * incy) % len(self.sprites)
                        px, py = x0 - 16 * x, y0 - 16 * y
                        spr_cells.append((px, py, cd, colour))
                        if 'spr' in layers:
                            t = self.sprites[cd]
                            if flipx: t = t[:, ::-1]
                            if flipy: t = t[::-1, :]
                            xa, xb = max(px, 0), min(px + 16, 256)
                            ya, yb = max(py, 0), min(py + 16, 256)
                            if xa < xb and ya < yb:
                                sub = t[ya - py:yb - py, xa - px:xb - px]
                                dst = img[ya:yb, xa:xb]
                                m = sub != 0
                                dst[m] = colour * 16 + sub[m].astype(np.int16)
                offs += 4
            nspr += 1
        if 'fg' in layers:
            img[frv] = bgv[frv]
        # text
        tv = np.frombuffer(bytes(ram[0x2000:0x2800]), '>u2').reshape(32, 32)
        ntext = 0
        if 'text' in layers:
            for r in range(32):
                for c in range(32):
                    w = int(tv[r, c])
                    if not w & 0xFFF: continue
                    t = self.chars[(w & 0xFFF) % len(self.chars)]
                    m = t != 0
                    if m.any(): ntext += 1
                    dst = img[r * 8:r * 8 + 8, c * 8:c * 8 + 8]
                    dst[m] = 256 + (w >> 14) * 8 + t[m].astype(np.int16)
        info = dict(scroll=(sx, sy), ctrl=list(self.ctrl), nspr=nspr, cells=spr_cells, bg_tiles=used_tiles, ntext=ntext)
        return img, info

    def frame_rgb(self, **kw):
        img, info = self.render(**kw)
        raw, rgb = self.palette()
        vis = img[8:248]
        return rgb[vis], vis, raw, info

    def save_png(self, path, scale=2, **kw):
        from PIL import Image
        rgb, vis, raw, info = self.frame_rgb(**kw)
        im = Image.fromarray(rgb, 'RGB')
        if scale != 1: im = im.resize((256 * scale, 240 * scale), Image.NEAREST)
        im.save(path)
        return vis, raw, info

    def snapshot(self):
        d = {}
        for k in ('ram', 'spriv', 'bank', 'ctrl', 'scroll', 'sprbuf', 'in0', 'in1', 'in2', 'frame', 'vblank'):
            d[k] = getattr(self, k)
        for n in ('main', 'sub'):
            c = getattr(self, n)
            d[n] = {k: getattr(c, k) for k in ('a', 'b', 'dp', 'x', 'y', 'u', 's', 'cc', 'pc', 'irq', 'nmi', 'waiting', 'cyc')}
        return pickle.dumps(d)

    def restore(self, blob):
        d = pickle.loads(blob)
        self.ram[:] = d['ram']; self.spriv[:] = d['spriv']
        self.bank = d['bank']
        self.mrom[0x4000:0x8000] = self.bankrom[self.bank * 0x4000:(self.bank + 1) * 0x4000]
        self.ctrl = list(d['ctrl']); self.scroll[:] = d['scroll']; self.sprbuf = d['sprbuf']
        self.in0, self.in1, self.in2, self.frame, self.vblank = d['in0'], d['in1'], d['in2'], d['frame'], d['vblank']
        for n in ('main', 'sub'):
            c = getattr(self, n)
            for k, v in d[n].items(): setattr(c, k, v)
