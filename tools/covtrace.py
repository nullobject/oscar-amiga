#!/usr/bin/env python3
"""covtrace.py romdir cov.pkl startstate|- nframes [coin=N start=N play=N pattern=right|mixed dsw1=HEX clear=N save=path]

Run the emulated machine and record, for both CPUs, what the program really does:
  exec   every address an instruction started at
  rom    ROM bytes read as data, with the instructions that read them
  ram    RAM/IO addresses, with the instructions that read ('r') and wrote ('w') them
  calls  indirect jump/call targets, with the instruction that jumped
clear=N ends the stage every N frames of play, to reach all eight stages.
The result is merged into cov.pkl, so several runs (boot, attract, play) add up.
ROM keys for the main CPU's banked window 4000-7FFF are (bank << 16) | address.

The file is derived from the ROMs and stays in out/.
"""
import sys, os, pickle, collections, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar, LINES, CYC_PER_LINE
from m6809 import I


class Cov:
    def __init__(self):
        self.exec = set()
        self.rom = collections.defaultdict(set)
        self.ram = collections.defaultdict(set)
        self.calls = collections.defaultdict(set)


class Traced(Oscar):
    def __init__(self, romdir):
        self.cov = {'main': Cov(), 'sub': Cov()}
        self.cur = {'main': 0, 'sub': 0}
        self.fetch = False
        super().__init__(romdir)

    def mkey(self, a):
        return (self.bank << 16) | a if 0x4000 <= a < 0x8000 else a

    def m_rd(self, a):
        if not self.fetch:
            c = self.cov['main']
            if a >= 0x4000: c.rom[self.mkey(a)].add(self.cur['main'])
            else: c.ram[a].add((self.cur['main'], 'r'))
        return Oscar.m_rd(self, a)

    def m_wr(self, a, v):
        self.cov['main'].ram[a].add((self.cur['main'], 'w'))
        Oscar.m_wr(self, a, v)

    def s_rd(self, a):
        if not self.fetch:
            c = self.cov['sub']
            if a >= 0x4000: c.rom[a].add(self.cur['sub'])
            else: c.ram[a].add((self.cur['sub'], 'r'))
        return Oscar.s_rd(self, a)

    def s_wr(self, a, v):
        self.cov['sub'].ram[a].add((self.cur['sub'], 'w'))
        Oscar.s_wr(self, a, v)

    def run_cpu(self, name, cycles):
        cpu = getattr(self, name)
        cov = self.cov[name]
        key = self.mkey if name == 'main' else (lambda a: a)
        end = cpu.cyc + cycles
        ops, rd = cpu.ops, cpu.rd
        while cpu.cyc < end:
            if cpu.nmi or (cpu.irq and not (cpu.cc & I)):
                self.fetch = True       # vector fetch and register stacking are not data reads
                cpu.service()
                self.fetch = False
            if cpu.waiting:
                cpu.cyc = end
                break
            pc = cpu.pc
            k = key(pc)
            self.cur[name] = k
            cov.exec.add(k)
            self.fetch = True
            op = rd(pc)
            self.fetch = False
            cpu.pc = (pc + 1) & 0xFFFF
            ops[op]()
            # indirect transfers: JMP/JSR indexed, and RTS used as a computed jump is ignored
            if op in (0x6E, 0xAD):
                cov.calls[k].add(key(cpu.pc))


def static_len(m, name, k):
    """length of the instruction at key k, from the disassembler"""
    import dis6809 as D
    class V:
        def b(_, a):
            a &= 0xFFFF
            if a < 0x4000: return m.ram[a]          # code copied into RAM: length from what is there now
            if name == 'sub': return m.srom[a]
            if a >= 0x8000: return m.mrom[a]
            return m.bankrom[(k >> 16) * 0x4000 + a - 0x4000]
        def w(s, a): return (s.b(a) << 8) | s.b(a + 1)
    return D.decode(V(), k & 0xFFFF)[0]


def main():
    romdir, covf, st, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
    opts = dict(a.split('=') for a in sys.argv[5:])
    m = Traced(romdir)
    if os.path.exists(covf):
        old = pickle.load(open(covf, 'rb'))
        for name in ('main', 'sub'):
            c = m.cov[name]
            c.exec |= old[name]['exec']
            for f in ('rom', 'ram', 'calls'):
                for a, s in old[name][f].items(): getattr(c, f)[a] |= s
    if st != '-': m.restore(open(st, 'rb').read())
    if 'dsw1' in opts: m.dsw1 = int(opts['dsw1'], 16)
    coin_at = int(opts.get('coin', -1)); start_at = int(opts.get('start', -1)); play_from = int(opts.get('play', 1 << 30))
    pattern = opts.get('pattern', 'right')
    clear_every = int(opts.get('clear', 0))
    t = time.time()
    for i in range(n):
        if i == coin_at: m.coin()
        if i == coin_at + 6: m.in2 |= 2
        in0 = 0
        if start_at <= i < start_at + 10: in0 |= 0x80
        if i >= play_from:
            k = i - play_from
            if pattern == 'right':
                in0 |= 0x08
                if k % 6 < 3: in0 |= 0x10
                if k % 70 < 12: in0 |= 0x20
            else:
                ph = (k // 240) % 4
                in0 |= (0x08, 0x08, 0x04, 0x08)[ph]
                if k % 6 < 3: in0 |= 0x10
                if k % 45 < 14: in0 |= 0x20
                if (k // 100) % 5 == 4: in0 |= 0x01
        if clear_every and i > play_from and (i - play_from) % clear_every == 0:
            m.ram[0x7B] |= 0x40         # player_flags: stage cleared, so the run moves on to the next stage
        m.in0 = 0xFF ^ in0
        for line in range(LINES):
            m.vblank = 1 if (line < 8 or line >= 248) else 0
            m.run_cpu('main', CYC_PER_LINE); m.run_cpu('sub', CYC_PER_LINE)
        m.frame += 1
    out = {}
    for name in ('main', 'sub'):
        c = m.cov[name]
        # operand bytes are read through the bus too: drop reads that fall inside executed instructions
        inside = set()
        for k in c.exec:
            for j in range(static_len(m, name, k)): inside.add(k + j)
        rom = {a: s for a, s in c.rom.items() if a not in inside}
        out[name] = dict(exec=c.exec, rom=rom, ram=dict(c.ram), calls=dict(c.calls))
        print('%s: %d instructions executed, %d ROM data bytes read, %d RAM/IO addresses, %d indirect sites'
              % (name, len(c.exec), len(rom), len(c.ram), len(c.calls)))
    pickle.dump(out, open(covf, 'wb'))
    if 'save' in opts: open(opts['save'], 'wb').write(m.snapshot())
    print('%.0fs for %d frames, now at frame %d, stage %d' % (time.time() - t, n, m.frame, m.ram[0x7F]))


if __name__ == '__main__':
    main()
