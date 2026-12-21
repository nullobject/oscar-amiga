#!/usr/bin/env python3
"""checklabels.py romdir symfile startstate nframes [coin=N start=N play=N dsw1=HEX]

Check what the symbol file claims about RAM against the running arcade program.
Once a frame, at the moment the main CPU sits in vblank_wait with the sprite list
finished, test:

  scroll      scroll_x / scroll_y are the words in the BAC06 scroll registers
  sprites     sprites_prev entries of sprite_ram are in use and the rest are clear
  player      player_sx/sy = (scroll + 256 - player position) & 511
  objects     the same for every live record of shots, enemy_shots and enemies
  handshake   sub_ack reached 2 during the frame

Each line reports frames (or records) checked and how many disagreed.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar, LINES, CYC_PER_LINE
import annotate as A

romdir, symf, st, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
opts = dict(a.split('=') for a in sys.argv[5:])
spaces = A.load_syms(symf)
ram = {s.name: a for a, s in spaces['ram'].items()}
mainsym = {s.name: a for a, s in spaces['main'].items()}
VB = mainsym['vblank_wait']
m = Oscar(romdir)
m.restore(open(st, 'rb').read())
if 'dsw1' in opts: m.dsw1 = int(opts['dsw1'], 16)
coin_at = int(opts.get('coin', -1)); start_at = int(opts.get('start', -1)); play_from = int(opts.get('play', 1 << 30))
r = m.ram
w = lambda a: (r[a] << 8) | r[a + 1]
# table name -> (record size, count, offset of world Y, world X, screen Y, screen X)
TABLES = {'shots': (24, 3, 2, 5, 8, 10), 'enemy_shots': (25, 12, 2, 5, 8, 10), 'enemies': (30, 17, 3, 6, 9, 11)}
tally = {k: [0, 0] for k in ('scroll', 'sprites', 'player', 'handshake') + tuple(TABLES)}
def check(k, ok):
    tally[k][0] += 1
    if not ok: tally[k][1] += 1
for i in range(n):
    if i == coin_at: m.coin()
    if i == coin_at + 6: m.in2 |= 2
    in0 = 0
    if start_at <= i < start_at + 10: in0 |= 0x80
    if i >= play_from:
        k = i - play_from
        in0 |= 0x08 | (0x10 if k % 6 < 3 else 0) | (0x20 if k % 70 < 12 else 0)
    m.in0 = 0xFF ^ in0
    seen = ack = False
    for line in range(LINES):
        m.vblank = 1 if (line < 8 or line >= 248) else 0
        m.main.run(CYC_PER_LINE); m.sub.run(CYC_PER_LINE)
        if r[ram['sub_ack']] == 2: ack = True
        if not seen and VB <= m.main.pc < VB + 13 and r[ram['sub_ack']] >= 1 and not r[ram['player_flags']] & 0xC0:
            seen = True
            sy, sx = w(ram['scroll_y']), w(ram['scroll_x'])
            n_now = r[ram['sprites_prev']]
            used = [bool(r[ram['sprite_ram'] + 8 * j] & 0x80) for j in range(128)]
            check('sprites', all(used[:n_now]) and not any(used[n_now:]))
            check('player', w(ram['player_sy']) == (sy + 256 - w(ram['player_y'])) & 511 and
                            w(ram['player_sx']) == (sx + 256 - w(ram['player_x'])) & 511)
            for name, (size, count, oy, ox, osy, osx) in TABLES.items():
                for j in range(count):
                    b = ram[name] + j * size
                    if r[b] & 0x80 and not r[b] & 0x4C:
                        check(name, w(b + osy) == (sy + 256 - w(b + oy)) & 511 and w(b + osx) == (sx + 256 - w(b + ox)) & 511)
    m.frame += 1
    if seen:
        check('handshake', ack)
        # the registers are written inside vblank_wait, so compare after the frame
        check('scroll', (m.scroll[2] << 8 | m.scroll[3]) == w(ram['scroll_y']) and (m.scroll[0] << 8 | m.scroll[1]) == w(ram['scroll_x']))
bad = 0
for k, (tot, wrong) in tally.items():
    print('%-12s %6d checked, %d disagree' % (k, tot, wrong))
    bad += wrong
sys.exit(1 if bad else 0)
