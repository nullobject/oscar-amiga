#!/usr/bin/env python3
"""Extract authentic 3-voice Amiga Paula BGM tracks from Psycho-Nics Oscar's
6502 sound ROM (roms/ed12) into a compact C header (amiga/build/bgm_data.h).

usage: extract_bgm.py <ed12_path> <out_header>

roms/ed12 is never committed to git; this script runs at build time just like
tools/trans6809.py and amiga/tools/convert_stage.py.

Compact per-voice bytecode emitted into bgm_data.h:
  0x00, dur           Rest for `dur` sub-ticks (1 sub-tick = 3 ed12 ticks)
  0x01..0x5F, dur     Play MIDI note (1..95) for `dur` sub-ticks (dur 1..255)
  0xFC, count         Loop start (nestable up to 4 deep)
  0xFD                Loop end
  0xFE, hi, lo        Loop track back to byte offset (hi<<8)|lo (within track)
  0xFF                End of track (silence)
"""
import os
import sys

# Songs to extract: (cmd_id, name, [bass_ch, arp_ch, lead_ch], [bass_oct_add, arp_oct_add, lead_oct_add])
# Channel indices in ed12 15-bit header mask:
#   0..2 = OPN0..2, 3..11 = OPL0..8, 12..14 = SSG0..2
SONGS = [
    # 0: Stage Theme 1 (Stages 1, 4, 5, 6 - F# major hero rock, 182 BPM)
    (0x29, 'STAGE1', [3, 6, 4],  [12, 12, 12]),
    # 1: Stage Theme 2 (Stages 2, 3, 7 - B minor synth-rock, 182 BPM)
    (0x2A, 'STAGE2', [3, 5, 4],  [12, 12, 12]),
    # 2: Stage 8 Theme (Final Stage - B minor finale, 182 BPM)
    (0x2B, 'STAGE8', [4, 5, 11], [12, 12, 12]),
    # 3: Stage Clear Fanfare (F major victory fanfare, 182 BPM, one-shot)
    (0x2E, 'CLEAR',  [5, 7, 6],  [12, 12, 12]),
    # 4: Game Over Jingle (C major/minor march, 166 BPM, one-shot)
    (0x30, 'GOVER',  [7, 4, 5],  [12, 12, 12]),
    # 5: Stage 1-7 Boss Theme (frantic chromatic ostinato, 166 BPM)
    (0x31, 'BOSS1',  [5, 7, 3],  [12, 12, 12]),
    # 6: Stage 8 Final Boss Theme (A minor, 179 BPM)
    (0x32, 'BOSS8',  [3, 5, 7],  [12, 12, 12]),
]


def u16le(rom, addr):
    o = addr - 0x8000
    return rom[o] | (rom[o + 1] << 8)


def get_song_channels(rom, cmd):
    hdr = u16le(rom, 0x8FFE + cmd * 2)
    o = hdr - 0x8000
    mask = (rom[o] << 8) | rom[o + 1]
    p = o + 4
    chans = {}
    for ch in range(15):
        if mask & (1 << (15 - ch)):
            chans[ch] = rom[p] | (rom[p + 1] << 8)
            p += 2
    return chans


def find_main_tempo(rom, chans):
    """Find the dominant (main-section) tempo word written by opcode 0x98."""
    tempos = []
    for ch, tp in sorted(chans.items()):
        pc = tp
        seen = set()
        while pc not in seen and 0x8000 <= pc < 0x10000:
            seen.add(pc)
            b = rom[pc - 0x8000]; pc += 1
            if b < 0x80 or b in (0x90, 0x91, 0x92, 0x95, 0x9B) or (0x80 <= b <= 0x8F):
                pass
            elif b in (0x93, 0x94, 0x96, 0x9A):
                pc += 1
            elif b == 0x97:
                pc += 2
            elif b == 0x98:
                tempos.append(u16le(rom, pc))
                pc += 2
            elif b == 0x99:
                dst = u16le(rom, pc); pc += 2
                if dst <= pc:
                    break
                pc = dst
            elif b == 0xA8:
                break
            else:
                break
    # Prefer last tempo (after any slow intro, e.g. 0x29 139->182 BPM)
    return tempos[-1] if tempos else 0x157C


def compile_voice(rom, start_pc, oct_add, is_bass):
    """Translate an ed12 track preserving 0x9A/0x9B loops and 0x99 loop points."""
    out = bytearray()
    pc_to_out = {}
    pc = start_pc
    dur = 24
    octv = 4
    cmul_shift = 0
    tie = False
    rem_ticks = 0  # fractional remainder mod 3

    def emit_event(midi, ticks):
        nonlocal rem_ticks
        total = ticks + rem_ticks
        sub = total // 3
        rem_ticks = total % 3
        if sub == 0:
            sub = 1
        while sub > 0:
            chunk = min(sub, 250)
            out.append(midi)
            out.append(chunk)
            sub -= chunk

    while 0x8000 <= pc < 0x10000 and len(out) < 4096:
        pc_to_out[pc] = len(out)
        b = rom[pc - 0x8000]; pc += 1
        if b < 0x80:
            dur = b if b > 0 else 1
        elif b <= 0x8F:
            n = b - 0x80
            midi = (octv - 1) * 12 + n + cmul_shift + oct_add
            if is_bass:
                while midi < 31:
                    midi += 12
                while midi > 64:
                    midi -= 12
            else:
                while midi < 36:
                    midi += 12
                while midi > 90:
                    midi -= 12
            if tie and len(out) >= 2 and out[-2] == midi and out[-1] + (dur // 3) <= 250:
                total = dur + rem_ticks
                out[-1] = min(250, out[-1] + (total // 3))
                rem_ticks = total % 3
            else:
                emit_event(midi, dur)
            tie = False
        elif b == 0x90:
            tie = False
            emit_event(0, dur)
        elif b == 0x91:
            octv += 1
        elif b == 0x92:
            octv -= 1
        elif b == 0x93:
            octv = rom[pc - 0x8000]; pc += 1
        elif b in (0x94, 0x96):
            pc += 1
        elif b == 0x95:
            tie = True
        elif b == 0x97:
            pptr = u16le(rom, pc); pc += 2
            cmul = rom[pptr - 0x8000 + 4] & 0x0F
            cmul_shift = -12 if cmul == 0 else (12 if cmul == 2 else 0)
        elif b == 0x98:
            pc += 2
        elif b == 0x99:
            dst = u16le(rom, pc); pc += 2
            if dst in pc_to_out:
                lo = pc_to_out[dst]
                out.append(0xFE)
                out.append((lo >> 8) & 0xFF)
                out.append(lo & 0xFF)
                return bytes(out), True
            elif dst > pc:
                pc = dst
            else:
                # Backward jump to unseen address (e.g. middle of intro): loop to start
                out.append(0xFE)
                out.append(0)
                out.append(0)
                return bytes(out), True
        elif b == 0x9A:
            cnt = rom[pc - 0x8000]; pc += 1
            out.append(0xFC)
            out.append(cnt)
        elif b == 0x9B:
            out.append(0xFD)
        elif b == 0xA8:
            out.append(0xFF)
            return bytes(out), False
        else:
            out.append(0xFF)
            return bytes(out), False

    out.append(0xFF)
    return bytes(out), False


def main():
    if len(sys.argv) != 3:
        sys.exit('usage: extract_bgm.py <ed12_path> <out_header>')
    ed12_path, out_path = sys.argv[1], sys.argv[2]
    rom = open(ed12_path, 'rb').read()
    assert len(rom) == 32768, f'expected 32KB ed12 ROM, got {len(rom)}'

    blob = bytearray()
    song_meta = []

    for cmd, name, ch_list, oct_adds in SONGS:
        chans = get_song_channels(rom, cmd)
        tempo = find_main_tempo(rom, chans)
        # ed12 IRQ = 868.0556 Hz; tick_hz = 868.0556 * tempo / 65536; subtick = 3 ed12 ticks
        # step_q8 = subticks per 25 Hz Amiga picture in 8.8 fixed point
        tick_hz = 868.0556 * tempo / 65536.0
        step_q8 = max(16, int(round((tick_hz / 3.0 / 25.0) * 256.0)))
        v_ofs = []
        looped = False
        for vi, (ch, oadd) in enumerate(zip(ch_list, oct_adds)):
            v_ofs.append(len(blob))
            vbytes, vloop = compile_voice(rom, chans[ch], oadd, is_bass=(vi == 0))
            blob.extend(vbytes)
            looped = looped or vloop
        song_meta.append((cmd, name, step_q8, 1 if looped else 0, v_ofs))
        print(f'BGM 0x{cmd:02X} ({name:6s}): tempo=0x{tempo:04X} ({tick_hz*60/24:5.1f} BPM, step_q8={step_q8:3d}) '
              f'loop={int(looped)} bytes={len(blob) - v_ofs[0]:4d}')

    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    lines = [
        '/* Auto-generated from roms/ed12 by amiga/tools/extract_bgm.py — do not commit. */',
        '#ifndef BGM_DATA_H',
        '#define BGM_DATA_H',
        '#include <stdint.h>',
        '',
        f'#define BGM_SONG_COUNT {len(song_meta)}',
        f'#define BGM_BLOB_BYTES {len(blob)}',
        '',
        'struct BgmSong {',
        '  uint8_t cmd;',
        '  uint8_t looped;',
        '  uint16_t step_q8;    /* sub-ticks per 25 Hz picture (8.8 fixed point) */',
        '  uint16_t voice_ofs[3]; /* 0=Bass(AUD0), 1=Arp(AUD1), 2=Lead(AUD2) */',
        '};',
        '',
        'static const struct BgmSong bgm_songs[BGM_SONG_COUNT] = {',
    ]
    for cmd, name, step_q8, looped, v_ofs in song_meta:
        lines.append(f'  {{ 0x{cmd:02X}, {looped}, {step_q8}, {{ {v_ofs[0]}, {v_ofs[1]}, {v_ofs[2]} }} }}, /* {name} */')
    lines.append('};')
    lines.append('')
    lines.append(f'static const uint8_t bgm_blob[{len(blob)}] = {{')
    for i in range(0, len(blob), 16):
        chunk = ', '.join(f'0x{b:02X}' for b in blob[i:i + 16])
        lines.append(f'  {chunk},')
    lines.append('};')
    lines.append('')
    # Exact PAL Amiga Paula periods for a 16-byte single-cycle waveform:
    #   period = round(3546895 / (16 * 440 * 2^((midi - 69)/12)))
    # For a 32-byte bass waveform, shift right by 1 (>> 1).
    lines.append('static const uint16_t bgm_per16[96] = {')
    pers = []
    for m in range(96):
        if m < 12:
            pers.append(0)
        else:
            freq = 440.0 * (2.0 ** ((m - 69) / 12.0))
            per = int(round(3546895.0 / (16.0 * freq)))
            pers.append(max(124, min(65535, per)))
    for i in range(0, 96, 12):
        lines.append('  ' + ', '.join(f'{p:4d}' for p in pers[i:i + 12]) + ',')
    lines.append('};')
    lines.append('')
    lines.append('#endif')
    open(out_path, 'w').write('\n'.join(lines) + '\n')
    print(f'wrote {out_path}: {len(song_meta)} songs, {len(blob)} bytes total')


if __name__ == '__main__':
    main()
