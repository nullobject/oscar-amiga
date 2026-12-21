#!/usr/bin/env python3
"""Pack a converted stage and its recording into the one file the prototype loads.

usage: pack_stage.py <stagedir> <out.pak>

<stagedir> holds what convert_stage.py and convert_sprites.py wrote. The file is
big-endian (src/stage.c reads it):

   0  'OSCR'
   4  uint16 version (1), bitplanes
   8  uint16 map width, height in tiles
  12  uint16 tiles, front ids
  16  uint16 bobs, recorded frames
  20  uint32 x 10, the size of each section
  60  the sections, in this order. The first seven can go in any memory:
        stage.map  stage.front  front.tab  bobs.tab  stage.pal  replay.bin  hudplay.bin
      the last three are graphics and go in chip RAM:
        stage.bank  front.bank  bobs.bank

Also writes config.h and config.inc, next to the file, with the bitplane count the
program is built for.
"""
import sys, os, json, struct

src, out = sys.argv[1], sys.argv[2]
ANY = ['stage.map', 'stage.front', 'front.tab', 'bobs.tab', 'stage.pal', 'replay.bin', 'hudplay.bin']
CHIP = ['stage.bank', 'front.bank', 'bobs.bank']
st = json.load(open(os.path.join(src, 'stage.json')))
rp = json.load(open(os.path.join(src, 'replay.json')))
parts = [open(os.path.join(src, n), 'rb').read() for n in ANY + CHIP]
assert all(len(p) % 2 == 0 for p in parts)
head = b'OSCR' + struct.pack('>8H', 1, st['bpp'], st['w'], st['h'], st['tiles'], st['fronts'], rp['bobs'], rp['frames'])
head += struct.pack('>10I', *[len(p) for p in parts])
open(out, 'wb').write(head + b''.join(parts))
build = os.path.dirname(os.path.abspath(out))
open(os.path.join(build, 'config.h'), 'w').write('#define NB_BPP %d\n' % st['bpp'])
open(os.path.join(build, 'config.inc'), 'w').write('NB_BPP equ %d\n' % st['bpp'])
print('%s: stage %d, %dx%d tiles, recorded frames %d-%d, %d bytes (%d of them chip)' %
      (out, st['stage'] + 1, st['w'], st['h'], rp['first'], rp['first'] + rp['frames'] - 1, len(head) + sum(map(len, parts)),
       sum(len(p) for p in parts[len(ANY):])))
