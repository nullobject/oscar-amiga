#!/usr/bin/env python3
"""Small recursive-descent MC6809 disassembler for the Oscar ROM set.

usage: dis6809.py <romdir> <main|sub|bankN> [--entry hexaddr ...] [--linear start end]
"""
import sys, os, collections

INH, IMM8, IMM16, DIR, IDX, EXT, REL8, REL16, REG, STK = range(10)

OPS = {}
def op(code, name, mode):
    OPS[code] = (name, mode)

rm = ['NEG', None, None, 'COM', 'LSR', None, 'ROR', 'ASR', 'LSL', 'ROL', 'DEC', None, 'INC', 'TST', 'JMP', 'CLR']
for i, n in enumerate(rm):
    if n:
        op(0x00 + i, n, DIR); op(0x60 + i, n, IDX); op(0x70 + i, n, EXT)
        if n != 'JMP':
            op(0x40 + i, n + 'A', INH); op(0x50 + i, n + 'B', INH)
for c, n, m in [(0x12, 'NOP', INH), (0x13, 'SYNC', INH), (0x16, 'LBRA', REL16), (0x17, 'LBSR', REL16),
                (0x19, 'DAA', INH), (0x1A, 'ORCC', IMM8), (0x1C, 'ANDCC', IMM8), (0x1D, 'SEX', INH),
                (0x1E, 'EXG', REG), (0x1F, 'TFR', REG), (0x30, 'LEAX', IDX), (0x31, 'LEAY', IDX),
                (0x32, 'LEAS', IDX), (0x33, 'LEAU', IDX), (0x34, 'PSHS', STK), (0x35, 'PULS', STK),
                (0x36, 'PSHU', STK), (0x37, 'PULU', STK), (0x39, 'RTS', INH), (0x3A, 'ABX', INH),
                (0x3B, 'RTI', INH), (0x3C, 'CWAI', IMM8), (0x3D, 'MUL', INH), (0x3F, 'SWI', INH)]:
    op(c, n, m)
br = ['BRA', 'BRN', 'BHI', 'BLS', 'BCC', 'BCS', 'BNE', 'BEQ', 'BVC', 'BVS', 'BPL', 'BMI', 'BGE', 'BLT', 'BGT', 'BLE']
for i, n in enumerate(br):
    op(0x20 + i, n, REL8)
    if i:
        op(0x1020 + i, 'L' + n, REL16)
ra = ['SUBA', 'CMPA', 'SBCA', 'SUBD', 'ANDA', 'BITA', 'LDA', 'STA', 'EORA', 'ADCA', 'ORA', 'ADDA', 'CMPX', 'JSR', 'LDX', 'STX']
rb = ['SUBB', 'CMPB', 'SBCB', 'ADDD', 'ANDB', 'BITB', 'LDB', 'STB', 'EORB', 'ADCB', 'ORB', 'ADDB', 'LDD', 'STD', 'LDU', 'STU']
W16 = {'SUBD', 'CMPX', 'LDX', 'ADDD', 'LDD', 'LDU', 'CMPD', 'CMPY', 'LDY', 'LDS', 'CMPU', 'CMPS'}
for base, tab in ((0x80, ra), (0xC0, rb)):
    for i, n in enumerate(tab):
        for j, m in enumerate((None, DIR, IDX, EXT)):
            if m is None:
                if n.startswith('ST') or n == 'JSR':
                    continue
                m = IMM16 if n in W16 else IMM8
            op(base + j * 16 + i, n, m)
op(0x8D, 'BSR', REL8)
for pg, tab in ((0x10, {0x83: 'CMPD', 0x8C: 'CMPY', 0x8E: 'LDY', 0x8F: 'STY', 0xCE: 'LDS', 0xCF: 'STS'}),
                (0x11, {0x83: 'CMPU', 0x8C: 'CMPS'})):
    for c, n in tab.items():
        for j, m in enumerate((IMM16, DIR, IDX, EXT)):
            if n.startswith('ST') and j == 0:
                continue
            op((pg << 8) | (c + j * 16), n, m)
op(0x103F, 'SWI2', INH); op(0x113F, 'SWI3', INH)

REGS = ['D', 'X', 'Y', 'U', 'S', 'PC', '?', '?', 'A', 'B', 'CC', 'DP', '?', '?', '?', '?']
IREG = 'XYUS'

HW = {0x3C00: 'IN0/BAC06_CTRL0', 0x3C01: 'IN1', 0x3C02: 'IN2/BAC06_CTRL2', 0x3C03: 'DSW0', 0x3C04: 'DSW1/BAC06_CTRL4',
      0x3C06: 'BAC06_CTRL6', 0x3C10: 'BAC06_SCROLLX_HI', 0x3C11: 'BAC06_SCROLLX_LO', 0x3C12: 'BAC06_SCROLLY_HI',
      0x3C13: 'BAC06_SCROLLY_LO', 0x3C80: 'SPRITE_DMA', 0x3D00: 'BANK', 0x3D80: 'SOUND_LATCH', 0x3E00: 'COIN_CLR',
      0x3E80: 'SUB_IRQ_ON', 0x3E81: 'MAIN_IRQ_OFF', 0x3E82: 'MAIN_IRQ_ON', 0x3E83: 'SUB_IRQ_OFF'}

def hwname(a):
    if a in HW: return HW[a]
    if 0x2000 <= a < 0x2800: return 'TEXTRAM'
    if 0x2800 <= a < 0x3000: return 'BGRAM'
    if 0x3000 <= a < 0x3800: return 'SPRRAM'
    if 0x3800 <= a < 0x3C00: return 'PALRAM'
    return None


class Mem:
    def __init__(self):
        self.m = {}
    def load(self, addr, data):
        for i, b in enumerate(data):
            self.m[addr + i] = b
    def has(self, a): return a in self.m
    def b(self, a): return self.m.get(a, 0)
    def w(self, a): return (self.b(a) << 8) | self.b(a + 1)


def s8(v): return v - 256 if v & 0x80 else v
def s16(v): return v - 65536 if v & 0x8000 else v


def decode(mem, pc):
    """returns (length, text, flow, targets, dataref). flow: 'next','jump','call','cond','stop','ijump'"""
    start = pc
    o = mem.b(pc); pc += 1
    if o in (0x10, 0x11):
        o = (o << 8) | mem.b(pc); pc += 1
    if o not in OPS:
        return 1, 'FCB $%02X ; ???' % mem.b(start), 'stop', [], None
    name, mode = OPS[o]
    flow, tg, dref, arg = 'next', [], None, ''
    if mode == IMM8:
        arg = '#$%02X' % mem.b(pc); pc += 1
    elif mode == IMM16:
        dref = mem.w(pc); arg = '#$%04X' % dref; pc += 2
    elif mode == DIR:
        arg = '<$%02X' % mem.b(pc); pc += 1
    elif mode == EXT:
        dref = mem.w(pc); arg = '$%04X' % dref; pc += 2
    elif mode == REL8:
        t = (pc + 1 + s8(mem.b(pc))) & 0xFFFF; pc += 1
        arg = '$%04X' % t; tg = [t]
    elif mode == REL16:
        t = (pc + 2 + s16(mem.w(pc))) & 0xFFFF; pc += 2
        arg = '$%04X' % t; tg = [t]
    elif mode == REG:
        p = mem.b(pc); pc += 1
        arg = '%s,%s' % (REGS[p >> 4], REGS[p & 15])
    elif mode == STK:
        p = mem.b(pc); pc += 1
        other = 'U' if name[-1] == 'S' else 'S'
        names = ['CC', 'A', 'B', 'DP', 'X', 'Y', other, 'PC']
        arg = ','.join(n for i, n in enumerate(names) if p & (1 << i))
        if name.startswith('PUL') and p & 0x80:
            flow = 'stop'
    elif mode == IDX:
        p = mem.b(pc); pc += 1
        r = IREG[(p >> 5) & 3]
        if not p & 0x80:
            off = p & 0x1F
            if off & 0x10: off -= 32
            arg = '%d,%s' % (off, r)
        else:
            t = p & 0x0F
            ind = p & 0x10
            if t == 0: a = ',%s+' % r
            elif t == 1: a = ',%s++' % r
            elif t == 2: a = ',-%s' % r
            elif t == 3: a = ',--%s' % r
            elif t == 4: a = ',%s' % r
            elif t == 5: a = 'B,%s' % r
            elif t == 6: a = 'A,%s' % r
            elif t == 8: a = '%d,%s' % (s8(mem.b(pc)), r); pc += 1
            elif t == 9:
                v = mem.w(pc); pc += 2
                a = '$%04X,%s' % (v, r); dref = v
            elif t == 11: a = 'D,%s' % r
            elif t == 12:
                v = (pc + 1 + s8(mem.b(pc))) & 0xFFFF; pc += 1
                a = '$%04X,PCR' % v; dref = v
            elif t == 13:
                v = (pc + 2 + s16(mem.w(pc))) & 0xFFFF; pc += 2
                a = '$%04X,PCR' % v; dref = v
            elif t == 15:
                v = mem.w(pc); pc += 2
                a = '$%04X' % v; dref = v
            else: a = '?idx%02X' % p
            arg = '[%s]' % a if ind else a
    if name in ('BRA', 'LBRA'):
        flow = 'jump'
    elif name in ('BSR', 'LBSR'):
        flow = 'call'
    elif mode in (REL8, REL16):
        flow = 'cond'
    elif name == 'JMP':
        if mode == EXT: flow, tg = 'jump', [dref]
        else: flow = 'ijump'
    elif name == 'JSR':
        if mode == EXT: flow, tg = 'call', [dref]
    elif name in ('RTS', 'RTI'):
        flow = 'stop'
    elif name in ('TFR', 'EXG') and arg.endswith(',PC'):
        flow = 'ijump'
    return pc - start, ('%-5s %s' % (name, arg)).rstrip(), flow, tg, dref


def trace(mem, entries, lo=0, hi=0x10000):
    code = {}           # addr -> (len, text, flow, targets, dref)
    xref = collections.defaultdict(set)
    subs = set()
    work = list(entries)
    covered = set()
    while work:
        pc = work.pop()
        while True:
            if pc in code or not mem.has(pc) or not (lo <= pc < hi) or pc in covered:
                break
            ins = decode(mem, pc)
            code[pc] = ins
            for i in range(ins[0]): covered.add(pc + i)
            n, text, flow, tg, dref = ins
            for t in tg:
                xref[t].add(pc)
                work.append(t)
                if flow == 'call': subs.add(t)
            if flow in ('stop', 'jump', 'ijump'):
                break
            pc += n
    return code, xref, subs


def listing(mem, code, xref, subs, lo, hi, out):
    a = lo
    while a < hi:
        if not mem.has(a):
            a += 1; continue
        if a in code:
            n, text, flow, tg, dref = code[a]
            if a in subs: out.write('\n; ---- sub_%04X  (called from %s)\n' % (a, ' '.join('%04X' % x for x in sorted(xref[a])[:12])))
            elif a in xref: out.write('L%04X:   ; <- %s\n' % (a, ' '.join('%04X' % x for x in sorted(xref[a])[:8])))
            raw = ' '.join('%02X' % mem.b(a + i) for i in range(n))
            cm = ''
            if dref is not None and hwname(dref): cm = ' ; ' + hwname(dref)
            out.write('%04X: %-14s %s%s\n' % (a, raw, text, cm))
            if flow in ('stop', 'jump', 'ijump'): out.write('\n')
            a += n
        else:
            e = a
            while e < hi and e not in code and mem.has(e) and e - a < 16 and (e == a or e not in xref):
                e += 1
            raw = ' '.join('%02X' % mem.b(i) for i in range(a, e))
            txt = ''.join(chr(mem.b(i)) if 32 <= mem.b(i) < 127 else '.' for i in range(a, e))
            out.write('%04X: .db %-48s ; %s\n' % (a, raw, txt))
            a = e


def build(romdir, which):
    rd = lambda f: open(os.path.join(romdir, f), 'rb').read()
    mem = Mem()
    if which == 'sub':
        mem.load(0x4000, rd('du11')[0x4000:])
    else:
        mem.load(0x8000, rd('du10'))
        bank = int(which[4:]) if which.startswith('bank') else 0
        mem.load(0x4000, rd('ed09')[bank * 0x4000:(bank + 1) * 0x4000])
    return mem


def vectors(mem):
    return [mem.w(a) for a in range(0xFFF2, 0x10000, 2)]


if __name__ == '__main__':
    romdir, which = sys.argv[1], sys.argv[2]
    mem = build(romdir, which)
    args = sys.argv[3:]
    entries = [mem.w(0xFFFE), mem.w(0xFFFC), mem.w(0xFFF8)]
    lin = None
    i = 0
    while i < len(args):
        if args[i] == '--entry':
            entries.append(int(args[i + 1], 16)); i += 2
        elif args[i] == '--entries-file':
            entries += [int(l.split()[0], 16) for l in open(args[i + 1]) if l.strip() and not l.startswith('#')]; i += 2
        elif args[i] == '--linear':
            lin = (int(args[i + 1], 16), int(args[i + 2], 16)); i += 3
        else:
            i += 1
    code, xref, subs = trace(mem, entries)
    if lin:
        # force linear decode in the range for bytes not already covered
        pc = lin[0]
        while pc < lin[1]:
            if pc not in code:
                code[pc] = decode(mem, pc)
            pc += code[pc][0]
        listing(mem, code, xref, subs, lin[0], lin[1], sys.stdout)
    else:
        lo = 0x4000
        listing(mem, code, xref, subs, lo, 0x10000, sys.stdout)
        nb = sum(c[0] for c in code.values())
        sys.stderr.write('%s: %d instructions, %d code bytes, %d subs\n' % (which, len(code), nb, len(subs)))
