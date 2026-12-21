import sys, os, pickle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar, W_RGB
from PIL import Image
import numpy as np
m = Oscar('roms')
res = pickle.load(open('out/stages/stagepal.pkl', 'rb'))
bankrom = m.bankrom
def pal_rgb(pal):
    raw = np.frombuffer(pal, '>u2').astype(np.int32)
    ch = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)
    return raw & 0xFFF, np.stack([ch(raw & 15), ch((raw >> 4) & 15), ch((raw >> 8) & 15)], axis=1).astype(np.uint8)
alltiles = set()
for stage in range(8):
    base = (stage // 2) * 0x4000 + (stage & 1) * 0x2000
    vertical = stage >= 5
    W, H = (32, 128) if vertical else (128, 32)
    idx = np.zeros((H * 16, W * 16), np.int16)
    words = np.zeros((H, W), np.int32)
    for s in range(8):
        for strip in range(2):
            d = np.frombuffer(bankrom[base + s * 0x200 + strip * 0x1000: base + s * 0x200 + strip * 0x1000 + 0x200], '>u2').reshape(16, 16)
            if vertical: words[s * 16:s * 16 + 16, strip * 16:strip * 16 + 16] = d
            else: words[strip * 16:strip * 16 + 16, s * 16:s * 16 + 16] = d
    for r in range(H):
        for c in range(W):
            w = int(words[r, c])
            idx[r * 16:r * 16 + 16, c * 16:c * 16 + 16] = 384 + ((w >> 12) & 7) * 16 + m.tiles[(w & 0xFFF) % 2048].astype(np.int16)
    raw, rgb = pal_rgb(res[stage]['pal'])
    Image.fromarray(rgb[idx], 'RGB').save('out/stages/map_stage%d.png' % stage)
    tiles = set(int(w) & 0xFFF for w in words.flat); alltiles |= tiles
    pals = sorted(set(int(w) >> 12 for w in words.flat))
    cols = np.unique(raw[idx])
    fg = sum(1 for w in words.flat if int(w) & 0x8000)
    print('stage %d %s: %4d unique tile codes, tile palettes %s, %2d distinct bg colours in whole map, %d/%d cells flagged in-front-of-sprites'
          % (stage, 'vertical  ' if vertical else 'horizontal', len(tiles), pals, len(cols), fg, words.size))
    # per-screen-window colour count (256x240 windows on a coarse grid)
    mx = 0
    for y in range(0, idx.shape[0] - 240 + 1, 64):
        for x in range(0, idx.shape[1] - 256 + 1, 64):
            mx = max(mx, len(np.unique(raw[idx[y:y + 240, x:x + 256]])))
    print('         max distinct bg colours in any 256x240 window: %d' % mx)
print('total distinct tile codes used by maps:', len(alltiles))
nz = lambda a: int((a.reshape(len(a), -1).max(axis=1) > 0).sum())
print('non-blank: tiles %d/2048, sprite cells %d/2048, chars %d/512' % (nz(m.tiles), nz(m.sprites), nz(m.chars)))
# thumbnails of horizontal stage 0 and vertical stage 5
im = Image.open('out/stages/map_stage0.png'); im.resize((1024, 256), Image.LANCZOS).save('out/stages/map_stage0_small.png')
