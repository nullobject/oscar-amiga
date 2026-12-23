#!/usr/bin/env python3
"""Extract the authentic 1987 arcade "PSYCHO-NICS OSCAR" title screen artwork
from the arcade ROMs and pack it into an LZSS-compressed Amiga OCS bitplane
file (build/title.pak) for oscar-play.

Usage: convert_title.py <romdir> <out.pak> [colours] [boot.state]

Output format ('OTIT', big-endian):
   0  'OTIT' (magic)
   4  uint16 version (1), bpp (4 or 5)
   8  uint16 width (256), height (240)
  12  uint32 comp_bytes (0 = uncompressed raw, >0 = LZSS compressed length)
  16  uint16 pal[32] (Amiga OCS 0x0RGB palette; index 0 is 0x000 black border)
  80  bitplane data: 240 rows x bpp planes x 32 bytes (LZSS-compressed in-place)
"""
import os
import struct
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
from oscar_emu import Oscar


def lzss_compress(data: bytes, tail_lit: int = 0, leave_tail_match: bool = False) -> bytes:
    """12-bit distance (1..4096), 4-bit length (3..18) byte-flagged LZSS matching src/lzss_asm.s."""
    n = len(data)
    match_end = max(0, n - tail_lit)
    out = bytearray()
    head = {}
    i = 0
    while i < n:
        flag_pos = len(out)
        out.append(0)
        flags = 0
        for bit in range(8):
            if i >= n:
                break
            best_len = 0
            best_dist = 0
            if i + 3 <= match_end:
                cands = head.get(data[i:i + 3])
                if cands:
                    max_l = min(18, match_end - i)
                    for pos in reversed(cands):
                        dist = i - pos
                        if dist > 4096:
                            break
                        l = 3
                        while l < max_l and data[pos + l] == data[i + l]:
                            l += 1
                        if l > best_len:
                            best_len = l
                            best_dist = dist
                            if l == max_l:
                                break
            if leave_tail_match and best_len > 3 and 0 < n - (i + best_len) < 3:
                trim = 3 - (n - (i + best_len))
                if best_len - trim >= 3:
                    best_len -= trim
            if best_len >= 3:
                flags |= (1 << bit)
                code = (((best_dist - 1) & 0xFFF) << 4) | (best_len - 3)
                out.append((code >> 8) & 0xFF)
                out.append(code & 0xFF)
                for k in range(best_len):
                    if i + k + 3 <= n:
                        lst = head.setdefault(data[i + k:i + k + 3], [])
                        lst.append(i + k)
                        if len(lst) > 16:
                            del lst[:-16]
                i += best_len
            else:
                out.append(data[i])
                if i + 3 <= n:
                    lst = head.setdefault(data[i:i + 3], [])
                    lst.append(i)
                    if len(lst) > 16:
                        del lst[:-16]
                i += 1
        out[flag_pos] = flags
    return bytes(out)


def lzss_verify_inplace(comp: bytes, raw: bytes) -> bool:
    """Verify exact round-trip AND zero-overlap safety when comp is placed at end of raw buffer."""
    n, m = len(raw), len(comp)
    if m >= n:
        return False
    buf = bytearray(n)
    src_base = n - m
    buf[src_base:] = comp
    si = src_base
    di = 0
    while di < n:
        if di > si or si >= n:
            return False
        flags = buf[si]
        si += 1
        for _ in range(8):
            if di >= n:
                break
            if flags & 1:
                if di > si or si + 1 >= n:
                    return False
                tok = (buf[si] << 8) | buf[si + 1]
                si += 2
                dist = (tok >> 4) + 1
                length = (tok & 15) + 3
                for _ in range(length):
                    if di >= si:
                        return False
                    buf[di] = buf[di - dist]
                    di += 1
            else:
                if di > si or si >= n:
                    return False
                b = buf[si]
                si += 1
                buf[di] = b
                di += 1
            flags >>= 1
    return bytes(buf) == raw


def stamp_arcade_text(rgb: np.ndarray, m: Oscar, y0: int, col0: int,
                      text: str, pal_rgb: np.ndarray, pal_grp: int = 0,
                      shadow: bool = True) -> None:
    """Stamp a string using the authentic arcade 8x8 text charset onto `rgb` (240x256x3)."""
    for i, ch in enumerate(text):
        code = ord(ch)
        if code == 0x20:
            continue
        glyph = m.chars[code]
        mask = glyph != 0
        if not mask.any():
            continue
        x0 = (col0 + i) * 8
        if x0 < 0 or x0 + 8 > rgb.shape[1] or y0 < 0 or y0 + 8 > rgb.shape[0]:
            continue
        # Copyright glyph 0x11 uses text palette group 1 (pen 7 = crisp white),
        # matching the arcade title screen's own attribute byte.
        grp = 1 if code == 0x11 else pal_grp
        if shadow:
            sy1 = min(y0 + 9, rgb.shape[0])
            sx1 = min(x0 + 9, rgb.shape[1])
            sm = mask[:sy1 - (y0 + 1), :sx1 - (x0 + 1)]
            rgb[y0 + 1:sy1, x0 + 1:sx1][sm] = (0, 0, 0)
        rgb[y0:y0 + 8, x0:x0 + 8][mask] = pal_rgb[256 + grp * 8 + glyph[mask].astype(np.int16)]


def capture_arcade_title(romdir: str, boot_state: str | None) -> np.ndarray:
    """Run the arcade ROM until the full 256x240 Psycho-Nics Oscar title screen is rendered,
    then composite the Data East copyright and Amiga port credit cleanly at the bottom."""
    m = Oscar(romdir)
    if boot_state and os.path.exists(boot_state):
        m.restore(open(boot_state, 'rb').read())
        max_frames = 350
    else:
        max_frames = 1000

    for _ in range(max_frames):
        m.run_frame()
        # Title screen appears in attract mode (game_mode == 0) with 120 logo/fortress sprites;
        # step 15 more frames so palettes and sprites settle cleanly.
        if m.ram[0x15] == 0:
            rgb, vis, raw, info = m.frame_rgb()
            if info['nspr'] >= 100 and len(info['cells']) >= 100:
                for _ in range(15):
                    m.run_frame()
                # Capture logo/fortress artwork without the baked arcade text layer so we can
                # shift Data East's credit up slightly and add the Amiga port credit cleanly.
                rgb, _, _, _ = m.frame_rgb(layers=('bg', 'spr', 'fg'))
                rgb = rgb.copy()
                _, pal_rgb = m.palette()
                stamp_arcade_text(rgb, m, 198, 11, 'DATA EAST', pal_rgb, pal_grp=0)
                stamp_arcade_text(rgb, m, 211, 2, '\x11 1987 DATA EAST CORPORATION', pal_rgb, pal_grp=0)
                stamp_arcade_text(rgb, m, 224, 2, '\x11 2026 NULLOBJECT (AMIGA OCS)', pal_rgb, pal_grp=0)
                return rgb
    raise RuntimeError('Failed to capture arcade title screen frame')


# Two adjacent sky pens (differing only in bitplane 0 so LZSS compression stays tight,
# and valid in both 4bpp/16-colour and 5bpp/32-colour builds) ping-ponged by the Amiga
# Copper list (src/copper.c) with a 4x4 Bayer dither baked into the sky pixels.
TITLE_SKY_PEN_A = 14
TITLE_SKY_PEN_B = 15
TITLE_SKY_RGB = (143, 112, 255)  # Authentic arcade 0x87F purple sky

# Must match title_sky_stops[] in amiga/src/copper.c (19 single-channel +/-1 OCS steps
# from exact arcade 0x87F purple down to warm sunset horizon 0xFA9).
TITLE_SKY_STOPS = (
    (24,  0x87F),
    (40,  0x87E),
    (54,  0x97E),
    (68,  0x96E),
    (82,  0xA6E),
    (96,  0xA6D),
    (110, 0xB6D),
    (124, 0xB6C),
    (138, 0xC6C),
    (150, 0xC7C),
    (162, 0xC7B),
    (174, 0xD7B),
    (185, 0xD8B),
    (195, 0xD8A),
    (205, 0xE8A),
    (214, 0xE9A),
    (222, 0xF9A),
    (229, 0xF99),
    (235, 0xFA9),
)

BAYER_4X4 = np.array([
    [ 0,  8,  2, 10],
    [12,  4, 14,  6],
    [ 3, 11,  1,  9],
    [15,  7, 13,  5],
], dtype=np.int32)


def quantize_ocs(rgb: np.ndarray, ncol: int) -> tuple[np.ndarray, np.ndarray]:
    """Perceptually reduce the arcade title screen to `ncol` exact 12-bit OCS colors,
    keeping index 0 = (0, 0, 0) for black borders/shadows and reserving adjacent pens
    14 & 15 exclusively for the 2-pen ping-pong Copper + 4x4 Bayer sky gradient."""
    sky_mask = ((rgb[..., 0] == TITLE_SKY_RGB[0]) &
                (rgb[..., 1] == TITLE_SKY_RGB[1]) &
                (rgb[..., 2] == TITLE_SKY_RGB[2]))

    ocs4 = np.clip(np.round(rgb.astype(np.float32) / 17.0), 0, 15).astype(np.int32)
    art_flat = ocs4[~sky_mask].reshape(-1, 3)
    uniq, counts = np.unique(art_flat, axis=0, return_counts=True)

    pool = [((int(c[0]), int(c[1]), int(c[2])), int(n))
            for c, n in zip(uniq, counts) if not (c[0] == 0 and c[1] == 0 and c[2] == 0)]
    art_slots = [k for k in range(1, ncol) if k not in (TITLE_SKY_PEN_A, TITLE_SKY_PEN_B)]
    want = len(art_slots)

    def dist2(a, b):
        dr, dg, db = a[0] - b[0], a[1] - b[1], a[2] - b[2]
        return 2 * dr * dr + 4 * dg * dg + 3 * db * db

    while len(pool) > want:
        best = None
        for i in range(len(pool)):
            ci, ni = pool[i]
            for j in range(i + 1, len(pool)):
                cj, nj = pool[j]
                d = dist2(ci, cj)
                w = (ni * nj / (ni + nj)) ** 0.35
                cost = d * w
                if best is None or cost < best[0]:
                    best = (cost, i, j)
        _, i, j = best
        ci, ni = pool[i]
        cj, nj = pool[j]
        ntot = ni + nj
        cm = tuple(int(round((ci[k] * ni + cj[k] * nj) / ntot)) for k in range(3))
        pool[i] = (cm, ntot)
        pool.pop(j)

    pal4 = np.zeros((32, 3), dtype=np.int32)
    for slot, (c, _) in zip(art_slots, pool):
        pal4[slot] = c
    # Initial Copper sky pair (rows 0..39 blend pen A -> pen B)
    c0, c1 = TITLE_SKY_STOPS[0][1], TITLE_SKY_STOPS[1][1]
    pal4[TITLE_SKY_PEN_A] = ((c0 >> 8) & 0xF, (c0 >> 4) & 0xF, c0 & 0xF)
    pal4[TITLE_SKY_PEN_B] = ((c1 >> 8) & 0xF, (c1 >> 4) & 0xF, c1 & 0xF)

    # Map non-sky art pixels ONLY to pen 0 and art_slots (never to sky pens 14/15)
    valid_art_pens = np.array([0] + art_slots[:len(pool)], dtype=np.int32)
    valid_pal = pal4[valid_art_pens]
    u_arr = uniq[:, None, :]
    p_arr = valid_pal[None, :, :]
    diff = u_arr - p_arr
    d2 = 2 * diff[..., 0] ** 2 + 4 * diff[..., 1] ** 2 + 3 * diff[..., 2] ** 2
    u_to_p = valid_art_pens[np.argmin(d2, axis=1)]

    key_u = uniq[:, 0] * 256 + uniq[:, 1] * 16 + uniq[:, 2]
    lut = np.zeros(4096, dtype=np.uint8)
    lut[key_u] = u_to_p.astype(np.uint8)
    keys = ocs4[..., 0] * 256 + ocs4[..., 1] * 16 + ocs4[..., 2]
    idx = lut[keys]

    # Bake 4x4 Bayer ping-pong dither into sky pixels so the Copper updates only
    # the currently-unused sky pen at each stop row (zero seam, 17 Copper moves).
    h, w = idx.shape
    xs = np.arange(w)
    k = 0
    for y in range(h):
        while k + 1 < len(TITLE_SKY_STOPS) and y >= TITLE_SKY_STOPS[k + 1][0]:
            k += 1
        if y < TITLE_SKY_STOPS[0][0] or k + 1 >= len(TITLE_SKY_STOPS):
            frac = 0.0
        else:
            y0 = TITLE_SKY_STOPS[k][0]
            y1 = TITLE_SKY_STOPS[k + 1][0]
            frac = (y - y0) / float(y1 - y0)
        thresh = int(round(frac * 16.0))
        use_next = BAYER_4X4[y & 3, xs & 3] < thresh
        cur_pen = TITLE_SKY_PEN_A if (k & 1) == 0 else TITLE_SKY_PEN_B
        nxt_pen = TITLE_SKY_PEN_B if (k & 1) == 0 else TITLE_SKY_PEN_A
        row_sky = sky_mask[y]
        idx[y, row_sky & (~use_next)] = cur_pen
        idx[y, row_sky & use_next] = nxt_pen

    pal12 = np.array([(int(r) << 8) | (int(g) << 4) | int(b) for r, g, b in pal4], dtype=np.uint16)
    return idx, pal12


def main():
    if len(sys.argv) < 3:
        sys.exit('usage: convert_title.py <romdir> <out.pak> [colours] [boot.state]')
    romdir = sys.argv[1]
    out_path = sys.argv[2]
    ncol = int(sys.argv[3]) if len(sys.argv) > 3 else 32
    boot_state = sys.argv[4] if len(sys.argv) > 4 else None
    assert ncol in (16, 32), f'Unsupported colour count: {ncol}'
    bpp = 4 if ncol == 16 else 5

    rgb = capture_arcade_title(romdir, boot_state)
    h, w, _ = rgb.shape
    assert (w, h) == (256, 240), f'Unexpected title size {w}x{h}'

    idx, pal12 = quantize_ocs(rgb, ncol)

    # Interleaved row-major bitplanes: 240 rows x bpp planes x 32 bytes
    raw = bytearray()
    for y in range(h):
        row = idx[y]
        for p in range(bpp):
            raw.extend(np.packbits((row >> p) & 1).tobytes())
    raw_bytes = bytes(raw)
    assert len(raw_bytes) == h * bpp * (w // 8)

    comp = raw_bytes
    use_lz = False
    for tl, ltm in ((0, False), (0, True), (64, False), (64, True)):
        c = lzss_compress(raw_bytes, tail_lit=tl, leave_tail_match=ltm)
        if lzss_verify_inplace(c, raw_bytes):
            comp = c
            use_lz = True
            break

    head = b'OTIT' + struct.pack('>4HI', 1, bpp, w, h, len(comp) if use_lz else 0)
    pal_bytes = struct.pack('>32H', *[int(x) for x in pal12])
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(head + pal_bytes + comp)

    print(f'{out_path}: {w}x{h} {bpp}bpp ({ncol} colours), {len(head)+len(pal_bytes)+len(comp)} bytes on disk '
          f'({len(raw_bytes)} raw, lzss={use_lz})')


if __name__ == '__main__':
    main()
