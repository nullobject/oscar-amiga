"""Compact MC6809 interpreter (enough for Oscar's main/sub CPUs). Not cycle exact."""

C, V, Z, N, I, H, F, E = 1, 2, 4, 8, 0x10, 0x20, 0x40, 0x80


class CPU:
    def __init__(self, rd, wr, name='cpu'):
        self.rd, self.wr, self.name = rd, wr, name
        self.a = self.b = self.dp = 0
        self.x = self.y = self.u = self.s = 0
        self.cc = I | F
        self.pc = 0
        self.irq = False
        self.nmi = False
        self.waiting = False
        self.cyc = 0
        self.ops = [None] * 256
        self.ops10 = {}
        self.ops11 = {}
        self.illegal = None
        self._build()

    # ---- helpers
    def reset(self):
        self.cc = I | F
        self.dp = 0
        self.pc = self.rd16(0xFFFE)
        self.waiting = False

    def rd16(self, a):
        return (self.rd(a) << 8) | self.rd((a + 1) & 0xFFFF)

    def wr16(self, a, v):
        self.wr(a, (v >> 8) & 0xFF)
        self.wr((a + 1) & 0xFFFF, v & 0xFF)

    def f8(self):
        v = self.rd(self.pc)
        self.pc = (self.pc + 1) & 0xFFFF
        return v

    def f16(self):
        pc = self.pc
        v = (self.rd(pc) << 8) | self.rd((pc + 1) & 0xFFFF)
        self.pc = (pc + 2) & 0xFFFF
        return v

    def getd(self):
        return (self.a << 8) | self.b

    def setd(self, v):
        self.a = (v >> 8) & 0xFF
        self.b = v & 0xFF

    def pushs8(self, v):
        self.s = (self.s - 1) & 0xFFFF
        self.wr(self.s, v)

    def pushs16(self, v):
        self.pushs8(v & 0xFF)
        self.pushs8(v >> 8)

    def pulls8(self):
        v = self.rd(self.s)
        self.s = (self.s + 1) & 0xFFFF
        return v

    def pulls16(self):
        h = self.pulls8()
        return (h << 8) | self.pulls8()

    def pushu8(self, v):
        self.u = (self.u - 1) & 0xFFFF
        self.wr(self.u, v)

    def pushu16(self, v):
        self.pushu8(v & 0xFF)
        self.pushu8(v >> 8)

    def pullu8(self):
        v = self.rd(self.u)
        self.u = (self.u + 1) & 0xFFFF
        return v

    def pullu16(self):
        h = self.pullu8()
        return (h << 8) | self.pullu8()

    # ---- effective addresses
    def ea_imm8(self):
        a = self.pc
        self.pc = (a + 1) & 0xFFFF
        return a

    def ea_imm16(self):
        a = self.pc
        self.pc = (a + 2) & 0xFFFF
        return a

    def ea_dir(self):
        return (self.dp << 8) | self.f8()

    def ea_ext(self):
        return self.f16()

    def _getr(self, r):
        return (self.x, self.y, self.u, self.s)[r]

    def _setr(self, r, v):
        v &= 0xFFFF
        if r == 0: self.x = v
        elif r == 1: self.y = v
        elif r == 2: self.u = v
        else: self.s = v

    def ea_idx(self):
        p = self.f8()
        r = (p >> 5) & 3
        base = self._getr(r)
        if not p & 0x80:
            off = p & 0x1F
            if off & 0x10: off -= 32
            self.cyc += 1
            return (base + off) & 0xFFFF
        t = p & 0x0F
        if t == 0:
            ea = base; self._setr(r, base + 1); self.cyc += 2
        elif t == 1:
            ea = base; self._setr(r, base + 2); self.cyc += 3
        elif t == 2:
            ea = (base - 1) & 0xFFFF; self._setr(r, ea); self.cyc += 2
        elif t == 3:
            ea = (base - 2) & 0xFFFF; self._setr(r, ea); self.cyc += 3
        elif t == 4:
            ea = base
        elif t == 5:
            b = self.b
            ea = (base + (b - 256 if b & 0x80 else b)) & 0xFFFF; self.cyc += 1
        elif t == 6:
            b = self.a
            ea = (base + (b - 256 if b & 0x80 else b)) & 0xFFFF; self.cyc += 1
        elif t == 8:
            b = self.f8()
            ea = (base + (b - 256 if b & 0x80 else b)) & 0xFFFF; self.cyc += 1
        elif t == 9:
            ea = (base + self.f16()) & 0xFFFF; self.cyc += 4
        elif t == 11:
            ea = (base + self.getd()) & 0xFFFF; self.cyc += 4
        elif t == 12:
            b = self.f8()
            ea = (self.pc + (b - 256 if b & 0x80 else b)) & 0xFFFF; self.cyc += 1
        elif t == 13:
            w = self.f16()
            ea = (self.pc + w) & 0xFFFF; self.cyc += 5
        elif t == 15:
            ea = self.f16(); self.cyc += 2
        else:
            raise RuntimeError('%s: bad index postbyte %02X at %04X' % (self.name, p, self.pc))
        if p & 0x10:
            ea = self.rd16(ea); self.cyc += 3
        return ea

    # ---- flag helpers
    def nz8(self, v):
        self.cc = (self.cc & ~(N | Z | V)) | (N if v & 0x80 else 0) | (0 if v else Z)

    def nz16(self, v):
        self.cc = (self.cc & ~(N | Z | V)) | (N if v & 0x8000 else 0) | (0 if v else Z)

    def add8(self, a, b, c=0):
        r = a + b + c
        cc = self.cc & ~(H | N | Z | V | C)
        if (a ^ b ^ r) & 0x10: cc |= H
        if r > 0xFF: cc |= C
        r &= 0xFF
        if (a ^ r) & (b ^ r) & 0x80: cc |= V
        if r & 0x80: cc |= N
        if not r: cc |= Z
        self.cc = cc
        return r

    def sub8(self, a, b, c=0):
        r = a - b - c
        cc = self.cc & ~(N | Z | V | C)
        if r < 0: cc |= C
        r &= 0xFF
        if (a ^ b) & (a ^ r) & 0x80: cc |= V
        if r & 0x80: cc |= N
        if not r: cc |= Z
        self.cc = cc
        return r

    def add16(self, a, b):
        r = a + b
        cc = self.cc & ~(N | Z | V | C)
        if r > 0xFFFF: cc |= C
        r &= 0xFFFF
        if (a ^ r) & (b ^ r) & 0x8000: cc |= V
        if r & 0x8000: cc |= N
        if not r: cc |= Z
        self.cc = cc
        return r

    def sub16(self, a, b):
        r = a - b
        cc = self.cc & ~(N | Z | V | C)
        if r < 0: cc |= C
        r &= 0xFFFF
        if (a ^ b) & (a ^ r) & 0x8000: cc |= V
        if r & 0x8000: cc |= N
        if not r: cc |= Z
        self.cc = cc
        return r

    # ---- RMW primitives: take value, return result, set flags
    def o_neg(self, v):
        return self.sub8(0, v)

    def o_com(self, v):
        r = (~v) & 0xFF
        self.nz8(r); self.cc |= C
        return r

    def o_lsr(self, v):
        r = v >> 1
        self.cc = (self.cc & ~(N | Z | C)) | (v & 1) | (0 if r else Z)
        return r

    def o_ror(self, v):
        r = (v >> 1) | ((self.cc & 1) << 7)
        self.cc = (self.cc & ~(N | Z | C)) | (v & 1) | (0 if r else Z) | (N if r & 0x80 else 0)
        return r

    def o_asr(self, v):
        r = (v >> 1) | (v & 0x80)
        self.cc = (self.cc & ~(N | Z | C)) | (v & 1) | (0 if r else Z) | (N if r & 0x80 else 0)
        return r

    def o_lsl(self, v):
        r = (v << 1) & 0xFF
        c = v >> 7
        cc = (self.cc & ~(N | Z | V | C)) | c | (0 if r else Z) | (N if r & 0x80 else 0)
        if (r >> 7) ^ c: cc |= V
        self.cc = cc
        return r

    def o_rol(self, v):
        r = ((v << 1) | (self.cc & 1)) & 0xFF
        c = v >> 7
        cc = (self.cc & ~(N | Z | V | C)) | c | (0 if r else Z) | (N if r & 0x80 else 0)
        if (r >> 7) ^ c: cc |= V
        self.cc = cc
        return r

    def o_dec(self, v):
        r = (v - 1) & 0xFF
        self.nz8(r)
        if v == 0x80: self.cc |= V
        return r

    def o_inc(self, v):
        r = (v + 1) & 0xFF
        self.nz8(r)
        if v == 0x7F: self.cc |= V
        return r

    def o_tst(self, v):
        self.nz8(v)
        return None

    def o_clr(self, v):
        self.cc = (self.cc & ~(N | V | C)) | Z
        return 0

    # ---- interrupts
    def _push_all(self):
        self.pushs16(self.pc); self.pushs16(self.u); self.pushs16(self.y); self.pushs16(self.x)
        self.pushs8(self.dp); self.pushs8(self.b); self.pushs8(self.a); self.pushs8(self.cc)

    def service(self):
        if self.nmi:
            self.nmi = False
            if not self.waiting:
                self.cc |= E; self._push_all()
            self.waiting = False
            self.cc |= I | F
            self.pc = self.rd16(0xFFFC)
            self.cyc += 19
        elif self.irq and not (self.cc & I):
            if not self.waiting:
                self.cc |= E; self._push_all()
            self.waiting = False
            self.cc |= I
            self.pc = self.rd16(0xFFF8)
            self.cyc += 19

    def run(self, cycles):
        """run for at least `cycles` cycles; returns cycles actually used"""
        start = self.cyc
        end = start + cycles
        ops = self.ops
        rd = self.rd
        while self.cyc < end:
            if self.nmi or (self.irq and not (self.cc & I)):
                self.service()
            if self.waiting:
                self.cyc = end
                break
            pc = self.pc
            op = rd(pc)
            self.pc = (pc + 1) & 0xFFFF
            h = ops[op]
            if h is None:
                raise RuntimeError('%s: illegal opcode %02X at %04X' % (self.name, op, pc))
            h()
        return self.cyc - start

    # ---- table construction
    def _build(self):
        s = self
        ops = s.ops
        EA = {'imm8': s.ea_imm8, 'imm16': s.ea_imm16, 'dir': s.ea_dir, 'idx': s.ea_idx, 'ext': s.ea_ext}
        base_c = {'imm8': 2, 'imm16': 3, 'dir': 4, 'idx': 4, 'ext': 5}

        # RMW on memory and accumulators
        rmw = {0: s.o_neg, 3: s.o_com, 4: s.o_lsr, 6: s.o_ror, 7: s.o_asr, 8: s.o_lsl, 9: s.o_rol,
               10: s.o_dec, 12: s.o_inc, 13: s.o_tst, 15: s.o_clr}

        def mk_mem(fn, ea, cy):
            def h():
                a = ea()
                r = fn(s.rd(a))
                if r is not None: s.wr(a, r)
                s.cyc += cy
            return h

        def mk_a(fn):
            def h():
                r = fn(s.a)
                if r is not None: s.a = r
                s.cyc += 2
            return h

        def mk_b(fn):
            def h():
                r = fn(s.b)
                if r is not None: s.b = r
                s.cyc += 2
            return h

        for lo, fn in rmw.items():
            ops[0x00 + lo] = mk_mem(fn, s.ea_dir, 6)
            ops[0x60 + lo] = mk_mem(fn, s.ea_idx, 6)
            ops[0x70 + lo] = mk_mem(fn, s.ea_ext, 7)
            ops[0x40 + lo] = mk_a(fn)
            ops[0x50 + lo] = mk_b(fn)

        def jmp(ea):
            def h():
                s.pc = ea(); s.cyc += 3
            return h
        ops[0x0E] = jmp(s.ea_dir); ops[0x6E] = jmp(s.ea_idx); ops[0x7E] = jmp(s.ea_ext)

        # 8-bit accumulator ops
        def acc8(reg, kind, ea, cy):
            get = (lambda: s.a) if reg == 'a' else (lambda: s.b)
            if reg == 'a':
                def put(v): s.a = v
            else:
                def put(v): s.b = v
            rd = s.rd
            if kind == 'sub':
                def h(): put(s.sub8(get(), rd(ea()))); s.cyc += cy
            elif kind == 'cmp':
                def h(): s.sub8(get(), rd(ea())); s.cyc += cy
            elif kind == 'sbc':
                def h(): put(s.sub8(get(), rd(ea()), s.cc & 1)); s.cyc += cy
            elif kind == 'and':
                def h():
                    r = get() & rd(ea()); put(r); s.nz8(r); s.cyc += cy
            elif kind == 'bit':
                def h(): s.nz8(get() & rd(ea())); s.cyc += cy
            elif kind == 'ld':
                def h():
                    r = rd(ea()); put(r); s.nz8(r); s.cyc += cy
            elif kind == 'st':
                def h():
                    r = get(); s.wr(ea(), r); s.nz8(r); s.cyc += cy
            elif kind == 'eor':
                def h():
                    r = get() ^ rd(ea()); put(r); s.nz8(r); s.cyc += cy
            elif kind == 'adc':
                def h(): put(s.add8(get(), rd(ea()), s.cc & 1)); s.cyc += cy
            elif kind == 'or':
                def h():
                    r = get() | rd(ea()); put(r); s.nz8(r); s.cyc += cy
            elif kind == 'add':
                def h(): put(s.add8(get(), rd(ea()))); s.cyc += cy
            return h

        kinds = {0: 'sub', 1: 'cmp', 2: 'sbc', 4: 'and', 5: 'bit', 6: 'ld', 7: 'st', 8: 'eor', 9: 'adc', 10: 'or', 11: 'add'}
        modes = ['imm8', 'dir', 'idx', 'ext']
        for base, reg in ((0x80, 'a'), (0xC0, 'b')):
            for j, m in enumerate(modes):
                for lo, k in kinds.items():
                    if k == 'st' and j == 0: continue
                    ops[base + j * 16 + lo] = acc8(reg, k, EA[m], base_c[m])

        # 16-bit ops
        def getset(r):
            if r == 'd': return s.getd, s.setd
            def g(): return getattr(s, r)
            def p(v): setattr(s, r, v)
            return g, p

        def op16(reg, kind, ea, cy):
            get, put = getset(reg)
            if kind == 'ld':
                def h():
                    r = s.rd16(ea()); put(r); s.nz16(r); s.cyc += cy
            elif kind == 'st':
                def h():
                    r = get(); s.wr16(ea(), r); s.nz16(r); s.cyc += cy
            elif kind == 'cmp':
                def h(): s.sub16(get(), s.rd16(ea())); s.cyc += cy + 1
            elif kind == 'sub':
                def h(): put(s.sub16(get(), s.rd16(ea()))); s.cyc += cy + 1
            elif kind == 'add':
                def h(): put(s.add16(get(), s.rd16(ea()))); s.cyc += cy + 1
            return h

        m16 = ['imm16', 'dir', 'idx', 'ext']
        for j, m in enumerate(m16):
            ea, cy = EA[m], base_c[m] + 1
            ops[0x83 + j * 16] = op16('d', 'sub', ea, cy)
            ops[0xC3 + j * 16] = op16('d', 'add', ea, cy)
            ops[0x8C + j * 16] = op16('x', 'cmp', ea, cy)
            ops[0x8E + j * 16] = op16('x', 'ld', ea, cy)
            ops[0xCC + j * 16] = op16('d', 'ld', ea, cy)
            ops[0xCE + j * 16] = op16('u', 'ld', ea, cy)
            s.ops10[0x83 + j * 16] = op16('d', 'cmp', ea, cy + 1)
            s.ops10[0x8C + j * 16] = op16('y', 'cmp', ea, cy + 1)
            s.ops10[0x8E + j * 16] = op16('y', 'ld', ea, cy + 1)
            s.ops10[0xCE + j * 16] = op16('s', 'ld', ea, cy + 1)
            s.ops11[0x83 + j * 16] = op16('u', 'cmp', ea, cy + 1)
            s.ops11[0x8C + j * 16] = op16('s', 'cmp', ea, cy + 1)
            if j:
                ops[0x8F + j * 16] = op16('x', 'st', ea, cy)
                ops[0xCD + j * 16] = op16('d', 'st', ea, cy)
                ops[0xCF + j * 16] = op16('u', 'st', ea, cy)
                s.ops10[0x8F + j * 16] = op16('y', 'st', ea, cy + 1)
                s.ops10[0xCF + j * 16] = op16('s', 'st', ea, cy + 1)

        def jsr(ea):
            def h():
                a = ea(); s.pushs16(s.pc); s.pc = a; s.cyc += 7
            return h
        ops[0x9D] = jsr(s.ea_dir); ops[0xAD] = jsr(s.ea_idx); ops[0xBD] = jsr(s.ea_ext)

        # branches
        def cond(i):
            def t():
                cc = s.cc
                n = (cc >> 3) & 1; v = (cc >> 1) & 1
                if i == 0: return True
                if i == 1: return False
                if i == 2: return not (cc & (C | Z))
                if i == 3: return bool(cc & (C | Z))
                if i == 4: return not (cc & C)
                if i == 5: return bool(cc & C)
                if i == 6: return not (cc & Z)
                if i == 7: return bool(cc & Z)
                if i == 8: return not (cc & V)
                if i == 9: return bool(cc & V)
                if i == 10: return not (cc & N)
                if i == 11: return bool(cc & N)
                if i == 12: return n == v
                if i == 13: return n != v
                if i == 14: return n == v and not (cc & Z)
                return n != v or bool(cc & Z)
            return t

        def br8(t):
            def h():
                o = s.f8()
                if t(): s.pc = (s.pc + (o - 256 if o & 0x80 else o)) & 0xFFFF
                s.cyc += 3
            return h

        def br16(t):
            def h():
                o = s.f16()
                if t(): s.pc = (s.pc + o) & 0xFFFF
                s.cyc += 6
            return h
        for i in range(16):
            ops[0x20 + i] = br8(cond(i))
            s.ops10[0x20 + i] = br16(cond(i))
        ops[0x16] = br16(cond(0))

        def bsr():
            o = s.f8(); s.pushs16(s.pc)
            s.pc = (s.pc + (o - 256 if o & 0x80 else o)) & 0xFFFF; s.cyc += 7

        def lbsr():
            o = s.f16(); s.pushs16(s.pc)
            s.pc = (s.pc + o) & 0xFFFF; s.cyc += 9
        ops[0x8D] = bsr; ops[0x17] = lbsr

        def page2():
            op = s.f8(); h = s.ops10.get(op)
            if h is None: raise RuntimeError('%s: illegal 10 %02X at %04X' % (s.name, op, s.pc))
            h()

        def page3():
            op = s.f8(); h = s.ops11.get(op)
            if h is None: raise RuntimeError('%s: illegal 11 %02X at %04X' % (s.name, op, s.pc))
            h()
        ops[0x10] = page2; ops[0x11] = page3

        def nop(): s.cyc += 2

        def sync():
            s.waiting = True; s.cyc += 2   # resumes via service() (approximation)

        def daa():
            a = s.a; cf = 0
            lsn, msn = a & 0x0F, a >> 4
            if lsn > 9 or s.cc & H: cf |= 0x06
            if msn > 9 or s.cc & C or (msn > 8 and lsn > 9): cf |= 0x60
            r = a + cf
            c = (s.cc & C) | (C if r > 0xFF else 0)
            r &= 0xFF
            s.a = r; s.nz8(r); s.cc = (s.cc & ~C) | c; s.cyc += 2

        def orcc(): s.cc |= s.f8(); s.cyc += 3
        def andcc(): s.cc &= s.f8(); s.cyc += 3

        def sex():
            s.a = 0xFF if s.b & 0x80 else 0
            s.nz16(s.getd()); s.cyc += 2

        def rget(r):
            if r == 0: return s.getd()
            if r == 1: return s.x
            if r == 2: return s.y
            if r == 3: return s.u
            if r == 4: return s.s
            if r == 5: return s.pc
            if r == 8: return s.a | 0xFF00
            if r == 9: return s.b | 0xFF00
            if r == 10: return s.cc | 0xFF00
            if r == 11: return s.dp | 0xFF00
            return 0xFFFF

        def rput(r, v):
            if r == 0: s.setd(v)
            elif r == 1: s.x = v
            elif r == 2: s.y = v
            elif r == 3: s.u = v
            elif r == 4: s.s = v
            elif r == 5: s.pc = v
            elif r == 8: s.a = v & 0xFF
            elif r == 9: s.b = v & 0xFF
            elif r == 10: s.cc = v & 0xFF
            elif r == 11: s.dp = v & 0xFF

        def exg():
            p = s.f8(); a, b = p >> 4, p & 15
            va, vb = rget(a), rget(b)
            rput(a, vb); rput(b, va); s.cyc += 8

        def tfr():
            p = s.f8()
            rput(p & 15, rget(p >> 4)); s.cyc += 6
        ops[0x12] = nop; ops[0x13] = sync; ops[0x19] = daa; ops[0x1A] = orcc; ops[0x1C] = andcc
        ops[0x1D] = sex; ops[0x1E] = exg; ops[0x1F] = tfr

        def leax():
            s.x = s.ea_idx(); s.cc = (s.cc & ~Z) | (0 if s.x else Z); s.cyc += 4
        def leay():
            s.y = s.ea_idx(); s.cc = (s.cc & ~Z) | (0 if s.y else Z); s.cyc += 4
        def leas(): s.s = s.ea_idx(); s.cyc += 4
        def leau(): s.u = s.ea_idx(); s.cyc += 4
        ops[0x30] = leax; ops[0x31] = leay; ops[0x32] = leas; ops[0x33] = leau

        def pshs():
            p = s.f8(); s.cyc += 5
            if p & 0x80: s.pushs16(s.pc); s.cyc += 2
            if p & 0x40: s.pushs16(s.u); s.cyc += 2
            if p & 0x20: s.pushs16(s.y); s.cyc += 2
            if p & 0x10: s.pushs16(s.x); s.cyc += 2
            if p & 0x08: s.pushs8(s.dp); s.cyc += 1
            if p & 0x04: s.pushs8(s.b); s.cyc += 1
            if p & 0x02: s.pushs8(s.a); s.cyc += 1
            if p & 0x01: s.pushs8(s.cc); s.cyc += 1

        def puls():
            p = s.f8(); s.cyc += 5
            if p & 0x01: s.cc = s.pulls8(); s.cyc += 1
            if p & 0x02: s.a = s.pulls8(); s.cyc += 1
            if p & 0x04: s.b = s.pulls8(); s.cyc += 1
            if p & 0x08: s.dp = s.pulls8(); s.cyc += 1
            if p & 0x10: s.x = s.pulls16(); s.cyc += 2
            if p & 0x20: s.y = s.pulls16(); s.cyc += 2
            if p & 0x40: s.u = s.pulls16(); s.cyc += 2
            if p & 0x80: s.pc = s.pulls16(); s.cyc += 2

        def pshu():
            p = s.f8(); s.cyc += 5
            if p & 0x80: s.pushu16(s.pc); s.cyc += 2
            if p & 0x40: s.pushu16(s.s); s.cyc += 2
            if p & 0x20: s.pushu16(s.y); s.cyc += 2
            if p & 0x10: s.pushu16(s.x); s.cyc += 2
            if p & 0x08: s.pushu8(s.dp); s.cyc += 1
            if p & 0x04: s.pushu8(s.b); s.cyc += 1
            if p & 0x02: s.pushu8(s.a); s.cyc += 1
            if p & 0x01: s.pushu8(s.cc); s.cyc += 1

        def pulu():
            p = s.f8(); s.cyc += 5
            if p & 0x01: s.cc = s.pullu8(); s.cyc += 1
            if p & 0x02: s.a = s.pullu8(); s.cyc += 1
            if p & 0x04: s.b = s.pullu8(); s.cyc += 1
            if p & 0x08: s.dp = s.pullu8(); s.cyc += 1
            if p & 0x10: s.x = s.pullu16(); s.cyc += 2
            if p & 0x20: s.y = s.pullu16(); s.cyc += 2
            if p & 0x40: s.s = s.pullu16(); s.cyc += 2
            if p & 0x80: s.pc = s.pullu16(); s.cyc += 2
        ops[0x34] = pshs; ops[0x35] = puls; ops[0x36] = pshu; ops[0x37] = pulu

        def rts(): s.pc = s.pulls16(); s.cyc += 5
        def abx(): s.x = (s.x + s.b) & 0xFFFF; s.cyc += 3

        def rti():
            s.cc = s.pulls8(); s.cyc += 6
            if s.cc & E:
                s.a = s.pulls8(); s.b = s.pulls8(); s.dp = s.pulls8()
                s.x = s.pulls16(); s.y = s.pulls16(); s.u = s.pulls16(); s.cyc += 9
            s.pc = s.pulls16()

        def cwai():
            s.cc &= s.f8(); s.cc |= E
            s._push_all(); s.waiting = True; s.cyc += 20

        def mul():
            r = s.a * s.b
            s.setd(r)
            s.cc = (s.cc & ~(Z | C)) | (0 if r else Z) | (C if r & 0x80 else 0); s.cyc += 11

        def swi():
            s.cc |= E; s._push_all(); s.cc |= I | F
            s.pc = s.rd16(0xFFFA); s.cyc += 19
        ops[0x39] = rts; ops[0x3A] = abx; ops[0x3B] = rti; ops[0x3C] = cwai; ops[0x3D] = mul; ops[0x3F] = swi
