#!/usr/bin/env python3
"""annotate.py romdir main|sub|bank0..3 symfile [--cov cov.pkl] [--out listing] [--report]

Labelled listing of one of Oscar's 6809 programs, with code and data kept apart.

Code is whatever can be reached: from the vectors, through jump tables, from every
`code` and `ptrs` entry in the symbol file and, with --cov, from every address the
emulator really executed (tools/covtrace.py). Everything else is data. Data is cut
at labels and at every address an instruction refers to, laid out as the symbol
file says (bytes, words, pointer tables, text), and with --cov each block names the routines
that read it.

Symbol file: one entry per line, `;` starts a comment that is carried into the listing.

    main 89B2 frame_loop                ; a code label (also: sub, bank0..bank3)
    main B521 spr_shape_tab words x4    ; data: bytes | words | text, optional xN count
    main B64B draw_tab ptrs x44         ; a table of pointers to code (ptrs) or to data (dptrs)
    ram  0010 stage                     ; RAM shared by both CPUs (0000-1FFF) or main only
    sram 0F00 sub_private               ; the sub CPU's private page
    ;; text                             ; an extra comment line for the entry above

--report prints coverage figures and what is still unlabelled instead of the listing.
The listing is derived from the ROMs: write it to out/, never commit it.
"""
import sys, os, re, pickle, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dis6809 as D
import autotrace as A

KINDS = ('bytes', 'words', 'ptrs', 'dptrs', 'text')


class Sym:
    def __init__(self, addr, name, kind=None, count=None, comment=''):
        self.addr, self.name, self.kind, self.count, self.comment = addr, name, kind, count, comment
        self.notes = []


def load_syms(path):
    spaces = collections.defaultdict(dict)
    last = None
    for ln, line in enumerate(open(path), 1):
        line = line.rstrip('\n')
        if line.lstrip().startswith(';;'):
            if last: last.notes.append(line.lstrip()[2:].strip())
            continue
        body, _, com = line.partition(';')
        f = body.split()
        if not f: continue
        if len(f) < 3: sys.exit('%s:%d: expected "space addr name"' % (path, ln))
        kind = count = None
        for x in f[3:]:
            if x in KINDS: kind = x
            elif re.fullmatch(r'x\d+', x): count = int(x[1:])
            else: sys.exit('%s:%d: unknown word %r' % (path, ln, x))
        last = Sym(int(f[1], 16), f[2], kind, count, com.strip())
        if last.addr in spaces[f[0]]: sys.exit('%s:%d: %s %04X is defined twice' % (path, ln, f[0], last.addr))
        spaces[f[0]][last.addr] = last
    return spaces


def unit(sym):
    return 2 if sym.kind in ('words', 'ptrs', 'dptrs') else 1


def analyse(romdir, which, spaces, cov):
    mem = D.build(romdir, which)
    rom_space = which
    syms = dict(spaces.get(rom_space, {}))
    if which.startswith('bank'):
        syms.update(spaces.get('main', {}))            # the fixed half is visible from every bank
    bank = int(which[4:]) if which.startswith('bank') else 0
    banked = which != 'sub'
    covname = 'sub' if which == 'sub' else 'main'
    def key(a): return (bank << 16) | a if banked and a < 0x8000 else a

    syms.setdefault(0xFFF0, Sym(0xFFF0, 'vectors', 'ptrs', 8, 'reserved, SWI3, SWI2, FIRQ, IRQ, SWI, NMI, reset'))
    extra = set()
    for s in syms.values():
        if not mem.has(s.addr): continue
        if s.kind is None: extra.add(s.addr)
        elif s.kind == 'ptrs':
            for i in range(s.count or 1):
                t = mem.w(s.addr + 2 * i)
                if t and mem.has(t) and t < 0xFFF0: extra.add(t)
    readers = {}
    dyn_exec = set()
    def mine(k): return (not banked) or k < 0x4000 or k >= 0x8000 or (k >> 16) == bank
    if cov:
        c = cov[covname]
        dyn_exec = {k & 0xFFFF for k in c['exec'] if mine(k) and mem.has(k & 0xFFFF)}
        for k, ts in c['calls'].items():
            extra |= {t & 0xFFFF for t in ts if mine(t) and mem.has(t & 0xFFFF)}
        for k, pcs in c['rom'].items():
            if mine(k): readers[k & 0xFFFF] = {p & 0xFFFF for p in pcs}
    tab_counts = {s.addr: s.count for s in syms.values() if s.kind == 'ptrs' and s.count and mem.has(s.addr)}
    mem2, code, xref, subs, tables = A.run(romdir, which, sorted(extra | dyn_exec), tab_counts=tab_counts)
    if readers:
        # Loops that sweep across code (ROM checksum, RAM copies) prove nothing about what is data.
        cov_bytes = set()
        for a, ins in code.items(): cov_bytes.update(range(a, a + ins[0]))
        hits = collections.Counter(p for a, pcs in readers.items() if a in cov_bytes for p in pcs)
        sweep = {p for p, n in hits.items() if n >= 32}
        readers = {a: pcs - sweep for a, pcs in readers.items() if pcs - sweep}
    # What the program read as data, or the symbol file calls data, is data: trace again with jump tables kept off it.
    deny = set(readers)
    for s in syms.values():
        if s.kind: deny.update(range(s.addr, s.addr + unit(s) * (s.count or 1)))
    mem2, code, xref, subs, tables = A.run(romdir, which, sorted(extra | dyn_exec), deny=deny, tab_counts=tab_counts)
    subs |= {s.addr for s in syms.values() if s.kind is None and s.addr in code}
    return dict(mem=mem, code=code, xref=xref, subs=subs, tables=tables, syms=syms, readers=readers,
                dyn_exec=dyn_exec, ram=spaces.get('sram' if which == 'sub' else 'ram', {}),
                shared=spaces.get('ram', {}), which=which)


def owner_of(st):
    """map every code address to the routine (labelled sub) it sits in"""
    owner, cur = {}, None
    for a in sorted(st['code']):
        if a in st['subs']: cur = a
        owner[a] = cur
    return owner


def name_of(st, a, auto=True):
    s = st['syms'].get(a)
    if s: return s.name
    if a < 0x4000:
        s = st['ram'].get(a) or (st['shared'].get(a) if a < 0x2000 or st['which'] != 'sub' else None)
        if s: return s.name
        h = D.hwname(a) if st['which'] != 'sub' else None
        return h.split('/')[0] if h and not h.endswith('RAM') else None
    if not auto: return None
    if a in st['code']:
        return ('sub_%04X' if a in st['subs'] else 'L%04X') % a
    if st['mem'].has(a): return 'D_%04X' % a
    return None


def operand(st, a, text, dref, tg):
    """replace addresses in the disassembled text by names"""
    for t in tg:
        n = name_of(st, t)
        if n: text = text.replace('$%04X' % t, n)
    if dref is not None:
        n = name_of(st, dref)
        if n: text = text.replace('$%04X' % dref, n)
    m = re.search(r'<\$([0-9A-F]{2})$', text)
    if m:
        n = name_of(st, int(m.group(1), 16))
        if n: text = text[:m.start()] + '<' + n
    return text


def data_refs(st):
    refs = collections.defaultdict(set)
    for a, (n, text, flow, tg, dref) in st['code'].items():
        if dref is not None and st['mem'].has(dref) and dref not in st['code']:
            refs[dref].add(a)
    for s in st['syms'].values():
        if s.kind == 'dptrs' and st['mem'].has(s.addr):
            for i in range(s.count or 1):
                t = st['mem'].w(s.addr + 2 * i)
                if st['mem'].has(t) and t not in st['code']: refs[t].add(s.addr)
    return refs


def listing(st, out):
    mem, code, xref, subs, syms = st['mem'], st['code'], st['xref'], st['subs'], st['syms']
    owner = owner_of(st)
    refs = data_refs(st)
    cov = set()
    for a, c in code.items(): cov.update(range(a, a + c[0]))
    def rname(p):
        o = owner.get(p)
        return name_of(st, o) if o is not None else '%04X' % p
    def header(s):
        for t in ([s.comment] if s.comment else []) + s.notes:
            out.write('; %s\n' % t)
    a = 0x4000
    while a < 0x10000:
        if not mem.has(a): a += 1; continue
        if a in code:
            n, text, flow, tg, dref = code[a]
            s = syms.get(a)
            if a in subs or s:
                out.write('\n')
                if s: header(s)
                callers = sorted({rname(x) for x in xref.get(a, ())})
                if callers: out.write('; called from %s\n' % ' '.join(callers[:10]) + (' ...' if len(callers) > 10 else '') + '\n')
                out.write('%s:\n' % name_of(st, a))
            elif a in xref:
                out.write('L%04X:\n' % a)
            raw = ' '.join('%02X' % mem.b(a + i) for i in range(n))
            mark = ' ' if (not st['dyn_exec'] or a in st['dyn_exec']) else '?'
            out.write('%04X:%s%-14s %s\n' % (a, mark, raw, operand(st, a, text, dref, tg)))
            if flow in ('stop', 'jump', 'ijump'): out.write('\n')
            a += n
            continue
        # ---- data block: runs to the next label, reference or instruction
        s = syms.get(a)
        end = a + 1
        limit = a + unit(s) * s.count if s and s.count else 0x10000
        while end < 0x10000 and mem.has(end) and end not in cov and end < limit and \
                (end not in syms) and (limit != 0x10000 or end not in refs):
            end += 1
        out.write('\n')
        if s: header(s)
        rd = sorted({rname(p) for x in range(a, end) for p in st['readers'].get(x, ())})
        if rd: out.write('; read by %s\n' % ' '.join(rd[:8]) + (' ...' if len(rd) > 8 else '') + '\n')
        elif st['readers']: out.write('; never read in the traced runs\n')
        if s or a in refs: out.write('%s:\n' % name_of(st, a))
        kind = s.kind if s and s.kind else 'bytes'
        p = a
        if kind in ('words', 'ptrs', 'dptrs'):
            while p + 1 < end:
                w = mem.w(p)
                t = name_of(st, w) if kind != 'words' else None
                out.write('%04X: .dw %s\n' % (p, t or '$%04X' % w)); p += 2
        elif kind == 'text':
            while p < end:
                q = min(end, p + 32)
                out.write('%04X: .text "%s"\n' % (p, ''.join(chr(mem.b(i)) if 32 <= mem.b(i) < 127 else '.' for i in range(p, q)))); p = q
        while p < end:
            q = min(end, p + 16)
            out.write('%04X: .db %s\n' % (p, ' '.join('%02X' % mem.b(i) for i in range(p, q)))); p = q
        a = end


def report(st, out):
    code, syms = st['code'], st['syms']
    cov = set()
    for a, c in code.items(): cov.update(range(a, a + c[0]))
    total = sum(1 for a in range(0x4000, 0x10000) if st['mem'].has(a))
    out.write('%s: %d bytes, %d code (%d instructions), %d data\n' % (st['which'], total, len(cov), len(code), total - len(cov)))
    if st['dyn_exec']:
        out.write('  executed in the traced runs: %d of %d instructions\n' % (len(st['dyn_exec'] & set(code)), len(code)))
        clash = sorted(a for a in st['readers'] if a in cov)
        out.write('  bytes both decoded as code and read as data: %d %s\n' % (len(clash), ' '.join('%04X' % a for a in clash[:12])))
    named = sum(1 for a in st['subs'] if a in syms)
    out.write('  routines: %d, named %d\n' % (len(st['subs']), named))
    refs = data_refs(st)
    out.write('  data blocks referred to by code: %d, named %d\n' % (len(refs), sum(1 for a in refs if a in syms)))
    for a, s in sorted(syms.items()):
        if st['mem'].has(a) and s.kind is None and a not in code:
            out.write('  WARNING %s %04X is labelled as code but is not reachable\n' % (s.name, a))
        if st['mem'].has(a) and s.kind and a in cov:
            out.write('  WARNING %s %04X is labelled as data but is reached as code\n' % (s.name, a))


def main():
    args = sys.argv[1:]
    covf = outf = None; rep = False; pos = []
    i = 0
    while i < len(args):
        if args[i] == '--cov': covf = args[i + 1]; i += 2
        elif args[i] == '--out': outf = args[i + 1]; i += 2
        elif args[i] == '--report': rep = True; i += 1
        else: pos.append(args[i]); i += 1
    romdir, which, symf = pos
    cov = pickle.load(open(covf, 'rb')) if covf else None
    st = analyse(romdir, which, load_syms(symf), cov)
    out = open(outf, 'w') if outf else sys.stdout
    (report if rep else listing)(st, out)


if __name__ == '__main__':
    main()
