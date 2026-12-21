#!/usr/bin/env python3
"""Iteratively trace code, discovering jump tables of the form LDr #table ... JMP/JSR [A|B,r]."""
import sys, re, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dis6809 as D

def find_tables(mem, code, lo_code):
    tabs = {}
    addrs = sorted(code)
    idx = {a: i for i, a in enumerate(addrs)}
    for a in addrs:
        n, text, flow, tg, dref = code[a]
        m = re.match(r'(JMP|JSR)\s+\[([ABD]),([XYU])\]', text)
        if not m: continue
        reg = m.group(3)
        for j in range(idx[a] - 1, max(idx[a] - 14, -1), -1):
            ja = addrs[j]
            _, t, jf, _, _ = code[ja]
            if jf in ('stop', 'jump', 'ijump'): break
            mm = re.match(r'LD%s\s+#\$([0-9A-F]{4})' % reg, t)
            if mm:
                tab = int(mm.group(1), 16)
                if tab not in tabs:
                    tabs[tab] = a
    return tabs

def table_entries(mem, tab, code, lo_code, hi_code=0x10000, deny=(), max_ents=128, stop_at=()):
    ents = []
    a = tab
    limit = 0x10000
    for s in stop_at:
        if s > tab: limit = min(limit, s)
    while a < limit and a not in code and len(ents) < max_ents:
        w = mem.w(a)
        if w == 0 or (w >> 8) == 0:
            ents.append(None); a += 2; continue
        if not (lo_code <= w < hi_code) or not mem.has(w) or w in deny:
            break
        ents.append(w)
        if w > tab: limit = min(limit, w)
        a += 2
    while ents and ents[-1] is None: ents.pop()
    return ents

def run(romdir, which, extra=(), deny=(), tab_counts=None):
    """deny: addresses known to be data; a jump table never points at one"""
    mem = D.build(romdir, which)
    # the main CPU's banked window 4000-7FFF holds only data, so its jump tables point at 8000 and up
    lo_code = 0x4000 if which == 'sub' else 0x8000
    # reset, NMI and IRQ; an unused vector points into the vector table itself
    entries = set(v for v in (mem.w(0xFFFE), mem.w(0xFFFC), mem.w(0xFFF8)) if v < 0xFFF0) | set(extra)
    tab_counts = tab_counts or {}
    tables = {}
    while True:
        code, xref, subs = D.trace(mem, entries)
        new = False
        found = find_tables(mem, code, lo_code)
        stop_at = set(found) | set(tab_counts) | set(entries)
        tables = {}
        for tab in sorted(found):
            site = found[tab]
            max_e = tab_counts.get(tab, 128)
            ents = table_entries(mem, tab, code, lo_code, deny=deny, max_ents=max_e, stop_at=stop_at)
            if not ents: continue
            tables[tab] = (site, ents)
            for e in ents:
                if e is not None:
                    stop_at.add(e)
                    if e not in entries:
                        entries.add(e); new = True
        if not new: break
    code, xref, subs = D.trace(mem, entries)
    for tab, (site, ents) in tables.items():
        for e in ents:
            if e is not None:
                subs.add(e); xref[e].add(tab)
    return mem, code, xref, subs, tables

if __name__ == '__main__':
    romdir, which, outf = sys.argv[1:4]
    extra = [int(x, 16) for x in sys.argv[4:]]
    mem, code, xref, subs, tables = run(romdir, which, extra)
    with open(outf, 'w') as f:
        D.listing(mem, code, xref, subs, 0x4000, 0x10000, f)
    nb = sum(c[0] for c in code.values())
    print('%s: %d insns, %d code bytes, %d subs, %d tables' % (which, len(code), nb, len(subs), len(tables)))
    for t in sorted(tables):
        s, e = tables[t]
        print('  table %04X (site %04X): %s' % (t, s, ' '.join('%04X' % x if x else '----' for x in e)))
    # gaps
    cov = set()
    for a, c in code.items():
        cov.update(range(a, a + c[0]))
    a = 0x4000; gaps = []
    while a < 0x10000:
        if mem.has(a) and a not in cov:
            s = a
            while a < 0x10000 and a not in cov and mem.has(a): a += 1
            if a - s >= 64: gaps.append((s, a))
        else: a += 1
    print('  gaps>=64: ' + ' '.join('%04X-%04X' % g for g in gaps))
