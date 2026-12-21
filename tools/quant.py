import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oscar_emu import Oscar
from PIL import Image
import numpy as np
m = Oscar('roms'); m.restore(open('out/frames/play0.state', 'rb').read()); m.dsw1 = 0xBF
frames = []; allcols = set()
for i in range(1700):
    k = i
    m.in0 = 0xFF ^ (0x08 | (0x10 if k % 6 < 3 else 0) | (0x20 if k % 70 < 12 else 0))
    m.run_frame()
    if i % 34 == 33:
        rgb, vis, raw, info = m.frame_rgb(); frames.append(rgb)
        allcols |= set(np.unique(raw[vis]).tolist())
print('distinct 12-bit colours across %d sampled stage-1 frames: %d' % (len(frames), len(allcols)))
big = np.concatenate(frames, axis=0)
src = Image.fromarray(big, 'RGB')
for n in (32, 16):
    q = src.quantize(colors=n, method=Image.MEDIANCUT, kmeans=4, dither=Image.NONE)
    pal = np.array(q.getpalette()[:n * 3], np.float32).reshape(n, 3)
    pal4 = np.clip(np.round(pal / 17), 0, 15) * 17          # snap to Amiga 12-bit RGB
    out = pal4.astype(np.uint8)[np.array(q)]
    err = np.abs(out.astype(np.int16) - big.astype(np.int16)).mean()
    print('%d colours: mean abs error per channel %.2f / 255' % (n, err))
    if n == 32:
        pick = [3, 14, 24, 38]
        sheet = Image.new('RGB', (len(pick) * 258, 2 * 242), (40, 0, 60))
        for j, f in enumerate(pick):
            sheet.paste(Image.fromarray(big[f * 240:(f + 1) * 240], 'RGB'), (j * 258 + 1, 1))
            sheet.paste(Image.fromarray(out[f * 240:(f + 1) * 240], 'RGB'), (j * 258 + 1, 243))
        sheet.save('out/frames/quant32.png')
