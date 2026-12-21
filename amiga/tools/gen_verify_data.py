#!/usr/bin/env python3
"""Generate golden bit-exact verification data for the 6809->68000 transcoder.

Runs tools/oscar_emu.py on Stage 1 from play0.state for N frames and writes:
  <outdir>/init.bin    initial 16KB RAM + bank + scroll + input/dsw state at frame_loop (80CA)
  <outdir>/golden.bin  per-frame idle_count + FNV-1a checksums of RAM regions & sprbuf
"""
import sys, os, struct
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'tools'))
from oscar_emu import Oscar, LINES, CYC_PER_LINE

def fnv32(buf):
    h = 5381
    for b in buf:
        h = (((h << 5) + h) ^ b) & 0xFFFFFFFF
    return h

def step_to_pc(m, target_pc, max_steps=200000):
    """Step main & sub until main.pc == target_pc."""
    line = 0
    cyc_in_line = 0
    for _ in range(max_steps):
        if m.main.pc == target_pc:
            return True
        m.vblank = 1 if (line < 8 or line >= 248) else 0
        # step one instruction on main and matching cycles on sub
        c0 = m.main.cyc
        m.main.run(1)
        dc = max(1, m.main.cyc - c0)
        m.sub.run(dc)
        cyc_in_line += dc
        while cyc_in_line >= CYC_PER_LINE:
            cyc_in_line -= CYC_PER_LINE
            line = (line + 1) % LINES
    return False

def run_one_frame_at_80ca(m, in0):
    """Starting at main.pc == 0x80CA, run exactly one iteration of frame_loop back to 0x80CA.
    Returns (idle_sub, idle_ee28, idle_eef7, exited_loop).
    """
    m.in0 = in0
    idle_sub = 0
    idle_ee28 = 0
    idle_eef7 = 0
    line = 8  # start in active display
    cyc_in_line = 0
    left_80ca = False
    got_sub = False
    for step in range(400000):
        pc = m.main.pc
        if left_80ca and pc == 0x80CA:
            return idle_sub, idle_ee28, idle_eef7, False
        if left_80ca and pc in (0x80DC, 0x81D1):
            return idle_sub, idle_ee28, idle_eef7, True
        if pc != 0x80CA:
            left_80ca = True
        if pc == 0xEE28:
            idle_ee28 = m.ram[0x1D]
        elif pc == 0xEEF7:
            idle_eef7 = m.ram[0x1D]
        m.vblank = 1 if (line < 8 or line >= 248) else 0
        c0 = m.main.cyc
        m.main.run(1)
        dc = max(1, m.main.cyc - c0)
        # step sub by dc cycles (not dc instructions!) while catching 4061
        sub_target = m.sub.cyc + dc
        while m.sub.cyc < sub_target:
            if not got_sub and m.sub.pc == 0x4061:
                idle_sub = m.ram[0x1D]
                got_sub = True
            m.sub.run(1)
        cyc_in_line += dc
        while cyc_in_line >= CYC_PER_LINE:
            cyc_in_line -= CYC_PER_LINE
            line = (line + 1) % LINES
    raise RuntimeError(f'did not return to 80CA (pc={m.main.pc:04X})')

def main():
    romdir, statef, outdir, nframes = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
    os.makedirs(outdir, exist_ok=True)
    m = Oscar(romdir)
    m.restore(open(statef, 'rb').read())
    m.dsw1 = 0xBF
    # Run 10 frames with autopilot first to ensure we are cleanly inside Stage 1 frame_loop
    for i in range(10):
        m.in0 = 0xFF ^ (0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0))
        m.run_frame()
    assert step_to_pc(m, 0x80CA), f'failed to reach 80CA (at {m.main.pc:04X})'

    # Write init.bin: 16KB ram + 4 bytes (bank, dsw0, dsw1, in2) + 4 bytes (scroll_x, scroll_y)
    sx = (m.scroll[0] << 8) | m.scroll[1]
    sy = (m.scroll[2] << 8) | m.scroll[3]
    init = bytes(m.ram[:0x4000]) + struct.pack('>BBBBHH', m.bank, m.dsw0, m.dsw1, m.in2, sx, sy)
    open(os.path.join(outdir, 'init.bin'), 'wb').write(init)

    # Run nframes and record golden hashes
    gold = bytearray()
    gold += struct.pack('>H', nframes)
    actual = 0
    for i in range(nframes):
        in0 = 0xFF ^ (0x08 | (0x10 if i % 6 < 3 else 0) | (0x20 if i % 70 < 12 else 0))
        i_sub, i_ee28, i_eef7, exited = run_one_frame_at_80ca(m, in0)
        r = m.ram
        h_player = fnv32(r[0x1E:0x2B]) ^ fnv32(r[0x7B:0x9F])
        h_shots  = fnv32(r[0x9F:0x1AA])
        h_eshots = fnv32(r[0x1AA:0x2D6])
        h_enem   = fnv32(r[0x2D6:0x4D4])
        h_spr    = fnv32(m.sprbuf)
        sx = (m.scroll[0] << 8) | m.scroll[1]
        sy = (m.scroll[2] << 8) | m.scroll[3]
        px = (r[0x21] << 8) | r[0x22]
        py = (r[0x1E] << 8) | r[0x1F]
        gold += struct.pack('>BBBBBBHHHHIIIIII',
                            in0, i_sub, i_ee28, i_eef7, r[0x1C], 0,
                            sx, sy, px, py,
                            h_player, h_shots, h_eshots, h_enem, h_spr,
                            (r[0x00] << 16) | (r[0x01] << 8) | r[0x02])
        actual += 1
        if exited:
            print(f'exited frame_loop at frame {i} (pc={m.main.pc:04X}, flags={r[0x7B]:02X})')
            break
    # Patch actual frame count
    struct.pack_into('>H', gold, 0, actual)
    open(os.path.join(outdir, 'golden.bin'), 'wb').write(gold)
    print(f'wrote init.bin ({len(init)}B) and golden.bin ({len(gold)}B, {actual} frames); final score={r[0]:02X}{r[1]:02X}{r[2]:02X} scroll=({sx},{sy}) player=({px},{py})')

if __name__ == '__main__':
    main()
