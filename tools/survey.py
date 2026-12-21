import sys, os, math, collections
d = sys.argv[1]
def ent(b):
    c = collections.Counter(b); n = len(b)
    return -sum(v/n*math.log2(v/n) for v in c.values())
for f in sorted(os.listdir(d)):
    b = open(os.path.join(d, f), 'rb').read()
    ff = b.count(0xff)/len(b); z = b.count(0)/len(b)
    print(f"{f} size={len(b):#x} ent={ent(b):.2f} ff={ff:.0%} 00={z:.0%}")
for f, base in (('du10', 0x8000), ('du11', 0x0000), ('ed12', 0x8000)):
    b = open(os.path.join(d, f), 'rb').read()
    v = b[-16:]
    if f == 'ed12':
        print(f, 'NMI %04x RESET %04x IRQ %04x' % (v[10]|v[11]<<8, v[12]|v[13]<<8, v[14]|v[15]<<8))
    else:
        names = ['rsv', 'SWI3', 'SWI2', 'FIRQ', 'IRQ', 'SWI', 'NMI', 'RESET']
        print(f, ' '.join('%s=%04x' % (n, v[i*2]<<8 | v[i*2+1]) for i, n in enumerate(names)))
# du11: used area per 16k
b = open(os.path.join(d, 'du11'), 'rb').read()
for i in range(0, 0x10000, 0x1000):
    blk = b[i:i+0x1000]
    print('du11 %04x ff=%.0f%%' % (i, 100*blk.count(0xff)/len(blk)), end='; ')
print()
b = open(os.path.join(d, 'ed09'), 'rb').read()
for i in range(0, 0x10000, 0x1000):
    blk = b[i:i+0x1000]
    print('ed09 %04x ff=%.0f%% ent=%.1f' % (i, 100*blk.count(0xff)/len(blk), ent(blk)), end='; ')
print()
