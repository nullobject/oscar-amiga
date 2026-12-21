#!/usr/bin/env python3
"""enemytypes.py romdir symfile startstate nframes [coin=N start=N play=N dsw1=HEX clear=N pattern=mixed]

Catalogue the enemy types by watching the `enemies` table during a run. For each
type (byte 1 of a record) print the stages it appeared in, how many records were
seen, the states it went through (byte 2), its speed range, how far it travelled,
and the addresses of its update routine (sub CPU) and draw routine (main CPU).
"""
import sys, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
import annotate as A
import dis6809 as D

romdir, symf, st, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
opts = dict(a.split('=') for a in sys.argv[5:])
spaces = A.load_syms(symf)
ram = {s.name: a for a, s in spaces['ram'].items()}
tab = {sp: {s.name: a for a, s in spaces[sp].items()} for sp in ('main', 'sub')}
mm, sm = D.build(romdir, 'main'), D.build(romdir, 'sub')
m = Oscar(romdir); m.restore(open(st, 'rb').read())
if 'dsw1' in opts: m.dsw1 = int(opts['dsw1'], 16)
coin_at = int(opts.get('coin', -1)); start_at = int(opts.get('start', -1)); play_from = int(opts.get('play', 1 << 30))
clear_every = int(opts.get('clear', 0)); pattern = opts.get('pattern', 'right')
r = m.ram
s16 = lambda a: ((r[a] << 8 | r[a + 1]) ^ 0x8000) - 0x8000
w = lambda a: r[a] << 8 | r[a + 1]
T = collections.defaultdict(lambda: dict(stages=set(), births=0, states=set(), vy=[0, 0], vx=[0, 0], span=[0, 0], special=False, frames=0))
live = {}
for i in range(n):
    if i == coin_at: m.coin()
    if i == coin_at + 6: m.in2 |= 2
    in0 = 0
    if start_at <= i < start_at + 10: in0 |= 0x80
    if i >= play_from:
        k = i - play_from
        if pattern == 'right':
            in0 |= 0x08 | (0x10 if k % 6 < 3 else 0) | (0x20 if k % 70 < 12 else 0)
        else:
            in0 |= (0x08, 0x08, 0x04, 0x08)[(k // 240) % 4] | (0x10 if k % 6 < 3 else 0) | (0x20 if k % 45 < 14 else 0)
        if clear_every and k and k % clear_every == 0: r[ram['player_flags']] |= 0x40
    m.in0 = 0xFF ^ in0
    m.run_frame()
    for j in range(17):
        b = ram['enemies'] + 30 * j
        if not r[b] & 0x80:
            live.pop(j, None); continue
        t = T[r[b + 1]]
        if live.get(j, (None,))[0] != r[b + 1]:
            live[j] = (r[b + 1], w(b + 3), w(b + 6)); t['births'] += 1
        t['stages'].add(r[ram['stage']] + 1); t['frames'] += 1
        if r[b] & 0x04: t['special'] = True
        else: t['states'].add(r[b + 2])
        for key, o in (('vy', 13), ('vx', 15)):
            v = s16(b + o); t[key][0] = min(t[key][0], v); t[key][1] = max(t[key][1], v)
        _, y0, x0 = live[j]
        t['span'][0] = max(t['span'][0], abs(w(b + 3) - y0)); t['span'][1] = max(t['span'][1], abs(w(b + 6) - x0))
print('type stages        seen  states            vy(8.8)        vx(8.8)        moved y,x   update draw  dying')
for ty in range(44):
    t = T.get(ty)
    upd = sm.w(tab['sub']['enemy_type_tab'] + 2 * ty)
    drw = mm.w(tab['main']['enemy_draw_tab'] + 2 * ty); die = mm.w(tab['main']['enemy_dying_draw_tab'] + 2 * ty)
    if not t:
        print('%02X   never seen                                                                    %04X   %04X  %04X' % (ty, upd, drw, die)); continue
    print('%02X   %-13s %4d  %-17s %5d..%-6d  %5d..%-6d  %4d,%-5d  %04X   %04X  %04X%s' % (
        ty, ','.join(map(str, sorted(t['stages']))), t['births'], ','.join('%X' % x for x in sorted(t['states']))[:17],
        t['vy'][0], t['vy'][1], t['vx'][0], t['vx'][1], t['span'][0], t['span'][1], upd, drw, die, '  special' if t['special'] else ''))
