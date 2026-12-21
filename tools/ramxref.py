#!/usr/bin/env python3
"""ramxref.py romdir symfile cov.pkl [lo hi]: who reads and writes each RAM address.

For every RAM/IO address in lo..hi (hex, default 0000-3FFF) touched in the traced runs
(tools/covtrace.py), list the routines of each CPU that read and wrote it. Runs of
addresses with the same users are folded into one line.
"""
import sys, os, pickle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import annotate as A

romdir, symf, covf = sys.argv[1:4]
lo, hi = (int(sys.argv[4], 16), int(sys.argv[5], 16)) if len(sys.argv) > 5 else (0, 0x3FFF)
cov = pickle.load(open(covf, 'rb'))
spaces = A.load_syms(symf)
rows = {}
for cpu in ('main', 'sub'):
    st = A.analyse(romdir, cpu, spaces, cov)
    owner = A.owner_of(st)
    def rname(p):
        p &= 0xFFFF
        o = owner.get(p)
        return A.name_of(st, o) if o is not None else '%04X' % p
    for a, users in cov[cpu]['ram'].items():
        if not lo <= a <= hi: continue
        for p, rw in users:
            rows.setdefault(a, {}).setdefault((cpu, rw), set()).add(rname(p))
def fmt(d):
    return '  '.join('%s %s: %s' % (c, rw, ' '.join(sorted(n))) for (c, rw), n in sorted(d.items()))
prev = None
for a in sorted(rows):
    t = fmt(rows[a])
    if prev and prev[2] == t and prev[1] == a - 1:
        prev[1] = a
    else:
        if prev: print('%04X-%04X  %s' % tuple(prev) if prev[0] != prev[1] else '%04X       %s' % (prev[0], prev[2]))
        prev = [a, a, t]
if prev: print('%04X-%04X  %s' % tuple(prev) if prev[0] != prev[1] else '%04X       %s' % (prev[0], prev[2]))
