#!/usr/bin/env python3
"""Render arcade-accurate 8-bit signed PCM SFX from Psycho-Nics Oscar's 6502
sound ROM (roms/ed12) by emulating the DECO 222 6502 CPU and YM2203 (OPN 4-op FM
+ 3-channel SSG) sound chip at build time.

Outputs:
  - amiga/build/sfx_data.s  (`section sfx,data_c`: 4B silence + 64B BGM waves + PCM)
  - amiga/build/sfx_data.h  (C lookup table for sound commands 0x04..0x28)

Optional:
  --wav-dir DIR   Write full-rate (20.83 kHz) and Paula-rate 16-bit WAV previews.
  --report        Print per-SFX duration, rate, byte size, and peak stats.

usage: render_sfx.py <ed12_path> <out_s> <out_h> [--wav-dir DIR] [--report]

roms/ed12 and all generated build artifacts stay out of git.
"""
import argparse
import math
import os
import sys
import wave

import numpy as np

# Hardware clocks from MAME src/mame/dataeast/oscar.cpp & roms/ed12 init ($2E prescaler)
YM2203_CLOCK = 1_500_000.0
# $2E sets FM prescaler = 1/3 (FM_RATE = clock / (3 * 24) = 20833.3333 Hz)
# and SSG prescaler = 1/2 (tone_freq = clock / (2 * 8 * TP) = 93750 / TP Hz).
FM_RATE = YM2203_CLOCK / 72.0          # 20833.3333 Hz
SSG_OVS = 9                            # 9 * FM_RATE = 187500.0 Hz = clock / 8 (exact!)
# YM3526 Timer 1: clock=3 MHz, tick=288/3e6=96us, reg $02=$F4 (12 ticks) -> 1.152 ms
# 1.152 ms * FM_RATE = 24.0000 FM samples per IRQ tick EXACTLY.
SAMPLES_PER_IRQ = 24
IRQ_HZ = FM_RATE / SAMPLES_PER_IRQ     # 868.0555556 Hz
PAL_PAULA_CLOCK = 3_546_895.0

# OPN operator register offset -> internal slot (0=S1, 1=S2, 2=S3, 3=S4)
# Registers $30+$ch=S1, $34+$ch=S3, $38+$ch=S2, $3C+$ch=S4
REG_SLOT_MAP = (0, 2, 1, 3)

# OPN detune table: 32 keycodes x 4 magnitudes (exact Yamaha die values)
DT_TABLE = (
    (0, 0, 1, 2), (0, 0, 1, 2), (0, 0, 1, 2), (0, 0, 1, 2),
    (0, 1, 2, 2), (0, 1, 2, 3), (0, 1, 2, 3), (0, 1, 2, 3),
    (0, 1, 2, 4), (0, 1, 3, 4), (0, 1, 3, 4), (0, 1, 3, 5),
    (0, 2, 4, 5), (0, 2, 4, 6), (0, 2, 4, 6), (0, 2, 5, 7),
    (0, 2, 5, 8), (0, 3, 6, 8), (0, 3, 6, 9), (0, 3, 7, 10),
    (0, 4, 8, 11), (0, 4, 8, 12), (0, 4, 9, 13), (0, 5, 10, 14),
    (0, 5, 11, 16), (0, 6, 12, 17), (0, 6, 13, 19), (0, 7, 14, 20),
    (0, 8, 16, 22), (0, 8, 16, 22), (0, 8, 16, 22), (0, 8, 16, 22),
)

# OPN envelope increment table (exact Yamaha 8-step patterns)
EG_INC = (
    (0, 1, 0, 1, 0, 1, 0, 1), (0, 1, 0, 1, 1, 1, 0, 1),
    (0, 1, 1, 1, 0, 1, 1, 1), (0, 1, 1, 1, 1, 1, 1, 1),
    (1, 1, 1, 1, 1, 1, 1, 1), (1, 1, 1, 2, 1, 1, 1, 2),
    (1, 2, 1, 2, 1, 2, 1, 2), (1, 2, 2, 2, 1, 2, 2, 2),
    (2, 2, 2, 2, 2, 2, 2, 2), (2, 2, 2, 4, 2, 2, 2, 4),
    (2, 4, 2, 4, 2, 4, 2, 4), (2, 4, 4, 4, 2, 4, 4, 4),
    (4, 4, 4, 4, 4, 4, 4, 4), (4, 4, 4, 8, 4, 4, 4, 8),
    (4, 8, 4, 8, 4, 8, 4, 8), (4, 8, 8, 8, 4, 8, 8, 8),
    (8, 8, 8, 8, 8, 8, 8, 8), (0, 0, 0, 0, 0, 0, 0, 0),
)

# Rate -> (shift, eg_inc_row)
EG_RATE_TABLE = []
for _r in range(64):
    if _r < 2:
        EG_RATE_TABLE.append((11, 17))
    elif _r < 4:
        EG_RATE_TABLE.append((11, 0))
    elif _r < 48:
        EG_RATE_TABLE.append((11 - ((_r - 4) >> 2), _r & 3))
    elif _r < 60:
        EG_RATE_TABLE.append((0, 4 + ((_r - 48) >> 2) * 4 + (_r & 3)))
    else:
        EG_RATE_TABLE.append((0, 16))
EG_RATE_TABLE = tuple(EG_RATE_TABLE)

# Exact 10-bit log-sin (quarter-wave 256 entries) and 8-bit exp tables
LOGSIN_TABLE = [
    int(round(-math.log2(math.sin((i + 0.5) * (math.pi / 2.0) / 256.0)) * 256.0))
    for i in range(256)
]
EXP_TABLE = [
    int(round((2.0 ** ((255 - i) / 256.0)) * 1024.0)) - 1
    for i in range(256)
]

# SSG 4-bit fixed volume table (YM2149/YM2203 ~1.5 dB per half-step -> 3 dB per step)
SSG_VOL_TABLE = [0.0] + [2.0 ** ((i - 15) * 0.5) for i in range(1, 16)]

# Per-SFX rendering & Paula playback config:
#   cmd: (rate_hz, max_ms, vol, prio, name, alias_of_or_None, pitch_scale)
# Tuned for ~14.5 KB total Chip RAM (2-drive floppy safe with headroom on Stages 5 & 8)
# while preserving authentic YM2203 FM + SSG character across all 32 gameplay SFX.
# Closely related variants reuse a rendered sibling via Paula period pitch scaling.
SFX_CONFIG = {
    0x04: (2100, 380, 60, 7, "Coin Insert",          None, 1.00),
    0x05: (3600, 200, 56, 3, "Player Jump",          None, 1.00),
    0x06: (2400, 180, 52, 2, "Player Land",          None, 1.00),
    0x07: (4000,  55, 26, 0, "Player Mech Step",     None, 1.00),
    0x08: (3000, 110, 30, 0, "Player Wall-Bump",     None, 1.00),
    0x09: (4400, 145, 58, 4, "Player Normal Shot",   None, 1.00),
    0x0A: (3000, 195, 62, 4, "Player Wave Shot",     None, 1.00),
    0x0B: (3200, 210, 64, 5, "Player Super Rifle",   None, 1.00),
    0x0C: (2600, 165, 62, 5, "Grenade Launch",       None, 1.00),
    0x0D: (3200, 165, 62, 5, "Missile Launch",       None, 1.00),
    0x0E: (4400, 105, 62, 6, "Pickup Collect",       None, 1.00),
    0x0F: (3000, 290, 64, 8, "Weapon Power-Up",      None, 1.00),
    0x10: (5000,  96, 58, 4, "Armor Deflect Clank",  None, 1.00),
    0x11: (2800, 210, 62, 7, "Helper Destroyed",     0x21, 0.85),
    0x12: (2300, 460, 64, 9, "Player Death",         None, 1.00),
    0x13: (3600, 300, 64, 9, "1-UP Extra Life",      None, 1.00),
    0x14: (3400, 125, 58, 4, "Enemy Hit",            None, 1.00),
    0x15: (2600, 175, 58, 4, "Shot Wall Impact",     None, 1.00),
    0x16: (3600, 100, 46, 2, "Enemy Bullet",         None, 1.00),
    0x17: (3200, 145, 48, 2, "Enemy Laser Zap",      None, 1.00),
    0x18: (2400, 180, 54, 3, "Enemy Heavy Cannon",   0x06, 0.90),
    0x19: (3400, 125, 42, 2, "(unused 0x19)",        0x14, 0.92),
    0x1A: (2600, 200, 42, 2, "(unused 0x1A)",        0x1B, 0.90),
    0x1B: (2600, 200, 52, 3, "Enemy Homing Plasma",  None, 1.00),
    0x1C: (2400, 155, 62, 5, "Enemy Bomb Explosion", None, 1.00),
    0x1D: (3600, 195, 64, 7, "Special Medal Pickup", None, 1.00),
    0x1E: (3400, 125, 42, 2, "(unused 0x1E)",        0x14, 0.85),
    0x1F: (2600, 175, 46, 2, "(unused 0x1F)",        0x15, 1.08),
    0x20: (2300, 460, 64, 7, "Enemy Death Medium",   0x12, 1.22),
    0x21: (2600, 210, 64, 6, "Enemy Death Small",    None, 1.00),
    0x22: (2300, 460, 64, 9, "Large/Boss Explosion", 0x12, 0.82),
    0x23: (2400, 180, 46, 2, "(unused 0x23)",        0x06, 0.85),
    0x24: (4200,  68, 52, 4, "Bonus Tally Tick",     None, 1.00),
    0x25: (2600, 200, 52, 3, "Enemy Beam Drone",     0x1B, 1.28),
    0x26: (3600, 200, 62, 6, "Helper PCU Dock",      0x05, 0.86),
    0x27: (2000, 170, 60, 4, "Bouncing Boulder",     None, 1.00),
    0x28: (2600, 310, 64, 8, "Mega-Bomb Surge",      None, 1.00),
}


def decode_deco222(b):
    return (b & 0x9F) | ((b & 0x40) >> 1) | ((b & 0x20) << 1)


class Deco6502:
    """Minimal cycle-free DECO 222 6502 runner for roms/ed12 sound driver."""

    def __init__(self, rom):
        self.rom = rom
        self.dec_rom = bytes(decode_deco222(b) for b in rom)
        self.ram = bytearray(0x800)
        self.a = self.x = self.y = 0
        self.sp = 0xFF
        self.p = 0x24
        self.pc = self.rd16(0xFFFC)
        self.latch = 0
        self.ym_addr = 0
        self.ym_events = []

    def rd(self, addr):
        addr &= 0xFFFF
        if addr < 0x800:
            return self.ram[addr]
        if addr == 0x6000:
            return self.latch
        if addr >= 0x8000:
            return self.rom[addr - 0x8000]
        return 0

    def wr(self, addr, val):
        addr &= 0xFFFF
        val &= 0xFF
        if addr < 0x800:
            self.ram[addr] = val
        elif addr == 0x2000:
            self.ym_addr = val
        elif addr == 0x2001:
            self.ym_events.append((self.ym_addr, val))

    def rd16(self, addr):
        return self.rd(addr) | (self.rd(addr + 1) << 8)

    def nz(self, v):
        v &= 0xFF
        self.p = (self.p & ~0x82) | (0x80 if v & 0x80 else 0) | (0x02 if v == 0 else 0)
        return v

    def push(self, v):
        self.ram[0x100 + self.sp] = v & 0xFF
        self.sp = (self.sp - 1) & 0xFF

    def pop(self):
        self.sp = (self.sp + 1) & 0xFF
        return self.ram[0x100 + self.sp]

    def adc(self, v):
        c = self.p & 1
        r = self.a + v + c
        self.p = (
            (self.p & ~0x41)
            | (0x01 if r > 0xFF else 0)
            | (0x40 if (~(self.a ^ v) & (self.a ^ r) & 0x80) else 0)
        )
        self.a = self.nz(r)

    def cmp(self, reg, v):
        r = reg - v
        self.p = (
            (self.p & ~0x83)
            | (0x01 if r >= 0 else 0)
            | (0x80 if r & 0x80 else 0)
            | (0x02 if (r & 0xFF) == 0 else 0)
        )

    def irq(self):
        if self.p & 0x04:
            return
        self.push(self.pc >> 8)
        self.push(self.pc & 0xFF)
        self.push(self.p & ~0x10)
        self.p |= 0x04
        self.pc = self.rd16(0xFFFE)
        self.run_until_idle()

    def nmi(self, cmd):
        self.latch = cmd & 0xFF
        self.push(self.pc >> 8)
        self.push(self.pc & 0xFF)
        self.push(self.p & ~0x10)
        self.p |= 0x04
        self.pc = self.rd16(0xFFFA)
        self.run_until_idle()

    def active_channels(self):
        return any(self.ram[0x203 + i] != 0 for i in range(15))

    def run_until_idle(self, limit=30000):
        rom = self.rom
        drom = self.dec_rom
        ram = self.ram
        for _ in range(limit):
            if self.pc == 0x8072:
                return
            off_pc = self.pc - 0x8000
            op = drom[off_pc]
            self.pc += 1
            if op == 0xEA:
                pass
            elif op == 0x78:
                self.p |= 0x04
            elif op == 0x58:
                self.p &= ~0x04
            elif op == 0xD8:
                self.p &= ~0x08
            elif op == 0x18:
                self.p &= ~0x01
            elif op == 0x38:
                self.p |= 0x01
            elif op == 0xB8:
                self.p &= ~0x40
            elif op == 0x48:
                self.push(self.a)
            elif op == 0x68:
                self.a = self.nz(self.pop())
            elif op == 0x08:
                self.push(self.p | 0x30)
            elif op == 0x28:
                self.p = (self.pop() | 0x20) & ~0x10
            elif op == 0xAA:
                self.x = self.nz(self.a)
            elif op == 0xA8:
                self.y = self.nz(self.a)
            elif op == 0x8A:
                self.a = self.nz(self.x)
            elif op == 0x98:
                self.a = self.nz(self.y)
            elif op == 0x9A:
                self.sp = self.x
            elif op == 0xBA:
                self.x = self.nz(self.sp)
            elif op == 0xE8:
                self.x = self.nz(self.x + 1)
            elif op == 0xCA:
                self.x = self.nz(self.x - 1)
            elif op == 0xC8:
                self.y = self.nz(self.y + 1)
            elif op == 0x88:
                self.y = self.nz(self.y - 1)
            elif op == 0x4C:
                p = self.pc - 0x8000
                self.pc = rom[p] | (rom[p + 1] << 8)
            elif op == 0x6C:
                p = self.pc - 0x8000
                a = rom[p] | (rom[p + 1] << 8)
                self.pc = self.rd(a) | (self.rd((a & 0xFF00) | ((a + 1) & 0xFF)) << 8)
            elif op == 0x20:
                p = self.pc - 0x8000
                a = rom[p] | (rom[p + 1] << 8)
                ret = self.pc + 1
                self.push(ret >> 8)
                self.push(ret & 0xFF)
                self.pc = a
            elif op == 0x60:
                lo = self.pop()
                hi = self.pop()
                self.pc = ((lo | (hi << 8)) + 1) & 0xFFFF
            elif op == 0x40:
                self.p = (self.pop() | 0x20) & ~0x10
                lo = self.pop()
                hi = self.pop()
                self.pc = lo | (hi << 8)
            elif op in (0x10, 0x30, 0x50, 0x70, 0x90, 0xB0, 0xD0, 0xF0):
                d = rom[self.pc - 0x8000]
                self.pc += 1
                take = (
                    (not (self.p & 0x80)) if op == 0x10 else
                    bool(self.p & 0x80) if op == 0x30 else
                    (not (self.p & 0x40)) if op == 0x50 else
                    bool(self.p & 0x40) if op == 0x70 else
                    (not (self.p & 0x01)) if op == 0x90 else
                    bool(self.p & 0x01) if op == 0xB0 else
                    (not (self.p & 0x02)) if op == 0xD0 else
                    bool(self.p & 0x02)
                )
                if take:
                    self.pc += d - 256 if d >= 128 else d
            elif op == 0xA9:
                self.a = self.nz(rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xA5:
                self.a = self.nz(ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xB5:
                self.a = self.nz(ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0xAD:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0xBD:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0xB9:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0xA1:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.a = self.nz(self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0xB1:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.a = self.nz(self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0xA2:
                self.x = self.nz(rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xA6:
                self.x = self.nz(ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xB6:
                self.x = self.nz(ram[(rom[self.pc - 0x8000] + self.y) & 0xFF]); self.pc += 1
            elif op == 0xAE:
                p = self.pc - 0x8000; self.pc += 2
                self.x = self.nz(self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0xBE:
                p = self.pc - 0x8000; self.pc += 2
                self.x = self.nz(self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0xA0:
                self.y = self.nz(rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xA4:
                self.y = self.nz(ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xB4:
                self.y = self.nz(ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0xAC:
                p = self.pc - 0x8000; self.pc += 2
                self.y = self.nz(self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0xBC:
                p = self.pc - 0x8000; self.pc += 2
                self.y = self.nz(self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0x85:
                ram[rom[self.pc - 0x8000]] = self.a; self.pc += 1
            elif op == 0x95:
                ram[(rom[self.pc - 0x8000] + self.x) & 0xFF] = self.a; self.pc += 1
            elif op == 0x8D:
                p = self.pc - 0x8000; self.pc += 2
                self.wr(rom[p] | (rom[p + 1] << 8), self.a)
            elif op == 0x9D:
                p = self.pc - 0x8000; self.pc += 2
                self.wr((rom[p] | (rom[p + 1] << 8)) + self.x, self.a)
            elif op == 0x99:
                p = self.pc - 0x8000; self.pc += 2
                self.wr((rom[p] | (rom[p + 1] << 8)) + self.y, self.a)
            elif op == 0x81:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.wr(ram[z] | (ram[(z + 1) & 0xFF] << 8), self.a)
            elif op == 0x91:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.wr((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y, self.a)
            elif op == 0x86:
                ram[rom[self.pc - 0x8000]] = self.x; self.pc += 1
            elif op == 0x96:
                ram[(rom[self.pc - 0x8000] + self.y) & 0xFF] = self.x; self.pc += 1
            elif op == 0x8E:
                p = self.pc - 0x8000; self.pc += 2
                self.wr(rom[p] | (rom[p + 1] << 8), self.x)
            elif op == 0x84:
                ram[rom[self.pc - 0x8000]] = self.y; self.pc += 1
            elif op == 0x94:
                ram[(rom[self.pc - 0x8000] + self.x) & 0xFF] = self.y; self.pc += 1
            elif op == 0x8C:
                p = self.pc - 0x8000; self.pc += 2
                self.wr(rom[p] | (rom[p + 1] << 8), self.y)
            elif op == 0x69:
                self.adc(rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0x65:
                self.adc(ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0x75:
                self.adc(ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0x6D:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0x7D:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0x79:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0x61:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.adc(self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0x71:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.adc(self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0xE9:
                self.adc(rom[self.pc - 0x8000] ^ 0xFF); self.pc += 1
            elif op == 0xE5:
                self.adc(ram[rom[self.pc - 0x8000]] ^ 0xFF); self.pc += 1
            elif op == 0xF5:
                self.adc(ram[(rom[self.pc - 0x8000] + self.x) & 0xFF] ^ 0xFF); self.pc += 1
            elif op == 0xED:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd(rom[p] | (rom[p + 1] << 8)) ^ 0xFF)
            elif op == 0xFD:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd((rom[p] | (rom[p + 1] << 8)) + self.x) ^ 0xFF)
            elif op == 0xF9:
                p = self.pc - 0x8000; self.pc += 2
                self.adc(self.rd((rom[p] | (rom[p + 1] << 8)) + self.y) ^ 0xFF)
            elif op == 0xE1:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.adc(self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)) ^ 0xFF)
            elif op == 0xF1:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.adc(self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y) ^ 0xFF)
            elif op == 0x29:
                self.a = self.nz(self.a & rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0x25:
                self.a = self.nz(self.a & ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0x35:
                self.a = self.nz(self.a & ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0x2D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a & self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0x3D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a & self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0x39:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a & self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0x21:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.a = self.nz(self.a & self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0x31:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.a = self.nz(self.a & self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0x09:
                self.a = self.nz(self.a | rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0x05:
                self.a = self.nz(self.a | ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0x15:
                self.a = self.nz(self.a | ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0x0D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a | self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0x1D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a | self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0x19:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a | self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0x01:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.a = self.nz(self.a | self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0x11:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.a = self.nz(self.a | self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0x49:
                self.a = self.nz(self.a ^ rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0x45:
                self.a = self.nz(self.a ^ ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0x55:
                self.a = self.nz(self.a ^ ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0x4D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a ^ self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0x5D:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a ^ self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0x59:
                p = self.pc - 0x8000; self.pc += 2
                self.a = self.nz(self.a ^ self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0x41:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.a = self.nz(self.a ^ self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0x51:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.a = self.nz(self.a ^ self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0x24:
                v = ram[rom[self.pc - 0x8000]]; self.pc += 1
                self.p = (self.p & ~0xC2) | (v & 0xC0) | (0x02 if (self.a & v) == 0 else 0)
            elif op == 0x2C:
                p = self.pc - 0x8000; self.pc += 2
                v = self.rd(rom[p] | (rom[p + 1] << 8))
                self.p = (self.p & ~0xC2) | (v & 0xC0) | (0x02 if (self.a & v) == 0 else 0)
            elif op == 0xC9:
                self.cmp(self.a, rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xC5:
                self.cmp(self.a, ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xD5:
                self.cmp(self.a, ram[(rom[self.pc - 0x8000] + self.x) & 0xFF]); self.pc += 1
            elif op == 0xCD:
                p = self.pc - 0x8000; self.pc += 2
                self.cmp(self.a, self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0xDD:
                p = self.pc - 0x8000; self.pc += 2
                self.cmp(self.a, self.rd((rom[p] | (rom[p + 1] << 8)) + self.x))
            elif op == 0xD9:
                p = self.pc - 0x8000; self.pc += 2
                self.cmp(self.a, self.rd((rom[p] | (rom[p + 1] << 8)) + self.y))
            elif op == 0xC1:
                z = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                self.cmp(self.a, self.rd(ram[z] | (ram[(z + 1) & 0xFF] << 8)))
            elif op == 0xD1:
                z = rom[self.pc - 0x8000]; self.pc += 1
                self.cmp(self.a, self.rd((ram[z] | (ram[(z + 1) & 0xFF] << 8)) + self.y))
            elif op == 0xE0:
                self.cmp(self.x, rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xE4:
                self.cmp(self.x, ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xEC:
                p = self.pc - 0x8000; self.pc += 2
                self.cmp(self.x, self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op == 0xC0:
                self.cmp(self.y, rom[self.pc - 0x8000]); self.pc += 1
            elif op == 0xC4:
                self.cmp(self.y, ram[rom[self.pc - 0x8000]]); self.pc += 1
            elif op == 0xCC:
                p = self.pc - 0x8000; self.pc += 2
                self.cmp(self.y, self.rd(rom[p] | (rom[p + 1] << 8)))
            elif op in (0x0A, 0x06, 0x16, 0x0E, 0x1E):
                if op == 0x0A:
                    v = self.a; self.p = (self.p & ~1) | (v >> 7); self.a = self.nz(v << 1)
                else:
                    if op == 0x06: a = rom[self.pc - 0x8000]; self.pc += 1
                    elif op == 0x16: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                    elif op == 0x0E: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                    else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                    v = self.rd(a); self.p = (self.p & ~1) | (v >> 7); self.wr(a, self.nz(v << 1))
            elif op in (0x4A, 0x46, 0x56, 0x4E, 0x5E):
                if op == 0x4A:
                    v = self.a; self.p = (self.p & ~1) | (v & 1); self.a = self.nz(v >> 1)
                else:
                    if op == 0x46: a = rom[self.pc - 0x8000]; self.pc += 1
                    elif op == 0x56: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                    elif op == 0x4E: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                    else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                    v = self.rd(a); self.p = (self.p & ~1) | (v & 1); self.wr(a, self.nz(v >> 1))
            elif op in (0x2A, 0x26, 0x36, 0x2E, 0x3E):
                c = self.p & 1
                if op == 0x2A:
                    v = self.a; self.p = (self.p & ~1) | (v >> 7); self.a = self.nz((v << 1) | c)
                else:
                    if op == 0x26: a = rom[self.pc - 0x8000]; self.pc += 1
                    elif op == 0x36: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                    elif op == 0x2E: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                    else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                    v = self.rd(a); self.p = (self.p & ~1) | (v >> 7); self.wr(a, self.nz((v << 1) | c))
            elif op in (0x6A, 0x66, 0x76, 0x6E, 0x7E):
                c = self.p & 1
                if op == 0x6A:
                    v = self.a; self.p = (self.p & ~1) | (v & 1); self.a = self.nz((v >> 1) | (c << 7))
                else:
                    if op == 0x66: a = rom[self.pc - 0x8000]; self.pc += 1
                    elif op == 0x76: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                    elif op == 0x6E: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                    else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                    v = self.rd(a); self.p = (self.p & ~1) | (v & 1); self.wr(a, self.nz((v >> 1) | (c << 7)))
            elif op in (0xE6, 0xF6, 0xEE, 0xFE):
                if op == 0xE6: a = rom[self.pc - 0x8000]; self.pc += 1
                elif op == 0xF6: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                elif op == 0xEE: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                self.wr(a, self.nz(self.rd(a) + 1))
            elif op in (0xC6, 0xD6, 0xCE, 0xDE):
                if op == 0xC6: a = rom[self.pc - 0x8000]; self.pc += 1
                elif op == 0xD6: a = (rom[self.pc - 0x8000] + self.x) & 0xFF; self.pc += 1
                elif op == 0xCE: p = self.pc - 0x8000; self.pc += 2; a = rom[p] | (rom[p + 1] << 8)
                else: p = self.pc - 0x8000; self.pc += 2; a = (rom[p] | (rom[p + 1] << 8)) + self.x
                self.wr(a, self.nz(self.rd(a) - 1))
            else:
                raise RuntimeError(f"Unimplemented 6502 opcode 0x{op:02X} at PC=0x{self.pc - 1:04X}")
        raise RuntimeError(f"6502 loop limit reached at PC=0x{self.pc:04X}")


class OPNSlot:
    """One YM2203 4-op FM operator (phase, ADSR + SSG-EG envelope)."""
    __slots__ = (
        "dt", "mul", "tl", "ks", "ar", "dr", "sr", "sl", "rr", "ssg_eg",
        "phase", "state", "env", "ssg_inv", "key_on", "out",
    )
    # Envelope states
    OFF = 0
    ATTACK = 1
    DECAY = 2
    SUSTAIN = 3
    RELEASE = 4

    def __init__(self):
        self.dt = 0
        self.mul = 1
        self.tl = 127
        self.ks = 0
        self.ar = 0
        self.dr = 0
        self.sr = 0
        self.sl = 0
        self.rr = 15
        self.ssg_eg = 0
        self.phase = 0
        self.state = self.OFF
        self.env = 0x3FF
        self.ssg_inv = False
        self.key_on = False
        self.out = 0

    def eff_rate(self, base, keycode):
        if base == 0:
            return 0
        r = base * 2 + (keycode >> (3 - self.ks))
        return 63 if r > 63 else r

    def set_key(self, on, keycode):
        if on and not self.key_on:
            self.key_on = True
            self.phase = 0
            self.ssg_inv = bool(self.ssg_eg & 0x04) if (self.ssg_eg & 0x08) else False
            ar_eff = self.eff_rate(self.ar, keycode)
            if ar_eff >= 62:
                self.env = 0
                self.state = self.DECAY
            else:
                self.state = self.ATTACK
        elif not on and self.key_on:
            self.key_on = False
            if self.state != self.OFF:
                if (self.ssg_eg & 0x08) and self.ssg_inv:
                    self.env = (0x200 - self.env) & 0x3FF
                self.ssg_inv = False
                self.state = self.RELEASE

    def clock_eg(self, eg_cnt, keycode):
        st = self.state
        if st == self.OFF:
            self.env = 0x3FF
            return
        ssg_on = bool(self.ssg_eg & 0x08)
        if st == self.ATTACK:
            rate = self.eff_rate(self.ar, keycode)
            if rate == 0:
                return
            shift, row = EG_RATE_TABLE[rate]
            if (eg_cnt & ((1 << shift) - 1)) == 0:
                inc = EG_INC[row][(eg_cnt >> shift) & 7]
                if inc:
                    self.env += ((-self.env - 1) * inc) >> 4
                    if self.env <= 0:
                        self.env = 0
                        self.state = self.DECAY
            return

        # Decay / Sustain / Release
        if st == self.DECAY:
            sl_val = 0x3E0 if self.sl == 15 else (self.sl << 5)
            if self.env >= sl_val:
                self.state = self.SUSTAIN
                st = self.SUSTAIN
        if st == self.DECAY:
            rate = self.eff_rate(self.dr, keycode)
        elif st == self.SUSTAIN:
            rate = self.eff_rate(self.sr, keycode)
        else:
            rate = self.eff_rate(self.rr * 2 + 1, keycode)

        if rate > 0:
            shift, row = EG_RATE_TABLE[rate]
            if (eg_cnt & ((1 << shift) - 1)) == 0:
                inc = EG_INC[row][(eg_cnt >> shift) & 7]
                if ssg_on and st != self.RELEASE:
                    if self.env < 0x200:
                        self.env += inc * 4
                else:
                    self.env += inc

        if ssg_on and st != self.RELEASE:
            if self.env >= 0x200:
                hold = bool(self.ssg_eg & 0x01)
                alt = bool(self.ssg_eg & 0x02)
                att = bool(self.ssg_eg & 0x04)
                if alt and (not hold or (self.ssg_inv == att)):
                    self.ssg_inv = not self.ssg_inv
                if not hold:
                    if not alt and not att:
                        self.ssg_inv = False
                    self.env = 0
                    self.state = self.ATTACK if self.eff_rate(self.ar, keycode) < 62 else self.DECAY
                    if self.state == self.DECAY:
                        self.env = 0
                else:
                    self.env = 0x200
        elif self.env >= 0x3FF:
            self.env = 0x3FF
            if st == self.RELEASE:
                self.state = self.OFF

    def env_atten(self):
        if (self.ssg_eg & 0x08) and self.state != self.RELEASE and self.state != self.OFF:
            e = (0x200 - self.env) if self.ssg_inv else self.env
            if e < 0:
                e = 0
            elif e > 0x3FF:
                e = 0x3FF
            return e + (self.tl << 3)
        return self.env + (self.tl << 3)

    def step_phase(self, fnum, block, keycode):
        base = (fnum << block) >> 1
        mag = self.dt & 3
        if mag:
            d = DT_TABLE[keycode][mag]
            if self.dt & 4:
                base = (base - d) & 0x1FFFF
            else:
                base = (base + d) & 0x1FFFF
        inc = (base >> 1) if self.mul == 0 else (base * self.mul)
        self.phase = (self.phase + inc) & 0xFFFFF

    def compute(self, mod_phase):
        env_a = self.env_atten()
        if env_a >= 0x3FF:
            self.out = 0
            return 0
        ph = ((self.phase >> 10) + mod_phase) & 0x3FF
        idx = ph & 0xFF
        if ph & 0x100:
            idx = 255 - idx
        atten = (env_a << 2) + LOGSIN_TABLE[idx]
        shift = atten >> 8
        if shift >= 13:
            self.out = 0
            return 0
        mag = ((EXP_TABLE[atten & 0xFF] + 1) << 2) >> shift
        val = -mag if (ph & 0x200) else mag
        self.out = val
        return val


class YM2203:
    """YM2203 (OPN 3x4-op FM + 3-ch SSG) emulator clocked at 1.5 MHz ($2E prescaler)."""

    def __init__(self):
        self.slots = [[OPNSlot() for _ in range(4)] for _ in range(3)]
        self.alg = [0, 0, 0]
        self.fb = [0, 0, 0]
        self.fb_buf = [[0, 0], [0, 0], [0, 0]]
        self.fnum = [0, 0, 0]
        self.block = [0, 0, 0]
        self.fnum_latch = [0, 0, 0]
        self.block_latch = [0, 0, 0]
        # CH3 special-mode per-slot freq: [S1, S2, S3] (regs $A8/$AC=S1, $AA/$AE=S2, $A9/$AD=S3)
        self.ch3_special = False
        self.ch3_fnum = [0, 0, 0]
        self.ch3_block = [0, 0, 0]
        self.ch3_fnum_latch = [0, 0, 0]
        self.ch3_block_latch = [0, 0, 0]
        self.eg_div = 0
        self.eg_cnt = 0

        # SSG state (clocked at 187.5 kHz = 9 * FM_RATE)
        self.ssg_regs = [0] * 16
        self.ssg_regs[7] = 0xFF
        self.ssg_cnt = [0, 0, 0]
        self.ssg_out = [0, 0, 0]
        self.noise_cnt = 0
        self.noise_lfsr = 1

    @staticmethod
    def keycode_of(fnum, block):
        b10 = (fnum >> 10) & 1
        b9 = (fnum >> 9) & 1
        b8 = (fnum >> 8) & 1
        b7 = (fnum >> 7) & 1
        f_bit = (b10 & (b9 | b8 | b7)) | ((1 - b10) & (b9 & b8 & b7))
        return (block << 2) | (b10 << 1) | f_bit

    def slot_freq(self, ch, slot_i):
        if ch == 2 and self.ch3_special and slot_i < 3:
            return self.ch3_fnum[slot_i], self.ch3_block[slot_i]
        return self.fnum[ch], self.block[ch]

    def write(self, reg, val):
        reg &= 0xFF
        val &= 0xFF
        if reg < 0x10:
            self.ssg_regs[reg] = val
            return
        if reg == 0x27:
            self.ch3_special = (val & 0xC0) == 0x40
            return
        if reg == 0x28:
            ch = val & 3
            if ch < 3:
                for si in range(4):
                    fn, blk = self.slot_freq(ch, si)
                    kc = self.keycode_of(fn, blk)
                    self.slots[ch][si].set_key(bool(val & (0x10 << si)), kc)
            return
        if 0x30 <= reg <= 0x9E:
            ch = reg & 3
            if ch >= 3:
                return
            si = REG_SLOT_MAP[(reg >> 2) & 3]
            op = self.slots[ch][si]
            grp = reg & 0xF0
            if grp == 0x30:
                op.mul = val & 0x0F
                op.dt = (val >> 4) & 0x07
            elif grp == 0x40:
                op.tl = val & 0x7F
            elif grp == 0x50:
                op.ar = val & 0x1F
                op.ks = (val >> 6) & 0x03
            elif grp == 0x60:
                op.dr = val & 0x1F
            elif grp == 0x70:
                op.sr = val & 0x1F
            elif grp == 0x80:
                op.rr = val & 0x0F
                op.sl = (val >> 4) & 0x0F
            elif grp == 0x90:
                op.ssg_eg = val & 0x0F
            return
        if 0xA4 <= reg <= 0xA6:
            ch = reg - 0xA4
            self.fnum_latch[ch] = (val & 0x07) << 8
            self.block_latch[ch] = (val >> 3) & 0x07
            return
        if 0xA0 <= reg <= 0xA2:
            ch = reg - 0xA0
            self.fnum[ch] = self.fnum_latch[ch] | val
            self.block[ch] = self.block_latch[ch]
            return
        if 0xAC <= reg <= 0xAE:
            si = REG_SLOT_MAP[reg - 0xAC]
            self.ch3_fnum_latch[si] = (val & 0x07) << 8
            self.ch3_block_latch[si] = (val >> 3) & 0x07
            return
        if 0xA8 <= reg <= 0xAA:
            si = REG_SLOT_MAP[reg - 0xA8]
            self.ch3_fnum[si] = self.ch3_fnum_latch[si] | val
            self.ch3_block[si] = self.ch3_block_latch[si]
            return
        if 0xB0 <= reg <= 0xB2:
            ch = reg - 0xB0
            self.alg[ch] = val & 0x07
            self.fb[ch] = (val >> 3) & 0x07

    def render_tick(self, n_samples=SAMPLES_PER_IRQ):
        """Render exactly one 6502 IRQ tick (24 FM samples + 216 SSG oversamples)."""
        out = np.empty(n_samples, dtype=np.float64)
        ssg_regs = self.ssg_regs
        mixer = ssg_regs[7]
        tps = [max(1, ssg_regs[c * 2] | ((ssg_regs[c * 2 + 1] & 0x0F) << 8)) for c in range(3)]
        vols = [SSG_VOL_TABLE[ssg_regs[8 + c] & 0x0F] for c in range(3)]
        np_val = max(1, ssg_regs[6] & 0x1F)
        tone_dis = [(mixer >> c) & 1 for c in range(3)]
        nz_dis = [(mixer >> (c + 3)) & 1 for c in range(3)]
        # On real YM2203 PCBs, 1 full-volume SSG square blends around 0.42 of 1 full FM sine
        ssg_active = any(v > 0.0 and (not tone_dis[c] or not nz_dis[c]) for c, v in enumerate(vols))
        ssg_gain = 3200.0

        for i in range(n_samples):
            # Clock Envelope Generator every 3 FM samples (6944.44 Hz)
            self.eg_div += 1
            if self.eg_div >= 3:
                self.eg_div = 0
                self.eg_cnt += 1
                ec = self.eg_cnt
                for ch in range(3):
                    ops = self.slots[ch]
                    for si in range(4):
                        fn, blk = self.slot_freq(ch, si)
                        ops[si].clock_eg(ec, self.keycode_of(fn, blk))

            # Sum 3 OPN 4-op FM channels
            fm_sum = 0
            for ch in range(3):
                ops = self.slots[ch]
                for si in range(4):
                    fn, blk = self.slot_freq(ch, si)
                    ops[si].step_phase(fn, blk, self.keycode_of(fn, blk))

                fb = self.fb[ch]
                fbb = self.fb_buf[ch]
                fb_mod = ((fbb[0] + fbb[1]) >> (10 - fb)) if fb > 0 else 0
                s0 = ops[0].compute(fb_mod)
                fbb[1] = fbb[0]
                fbb[0] = s0

                alg = self.alg[ch]
                if alg == 0:
                    s1 = ops[1].compute(s0 >> 1)
                    s2 = ops[2].compute(s1 >> 1)
                    fm_sum += ops[3].compute(s2 >> 1)
                elif alg == 1:
                    s1 = ops[1].compute(0)
                    s2 = ops[2].compute((s0 + s1) >> 1)
                    fm_sum += ops[3].compute(s2 >> 1)
                elif alg == 2:
                    s1 = ops[1].compute(0)
                    s2 = ops[2].compute(s1 >> 1)
                    fm_sum += ops[3].compute((s0 + s2) >> 1)
                elif alg == 3:
                    s1 = ops[1].compute(s0 >> 1)
                    s2 = ops[2].compute(0)
                    fm_sum += ops[3].compute((s1 + s2) >> 1)
                elif alg == 4:
                    s1 = ops[1].compute(s0 >> 1)
                    s2 = ops[2].compute(0)
                    fm_sum += s1 + ops[3].compute(s2 >> 1)
                elif alg == 5:
                    m = s0 >> 1
                    fm_sum += ops[1].compute(m) + ops[2].compute(m) + ops[3].compute(m)
                elif alg == 6:
                    s1 = ops[1].compute(s0 >> 1)
                    fm_sum += s1 + ops[2].compute(0) + ops[3].compute(0)
                else:
                    fm_sum += s0 + ops[1].compute(0) + ops[2].compute(0) + ops[3].compute(0)

            # Render 9 SSG oversamples (187.5 kHz) and box-average into this FM sample
            ssg_acc = 0.0
            if ssg_active:
                for _ in range(SSG_OVS):
                    self.noise_cnt += 1
                    if self.noise_cnt >= np_val * 2:
                        self.noise_cnt = 0
                        bit = (self.noise_lfsr ^ (self.noise_lfsr >> 3)) & 1
                        self.noise_lfsr = (self.noise_lfsr >> 1) | (bit << 16)
                    nz_b = self.noise_lfsr & 1
                    sub = 0.0
                    for c in range(3):
                        self.ssg_cnt[c] += 1
                        if self.ssg_cnt[c] >= tps[c]:
                            self.ssg_cnt[c] = 0
                            self.ssg_out[c] ^= 1
                        if not tone_dis[c] or not nz_dis[c]:
                            g = (self.ssg_out[c] | tone_dis[c]) & (nz_b | nz_dis[c])
                            # Bipolar centered around 0 so DC never steals headroom
                            sub += vols[c] if g else -vols[c]
                    ssg_acc += sub
                ssg_acc = (ssg_acc / SSG_OVS) * (ssg_gain * 0.5)
            else:
                # Keep LFSR/counters advancing cleanly for exact phase consistency
                self.noise_cnt += SSG_OVS
                for c in range(3):
                    self.ssg_cnt[c] = (self.ssg_cnt[c] + SSG_OVS) % tps[c]

            out[i] = fm_sum + ssg_acc
        return out


def render_cmd_full(rom, cmd, max_ticks=3200, tail_ticks=120):
    """Run roms/ed12 sound driver for one SFX command and return float64 PCM @ FM_RATE."""
    cpu = Deco6502(rom)
    ym = YM2203()
    cpu.run_until_idle()
    for reg, val in cpu.ym_events:
        ym.write(reg, val)
    cpu.ym_events.clear()

    cpu.nmi(cmd)
    for reg, val in cpu.ym_events:
        ym.write(reg, val)
    cpu.ym_events.clear()

    chunks = []
    idle_ticks = 0
    for t in range(max_ticks):
        cpu.irq()
        for reg, val in cpu.ym_events:
            ym.write(reg, val)
        cpu.ym_events.clear()

        chunk = ym.render_tick()
        chunks.append(chunk)

        if t > 5 and not cpu.active_channels():
            idle_ticks += 1
            if idle_ticks >= tail_ticks and np.max(np.abs(chunk)) < 25.0:
                break
        else:
            idle_ticks = 0

    return np.concatenate(chunks)


def resample_windowed_sinc(sig, src_rate, dst_rate):
    """Anti-aliased windowed-sinc FIR low-pass + linear interpolation resampling."""
    if len(sig) == 0:
        return np.zeros(0, dtype=np.float64)
    ratio = dst_rate / src_rate
    if ratio < 1.0:
        # Low-pass at 0.44 * dst_rate with a 63-tap Blackman-windowed sinc
        fc = 0.44 * ratio
        taps = 63
        half = taps // 2
        n = np.arange(taps, dtype=np.float64) - half
        h = np.sinc(2.0 * fc * n) * np.blackman(taps)
        h /= np.sum(h)
        sig = np.convolve(sig, h, mode="same")
    out_len = max(1, int(round(len(sig) * ratio)))
    pos = np.arange(out_len, dtype=np.float64) / ratio
    idx = np.clip(pos.astype(np.int64), 0, len(sig) - 1)
    idx1 = np.minimum(idx + 1, len(sig) - 1)
    frac = pos - idx
    return sig[idx] * (1.0 - frac) + sig[idx1] * frac


def trim_cap_normalize(sig, src_rate, dst_rate, max_ms):
    """Trim leading/trailing silence, cap max length with smooth fade-out, resample, quantize int8."""
    if len(sig) == 0:
        return np.zeros(2, dtype=np.int8)

    # Remove DC offset (small SSG residue) before peak detection
    sig = sig - np.mean(sig)
    peak = float(np.max(np.abs(sig)))
    if peak < 1e-6:
        return np.zeros(2, dtype=np.int8)

    # Trim leading/trailing near-silence (below -40 dB of peak)
    lead_thr = peak * 0.01
    trail_thr = peak * 0.018
    nz_lead = np.flatnonzero(np.abs(sig) > lead_thr)
    nz_trail = np.flatnonzero(np.abs(sig) > trail_thr)
    if len(nz_lead) == 0:
        return np.zeros(2, dtype=np.int8)
    start = max(0, int(nz_lead[0]) - 8)
    end = min(len(sig), int(nz_trail[-1]) + int(src_rate * 0.006))
    sig = sig[start:end].copy()

    # Cap duration cleanly with a cosine fade-out so explosions end musically
    max_src = int(round(src_rate * (max_ms / 1000.0)))
    truncated = len(sig) > max_src
    if truncated:
        sig = sig[:max_src].copy()
        fade_len = min(len(sig) // 3, int(round(src_rate * 0.045)))
    else:
        fade_len = min(len(sig) // 6, int(round(src_rate * 0.006)))
    if fade_len > 1:
        fade = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fade_len)))
        sig[-fade_len:] *= fade

    # Resample to target Paula rate
    pcm_f = resample_windowed_sinc(sig, src_rate, dst_rate)

    # Guarantee at least ~44 ms (so Paula's 1-frame ch_arm_silence never loops short clicks)
    min_samples = max(64, int(math.ceil(dst_rate * 0.044)))
    if len(pcm_f) < min_samples:
        pcm_f = np.pad(pcm_f, (0, min_samples - len(pcm_f)))

    # Loudness-consistent normalization for 8-bit Paula: lift high-crest FM spikes
    # gently (max 2.0x gain over peak norm, soft-saturating only overs) so shots,
    # power-ups, and explosions match perceived punch without harsh clipping.
    peak_r = float(np.max(np.abs(pcm_f)))
    if peak_r > 1e-6:
        pcm_u = pcm_f / peak_r
        rms = float(np.sqrt(np.mean(pcm_u * pcm_u)))
        target_rms = 0.36  # ~ -8.9 dBFS
        gain = min(2.2, max(1.0, target_rms / max(rms, 1e-6)))
        if gain > 1.01:
            pcm_u = np.tanh(pcm_u * gain) / math.tanh(gain)
            # Re-check peak so output stays hot without flat-topping
            pcm_u /= max(float(np.max(np.abs(pcm_u))), 1e-6)
        pcm_f = pcm_u * 124.0
    pcm = np.clip(np.rint(pcm_f), -127, 127).astype(np.int8)

    # Ensure even byte length (Paula ac_len counts 16-bit words)
    if len(pcm) & 1:
        pcm = np.append(pcm, np.int8(0))
    return pcm


def write_wav(path, samples_f, rate):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    peak = float(np.max(np.abs(samples_f))) if len(samples_f) else 0.0
    if peak > 1e-6:
        s16 = np.clip(np.rint(samples_f * (30000.0 / peak)), -32767, 32767).astype("<i2")
    else:
        s16 = np.zeros(max(1, len(samples_f)), dtype="<i2")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(round(rate)))
        wf.writeframes(s16.tobytes())


def generate_bgm_waves():
    """Exact same 64B BGM wavetables previously synthesized in audio.c."""
    sin32 = [
        0, 25, 49, 71, 90, 106, 117, 125,
        127, 125, 117, 106, 90, 71, 49, 25,
        0, -25, -49, -71, -90, -106, -117, -125,
        -127, -125, -117, -106, -90, -71, -49, -25,
    ]
    def fsin(ph):
        return sin32[(ph >> 11) & 31]
    def clamp8(v):
        return max(-127, min(127, v))
    bass = []
    for i in range(32):
        p = (i << 11) & 0xFFFF
        v = (fsin(p) * 6 + fsin((p * 2) & 0xFFFF) * 4 + fsin((p * 3) & 0xFFFF) * 2 + fsin((p * 5) & 0xFFFF)) >> 3
        bass.append(clamp8(v))
    arp = [92 if i < 4 else -46 for i in range(16)]
    lead = []
    for i in range(16):
        p = (i << 12) & 0xFFFF
        v = (fsin(p) * 5 + fsin((p * 2) & 0xFFFF) * 4 + fsin((p * 3) & 0xFFFF) * 3 + fsin((p * 4) & 0xFFFF) * 2) >> 3
        lead.append(clamp8(v))
    return bytes(b & 0xFF for b in bass), bytes(b & 0xFF for b in arp), bytes(b & 0xFF for b in lead)


def fmt_dc_b(data):
    lines = []
    for i in range(0, len(data), 16):
        chunk = ",".join(f"${b:02x}" for b in data[i:i + 16])
        lines.append(f"        dc.b    {chunk}")
    return lines


def main():
    ap = argparse.ArgumentParser(description="Render YM2203 SFX PCM from roms/ed12")
    ap.add_argument("ed12_path")
    ap.add_argument("out_s")
    ap.add_argument("out_h")
    ap.add_argument("--wav-dir", default=None, help="Optional directory for WAV previews")
    ap.add_argument("--report", action="store_true", help="Print per-SFX summary table")
    args = ap.parse_args()

    rom = open(args.ed12_path, "rb").read()
    if len(rom) != 32768:
        sys.exit(f"expected 32768-byte ed12 ROM, got {len(rom)}")

    # Header layout in section sfx,data_c: silence (4B) + bass (32B) + arp (16B) + lead (16B) = 68B
    bass_w, arp_w, lead_w = generate_bgm_waves()
    blob = bytearray(b"\x00\x00\x00\x00" + bass_w + arp_w + lead_w)
    assert len(blob) == 68

    unique_meta = {}   # cmd -> (ofs, len_words, period, dur_pics, n_bytes, rate, name)
    cmd_entries = []   # 37 entries for 0x04..0x28

    for cmd in range(0x04, 0x29):
        rate, max_ms, vol, prio, name, alias, _ = SFX_CONFIG[cmd]
        if alias is None:
            full = render_cmd_full(rom, cmd)
            pcm = trim_cap_normalize(full, FM_RATE, rate, max_ms)
            if args.wav_dir:
                write_wav(os.path.join(args.wav_dir, f"sfx_{cmd:02X}_full.wav"), full, FM_RATE)
                write_wav(os.path.join(args.wav_dir, f"sfx_{cmd:02X}_paula.wav"), pcm.astype(np.float64), rate)
            ofs = len(blob)
            blob.extend(pcm.tobytes())
            len_words = len(pcm) // 2
            period = max(124, min(65535, int(round(PAL_PAULA_CLOCK / rate))))
            dur_sec = len(pcm) / float(rate)
            dur_pics = max(2, min(40, int(math.ceil(dur_sec * 25.0))))
            unique_meta[cmd] = (ofs, len_words, period, dur_pics, len(pcm), rate, name)
            if args.report:
                print(
                    f"0x{cmd:02X} {name:22s}: full={len(full)/FM_RATE*1000:6.0f}ms  "
                    f"pcm={len(pcm):4d}B ({dur_sec*1000:5.0f}ms @{rate:4d}Hz per={period:3d} dur={dur_pics:2d})"
                )

    for cmd in range(0x04, 0x29):
        rate, max_ms, vol, prio, name, alias, pscale = SFX_CONFIG[cmd]
        src_cmd = alias if alias is not None else cmd
        ofs, len_words, base_per, _, n_bytes, _, _ = unique_meta[src_cmd]
        period = max(124, min(65535, int(round(base_per / pscale))))
        eff_rate = PAL_PAULA_CLOCK / float(period)
        dur_pics = max(2, min(40, int(math.ceil((n_bytes / eff_rate) * 25.0))))
        cmd_entries.append((cmd, ofs, len_words, period, dur_pics, vol, prio, name, alias, pscale))

    total_pcm = len(blob) - 68
    total_chip = len(blob)

    # Emit assembly Chip RAM hunk
    os.makedirs(os.path.dirname(args.out_s) or ".", exist_ok=True)
    s_lines = [
        "; Auto-generated from roms/ed12 by amiga/tools/render_sfx.py -- do not commit.",
        "; Zero-copy Chip RAM hunk: 4B silence + 64B BGM waves + YM2203-rendered 8-bit PCM.",
        "        xdef    _sfx_chip_data",
        "",
        "        section sfx,data_c",
        "        even",
        "_sfx_chip_data:",
        "; Silence (0..3) + BGM Bass (4..35) + Arp (36..51) + Lead (52..67)",
    ]
    s_lines.extend(fmt_dc_b(blob[:68]))
    for cmd in range(0x04, 0x29):
        if cmd in unique_meta:
            ofs, _, _, _, n_bytes, rate, name = unique_meta[cmd]
            s_lines.append(f"; 0x{cmd:02X} {name} ({n_bytes}B @{rate}Hz)")
            s_lines.extend(fmt_dc_b(blob[ofs:ofs + n_bytes]))
    with open(args.out_s, "w") as f:
        f.write("\n".join(s_lines) + "\n")

    # Emit C header table
    os.makedirs(os.path.dirname(args.out_h) or ".", exist_ok=True)
    h_lines = [
        "/* Auto-generated from roms/ed12 by amiga/tools/render_sfx.py -- do not commit. */",
        "#ifndef SFX_DATA_H",
        "#define SFX_DATA_H",
        "#include <stdint.h>",
        "",
        "#define SFX_SILENCE_OFS    0",
        "#define SFX_SILENCE_BYTES  4",
        "#define SFX_WAVE_BASS_OFS  4",
        "#define SFX_WAVE_BASS_LEN  32",
        "#define SFX_WAVE_ARP_OFS   36",
        "#define SFX_WAVE_ARP_LEN   16",
        "#define SFX_WAVE_LEAD_OFS  52",
        "#define SFX_WAVE_LEAD_LEN  16",
        f"#define SFX_PCM_BYTES      {total_pcm}",
        f"#define SFX_CHIP_BYTES     {total_chip}",
        "#define SFX_CMD_FIRST      0x04",
        "#define SFX_CMD_LAST       0x28",
        "#define SFX_CMD_COUNT      37",
        "",
        "extern const int8_t sfx_chip_data[];",
        "",
        "struct SfxEntry {",
        "  uint16_t ofs;       /* byte offset into sfx_chip_data */",
        "  uint16_t len_words; /* Paula ac_len (16-bit words) */",
        "  uint16_t period;    /* exact PAL Paula period: round(3546895 / sample_rate) */",
        "  uint8_t  dur_pics;  /* duration in 25 fps pictures */",
        "  uint8_t  vol;       /* Paula volume (0..64) */",
        "  uint8_t  prio;      /* channel allocation / steal priority (0..9) */",
        "};",
        "",
        "static const struct SfxEntry sfx_table[SFX_CMD_COUNT] = {",
    ]
    for cmd, ofs, len_words, period, dur_pics, vol, prio, name, alias, pscale in cmd_entries:
        note = f"alias 0x{alias:02X} x{pscale:.2f}" if alias is not None else name
        h_lines.append(
            f"  {{ {ofs:5d}, {len_words:4d}, {period:3d}, {dur_pics:2d}, {vol:2d}, {prio} }}, /* 0x{cmd:02X} {note} */"
        )
    h_lines.extend(["};", "", "#endif", ""])
    with open(args.out_h, "w") as f:
        f.write("\n".join(h_lines))

    print(
        f"rendered {len(unique_meta)} unique YM2203 SFX: "
        f"{total_pcm} B PCM + 68 B waves/silence = {total_chip} B Chip RAM -> {args.out_s}, {args.out_h}"
    )


if __name__ == "__main__":
    main()
