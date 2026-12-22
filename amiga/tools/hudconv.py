"""The arcade's text layer as the Amiga HUD strip: font, recording and reference renders.

Used by convert_sprites.py, which runs the recording. The font is the same for
every stage; each stage has its own recording.

The arcade draws its HUD as 8x8 characters over the playfield: two rows at the top
(score, lives, time, energy) and three at the bottom (the weapon bar, the icons
above it and the "K" stock). The Amiga shows them as one 256x32 strip of 32x4
cells outside the playfield, so the rows are moved together (ROW_MAP, MOVED). A
cell holds the arcade's own text word (colour group in bits 14-15, character in
the low bits) and the strip's 32 colours are the arcade's 32 text colours, so
what the game writes to its text RAM and palette can go to the HUD unchanged.

  hud.font     per character, 32 bytes: 8 rows of planes 0-2, then 8 rows of mask
               (the pixels that are not pen 0); character 0 is blank
  hudplay.bin  per recorded frame: uint16 cells, colours, then cells x (uint16
               cell, uint16 word), colours x (uint16 index, uint16 Amiga colour):
               what changed since the frame before (since an empty strip for frame 0)
  hudfont.h, hudfont.inc  counts;  hudrefs/fNNNN.png  the strip for every odd frame
"""
import os, struct
import numpy as np
from PIL import Image

COLS, ROWS = 32, 4
ROW_MAP = {2: 0, 3: 1, 27: 2, 28: 3}            # arcade text row -> strip row
MOVED = {(28, 1): (2, 1), (28, 2): (2, 2),      # the 16x16 "K": up a row, to end on the strip's last
         (29, 1): (3, 1), (29, 2): (3, 2)}

def cell_of(r, c):
    """Strip cell index of arcade text cell (r, c), or None if it is not on the strip."""
    if (r, c) in MOVED: r, c = MOVED[(r, c)]
    elif r in ROW_MAP: r = ROW_MAP[r]
    else: return None
    return r * COLS + c

def _write_if_changed(path, data):
    mode = 'rb' if isinstance(data, (bytes, bytearray)) else 'r'
    if os.path.exists(path):
        with open(path, mode) as f:
            if f.read() == data:
                return
    with open(path, 'wb' if mode == 'rb' else 'w') as f:
        f.write(data)


class HudRecorder:
    def __init__(self, m, dac):
        self.m, self.dac = m, dac
        self.nchars = len(m.chars)
        self.chars = m.chars.copy(); self.chars[0] = 0
        self.states = []                        # per frame: (cells[128] words, colours[32])
        self.off_strip = 0

    def colour(self, raw):                      # arcade xBGR word -> Amiga 12-bit RGB
        d = self.dac
        r, g, b = (int(round(d((raw >> s) & 15) / 17)) for s in (0, 4, 8))
        return r << 8 | g << 4 | b

    def frame(self):
        m = self.m
        tv = np.frombuffer(bytes(m.ram[0x2000:0x2800]), '>u2').reshape(32, 32)
        cells = np.zeros(COLS * ROWS, np.uint16)
        for r in range(32):
            for c in range(32):
                w = int(tv[r, c])
                if not self.chars[(w & 0xFFF) % self.nchars].any(): w = 0
                i = cell_of(r, c)
                if i is None: self.off_strip += w != 0
                elif w: cells[i] = w
        raw = np.frombuffer(bytes(m.ram[0x3A00:0x3A40]), '>u2').astype(np.int32)
        cols = np.array([0 if i % 8 == 0 else self.colour(int(raw[i])) for i in range(32)], np.uint16)
        self.states.append((cells, cols))

    def render(self, n):
        cells, cols = self.states[n]
        rgb = np.array([[(c >> 8) * 17, ((c >> 4) & 15) * 17, (c & 15) * 17] for c in cols], np.uint8)
        img = np.zeros((ROWS * 8, COLS * 8), np.uint8)
        for i, w in enumerate(cells):
            t = self.chars[(int(w) & 0xFFF) % self.nchars]
            r, c = divmod(i, COLS)
            img[r * 8:r * 8 + 8, c * 8:c * 8 + 8] = np.where(t != 0, (int(w) >> 14) * 8 + t, 0)
        return rgb[img]

    def write(self, outdir, shared, first):
        """The recording goes to `outdir`; the font and the reference strips, numbered from `first`, to `shared`."""
        font = bytearray()
        for t in self.chars:
            for y in range(8):
                for p in range(3):
                    font.append(sum(((int(t[y, x]) >> p) & 1) << (7 - x) for x in range(8)))
            for y in range(8):
                font.append(sum((1 if t[y, x] else 0) << (7 - x) for x in range(8)))
        _write_if_changed(os.path.join(shared, 'hud.font'), bytes(font))
        play = bytearray()
        pc, pp = np.zeros(COLS * ROWS, np.uint16), np.zeros(32, np.uint16)
        most = 0
        for cells, cols in self.states:
            dc, dp = np.nonzero(cells != pc)[0], np.nonzero(cols != pp)[0]
            most = max(most, len(dc))
            play += struct.pack('>HH', len(dc), len(dp))
            for i in dc: play += struct.pack('>HH', int(i), int(cells[i]))
            for i in dp: play += struct.pack('>HH', int(i), int(cols[i]))
            pc, pp = cells, cols
        open(os.path.join(outdir, 'hudplay.bin'), 'wb').write(play)
        _write_if_changed(os.path.join(shared, 'hudfont.h'), '#define HUD_CHARS %d\n' % self.nchars)
        _write_if_changed(os.path.join(shared, 'hudfont.inc'), 'HUD_CHARS equ %d\n' % self.nchars)
        os.makedirs(os.path.join(shared, 'hudrefs'), exist_ok=True)
        for n in range(1, len(self.states), 2):
            Image.fromarray(self.render(n)).save(os.path.join(shared, 'hudrefs', 'f%04d.png' % (first + n)))
        used = len({int(w) for cells, _ in self.states for w in cells if w})
        ncol = len({int(c) for _, cols in self.states for c in cols})
        print('HUD: %d characters (font %d bytes), %d distinct cell words and %d colours in the recording, '
              'at most %d cells change in a frame, replay %d bytes' % (self.nchars, len(font), used, ncol, most, len(play)))
        if self.off_strip:
            print('HUD: WARNING: %d visible text cells fell outside the strip' % self.off_strip)


def write_font(romdir, shared):
    """Extract only hud.font, hudfont.h and hudfont.inc directly from the arcade ROMs."""
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, '..', '..', 'tools'))
    from oscar_emu import Oscar, W_RGB
    m = Oscar(romdir)
    dac = lambda v: W_RGB[0] * (v & 1) + W_RGB[1] * ((v >> 1) & 1) + W_RGB[2] * ((v >> 2) & 1) + W_RGB[3] * ((v >> 3) & 1)
    hud = HudRecorder(m, dac)
    font = bytearray()
    for t in hud.chars:
        for y in range(8):
            for p in range(3):
                font.append(sum(((int(t[y, x]) >> p) & 1) << (7 - x) for x in range(8)))
        for y in range(8):
            font.append(sum((1 if t[y, x] else 0) << (7 - x) for x in range(8)))
    os.makedirs(shared, exist_ok=True)
    open(os.path.join(shared, 'hud.font'), 'wb').write(font)
    open(os.path.join(shared, 'hudfont.h'), 'w').write('#define HUD_CHARS %d\n' % hud.nchars)
    open(os.path.join(shared, 'hudfont.inc'), 'w').write('HUD_CHARS equ %d\n' % hud.nchars)


if __name__ == '__main__':
    import sys
    if len(sys.argv) != 3:
        sys.exit('usage: hudconv.py <romdir> <outdir>')
    write_font(sys.argv[1], sys.argv[2])
