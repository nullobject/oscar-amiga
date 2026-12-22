#!/usr/bin/env python3
"""Pack a converted stage into the file the engine loads when the stage starts,
and its recording into the file the demo plays on it.

usage: pack_stage.py <stagedir> <out.pak>

<stagedir> holds what convert_stage.py and convert_sprites.py wrote. The stage
number is in the pack and the engine finds the pack by it, so <out.pak> must be
stage<n>.pak; the recording goes next to it as stage<n>.rec. Both files are
big-endian.

The pack (src/stage.c reads it) has nothing in it but the stage:

   0  'OSCR'
   4  uint16 version (2), bitplanes
   8  uint16 map width, height in tiles
  12  uint16 tiles, front ids
  16  uint16 bobs, stage number (1-8)
  20  uint32 x 8, the size of each section
  52  the sections, in this order. The first five can go in any memory:
        stage.map  stage.front  front.tab  bobs.tab  stage.pal
      the last three are graphics and go in chip RAM:
        stage.bank  front.bank  bobs.bank

The recording (src/recording.c):

   0  'OREC'
   4  uint16 version (1), stage number
   8  uint16 recorded frames, bobs of the stage's pack
  12  uint32 x 2, the size of each section
  20  replay.bin  hudplay.bin

Also writes config.h and config.inc, next to the files, with the bitplane count
the program is built for.
"""
import sys, os, json, struct

src, out = sys.argv[1], sys.argv[2]
st = json.load(open(os.path.join(src, 'stage.json')))
live = os.path.exists(os.path.join(src, 'spr.lut'))
number = st['stage'] + 1
read = lambda names: [open(os.path.join(src, n), 'rb').read() for n in names]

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
            if i >= n: break
            best_len = 0
            best_dist = 0
            if i + 3 <= match_end:
                cands = head.get(data[i:i + 3])
                if cands:
                    max_l = min(18, match_end - i)
                    for pos in reversed(cands):
                        dist = i - pos
                        if dist > 4096: break
                        l = 3
                        while l < max_l and data[pos + l] == data[i + l]:
                            l += 1
                        if l > best_len:
                            best_len = l; best_dist = dist
                            if l == max_l: break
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
                        if len(lst) > 16: del lst[:-16]
                i += best_len
            else:
                out.append(data[i])
                if i + 3 <= n:
                    lst = head.setdefault(data[i:i + 3], [])
                    lst.append(i)
                    if len(lst) > 16: del lst[:-16]
                i += 1
        out[flag_pos] = flags
    return bytes(out)

def lzss_verify_inplace(comp: bytes, raw: bytes) -> bool:
    """Verify exact round-trip AND zero-overlap safety when comp is placed at end of raw buffer.
    Invariant: write head `di` never overtakes read head `si` (di <= si before every read,
    and di < si before writing any byte while unread input remains)."""
    n, m = len(raw), len(comp)
    if m >= n: return False
    buf = bytearray(n)
    src_base = n - m
    buf[src_base:] = comp
    si = src_base
    di = 0
    while di < n:
        if di > si or si >= n: return False
        flags = buf[si]; si += 1
        for _ in range(8):
            if di >= n: break
            if flags & 1:
                if di > si or si + 1 >= n: return False
                tok = (buf[si] << 8) | buf[si + 1]; si += 2
                dist = (tok >> 4) + 1
                length = (tok & 15) + 3
                for _ in range(length):
                    if di >= si: return False
                    buf[di] = buf[di - dist]; di += 1
            else:
                if di > si or si >= n: return False
                b = buf[si]; si += 1
                buf[di] = b; di += 1
            flags >>= 1
    return bytes(buf) == raw

if live:
    ANY = ['stage.map', 'stage.front', 'front.tab', 'bobs.tab', 'stage.pal', 'spr.lut', 'bank.bin']
    CHIP = ['stage.bank', 'front.bank', 'bobs.bank']
    sp = json.load(open(os.path.join(src, 'spr.json')))
    parts = read(ANY + CHIP)
    assert all(len(p) % 2 == 0 for p in parts)
    # Bake the zeroed trailing row into stage.front (compresses to ~10B in LZSS
    # and eliminates the 35 KB runtime shift in stage.c).
    parts[1] = parts[1] + bytes(st['w'] * 2)
    raw_any = b''.join(parts[:len(ANY)])
    raw_chip = b''.join(parts[len(ANY):])
    def compress_inplace(raw: bytes):
        for tl, ltm in ((0, False), (0, True), (64, False), (64, True)):
            c = lzss_compress(raw, tail_lit=tl, leave_tail_match=ltm)
            if lzss_verify_inplace(c, raw):
                return c, True
        return raw, False
    pay_any, use_any = compress_inplace(raw_any)
    pay_chip, use_chip = compress_inplace(raw_chip)
    c_any, c_chip = pay_any, pay_chip
    head = b'OSCR' + struct.pack('>8H', 6, st['bpp'], st['w'], st['h'], st['tiles'], st['fronts'], sp['bobs'], number)
    head += struct.pack('>10I', *[len(p) for p in parts])
    head += struct.pack('>2I', len(c_any) if use_any else 0, len(c_chip) if use_chip else 0)
    open(out, 'wb').write(head + pay_any + pay_chip)
    build = os.path.dirname(os.path.abspath(out))
    for fn, txt in (('config.h', '#define NB_BPP %d\n' % st['bpp']),
                    ('config.inc', 'NB_BPP equ %d\n' % st['bpp'])):
        p = os.path.join(build, fn)
        if not os.path.exists(p) or open(p).read() != txt:
            open(p, 'w').write(txt)
    print('%s (live v6 lzss): stage %d, %dx%d tiles, %d bobs, %d bytes on disk (%d raw, %d chip)' %
          (out, number, st['w'], st['h'], sp['bobs'], len(head) + len(pay_any) + len(pay_chip),
           len(raw_any) + len(raw_chip), len(raw_chip)))
else:
    ANY = ['stage.map', 'stage.front', 'front.tab', 'bobs.tab', 'stage.pal']
    CHIP = ['stage.bank', 'front.bank', 'bobs.bank']
    REC = ['replay.bin', 'hudplay.bin']
    rp = json.load(open(os.path.join(src, 'replay.json')))
    assert os.path.basename(out) == 'stage%d.pak' % number, 'the engine looks for stage%d.pak' % number
    parts = read(ANY + CHIP)
    assert all(len(p) % 2 == 0 for p in parts)
    # Bake the zeroed trailing row into stage.front (compresses to ~10B in LZSS
    # and eliminates the 35 KB runtime shift in stage.c).
    parts[1] = parts[1] + bytes(st['w'] * 2)
    head = b'OSCR' + struct.pack('>8H', 2, st['bpp'], st['w'], st['h'], st['tiles'], st['fronts'], rp['bobs'], number)
    head += struct.pack('>8I', *[len(p) for p in parts])
    open(out, 'wb').write(head + b''.join(parts))
    rec = read(REC)
    assert all(len(p) % 2 == 0 for p in rec)
    rhead = b'OREC' + struct.pack('>4H', 1, number, rp['frames'], rp['bobs']) + struct.pack('>2I', *[len(p) for p in rec])
    rout = out[:-4] + '.rec'
    open(rout, 'wb').write(rhead + b''.join(rec))
    build = os.path.dirname(os.path.abspath(out))
    for fn, txt in (('config.h', '#define NB_BPP %d\n' % st['bpp']),
                    ('config.inc', 'NB_BPP equ %d\n' % st['bpp'])):
        p = os.path.join(build, fn)
        if not os.path.exists(p) or open(p).read() != txt:
            open(p, 'w').write(txt)
    print('%s: stage %d, %dx%d tiles, %d bytes (%d of them graphics, for chip RAM)' %
          (out, number, st['w'], st['h'], len(head) + sum(map(len, parts)), sum(len(p) for p in parts[len(ANY):])))
    print('%s: recorded frames %d-%d, %d bytes' % (rout, rp['first'], rp['first'] + rp['frames'] - 1, len(rhead) + sum(map(len, rec))))
