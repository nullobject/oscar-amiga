"""compare_frame.py <screenshot.png> <ref_frame.png> <side_by_side_out.png>"""
import sys
from PIL import Image
import numpy as np
shot = np.array(Image.open(sys.argv[1]).convert('RGB'))[::2, ::2].astype(np.int16)
ref = np.array(Image.open(sys.argv[2]).convert('RGB')).astype(np.int16)
win = shot[15:255, 45:301]
bad = (np.abs(win - ref).max(axis=2) > 8)
print('%d of %d pixels differ' % (bad.sum(), bad.size))
ys, xs = np.nonzero(bad)
if len(ys): print('diff bbox x %d..%d y %d..%d' % (xs.min(), xs.max(), ys.min(), ys.max()))
Image.fromarray(np.concatenate([ref, win], axis=1).astype(np.uint8)).save(sys.argv[3])
