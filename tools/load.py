import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar, LINES
m = Oscar(sys.argv[1]); m.restore(open(sys.argv[2], 'rb').read()); m.dsw1 = 0xBF
n = int(sys.argv[3])
def idle_m(pc): return 0xEE1A <= pc <= 0xEE26 or 0xEEF0 <= pc <= 0xEEF5 or 0xF6C8 <= pc <= 0xF6D5
def wait_m(pc): return 0x89AC <= pc <= 0x89B0
def idle_s(pc): return 0x4051 <= pc <= 0x4053 or 0x405B <= pc <= 0x405F
SL = 8  # cycles per sample slice
per = LINES * 96 // SL
res = []
for i in range(n):
    k = i
    in0 = 0x08 | (0x10 if k % 6 < 3 else 0) | (0x20 if k % 70 < 12 else 0)
    if i < 20 and len(sys.argv) > 4: in0 = 0
    m.in0 = 0xFF ^ in0
    bm = bs = wm = 0
    for line in range(LINES):
        m.vblank = 1 if (line < 8 or line >= 248) else 0
        for s in range(96 // SL):
            m.main.run(SL); m.sub.run(SL)
            pc = m.main.pc
            if wait_m(pc): wm += 1
            elif not idle_m(pc): bm += 1
            if not idle_s(m.sub.pc): bs += 1
    m.frame += 1
    res.append((bm / per, bs / per, wm / per))
import statistics as S
for name, j in (('main busy', 0), ('sub busy', 1), ('main waiting on sub', 2)):
    v = sorted(r[j] for r in res)
    print('%-20s avg %.1f%%  p95 %.1f%%  max %.1f%%' % (name, 100 * S.mean(v), 100 * v[int(len(v) * .95)], 100 * v[-1]))
v = sorted(r[0] + r[1] for r in res)
print('combined (main+sub)  avg %.1f%%  p95 %.1f%%  max %.1f%% of one 1.5MHz 6809 frame (26112 cycles)' % (100 * S.mean(v), 100 * v[int(len(v) * .95)], 100 * v[-1]))
