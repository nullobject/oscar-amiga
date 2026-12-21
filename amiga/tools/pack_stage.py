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

if live:
    ANY = ['stage.map', 'stage.front', 'front.tab', 'bobs.tab', 'stage.pal', 'spr.lut', 'bank.bin']
    CHIP = ['stage.bank', 'front.bank', 'bobs.bank']
    sp = json.load(open(os.path.join(src, 'spr.json')))
    parts = read(ANY + CHIP)
    assert all(len(p) % 2 == 0 for p in parts)
    head = b'OSCR' + struct.pack('>8H', 3, st['bpp'], st['w'], st['h'], st['tiles'], st['fronts'], sp['bobs'], number)
    head += struct.pack('>10I', *[len(p) for p in parts])
    open(out, 'wb').write(head + b''.join(parts))
    build = os.path.dirname(os.path.abspath(out))
    open(os.path.join(build, 'config.h'), 'w').write('#define NB_BPP %d\n' % st['bpp'])
    open(os.path.join(build, 'config.inc'), 'w').write('NB_BPP equ %d\n' % st['bpp'])
    print('%s (live v3): stage %d, %dx%d tiles, %d bobs, %d bytes (%d chip)' %
          (out, number, st['w'], st['h'], sp['bobs'], len(head) + sum(map(len, parts)), sum(len(p) for p in parts[len(ANY):])))
else:
    ANY = ['stage.map', 'stage.front', 'front.tab', 'bobs.tab', 'stage.pal']
    CHIP = ['stage.bank', 'front.bank', 'bobs.bank']
    REC = ['replay.bin', 'hudplay.bin']
    rp = json.load(open(os.path.join(src, 'replay.json')))
    assert os.path.basename(out) == 'stage%d.pak' % number, 'the engine looks for stage%d.pak' % number
    parts = read(ANY + CHIP)
    assert all(len(p) % 2 == 0 for p in parts)
    head = b'OSCR' + struct.pack('>8H', 2, st['bpp'], st['w'], st['h'], st['tiles'], st['fronts'], rp['bobs'], number)
    head += struct.pack('>8I', *[len(p) for p in parts])
    open(out, 'wb').write(head + b''.join(parts))
    rec = read(REC)
    assert all(len(p) % 2 == 0 for p in rec)
    rhead = b'OREC' + struct.pack('>4H', 1, number, rp['frames'], rp['bobs']) + struct.pack('>2I', *[len(p) for p in rec])
    rout = out[:-4] + '.rec'
    open(rout, 'wb').write(rhead + b''.join(rec))
    build = os.path.dirname(os.path.abspath(out))
    open(os.path.join(build, 'config.h'), 'w').write('#define NB_BPP %d\n' % st['bpp'])
    open(os.path.join(build, 'config.inc'), 'w').write('NB_BPP equ %d\n' % st['bpp'])
    print('%s: stage %d, %dx%d tiles, %d bytes (%d of them graphics, for chip RAM)' %
          (out, number, st['w'], st['h'], len(head) + sum(map(len, parts)), sum(len(p) for p in parts[len(ANY):])))
    print('%s: recorded frames %d-%d, %d bytes' % (rout, rp['first'], rp['first'] + rp['frames'] - 1, len(rhead) + sum(map(len, rec))))
