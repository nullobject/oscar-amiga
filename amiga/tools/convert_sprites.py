#!/usr/bin/env python3
"""Record real gameplay from the arcade code and convert its sprites into Amiga bobs.

usage: convert_sprites.py <romdir> <run.state> <nframes> <outdir> [skip=0] [first=0] [input=play|none]
       (needs <outdir>/stage.pal, stage.json, ref_map.png, ref_front.png)

Records <nframes> frames (an even number) after the first <skip>, played by the
autopilot (input=play) or left alone (input=none: the attract mode plays itself).
<outdir> is the stage's own folder. The demo plays the stages' recordings one after
the other, so the reference pictures are numbered from <first>, this recording's
first frame in the whole replay, and go to the folder above <outdir>.

Each arcade sprite entry (w x h cells of 16x16) becomes one bob (two entries side by side
are joined), split into pieces at most 32px wide; pieces with no pixels are dropped and the rest are trimmed to the bounding
box of their pixels. Bobs are unique by image after remapping to the Amiga palette.

  bobs.bank    chip data: per bob, image then mask; planes interleaved, w words per plane row
  bobs.tab     per bob: uint16 w_words, uint16 h_px, uint32 offset into bobs.bank
  replay.bin   per frame: uint16 cam_x, cam_y, count, then count x (int16 world_x, world_y, uint16 bob)
  replay.json  counts;  ref_frame_<n>.png  reference composites for chosen frames;
  ../refs/fNNNN.png  the same for every odd frame
  and the HUD's font, recording and references (see hudconv.py)
"""
import sys, os, struct, json, re
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
from oscar_emu import Oscar, W_RGB
sys.path.insert(0, HERE)
from hudconv import HudRecorder
from PIL import Image
import numpy as np

romdir, state, nframes, outdir = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
shared = os.path.join(outdir, '..')
BPP = json.load(open(os.path.join(outdir, 'stage.json')))['bpp']
NCOL = 1 << BPP
SKIP = int(sys.argv[5]) if len(sys.argv) > 5 else 0   # frames to run before recording starts
FIRST = int(sys.argv[6]) if len(sys.argv) > 6 else 0  # the recording's first frame in the whole replay
INPUT = sys.argv[7] if len(sys.argv) > 7 else 'play'
assert nframes % 2 == 0 and FIRST % 2 == 0, 'a picture is two recorded frames'
amiga = struct.unpack('>32H', open(os.path.join(outdir, 'stage.pal'), 'rb').read())
amiga_rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in amiga[:NCOL]], np.float32)
wts = np.array([0.30, 0.59, 0.11], np.float32)
dac = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)
near_cache = {}
def nearest(c12):
    if c12 not in near_cache:
        rgb = np.array([dac(c12 & 15), dac((c12 >> 4) & 15), dac((c12 >> 8) & 15)], np.float32)
        near_cache[c12] = int((((amiga_rgb[1:] - rgb) ** 2) * wts).sum(axis=1).argmin()) + 1
    return near_cache[c12]

m = Oscar(romdir); m.restore(open(state, 'rb').read()); m.dsw1 = 0xBF
hud = HudRecorder(m, dac)
bobs = []; bob_index = {}
frames = []
for i in range(SKIP + nframes):
    if INPUT == 'play': m.in0 = 0xFF ^ (0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0))
    m.run_frame()
    if i < SKIP: continue
    hud.frame()
    sx = (m.scroll[0] << 8) | m.scroll[1]; sy = (m.scroll[2] << 8) | m.scroll[3]
    pal = np.frombuffer(bytes(m.ram[0x3800:0x3A00]), '>u2').astype(np.int32) & 0xFFF
    spr = np.frombuffer(m.sprbuf, '>u2')
    items = []
    ents = []                                           # this frame's sprites: (left, top, image), in draw order
    offs = 0
    while offs < 0x400:
        d0 = int(spr[offs]); d2 = int(spr[offs + 2])
        if not d0 & 0x8000:
            offs += 4; continue
        colour = d2 >> 12
        flipx, flipy = bool(d0 & 0x2000), bool(d0 & 0x4000)
        h = 1 << ((d0 & 0x1800) >> 11); w = 1 << ((d0 & 0x0600) >> 9)
        x0 = d2 & 0x1FF; y0 = d0 & 0x1FF
        if x0 >= 256: x0 -= 512
        if y0 >= 256: y0 -= 512
        x0 = 240 - x0; y0 = 240 - y0
        img = np.zeros((16 * h, 16 * w), np.uint8)
        for x in range(w):
            if offs < 0x400:
                code = int(spr[offs + 1]) & 0x1FFF
                code &= ~(h - 1)
                if flipy: incy = -1
                else: code += h - 1; incy = 1
                for y in range(h):
                    t = m.sprites[(code - y * incy) % 2048]
                    if flipx: t = t[:, ::-1]
                    if flipy: t = t[::-1, :]
                    img[(h - 1 - y) * 16:(h - y) * 16, (w - 1 - x) * 16:(w - x) * 16] = t
            offs += 4
        left, top = x0 - 16 * (w - 1), y0 - 16 * (h - 1)
        lut = np.array([0] + [nearest(int(pal[colour * 16 + p])) for p in range(1, 16)], np.uint8)
        img = lut[img]
        ents.append((left, top, img))
    # The arcade builds wider objects from 16px-wide sprites side by side. Two
    # consecutive ones that abut exactly become one bob: half the per-bob work
    # and one shift word between them, not two. (Consecutive, so the draw order
    # against everything else is unchanged.)
    merged = []
    for left, top, img in ents:
        if merged:
            pl, pt, pi = merged[-1]
            if pt == top and pi.shape[0] == img.shape[0] and pi.shape[1] + img.shape[1] <= 32:
                if left == pl + pi.shape[1]:
                    merged[-1] = (pl, pt, np.concatenate([pi, img], axis=1)); continue
                if pl == left + img.shape[1]:
                    merged[-1] = (left, pt, np.concatenate([img, pi], axis=1)); continue
        merged.append((left, top, img))
    for left, top, img in merged:
        w = img.shape[1] // 16
        for cx in range(0, w, 2):                       # pieces at most 2 cells (32px) wide
            piece = img[:, cx * 16:(cx + 2) * 16]
            if not piece.any(): continue
            # Trim to the bounding box of the non-transparent pixels (to the pixel:
            # the blit shifts anyway), then pad the width back up to whole words.
            ys = np.nonzero(piece.any(axis=1))[0]; xs = np.nonzero(piece.any(axis=0))[0]
            tx, ty = int(xs[0]), int(ys[0])
            piece = piece[ty:int(ys[-1]) + 1, tx:int(xs[-1]) + 1]
            padw = -piece.shape[1] % 16
            if padw: piece = np.pad(piece, ((0, 0), (0, padw)))
            px, py = left + cx * 16 + tx, top + ty
            if px >= 256 or px + piece.shape[1] <= 0 or py >= 248 or py + piece.shape[0] <= 8: continue
            k = (piece.shape, piece.tobytes())
            if k not in bob_index:
                bob_index[k] = len(bobs); bobs.append(piece.copy())
            items.append((sx + px, sy + py, bob_index[k]))
    frames.append((sx, sy + 8, items))

bank = bytearray(); tab = bytearray()
for b in bobs:
    h, wpx = b.shape; ww = wpx // 16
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
rep = bytearray()
for cx, cy, items in frames:
    rep += struct.pack('>HHH', cx, cy, len(items))
    for wx, wy, bid in items: rep += struct.pack('>hhH', wx, wy, bid)
open(os.path.join(outdir, 'bobs.bank'), 'wb').write(bank)
open(os.path.join(outdir, 'bobs.tab'), 'wb').write(tab)
open(os.path.join(outdir, 'replay.bin'), 'wb').write(rep)
hud.write(outdir, shared, FIRST)

cells = [sum(bobs[b].size // 256 for _, _, b in it) for _, _, it in frames]
cnt = [len(it) for _, _, it in frames]
busiest = int(np.argmax(cells))
print('%d frames, %d unique bobs, bank %d bytes chip, replay %d bytes' % (len(frames), len(bobs), len(bank), len(rep)))
print('bobs/frame avg %.1f max %d; 16x16 cells/frame avg %.1f p95 %d max %d (frame %d)' %
      (np.mean(cnt), max(cnt), np.mean(cells), sorted(cells)[int(len(cells) * .95)], max(cells), busiest))
print('camera x %d..%d y %d..%d' % (min(f[0] for f in frames), max(f[0] for f in frames), min(f[1] for f in frames), max(f[1] for f in frames)))
ref_map = np.array(Image.open(os.path.join(outdir, 'ref_map.png')).convert('RGB'))
ref_front = np.array(Image.open(os.path.join(outdir, 'ref_front.png'))) > 0   # tile pixels drawn over sprites
MAP_H, MAP_W = ref_map.shape[:2]
rgb8 = amiga_rgb.astype(np.uint8)
def composite(n):
    cx, cy, items = frames[n]
    canvas = np.zeros((MAP_H + 256, MAP_W + 256, 3), np.uint8); canvas[:MAP_H, :MAP_W] = ref_map
    for wx, wy, bid in items:
        b = bobs[bid]; hh, ww = b.shape
        y0, x0 = max(wy, 0), max(wx, 0)
        part = b[y0 - wy:, x0 - wx:]
        view = canvas[y0:y0 + part.shape[0], x0:x0 + part.shape[1]]
        part = part[:view.shape[0], :view.shape[1]]
        view[part > 0] = rgb8[part[part > 0]]
    canvas[:MAP_H, :MAP_W][ref_front] = ref_map[ref_front]
    return canvas[cy:cy + 240, cx:cx + 256]
# The 25 fps display shows every second recorded frame (the odd ones); all of
# them are written to refs/ so a live screenshot can be matched to one.
os.makedirs(os.path.join(shared, 'refs'), exist_ok=True)
for n in range(1, len(frames), 2):
    Image.fromarray(composite(n)).save(os.path.join(shared, 'refs', 'f%04d.png' % (FIRST + n)))
picks = sorted(set([busiest | 1, (len(frames) // 3) | 1, (len(frames) - 1) | 1]))
for n in picks:
    cx, cy, items = frames[n]
    Image.fromarray(composite(n)).save(os.path.join(outdir, 'ref_frame_%d.png' % (FIRST + n)))
    print('reference frame %d: camera (%d,%d), %d bobs, %d cells' % (FIRST + n, cx, cy, len(items), cells[n]))
json.dump(dict(first=FIRST, frames=len(frames), bobs=len(bobs), picks=[FIRST + n for n in picks], cams=[frames[n][:2] for n in picks], cells=cells),
          open(os.path.join(outdir, 'replay.json'), 'w'))
