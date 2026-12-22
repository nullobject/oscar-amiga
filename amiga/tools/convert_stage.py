#!/usr/bin/env python3
"""Convert an Oscar stage (from the arcade ROMs) into Amiga OCS prototype assets.

usage: convert_stage.py <romdir> <stagepal.pkl> <run.state> <stage> <outdir> [colours=32] [frames=1700] [input=play|none]

<run.state> is where the run that the palette is taken from starts: `frames` frames of
it are sampled, played by the autopilot (input=play) or left alone (input=none, for
the attract mode, which plays itself). <outdir> is the stage's own folder.

Outputs (all big-endian):
  stage.pal   32 x uint16 Amiga colours (index 0 reserved black for the border and bob
              transparency; entries past the colour count are zero)
  stage.map   width x height uint16 tile ids, row-major (id 0 = blank)
  stage.front LEVEL_W x LEVEL_H uint16 front ids (0 = nothing drawn over sprites)
  front.tab   per front id: uint16 tile id;  front.bank  per front id: its mask, as a tile
  stage.bank  tiles, 4 or 5 planes interleaved, one word per plane row
  stage.json  the counts;  ref_map.png  the map rendered with the Amiga palette
"""
import sys, os, pickle, struct, json
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
from oscar_emu import Oscar, W_RGB
from PIL import Image
import numpy as np

romdir, palpkl, state, stage, outdir = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
NCOL = int(sys.argv[6]) if len(sys.argv) > 6 else 32
NFRAMES = int(sys.argv[7]) if len(sys.argv) > 7 else 1700
INPUT = sys.argv[8] if len(sys.argv) > 8 else 'play'
BPP = {16: 4, 32: 5}[NCOL]
HUD_TOP, HUD_BOTTOM = 24, 208   # playfield rows; the HUD strips would get their own copper palette
m = Oscar(romdir)

def dac(v):  # arcade 4-bit channel -> 0..255 through the RM-C3 resistor weights
    return W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)

# 1. palette: quantise real gameplay frames (background + sprites + HUD share the 32 colours)
res = pickle.load(open(palpkl, 'rb'))
blob = res[stage]['state'] if state in ('pkl', '-') else open(state, 'rb').read()
m.restore(blob); m.dsw1 = 0xBF
frames = []
spr_obs = {}  # (code, col, tall) -> count of 16px-wide sprite appearances for OCS hw-sprite palette ordering
for i in range(NFRAMES):
    if INPUT == 'play':
        if stage >= 5:
            bits = (0x04 if (i // 90) % 2 else 0x08) | 0x01 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 40 < 12 else 0)
        else:
            bits = 0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0)
        m.in0 = 0xFF ^ bits
    m.run_frame()
    if i % 34 == 33: frames.append(m.frame_rgb()[0][HUD_TOP:HUD_BOTTOM])
    if NCOL == 32 and (i & 3) == 0:
        sb = m.sprbuf
        lim = min(m.ram[0x40], 256) if m.ram[0x40] else 256
        si = 0
        while si < lim:
            w0, w1, w2 = struct.unpack('>3H', sb[si * 8:si * 8 + 6])
            if not (w0 & 0x8000):
                si += 1; continue
            hw = (w0 >> 9) & 15
            col = (w2 >> 12) & 15
            if col != 12:
                if hw == 0:
                    k = (w1 & 0x7FF, col, False)
                    spr_obs[k] = spr_obs.get(k, 0) + 1
                elif hw == 4:
                    # Skip 32x32 horizontal pairs; count 16x32 tall sprites
                    is_pair = False
                    if si + 1 < lim:
                        nw0, nw1, nw2 = struct.unpack('>3H', sb[(si + 1) * 8:(si + 1) * 8 + 6])
                        if nw0 == w0 and ((nw2 ^ w2) & 0xF000) == 0 and ((nw2 - w2) & 0x1FF) in (16, 496):
                            is_pair = True
                    if is_pair:
                        si += 2; continue
                    k = (w1 & 0x7FE, col, True)
                    spr_obs[k] = spr_obs.get(k, 0) + 1
            si += 1
big = Image.fromarray(np.concatenate(frames, axis=0), 'RGB')
q = big.quantize(colors=NCOL - 1, method=Image.MEDIANCUT, kmeans=4, dither=Image.NONE)
pal = np.array(q.getpalette()[:(NCOL - 1) * 3], np.float32).reshape(NCOL - 1, 3)
pal4 = np.clip(np.round(pal / 17), 0, 15).astype(np.int32)
amiga = [0x000] + [int(r) << 8 | int(g) << 4 | int(b) for r, g, b in pal4]
amiga += [0] * (32 - len(amiga))
amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:NCOL]], np.float32)

# 2. stage palette (arcade) -> nearest Amiga index (never 0)
raw = np.frombuffer(res[stage]['pal'], '>u2').astype(np.int32) & 0xFFF
src_rgb = np.stack([dac(raw & 15), dac((raw >> 4) & 15), dac((raw >> 8) & 15)], axis=1).astype(np.float32)
wts = np.array([0.30, 0.59, 0.11], np.float32)
d = (((src_rgb[:, None, :] - amiga_rgb[None, 1:, :]) ** 2) * wts).sum(axis=2)
remap = d.argmin(axis=1) + 1            # arcade palette entry (0..511) -> Amiga colour 1..31

# 2b. For 32-colour (5bpp) mode, permute indices 1..31 (lossless for the 5bpp playfield!)
#     so the 15 colours that cover the most 16px-wide projectiles/sparks/sprites land in
#     COLOR17..COLOR31 (OCS attached hardware sprite palette) with brightest white at COLOR31
#     (which also turns bobs.s hit-flash into a single 5-plane $0BFA blit!).
if NCOL == 32:
    # Seed projectile/enemy-shot/spark codes with extra weight so bullets & sparks always fit
    proj_codes = (set(range(0x9E, 0xB3)) | set(range(0xC4, 0xC8)) | {0x1B2, 0x1B3, 0x240, 0x241} |
                  set(range(0x64, 0x6C)) | set(range(0x100, 0x104)) | set(range(0x392, 0x397)))
    for code in proj_codes:
        for col in (0, 1, 2, 3, 4):
            k = (code, col, False)
            if k in spr_obs:
                spr_obs[k] *= 10
    for code in (0x222, 0x23E, 0x2AE, 0x2FE):
        spr_obs[(code, 0, True)] = spr_obs.get((code, 0, True), 0) * 10 + 50
    w1_sets = []
    for (code, col, tall), cnt in spr_obs.items():
        if tall:
            raw_px = np.concatenate([m.sprites[code % 2048], m.sprites[(code + 1) % 2048]], axis=0)
        else:
            raw_px = m.sprites[code % 2048]
        nz = raw_px[raw_px != 0]
        if nz.size == 0:
            continue
        cs = set(int(remap[col * 16 + int(p)]) for p in np.unique(nz))
        if cs:
            w1_sets.append((cnt, cs))
    # Brightest colour goes to index 31 (white hit-flash + inside COLOR17..31)
    luma = (amiga_rgb[1:32] * wts).sum(axis=1)
    white_idx = int(np.argmax(luma)) + 1
    chosen = set(range(1, 32))
    while len(chosen) > 15:
        best_c, best_loss = None, 10 ** 18
        for c in list(chosen):
            if c == white_idx:
                continue
            loss = sum(cnt for cnt, cs in w1_sets if cs <= chosen and c in cs)
            if loss < best_loss:
                best_loss = loss; best_c = c
        chosen.remove(best_c)
    rest = [c for c in range(1, 32) if c not in chosen]
    hw14 = [c for c in range(1, 32) if c in chosen and c != white_idx]
    order = [0] + rest + hw14 + [white_idx]
    assert len(order) == 32 and len(set(order)) == 32
    amiga = [amiga[idx] for idx in order]
    amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:NCOL]], np.float32)
    d = (((src_rgb[:, None, :] - amiga_rgb[None, 1:, :]) ** 2) * wts).sum(axis=2)
    remap = d.argmin(axis=1) + 1

# 3. map
base = (stage // 2) * 0x4000 + (stage & 1) * 0x2000
vertical = stage >= 5
W, H = (32, 128) if vertical else (128, 32)
words = np.zeros((H, W), np.int32)
for s in range(8):
    for strip in range(2):
        o = base + s * 0x200 + strip * 0x1000
        dd = np.frombuffer(m.bankrom[o:o + 0x200], '>u2').reshape(16, 16)
        if vertical: words[s * 16:s * 16 + 16, strip * 16:strip * 16 + 16] = dd
        else: words[strip * 16:strip * 16 + 16, s * 16:s * 16 + 16] = dd

# 4. tiles: one Amiga tile per distinct remapped 16x16 image
tiles = [np.zeros((16, 16), np.uint8)]
index = {tiles[0].tobytes(): 0}
ids = np.zeros((H, W), np.uint16)
# Front tiles: in a map cell with bit 15 set, the tile's pens 8-15 are drawn over
# the sprites. One entry per distinct (Amiga tile, mask) pair; id 0 = nothing in front.
fronts = [(0, np.zeros((16, 16), bool))]
findex = {}
fids = np.zeros((H, W), np.uint16)
flagged = 0
for r in range(H):
    for c in range(W):
        w = int(words[r, c])
        img = remap[384 + ((w >> 12) & 7) * 16 + m.tiles[(w & 0xFFF) % 2048].astype(np.int32)].astype(np.uint8)
        k = img.tobytes()
        if k not in index:
            index[k] = len(tiles); tiles.append(img)
        ids[r, c] = index[k]
        if w & 0x8000:
            flagged += 1
            fm = m.tiles[(w & 0xFFF) % 2048] >= 8
            if fm.any():
                fk = (index[k], fm.tobytes())
                if fk not in findex:
                    findex[fk] = len(fronts); fronts.append((index[k], fm))
                fids[r, c] = findex[fk]

bank = bytearray()
for t in tiles:
    for y in range(16):
        for p in range(BPP):
            wv = 0
            for x in range(16): wv = (wv << 1) | ((int(t[y, x]) >> p) & 1)
            bank += struct.pack('>H', wv)

fbank = bytearray(); ftab = bytearray()
for tid, fm in fronts:
    ftab += struct.pack('>H', tid)
    for y in range(16):
        wv = 0
        for x in range(16): wv = (wv << 1) | int(fm[y, x])
        fbank += struct.pack('>H', wv) * BPP          # the mask once per plane row
os.makedirs(outdir, exist_ok=True)
open(os.path.join(outdir, 'stage.front'), 'wb').write(fids.astype('>u2').tobytes())
open(os.path.join(outdir, 'front.tab'), 'wb').write(ftab)
open(os.path.join(outdir, 'front.bank'), 'wb').write(fbank)
fref = np.zeros((H * 16, W * 16), np.uint8)
for r in range(H):
    for c in range(W): fref[r * 16:r * 16 + 16, c * 16:c * 16 + 16] = fronts[fids[r, c]][1] * 255
Image.fromarray(fref, 'L').save(os.path.join(outdir, 'ref_front.png'))
print('front tiles: %d of %d map cells flagged, %d with pixels in front, %d distinct masks (%d bytes chip)' %
      (flagged, W * H, int((fids > 0).sum()), len(fronts) - 1, len(fbank)))
open(os.path.join(outdir, 'stage.pal'), 'wb').write(struct.pack('>32H', *amiga))
open(os.path.join(outdir, 'stage.map'), 'wb').write(ids.astype('>u2').tobytes())
open(os.path.join(outdir, 'stage.bank'), 'wb').write(bank)
json.dump(dict(stage=stage, w=W, h=H, tiles=len(tiles), bpp=BPP, fronts=len(fronts)), open(os.path.join(outdir, 'stage.json'), 'w'))
ref = np.zeros((H * 16, W * 16), np.uint8)
for r in range(H):
    for c in range(W): ref[r * 16:r * 16 + 16, c * 16:c * 16 + 16] = tiles[ids[r, c]]
Image.fromarray(amiga_rgb.astype(np.uint8)[ref], 'RGB').save(os.path.join(outdir, 'ref_map.png'))
# How far the fixed palette is from the arcade picture, over the sampled gameplay frames.
src = np.concatenate(frames, axis=0)
flat = src.reshape(-1, 3)
uniq, inv = np.unique(flat, axis=0, return_inverse=True)
du = (((uniq[:, None, :].astype(np.float32) - amiga_rgb[None, 1:, :]) ** 2) * wts).sum(axis=2)
qimg = amiga_rgb[1:][du.argmin(axis=1)][inv.reshape(-1)].reshape(src.shape)
err = np.abs(qimg - src).mean()
fh = HUD_BOTTOM - HUD_TOP
picks = [p for p in (3, 14, 24, 38) if p < len(frames)]
strip = np.concatenate([qimg[f * fh:(f + 1) * fh] for f in picks], axis=1).astype(np.uint8)
Image.fromarray(strip).save(os.path.join(outdir, 'quant_%d.png' % NCOL))
if NCOL == 32: Image.fromarray(np.concatenate([src[f * fh:(f + 1) * fh] for f in picks], axis=1)).save(os.path.join(outdir, 'quant_arcade.png'))
print('%d colours: mean abs error %.2f / 255 per channel over %d gameplay frames (%d distinct arcade colours)' % (NCOL, err, len(frames), len(uniq)))
print('stage %d: %dx%d tiles, %d distinct Amiga tiles (bank %d bytes chip), palette %s' %
      (stage, W, H, len(tiles), len(bank), ' '.join('%03X' % c for c in amiga[:NCOL])))
