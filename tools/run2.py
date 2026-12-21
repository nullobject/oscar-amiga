"""run2.py romdir outprefix startstate|- nframes shot_every [frame:action ...]
actions: coin, start, in0=HEX (active-high mask of pressed bits), save=path"""
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
from PIL import Image
import numpy as np
romdir, outp, st, n, every = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
acts = {}
for a in sys.argv[6:]:
    f, x = a.split(':', 1); acts.setdefault(int(f), []).append(x)
m = Oscar(romdir)
if st != '-': m.restore(open(st, 'rb').read())
f0 = m.frame
shots = []; stats = []
t = time.time()
coin_release = -1
for i in range(n):
    for x in acts.get(i, []):
        if x == 'coin': m.coin(); coin_release = i + 6
        elif x.startswith('in0='): m.in0 = 0xFF ^ int(x[4:], 16)
        elif x.startswith('save='): open(x[5:], 'wb').write(m.snapshot())
    if i == coin_release: m.in2 |= 0x02
    try:
        m.run_frame()
    except Exception as e:
        print('ERR frame', i, e, 'main pc %04X sub pc %04X' % (m.main.pc, m.sub.pc)); break
    if i % every == every - 1:
        rgb, vis, raw, info = m.frame_rgb()
        shots.append((m.frame, rgb))
        ncol = len(np.unique(raw[vis]))
        perline = max(len(np.unique(raw[vis[y]])) for y in range(240))
        stats.append(dict(frame=m.frame, nspr=info['nspr'], cells=len(info['cells']), scroll=info['scroll'], ctrl=info['ctrl'],
                          bank=m.bank, colours=ncol, maxline=perline, bgtiles=len(info['bg_tiles'])))
print('%.1fs for %d frames' % (time.time() - t, n))
cols = 6
rows = (len(shots) + cols - 1) // cols
per = 24
for s0 in range(0, len(shots), per):
    part = shots[s0:s0 + per]
    r = (len(part) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * 258, r * 242), (40, 0, 60))
    for j, (fr, rgb) in enumerate(part):
        sheet.paste(Image.fromarray(rgb, 'RGB'), ((j % cols) * 258 + 1, (j // cols) * 242 + 1))
    sheet.save('%s_sheet%d.png' % (outp, s0 // per))
for s in stats: print(json.dumps(s))
print('sound', m.sound_log)
open(outp + '.state', 'wb').write(m.snapshot())
