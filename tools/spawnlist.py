#!/usr/bin/env python3
"""spawnlist.py romdir symfile [stage]: decode the enemy placement lists in the sub ROM.

spawn_lists has one pointer per stage to a table of pointers, one per 256-pixel
strip of the level along its scroll axis. A strip's list is a count (bit 7 set =
none) and then 4 bytes per enemy: Y / 8, X / 8, flags (high nibble) and starting
state (low nibble), type. spawn_from_list starts an entry when the scroll edge
reaches its 8-pixel cell on the scroll axis: X in stages 1-5, Y in stages 6-8.

Without a stage, print for each enemy type the stages that place it and how many.
With a stage (1-8), list every placement.
"""
import sys, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import annotate as A
import dis6809 as D

romdir, symf = sys.argv[1], sys.argv[2]
only = int(sys.argv[3]) if len(sys.argv) > 3 else None
sub = {s.name: a for a, s in A.load_syms(symf)['sub'].items()}
mem = D.build(romdir, 'sub')
base = sub['spawn_lists']
count = collections.defaultdict(collections.Counter)
for stage in range(8):
    strips = mem.w(base + 2 * stage)
    for strip in range(8):
        p = mem.w(strips + 2 * strip)
        if not (0x4000 <= p < 0x10000): continue
        n = mem.b(p)
        if n & 0x80: continue
        for k in range(n):
            y, x, fl, ty = (mem.b(p + 1 + 4 * k + j) for j in range(4))
            count[ty][stage + 1] += 1
            if only == stage + 1:
                print('stage %d strip %d  type %02X  state %X  flags %X0  x %4d  y %4d' % (stage + 1, strip, ty, fl & 15, fl >> 4, x * 8, y * 8))
if only is None:
    for ty in sorted(count):
        print('type %02X  %3d placed  %s' % (ty, sum(count[ty].values()), '  '.join('stage %d: %d' % kv for kv in sorted(count[ty].items()))))
