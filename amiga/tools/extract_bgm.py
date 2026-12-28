#!/usr/bin/env python3
"""Extract authentic 3-voice Amiga Paula BGM tracks AND real YM3526 (OPL)
per-patch 2-stage (attack + sustain) wavetables from Psycho-Nics Oscar's
6502 sound ROM (roms/ed12).

usage: extract_bgm.py <ed12_path> <out_header> <out_waves_s>

roms/ed12 is never committed to git; this script runs at build time just like
tools/trans6809.py and amiga/tools/render_sfx.py.

Compact per-voice bytecode emitted into bgm_data.h:
  0x00, dur           Rest for `dur` sub-ticks (1 sub-tick = 3 ed12 ticks)
  0x01..0x5F, dur     Play MIDI note (1..95) for `dur` sub-ticks (dur 1..255)
  0xFB, patch_id      Select YM3526 OPL wavetable patch (0..BGM_PATCH_COUNT-1)
  0xFC, count         Loop start (nestable up to 4 deep)
  0xFD                Loop end
  0xFE, hi, lo        Loop track back to byte offset (hi<<8)|lo (within track)
  0xFF                End of track (silence)
"""
import math
import os
import sys

import numpy as np

# Songs to extract: (cmd_id, name, [bass_ch, arp_ch, lead_ch], [bass_oct_add, arp_oct_add, lead_oct_add])
# Channel indices in ed12 15-bit header mask:
#   0..2 = OPN0..2, 3..11 = OPL0..8, 12..14 = SSG0..2
# Note: 0x2F (Ending & Staff Roll) is packed into ending.pak by convert_ending.py
# so it costs 0 bytes of permanent Chip RAM during Stage 1-8 gameplay.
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

# YM3526 (OPL) operator frequency multiplier table (reg $20 bits 0..3)
OPL_MULT = [0.5, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 12, 12, 15, 15]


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


def synthesize_opl_cycle(pbytes, n_samples, km, kc, m_atten_db):
    """Render one exact periodic cycle of a YM3526 2-op FM/Additive patch.

    Oversamples 16x for accurate OPL feedback steady-state, then FFT band-limits
    strictly below wavetable Nyquist (zero aliasing on Paula) and phase-aligns
    the fundamental to rising zero-crossing so Attack->Sustain morphing is click-free.
    """
    m20, m40, m60, m80, c20, c40, c60, c80, c0 = pbytes
    fb = (c0 >> 1) & 7
    cnt = c0 & 1

    ovs = 16
    N = n_samples * ovs
    # Exact YM3526 OPL feedback depth (FB=1..7 -> pi/16 .. 4*pi rad)
    fb_rad = (2.0 ** (fb - 1) * math.pi / 16.0) if fb > 0 else 0.0
    # Exact YM3526 OPL peak modulation index (TL=0 -> 4*pi rad)
    i_mod = 4.0 * math.pi * (10.0 ** (-m_atten_db / 20.0))
    a_mod = 10.0 ** (-m_atten_db / 20.0)

    # Warm up 4 cycles so feedback reaches steady periodic oscillation
    p1 = p2 = 0.0
    car_out = np.zeros(N, dtype=np.float64)
    two_pi_n = 2.0 * math.pi / N
    for cyc in range(5):
        for i in range(N):
            th = two_pi_n * i
            m = math.sin(km * th + fb_rad * 0.5 * (p1 + p2))
            p2 = p1
            p1 = m
            if cyc == 4:
                if cnt == 0:
                    car_out[i] = math.sin(kc * th + i_mod * m)
                else:
                    car_out[i] = 0.5 * (math.sin(kc * th) + a_mod * m)

    # FFT band-limit to wavetable Nyquist (strictly < n_samples/2) and zero DC
    spec = np.fft.rfft(car_out)
    max_h = max(1, (n_samples // 2) - 1)
    spec[max_h + 1:] = 0
    spec[0] = 0

    # Phase-align dominant fundamental harmonic (kc if integer else 1) to rising sin(0)=0
    ref_h = int(round(kc))
    if ref_h < 1 or ref_h > max_h or abs(spec[ref_h]) < 1e-6:
        ref_h = int(np.argmax(np.abs(spec[1:max_h + 1]))) + 1
    # For pure sin(ref_h * th), rfft bin ref_h has phase -pi/2
    cur_ang = np.angle(spec[ref_h])
    delta = (-math.pi / 2.0) - cur_ang
    ks = np.arange(len(spec), dtype=np.float64)
    spec *= np.exp(1j * (delta * (ks / ref_h)))

    bl = np.fft.irfft(spec, n=n_samples)
    peak = float(np.max(np.abs(bl)))
    if peak > 1e-6:
        bl = bl * (116.0 / peak)
    return np.clip(np.rint(bl), -127, 127).astype(np.int8)


def build_opl_patch_waves(rom, pptr, is_bass):
    """Build 2-stage (Attack + Sustain) Paula wavetables for one 9-byte ed12 OPL patch."""
    pbytes = rom[pptr - 0x8000:pptr - 0x8000 + 9]
    m20, m40, m60, m80, c20, c40, c60, c80, c0 = pbytes
    mmul = OPL_MULT[m20 & 15]
    cmul = OPL_MULT[c20 & 15]
    mtl_db = (m40 & 63) * 0.75
    mdr = m60 & 15
    msl_db = min(93.0, (m80 >> 4) * 3.0)
    cdr = c60 & 15
    csl = c80 >> 4

    # Choose wavetable length and exact integer harmonic pair (km, kc):
    # - Bass (v==0): 32-byte 1-cycle wave, per_shift=1 (plays at per16 >> 1 -> exact pitch)
    # - Exact half-integer ratio Arp/Lead (0.5:1, 1:2, 7:2):
    #   32-byte 2-cycle wave, per_shift=0 (plays at per16 -> exact pitch + true sub-harmonic!)
    # - Standard Arp/Lead (mMUL >= cMUL): 16-byte 1-cycle wave, per_shift=0
    # - High carrier/mod Lead (e.g. 0xE0DA 1:6, 0xE0F5 0.5:5): anchor carrier at kc=1 so
    #   sustained melody notes never jump pitch up an octave+fifth when modulator decays,
    #   and apply the high ratio as modulator shimmer (km=5..6).
    half_r = 2.0 * mmul / cmul
    half_ri = int(round(half_r))
    if is_bass:
        n_samples = 32
        per_shift = 1
        km = max(1.0, round(mmul / cmul))
        kc = 1.0
    elif abs(half_r - half_ri) < 0.05 and (half_ri % 2 == 1) and 1 <= half_ri <= 9:
        n_samples = 32
        per_shift = 0
        km = float(half_ri)
        kc = 2.0
    elif mmul >= cmul:
        n_samples = 16
        per_shift = 0
        km = float(min(7, max(1, round(mmul / cmul))))
        kc = 1.0
    else:
        n_samples = 16
        per_shift = 0
        km = float(min(6, max(2, round(cmul / mmul))))
        kc = 1.0

    # Attack snapshot = initial modulator TL; Sustain = after modulator decay toward SL
    # (cap effective decay at +36 dB if mDR is moderate so sustain still keeps FM warmth)
    if mdr == 0:
        sus_db = mtl_db
    else:
        decay_drop = min(msl_db, 12.0 + mdr * 4.5)
        sus_db = min(72.0, mtl_db + decay_drop)

    w_atk = synthesize_opl_cycle(pbytes, n_samples, km, kc, mtl_db)
    w_sus = synthesize_opl_cycle(pbytes, n_samples, km, kc, sus_db)

    # Derive attack-stage duration (in 50 Hz VBlank ticks) from real modulator decay rate mDR
    if mdr >= 8:
        atk_pics = 2
    elif mdr >= 5:
        atk_pics = 4
    elif mdr >= 3:
        atk_pics = 6
    elif mdr >= 1:
        atk_pics = 8
    else:
        atk_pics = 6

    # Derive sustain volume multiplier (Q6: 64 = 1.0x bgm_vol_lo) from real carrier cDR/cSL:
    # held organ/brass (cDR==0) sustains fuller; percussive plucks (cDR>=3, cSL>=10) drop crisper
    if cdr == 0:
        sus_vol = 80
    elif cdr >= 3 and csl >= 10:
        sus_vol = 52
    else:
        sus_vol = 64

    return {
        'pptr': pptr,
        'is_bass': is_bass,
        'n_samples': n_samples,
        'len_words': n_samples // 2,
        'per_shift': per_shift,
        'atk_pics': atk_pics,
        'sus_vol': sus_vol,
        'w_atk': w_atk,
        'w_sus': w_sus,
        'km': km,
        'kc': kc,
        'mtl_db': mtl_db,
        'sus_db': sus_db,
    }


def compile_voice(rom, start_pc, oct_add, is_bass, patch_map):
    """Translate an ed12 track preserving 0x97 patches, 0x9A/0x9B loops, and 0x99 loop points."""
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
            key = (pptr, bool(is_bass))
            if key not in patch_map:
                patch_map[key] = len(patch_map)
            pid = patch_map[key]
            out.append(0xFB)
            out.append(pid)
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


def fmt_dc_b(data, gas=False):
    lines = []
    if gas:
        for i in range(0, len(data), 16):
            chunk = ','.join(f'0x{b:02x}' for b in data[i:i + 16])
            lines.append(f'        .byte   {chunk}')
    else:
        for i in range(0, len(data), 16):
            chunk = ','.join(f'${b:02x}' for b in data[i:i + 16])
            lines.append(f'        dc.b    {chunk}')
    return lines


def main():
    args = [a for a in sys.argv[1:] if a != '--gas']
    gas = '--gas' in sys.argv[1:]
    if len(args) != 3:
        sys.exit('usage: extract_bgm.py [--gas] <ed12_path> <out_header> <out_waves_s>')
    ed12_path, out_h, out_s = args[0], args[1], args[2]
    rom = open(ed12_path, 'rb').read()
    assert len(rom) == 32768, f'expected 32KB ed12 ROM, got {len(rom)}'

    blob = bytearray()
    song_meta = []
    patch_map = {}  # (pptr, is_bass) -> patch_id

    for cmd, name, ch_list, oct_adds in SONGS:
        chans = get_song_channels(rom, cmd)
        tempo = find_main_tempo(rom, chans)
        tick_hz = 868.0556 * tempo / 65536.0
        step_q8 = max(8, int(round((tick_hz / 3.0 / 50.0) * 256.0)))
        v_ofs = []
        looped = False
        for vi, (ch, oadd) in enumerate(zip(ch_list, oct_adds)):
            v_ofs.append(len(blob))
            vbytes, vloop = compile_voice(rom, chans[ch], oadd, is_bass=(vi == 0), patch_map=patch_map)
            blob.extend(vbytes)
            looped = looped or vloop
        song_meta.append((cmd, name, step_q8, 1 if looped else 0, v_ofs))
        print(f'BGM 0x{cmd:02X} ({name:6s}): tempo=0x{tempo:04X} ({tick_hz*60/24:5.1f} BPM, step_q8={step_q8:3d}) '
              f'loop={int(looped)} bytes={len(blob) - v_ofs[0]:4d}')

    # Synthesize real YM3526 OPL 2-stage (Attack + Sustain) wavetables for every used patch
    wave_blob = bytearray()
    patch_entries = []
    for (pptr, is_bass), pid in sorted(patch_map.items(), key=lambda kv: kv[1]):
        info = build_opl_patch_waves(rom, pptr, is_bass)
        atk_bytes = info['w_atk'].tobytes()
        sus_bytes = info['w_sus'].tobytes()
        atk_ofs = len(wave_blob)
        wave_blob.extend(atk_bytes)
        if sus_bytes == atk_bytes:
            sus_ofs = atk_ofs
        else:
            sus_ofs = len(wave_blob)
            wave_blob.extend(sus_bytes)
        info['pid'] = pid
        info['atk_ofs'] = atk_ofs
        info['sus_ofs'] = sus_ofs
        patch_entries.append(info)
        role = 'Bass' if is_bass else 'Lead/Arp'
        same = ' (static)' if sus_ofs == atk_ofs else ''
        print(
            f'  OPL patch {pid:2d} (0x{pptr:04X} {role:8s}): '
            f'{info["n_samples"]:2d}B sh={info["per_shift"]} km={info["km"]:g}:kc={info["kc"]:g} '
            f'mTL={info["mtl_db"]:4.1f}->{info["sus_db"]:4.1f}dB atk={info["atk_pics"]}p susV={info["sus_vol"]}{same}'
        )

    # Emit assembly Chip RAM wavetable hunk (section sfx,data_c for vasm; .datachip for GAS)
    os.makedirs(os.path.dirname(out_s) or '.', exist_ok=True)
    if gas:
        s_lines = [
            '/* Auto-generated from roms/ed12 by amiga/tools/extract_bgm.py -- do not commit. */',
            '        .globl  _bgm_wave_data',
            '',
            '        .section .datachip',
            '        .align  2',
            '_bgm_wave_data:',
        ]
    else:
        s_lines = [
            '; Auto-generated from roms/ed12 by amiga/tools/extract_bgm.py -- do not commit.',
            '; Authentic YM3526 (OPL) 2-stage Attack/Sustain single-cycle BGM wavetables in Chip RAM.',
            '        xdef    _bgm_wave_data',
            '',
            '        section sfx,data_c',
            '        even',
            '_bgm_wave_data:',
        ]
    for info in patch_entries:
        n = info['n_samples']
        cmt = '/*' if gas else ';'
        end = ' */' if gas else ''
        s_lines.append(f'{cmt} Patch {info["pid"]:2d}: OPL 0x{info["pptr"]:04X} ATK ({n}B){end}')
        s_lines.extend(fmt_dc_b(wave_blob[info['atk_ofs']:info['atk_ofs'] + n], gas=gas))
        if info['sus_ofs'] != info['atk_ofs']:
            s_lines.append(f'{cmt} Patch {info["pid"]:2d}: OPL 0x{info["pptr"]:04X} SUS ({n}B){end}')
            s_lines.extend(fmt_dc_b(wave_blob[info['sus_ofs']:info['sus_ofs'] + n], gas=gas))
    with open(out_s, 'w') as f:
        f.write('\n'.join(s_lines) + '\n')

    # Emit C header
    os.makedirs(os.path.dirname(out_h) or '.', exist_ok=True)
    lines = [
        '/* Auto-generated from roms/ed12 by amiga/tools/extract_bgm.py -- do not commit. */',
        '#ifndef BGM_DATA_H',
        '#define BGM_DATA_H',
        '#include <stdint.h>',
        '',
        f'#define BGM_SONG_COUNT  {len(song_meta)}',
        f'#define BGM_BLOB_BYTES  {len(blob)}',
        f'#define BGM_PATCH_COUNT {len(patch_entries)}',
        f'#define BGM_WAVE_BYTES  {len(wave_blob)}',
        '',
        'extern const int8_t bgm_wave_data[];',
        '',
        'struct BgmPatch {',
        '  uint16_t atk_ofs;   /* byte offset into bgm_wave_data (Attack FM cycle) */',
        '  uint16_t sus_ofs;   /* byte offset into bgm_wave_data (Sustain FM cycle) */',
        '  uint8_t  len_words; /* Paula ac_len (8 for 16B, 16 for 32B) */',
        '  uint8_t  per_shift; /* 1 for 32B 1-cycle Bass, 0 for 16B or 32B 2-cycle */',
        '  uint8_t  atk_pics;  /* 50 Hz VBlank ticks before morphing ATK -> SUS */',
        '  uint8_t  sus_vol;   /* sustain vol multiplier (Q6: 64 = 1.0x bgm_vol_lo) */',
        '};',
        '',
        'static const struct BgmPatch bgm_patches[BGM_PATCH_COUNT] = {',
    ]
    for info in patch_entries:
        lines.append(
            f'  {{ {info["atk_ofs"]:4d}, {info["sus_ofs"]:4d}, {info["len_words"]:2d}, '
            f'{info["per_shift"]}, {info["atk_pics"]}, {info["sus_vol"]:2d} }}, '
            f'/* {info["pid"]:2d}: OPL 0x{info["pptr"]:04X} */'
        )
    lines.extend([
        '};',
        '',
        'struct BgmSong {',
        '  uint8_t cmd;',
        '  uint8_t looped;',
        '  uint16_t step_q8;      /* sub-ticks per 50 Hz VBlank (8.8 fixed point) */',
        '  uint16_t voice_ofs[3]; /* 0=Bass(AUD0), 1=Arp(AUD1), 2=Lead(AUD2) */',
        '};',
        '',
        'static const struct BgmSong bgm_songs[BGM_SONG_COUNT] = {',
    ])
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
    with open(out_h, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    print(
        f'wrote {out_h} + {out_s}: {len(song_meta)} songs ({len(blob)} B bytecode), '
        f'{len(patch_entries)} OPL patches ({len(wave_blob)} B Chip RAM)'
    )


if __name__ == '__main__':
    main()
