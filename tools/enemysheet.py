#!/usr/bin/env python3
"""enemysheet.py romdir symfile playstate outdir: put one enemy of each type on screen and watch it.

Starting from a saved state taken during play, each type in turn is written into
a free record of the `enemies` table near the player (flags and starting state
from its first placement in spawn_lists, or 80/0 if it is never placed) and the
machine runs on for 90 frames with no input. Printed per type: how many sprite
list entries it adds, how far it moves, how many enemy shots it fires, the states
it passes through and whether its record is still alive at the end. A picture of
frame 30 goes to outdir/enemy_NN.png (derived from the ROMs: keep it in out/).
The stage's palette and map are those of the saved state, so colours are only
right for types that belong to that stage.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
import annotate as A
import dis6809 as D
from PIL import Image

romdir, symf, statef, outdir = sys.argv[1:5]
spaces = A.load_syms(symf)
ram = {s.name: a for a, s in spaces['ram'].items()}
sub = {s.name: a for a, s in spaces['sub'].items()}
smem = D.build(romdir, 'sub')
first = {}
for stage in range(8):
    strips = smem.w(sub['spawn_lists'] + 2 * stage)
    for strip in range(8):
        p = smem.w(strips + 2 * strip)
        if 0x4000 <= p and not smem.b(p) & 0x80:
            for k in range(smem.b(p)):
                fl, ty = smem.b(p + 3 + 4 * k), smem.b(p + 4 + 4 * k)
                first.setdefault(ty, fl)
blob = open(statef, 'rb').read()
SLOT = 16
def run(ty):
    m = Oscar(romdir); m.restore(blob); m.dsw1 = 0xBF
    r = m.ram; w = lambda a: r[a] << 8 | r[a + 1]
    b = ram['enemies'] + 30 * SLOT
    if ty is not None:
        fl = first.get(ty, 0x80)
        for j in range(30): r[b + j] = 0
        r[b] = (fl & 0xF0) | 0x80; r[b + 1] = ty; r[b + 2] = fl & 0x0F
        y, x = w(ram['player_y']) + 48, w(ram['player_x']) + 72
        r[b + 3], r[b + 4], r[b + 6], r[b + 7] = y >> 8, y & 255, x >> 8, x & 255
        y0, x0 = y, x
    out = dict(n=[], states=set(), shots=0, dy=0, dx=0, alive=True, img=None)
    for i in range(90):
        m.in0 = 0xFF
        try: m.run_frame()
        except RuntimeError as e:
            out['crash'] = str(e); break
        out['n'].append(r[ram['sprites_prev']])
        out['shots'] = max(out['shots'], sum(1 for j in range(12) if r[ram['enemy_shots'] + 25 * j] & 0x80))
        if ty is not None:
            if r[b] & 0x80 and r[b + 1] == ty:
                out['states'].add(r[b + 2]); out['dy'] = w(b + 3) - y0; out['dx'] = w(b + 6) - x0
            else: out['alive'] = False
        if i == 30 and ty is not None: out['img'] = m.frame_rgb()[0]
    return out
base = run(None)
os.makedirs(outdir, exist_ok=True)
print('type placed  sprites(+f10,+f30,+f80)  moved y,x   shots  states        end')
for ty in range(44):
    o = run(ty)
    if o['img'] is not None: Image.fromarray(o['img'], 'RGB').save(os.path.join(outdir, 'enemy_%02X.png' % ty))
    d = [o['n'][f] - base['n'][f] if f < len(o['n']) else 0 for f in (10, 30, 80)]
    print('%02X   %-6s  %3d %3d %3d              %5d,%-5d  %2d     %-13s %s' % (
        ty, '%02X' % first[ty] if ty in first else '-', d[0], d[1], d[2], o['dy'], o['dx'], o['shots'] - base['shots'],
        ','.join('%X' % s for s in sorted(o['states']))[:13], o.get('crash') or ('alive' if o['alive'] else 'gone')))
