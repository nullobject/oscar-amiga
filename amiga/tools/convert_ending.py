#!/usr/bin/env python3
"""Extract the authentic 1987 arcade Psycho-Nics Oscar Stage 8 ending cutscene
(valley escape, Citadel tower explosion, Oscar transformation, and "THE END")
from the arcade ROMs and pack it into an LZSS-compressed Amiga OCS asset file
(build/ending.pak) for oscar-play.

Usage: convert_ending.py <romdir> <out.pak> [colours] [boot.state]

Output format ('OEND', version 3, big-endian):
   0   4B  magic       ('OEND')
   4   2B  version     (3)
   6   2B  bpp         (4 or 5)
   8   2B  ntiles      (number of unique 16x16 sprite/text tiles)
  10   2B  nframes     (number of run-length-timed 25 fps keyframes)
  12   4B  raw_bytes   (uncompressed payload size)
  16   4B  comp_bytes  (LZSS compressed payload size, 0 = uncompressed)
  20   4B  anim_ofs    (byte offset of keyframe stream inside uncompressed payload)
  24   4B  credits_ofs (byte offset of 15-page STAFF credits blob inside payload)
  28   4B  bgm_ofs     (byte offset of 0x2F Ending BGM bytecode inside payload)
  32   2B  bgm_step_q8 (0x2F tempo step_q8 at 50 Hz VBL)
  34   6B  bgm_vofs[3] (uint16 offsets of Bass/Arp/Lead voices relative to bgm_ofs)
  40  64B  pal[32]     (uint16 Amiga OCS 0x0RGB palette; pen 0 = 0x000 black)
 104  ...  payload (LZSS-compressed in-place):
             - BG: 240 rows x bpp planes x 32 bytes (interleaved row-major)
             - Tiles: ntiles x ((bpp + 1) * 32) bytes:
                 32B 1-bit mask (16 uint16 words)
                 bpp * 32B planar image (plane 0..bpp-1, each 16 uint16 words)
             - Keyframes (starting at anim_ofs), nframes records:
                 uint8 hold_pics  (25 fps pictures to hold; 1..255)
                 uint8 sfx_cmd    (0 = none, 0x22 = tower explosion)
                 uint8 ncells     (number of 16x16 tiles drawn on this frame)
                 uint8 flags      (bit 0 = "THE END" visible)
                 ncells x 4 bytes:
                   uint8 x        (screen X, 0..240)
                   uint8 y        (screen Y, 0..224)
                   uint16 tile_id (0..ntiles-1)
             - Credits (starting at credits_ofs):
                 uint16 page_ofs[15] (byte offsets relative to credits_ofs)
                 per page: sequence of (col, row, grp, ascii..., 0), end with 0xFF
             - BGM 0x2F (starting at bgm_ofs):
                 3-voice bytecode compiled with extract_bgm's patch table
"""
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, HERE)

import extract_bgm
from convert_title import lzss_compress, lzss_verify_inplace
from oscar_emu import Oscar


def extract_spr_cells(m: Oscar) -> list[tuple[int, int, int, int, int, int]]:
    """Decode active MXC06 16x16 sprite cells in exact arcade draw order.
    Returns list of (screen_x, screen_y, code, colour, flipx, flipy)."""
    spr = np.frombuffer(m.sprbuf, '>u2')
    out = []
    offs = 0
    nspr_rom = len(m.sprites)
    while offs < 0x400:
        d0 = int(spr[offs])
        d2 = int(spr[offs + 2])
        if not (d0 & 0x8000):
            offs += 4
            continue
        colour = d2 >> 12
        flipx = 1 if (d0 & 0x2000) else 0
        flipy = 1 if (d0 & 0x4000) else 0
        h = 1 << ((d0 & 0x1800) >> 11)
        w = 1 << ((d0 & 0x0600) >> 9)
        x0 = d2 & 0x1FF
        y0 = d0 & 0x1FF
        if x0 >= 256:
            x0 -= 512
        if y0 >= 256:
            y0 -= 512
        x0 = 240 - x0
        y0 = 240 - y0
        for x in range(w):
            if offs < 0x400:
                code = int(spr[offs + 1]) & 0x1FFF
                code &= ~(h - 1)
                if flipy:
                    incy = -1
                else:
                    code += h - 1
                    incy = 1
                for y in range(h):
                    cd = (code - y * incy) % nspr_rom
                    px = x0 - 16 * x
                    py = (y0 - 16 * y) - 8  # visible screen starts at scanline 8
                    out.append((px, py, cd, colour, flipx, flipy))
            offs += 4
    return out


def capture_arcade_ending(romdir: str, boot_state: str | None):
    """Run the arcade ROM through Stage 8 clear -> sub_F644 ending cutscene.

    Returns (bg_rgb, spr_pal_rgb, tile_pixels_rgb_mask, arcade_frames, the_end_tiles):
      - bg_rgb: (240, 256, 3) uint8 clean valley + ruined Citadel background
      - tile_bank: list of (rgb_16x16, mask_16x16) for every unique sprite/text tile
      - frames: list of (cells[(x, y, tile_id)], sfx_cmd, is_the_end) per arcade frame
    """
    m = Oscar(romdir)
    if boot_state and os.path.exists(boot_state):
        m.restore(open(boot_state, 'rb').read())
    else:
        for _ in range(600):
            m.run_frame()

    # Jump straight into start_1p ($809A) so game_init + stage_load initialize
    # the authentic sprite & text palettes into $3800-$3BFF cleanly without waiting
    # through the boot warning screen.
    m.ram[0x0C] = 1
    m.ram[0x15] = 0x80
    m.main.pc = 0x809A
    m.main.s = 0x0EFF
    m.main.u = 0x0E7F

    # Let game_init + stage_load finish loading palettes into $3800-$3BFF
    ready = False
    for _ in range(240):
        m.run_frame()
        if m.main.pc == 0xEEF2:
            ready = True
            break
    if not ready:
        raise RuntimeError(f'Failed to reach gameplay loop (pc=0x{m.main.pc:04X})')

    # Trigger Stage 8 (index 7) clear -> stage_cleared -> sub_F644
    m.ram[0x7F] = 7
    m.ram[0x80] = 14
    m.ram[0x7B] |= 0x40
    m.ram[0x29] = 0x7E

    sounds = []
    orig_wr = m.main.wr
    frame_no = 0

    def hook_wr(a, v):
        if a == 0x3D80:
            sounds.append((frame_no, v))
        return orig_wr(a, v)

    m.main.wr = hook_wr

    bg_rgb = None
    the_end_rgb = None
    the_end_mask = None
    tile_map = {}   # (code, colour, flipx, flipy) -> tile_id
    tile_bank = []  # list of (rgb[16,16,3], mask[16,16])
    arcade_frames = []
    in_cutscene = False

    for frame_no in range(720):
        snd_before = len(sounds)
        m.run_frame()
        pc = m.main.pc

        # After $94 runs and $96 starts (pc in $1800..$1CFF), BG is loaded at $2800
        if not in_cutscene and 0x1800 <= pc < 0x1D00:
            in_cutscene = True
            bg_rgb, _, _, _ = m.frame_rgb(layers=('bg',))

        if not in_cutscene:
            continue

        # Stop when sub_F644 clears the screen for the staff roll ($F68E..$F6A5)
        if 0xF68E <= pc <= 0xF6A8:
            break

        _, pal_rgb = m.palette()
        cells_raw = extract_spr_cells(m)
        frame_cells = []
        for (px, py, cd, colour, fx, fy) in cells_raw:
            if px < 0 or py < 0 or px + 16 > 256 or py + 16 > 240:
                continue
            key = (cd, colour, fx, fy)
            tid = tile_map.get(key)
            if tid is None:
                t = m.sprites[cd]
                if fx:
                    t = t[:, ::-1]
                if fy:
                    t = t[::-1, :]
                msk = t != 0
                if not msk.any():
                    continue
                rgb_tile = pal_rgb[colour * 16 + t.astype(np.int16)]
                tid = len(tile_bank)
                tile_map[key] = tid
                tile_bank.append((rgb_tile, msk))
            frame_cells.append((px, py, tid))

        # Detect "THE END" in text RAM ($251A..$2526). Once "THE END" has been
        # displayed and then cleared by text_clear ($F68E), the cutscene is over!
        has_the_end = (m.ram[0x251B] == ord('T'))
        if the_end_rgb is not None and not has_the_end:
            break
        if has_the_end and the_end_rgb is None:
            txt_img, _ = m.render(layers=('text',))
            vis_txt = txt_img[8:248]
            the_end_mask = vis_txt != 0
            the_end_rgb = pal_rgb[vis_txt]

        # Track explosion SFX (0x22) fired on this arcade frame
        sfx = 0
        for _, sv in sounds[snd_before:]:
            if sv == 0x22:
                sfx = 0x22

        arcade_frames.append((frame_cells, sfx, has_the_end))

    if bg_rgb is None or the_end_rgb is None or not arcade_frames:
        raise RuntimeError('Failed to capture arcade ending cutscene')

    # Slice "THE END" text (row 20 -> screen y=152, cols 13..19 -> x=104..159) into 4 16x16 tiles
    the_end_cells = []
    for bx in range(104, 160, 16):
        sub_rgb = the_end_rgb[152:168, bx:bx + 16]
        sub_msk = the_end_mask[152:168, bx:bx + 16]
        if sub_msk.any():
            tid = len(tile_bank)
            tile_bank.append((sub_rgb, sub_msk))
            the_end_cells.append((bx, 152, tid))

    # Append "THE END" tiles to every frame where "THE END" is shown
    full_frames = []
    for cells, sfx, is_end in arcade_frames:
        if is_end:
            full_frames.append((cells + the_end_cells, sfx, True))
        else:
            full_frames.append((cells, sfx, False))

    return bg_rgb, tile_bank, full_frames


def quantize_ending_ocs(bg_rgb: np.ndarray, tile_bank: list, ncol: int):
    """Perceptually reduce BG + all ending sprites + 'THE END' to `ncol` exact 12-bit
    Amiga OCS colours (pen 0 = 0x000 black). Gives extra weight to sprite & text pixels
    so Oscar, the explosions, and red 'THE END' stay vivid alongside the valley BG."""
    bg4 = np.clip(np.round(bg_rgb.astype(np.float32) / 17.0), 0, 15).astype(np.int32)
    counts = np.zeros(4096, dtype=np.float64)

    bg_keys = bg4[..., 0] * 256 + bg4[..., 1] * 16 + bg4[..., 2]
    u, c = np.unique(bg_keys, return_counts=True)
    counts[u] += c.astype(np.float64)

    # Weight opaque sprite/text pixels higher so hero mecha + fireballs + red text get dedicated pens
    for rgb_t, msk_t in tile_bank:
        t4 = np.clip(np.round(rgb_t[msk_t].astype(np.float32) / 17.0), 0, 15).astype(np.int32)
        tk = t4[:, 0] * 256 + t4[:, 1] * 16 + t4[:, 2]
        tu, tc = np.unique(tk, return_counts=True)
        counts[tu] += tc.astype(np.float64) * 3.0

    # Pen 0 is reserved for pure black (0, 0, 0)
    nz = np.nonzero(counts)[0]
    pool = []
    for k in nz:
        if k == 0:
            continue
        r, g, b = (int(k) >> 8) & 15, (int(k) >> 4) & 15, int(k) & 15
        pool.append(((r, g, b), float(counts[k])))

    want = ncol - 1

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
    for idx_p, (c_rgb, _) in enumerate(pool, start=1):
        pal4[idx_p] = c_rgb

    active = pal4[:ncol]
    # Build 4096-entry lookup table from 12-bit OCS RGB -> nearest pen 0..ncol-1
    all_rgb = np.stack([
        (np.arange(4096) >> 8) & 15,
        (np.arange(4096) >> 4) & 15,
        np.arange(4096) & 15,
    ], axis=1)
    diff = all_rgb[:, None, :] - active[None, :, :]
    d2 = 2 * diff[..., 0] ** 2 + 4 * diff[..., 1] ** 2 + 3 * diff[..., 2] ** 2
    lut = np.argmin(d2, axis=1).astype(np.uint8)
    lut[0] = 0

    bg_idx = lut[bg_keys]
    tiles_idx = []
    for rgb_t, msk_t in tile_bank:
        t4 = np.clip(np.round(rgb_t.astype(np.float32) / 17.0), 0, 15).astype(np.int32)
        tk = t4[..., 0] * 256 + t4[..., 1] * 16 + t4[..., 2]
        ti = np.where(msk_t, lut[tk], 0).astype(np.uint8)
        tiles_idx.append((ti, msk_t))

    pal12 = np.array([(int(r) << 8) | (int(g) << 4) | int(b) for r, g, b in pal4], dtype=np.uint16)
    return bg_idx, tiles_idx, pal12


def downsample_to_25fps_rle(arcade_frames):
    """Sample every 2 arcade frames (matching 25 fps double-buffered Amiga pictures)
    while preserving one-shot SFX triggers, then run-length encode identical consecutive frames."""
    pics = []
    i = 0
    n = len(arcade_frames)
    while i < n:
        cells, sfx0, end0 = arcade_frames[i]
        sfx = sfx0
        if i + 1 < n:
            _, sfx1, end1 = arcade_frames[i + 1]
            if sfx1:
                sfx = sfx1
            end0 = end0 or end1
        pics.append((tuple(cells), sfx, end0))
        i += 2

    # Run-length encode consecutive identical frames (never merge across an SFX trigger)
    rle = []
    for cells, sfx, is_end in pics:
        if rle and sfx == 0 and rle[-1][0] == cells and rle[-1][2] == is_end and rle[-1][3] < 250:
            rle[-1][3] += 1
        else:
            rle.append([cells, sfx, is_end, 1])
    return rle


def extract_staff_credits(romdir: str) -> bytes:
    """Extract all 14 authentic STAFF credit pages from du11 ($ECDB..$F235), plus
    Page 14 (closing Amiga OCS conversion credit card).
    Encoded as uint16 page_ofs[15] followed by per-page records:
      (uint8 col, uint8 row, uint8 grp, ascii bytes..., 0x00), terminated by 0xFF.
    Arcade text rows (1..30) are shifted by -1 to Amiga overlay rows (0..29)."""
    du11 = open(os.path.join(romdir, 'du11'), 'rb').read()
    blob = du11[0xECDB:0xF235]
    pages_data = []
    for page in range(14):
        ptr = (blob[0x16C + page * 2] << 8) | blob[0x16C + page * 2 + 1]
        ofs = ptr - 0x1800
        grp = 1
        out = bytearray()
        while ofs < len(blob):
            addr = (blob[ofs] << 8) | blob[ofs + 1]
            ofs += 2
            row = (addr - 0x2000) // 64
            col = ((addr - 0x2000) % 64) // 2
            cur_grp = grp
            chars = bytearray()
            done = False
            while ofs < len(blob):
                b = blob[ofs]
                ofs += 1
                if b == 0xFF:
                    done = True
                    break
                elif b == 0xFE:
                    break
                elif b == 0xFD:
                    grp = 2
                    break
                else:
                    chars.append(b)
            # Skip Page 13's blank overwrite of the "STAFF" header (handled by page < 13)
            if chars and not all(c == 0x20 for c in chars):
                out.append(col)
                out.append(max(0, row - 1))
                out.append(cur_grp)
                out.extend(chars)
                out.append(0)
            if done:
                break
        out.append(0xFF)
        pages_data.append(bytes(out))

    # Page 14: Closing Amiga OCS port credit card (mirrors Page 13, no STAFF header)
    amiga_page = bytearray()
    for col, row, grp, text in (
        (9, 11, 1, b'AMIGA OCS PORT'),
        (7, 15, 2, b'\x11 2026 NULLOBJECT'),
        (5, 21, 2, b'THANK YOU FOR PLAYING!'),
    ):
        amiga_page.extend((col, row, grp))
        amiga_page.extend(text)
        amiga_page.append(0)
    amiga_page.append(0xFF)
    pages_data.append(bytes(amiga_page))

    table_size = len(pages_data) * 2
    ofs_list = []
    body = bytearray()
    for pd in pages_data:
        ofs_list.append(table_size + len(body))
        body.extend(pd)
    if len(body) & 1:
        body.append(0)
    return struct.pack(f'>{len(pages_data)}H', *ofs_list) + bytes(body)


def extract_ending_bgm(romdir: str) -> tuple[int, list[int], bytes]:
    """Compile authentic 3-voice Ending & Staff Roll BGM (0x2F) from roms/ed12
    using the exact OPL patch IDs already resident in bgm_data.h (0 extra Chip RAM)."""
    ed12 = open(os.path.join(romdir, 'ed12'), 'rb').read()
    # Replay resident SONGS first so patch_map indices match bgm_patches[] exactly
    patch_map = {}
    for cmd, _, ch_list, oct_adds in extract_bgm.SONGS:
        chans = extract_bgm.get_song_channels(ed12, cmd)
        for vi, (ch, oadd) in enumerate(zip(ch_list, oct_adds)):
            extract_bgm.compile_voice(ed12, chans[ch], oadd, is_bass=(vi == 0), patch_map=patch_map)
    n_res_patches = len(patch_map)

    chans = extract_bgm.get_song_channels(ed12, 0x2F)
    tempo = 0x1200  # ~152.6 BPM (avg across 119->175->142 BPM sections, ~130s total)
    tick_hz = 868.0556 * tempo / 65536.0
    step_q8 = max(8, int(round((tick_hz / 3.0 / 50.0) * 256.0)))
    blob = bytearray()
    v_ofs = []
    for vi, ch in enumerate((4, 6, 5)):  # Bass=OPL1(4), Harmony=OPL3(6), Lead=OPL2(5)
        v_ofs.append(len(blob))
        vbytes, _ = extract_bgm.compile_voice(ed12, chans[ch], 12, is_bass=(vi == 0), patch_map=patch_map)
        blob.extend(vbytes)
    assert len(patch_map) == n_res_patches, (
        f'0x2F introduced {len(patch_map) - n_res_patches} patches not in resident bgm_patches[]'
    )
    if len(blob) & 1:
        blob.append(0)
    return step_q8, v_ofs, bytes(blob)


def main():
    if len(sys.argv) < 3:
        sys.exit('usage: convert_ending.py <romdir> <out.pak> [colours] [boot.state]')
    romdir = sys.argv[1]
    out_path = sys.argv[2]
    ncol = int(sys.argv[3]) if len(sys.argv) > 3 else 32
    boot_state = sys.argv[4] if len(sys.argv) > 4 else None
    assert ncol in (16, 32), f'Unsupported colour count: {ncol}'
    bpp = 4 if ncol == 16 else 5

    bg_rgb, tile_bank, arcade_frames = capture_arcade_ending(romdir, boot_state)
    bg_idx, tiles_idx, pal12 = quantize_ending_ocs(bg_rgb, tile_bank, ncol)
    rle_frames = downsample_to_25fps_rle(arcade_frames)

    # Deduplicate identical quantized tiles (e.g. if two arcade palettes mapped to same OCS pixels)
    dedup_map = {}
    dedup_tiles = []
    old_to_new = {}
    for old_id, (ti, msk) in enumerate(tiles_idx):
        key = ti.tobytes() + msk.tobytes()
        nid = dedup_map.get(key)
        if nid is None:
            nid = len(dedup_tiles)
            dedup_map[key] = nid
            dedup_tiles.append((ti, msk))
        old_to_new[old_id] = nid

    # Pack uncompressed payload: BG + planar tiles + keyframe stream
    payload = bytearray()

    # 1. BG: 240 rows x bpp planes x 32 bytes (row-major interleaved, matching title.pak)
    for y in range(240):
        row = bg_idx[y]
        for p in range(bpp):
            payload.extend(np.packbits((row >> p) & 1).tobytes())
    bg_bytes = len(payload)
    assert bg_bytes == 240 * bpp * 32

    # 2. Tiles: per tile: 32B 1-bit mask + bpp * 32B planar image (16 words per plane)
    for ti, msk in dedup_tiles:
        payload.extend(np.packbits(msk.astype(np.uint8)).tobytes())
        for p in range(bpp):
            payload.extend(np.packbits((ti >> p) & 1).tobytes())
    tiles_bytes = len(payload) - bg_bytes
    assert tiles_bytes == len(dedup_tiles) * (bpp + 1) * 32

    # 3. Keyframe stream (16-bit aligned)
    anim_ofs = len(payload)
    for cells, sfx, is_end, hold in rle_frames:
        flags = 1 if is_end else 0
        payload.extend(struct.pack('>BBBB', hold, sfx, len(cells), flags))
        for (px, py, tid) in cells:
            payload.extend(struct.pack('>BBH', px, py, old_to_new[tid]))
    if len(payload) & 1:
        payload.append(0)

    # 4. 15-page STAFF credits (14 authentic pages from du11 + Amiga port closing card)
    credits_ofs = len(payload)
    credits_blob = extract_staff_credits(romdir)
    payload.extend(credits_blob)

    # 5. Ending & Staff Roll 3-voice BGM (0x2F) extracted from ed12
    bgm_ofs = len(payload)
    bgm_step_q8, bgm_vofs, bgm_blob = extract_ending_bgm(romdir)
    payload.extend(bgm_blob)

    # Pad with 32 trailing zero bytes so in-place LZSS decompression always has
    # ample headroom at the tail of the stream (compresses to ~4 bytes).
    if len(payload) & 1:
        payload.append(0)
    payload.extend(bytes(32))
    raw_bytes = bytes(payload)

    comp = raw_bytes
    use_lz = False
    for tl, ltm in ((0, False), (0, True), (64, False), (64, True)):
        c = lzss_compress(raw_bytes, tail_lit=tl, leave_tail_match=ltm)
        if lzss_verify_inplace(c, raw_bytes):
            comp = c
            use_lz = True
            break

    head = b'OEND' + struct.pack(
        '>4H5I4H',
        3,
        bpp,
        len(dedup_tiles),
        len(rle_frames),
        len(raw_bytes),
        len(comp) if use_lz else 0,
        anim_ofs,
        credits_ofs,
        bgm_ofs,
        bgm_step_q8,
        bgm_vofs[0],
        bgm_vofs[1],
        bgm_vofs[2],
    )
    pal_bytes = struct.pack('>32H', *[int(x) for x in pal12])
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(head + pal_bytes + comp)

    tot_pics = sum(f[3] for f in rle_frames)
    print(
        f'{out_path}: {len(dedup_tiles)} tiles ({len(tile_bank)} raw), {len(rle_frames)} keyframes '
        f'({tot_pics} pics = {tot_pics / 25.0:.1f}s @ 25fps), {bpp}bpp ({ncol} colours), '
        f'credits={len(credits_blob)}B, bgm0x2F={len(bgm_blob)}B (step_q8={bgm_step_q8}), '
        f'{len(head) + len(pal_bytes) + len(comp)} bytes on disk '
        f'({len(raw_bytes)} raw, lzss={use_lz})'
    )


if __name__ == '__main__':
    main()
