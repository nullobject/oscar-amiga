"""run3.py romdir outprefix startstate nframes shot_every [opts]: autopilot play with per-frame stats (jsonl)."""
import sys, os, time, json, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar, LINES, CYC_PER_LINE
from PIL import Image
import numpy as np
romdir, outp, st, n, every = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
opts = dict(a.split('=') for a in sys.argv[6:])
m = Oscar(romdir)
m.restore(open(st, 'rb').read())
if 'dsw1' in opts: m.dsw1 = int(opts['dsw1'], 16)
coin_at = int(opts.get('coin', -1)); start_at = int(opts.get('start', -1)); play_from = int(opts.get('play', 1 << 30))
pattern = opts.get('pattern', 'right')
pcm = collections.Counter(); pcs = collections.Counter()
shots = []; out = open(outp + '.jsonl', 'w')
prev_bg = bytes(m.ram[0x2800:0x3000]); prev_pal = bytes(m.ram[0x3800:0x3C00]); prev_txt = bytes(m.ram[0x2000:0x2800])
t = time.time()
for i in range(n):
    if i == coin_at: m.coin()
    if i == coin_at + 6: m.in2 |= 2
    in0 = 0
    if start_at <= i < start_at + 10: in0 |= 0x80
    if i >= play_from:
        k = i - play_from
        if pattern == 'right':
            in0 |= 0x08
            if k % 6 < 3: in0 |= 0x10
            if k % 70 < 12: in0 |= 0x20
        elif pattern == 'mixed':
            ph = (k // 240) % 4
            in0 |= (0x08, 0x08, 0x04, 0x08)[ph]
            if k % 6 < 3: in0 |= 0x10
            if k % 45 < 14: in0 |= 0x20
            if (k // 100) % 5 == 4: in0 |= 0x01
    m.in0 = 0xFF ^ in0
    try:
        for line in range(LINES):
            m.vblank = 1 if (line < 8 or line >= 248) else 0
            m.main.run(CYC_PER_LINE); m.sub.run(CYC_PER_LINE)
            pcm[m.main.pc] += 1; pcs[m.sub.pc] += 1
        m.frame += 1
    except Exception as e:
        print('ERR frame', i, e, 'main pc %04X sub pc %04X' % (m.main.pc, m.sub.pc)); break
    rgb, vis, raw, info = m.frame_rgb()
    bg = bytes(m.ram[0x2800:0x3000]); pal = bytes(m.ram[0x3800:0x3C00]); txt = bytes(m.ram[0x2000:0x2800])
    bgch = sum(1 for j in range(0, 0x800, 2) if bg[j:j + 2] != prev_bg[j:j + 2])
    palch = sum(1 for j in range(0, 0x400, 2) if pal[j:j + 2] != prev_pal[j:j + 2])
    txch = sum(1 for j in range(0, 0x800, 2) if txt[j:j + 2] != prev_txt[j:j + 2])
    prev_bg, prev_pal, prev_txt = bg, pal, txt
    cells = info['cells']
    # per-scanline sprite cell coverage (visible lines 8..247)
    cov = np.zeros(256, np.int32)
    for (px, py, cd, col) in cells:
        if -16 < px < 256: cov[max(py, 0):max(min(py + 16, 256), 0)] += 1
    spr_cols = sorted(set(c[3] for c in cells))
    bgpix = vis[(vis >= 384)]; sppix = vis[vis < 256]; txpix = vis[(vis >= 256) & (vis < 384)]
    rec = dict(frame=m.frame, nspr=info['nspr'], cells=len(cells), maxline_cells=int(cov[8:248].max()), scroll=info['scroll'],
               bank=m.bank, colours=len(np.unique(raw[vis])), maxline_colours=max(len(np.unique(raw[vis[y]])) for y in range(0, 240, 4)),
               bg_colours=len(np.unique(raw[bgpix])) if bgpix.size else 0, spr_colours=len(np.unique(raw[sppix])) if sppix.size else 0,
               txt_colours=len(np.unique(raw[txpix])) if txpix.size else 0,
               bg_pals=sorted(set(int(w) >> 12 for w in info['bg_tiles'])), spr_pals=spr_cols, bgtiles=len(info['bg_tiles']),
               bgch=bgch, palch=palch, txch=txch, stage=m.ram[0x10], lives=m.ram[0x7D])
    out.write(json.dumps(rec) + '\n')
    if i % every == every - 1: shots.append(rgb)
print('%.1fs for %d frames' % (time.time() - t, n))
cols, per = 6, 24
for s0 in range(0, len(shots), per):
    part = shots[s0:s0 + per]
    r = (len(part) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * 258, r * 242), (40, 0, 60))
    for j, rgb in enumerate(part):
        sheet.paste(Image.fromarray(rgb, 'RGB'), ((j % cols) * 258 + 1, (j // cols) * 242 + 1))
    sheet.save('%s_sheet%d.png' % (outp, s0 // per))
tot = sum(pcm.values())
print('main pc top:', [('%04X' % a, round(100 * c / tot, 1)) for a, c in pcm.most_common(12)])
print('sub pc top:', [('%04X' % a, round(100 * c / tot, 1)) for a, c in pcs.most_common(12)])
print('sound cmds', sorted(set(v for f, v in m.sound_log)))
open(outp + '.state', 'wb').write(m.snapshot())
