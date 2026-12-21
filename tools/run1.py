import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
m = Oscar(sys.argv[1]); out = sys.argv[2]; n = int(sys.argv[3]); every = int(sys.argv[4])
t = time.time()
for f in range(n):
    try:
        m.run_frame()
    except Exception as e:
        print('ERR frame', f, e, 'main pc %04X sub pc %04X' % (m.main.pc, m.sub.pc)); break
    if f % every == every - 1:
        vis, raw, info = m.save_png('%s/boot_%04d.png' % (out, f + 1), scale=1)
        print(f + 1, 'main %04X sub %04X' % (m.main.pc, m.sub.pc), 'nspr', info['nspr'], 'scroll', info['scroll'], 'ctrl', info['ctrl'], 'bank', m.bank, 'text', info['ntext'])
print('%.1fs' % (time.time() - t), 'sound', m.sound_log[:20])
open(out + '/boot.state', 'wb').write(m.snapshot())
