import sys, os, pickle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
from PIL import Image
import numpy as np
boot = open('out/frames/boot.state', 'rb').read()
res = {}
shots = []
for stage in range(8):
    m = Oscar('roms'); m.restore(boot)
    area = {0: 0, 1: 2, 2: 4, 3: 6, 4: 8, 5: 10, 6: 12, 7: 14}[stage]
    for e in range(4):
        m.mrom[0x8117 + e * 2] = stage; m.mrom[0x8118 + e * 2] = area
    pals = []
    try:
        for i in range(2500):
            m.run_frame()
            if i >= 2250 and i % 50 == 0:
                rgb, vis, raw, info = m.frame_rgb()
                pals.append(bytes(m.ram[0x3800:0x3C00]))
                if i == 2400: shots.append(rgb)
    except Exception as e:
        print('stage', stage, 'ERR', e)
    print('stage', stage, 'ram7F', m.ram[0x7F], 'area', m.ram[0x80], 'bank', m.bank, 'scroll', info['scroll'], 'distinct palettes sampled', len(set(pals)))
    res[stage] = dict(pal=pals[-1], pals=pals, bank=m.bank, state=m.snapshot())
pickle.dump(res, open('out/stages/stagepal.pkl', 'wb'))
sheet = Image.new('RGB', (4 * 258, 2 * 242), (40, 0, 60))
for j, rgb in enumerate(shots):
    sheet.paste(Image.fromarray(rgb, 'RGB'), ((j % 4) * 258 + 1, (j // 4) * 242 + 1))
sheet.save('out/stages/stage_shots.png')
