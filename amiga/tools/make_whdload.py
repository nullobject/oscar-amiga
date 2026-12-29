#!/usr/bin/env python3
"""Package the native WHDLoad distribution for Psycho-Nics Oscar (oscar-whdload.lha).

Creates a standard WHDLoad directory layout with Amiga Workbench .info icons,
ReadMe, native PsychoNicsOscar.slave, data/oscar-whd, and all compressed .pak
assets, then writes a standard Level-1 LHA archive (-lh0-, all .pak assets are
already LZSS-compressed) with zero external dependencies.
"""
import argparse
import os
import shutil
import struct
import sys
import time
from pathlib import Path

NO_ICON_POSITION = -0x80000000

# 4-colour Amiga Workbench pixel art icons (2 bitplanes: 0=bg, 1=black, 2=white, 3=accent).
# Designed at 48x24 for crisp display on both Kickstart 1.3 and Workbench 3.x.
GAME_ICON_ART = [
    "................................................",
    ".111111111111111111111111111111111111111111111..",
    ".1222222222222222222222222222222222222222222211.",
    ".1233333333333333333333333333333333333333333111.",
    ".1231111111111111111111111111111111111111113111.",
    ".1231......................................1311.",
    ".1231..2222...2222...2222...2222...2222....1311.",
    ".1231.22..22.22..22.22..22.22..22.22..22...1311.",
    ".1231.22..22.22.....22.....22..22.22..22...1311.",
    ".1231.22..22..2222..22.....222222.22222....1311.",
    ".1231.22..22.....22.22.....22..22.22..22...1311.",
    ".1231.22..22.22..22.22..22.22..22.22..22...1311.",
    ".1231..2222...2222...2222..22..22.22..22...1311.",
    ".1231......................................1311.",
    ".1231...33333333333333333333333333333333...1311.",
    ".1231......................................1311.",
    ".1231....2.2.2..2.2..22...2...22..2..22....1311.",
    ".1231....2.2.2..222..2.2..2..2..2.22.2.2...1311.",
    ".1231....22222..2.2..22...22..22..22.22....1311.",
    ".1231......................................1311.",
    ".1231111111111111111111111111111111111111113111.",
    ".1233333333333333333333333333333333333333333111.",
    ".1111111111111111111111111111111111111111111111.",
    "..111111111111111111111111111111111111111111111.",
]

DRAWER_ICON_ART = [
    "................................................",
    "..111111111111111111............................",
    ".12222222222222222221...........................",
    ".12333333333333333321111111111111111111111111...",
    ".123333333333333333322222222222222222222222221..",
    ".1222222222222222222222222222222222222222222211.",
    ".1233333333333333333333333333333333333333333111.",
    ".123........................................111.",
    ".123...1111...1111...1111...1111...1111.....111.",
    ".123..11..11.11..11.11..11.11..11.11..11....111.",
    ".123..11..11.11.....11.....11..11.11..11....111.",
    ".123..11..11..1111..11.....111111.11111.....111.",
    ".123..11..11.....11.11.....11..11.11..11....111.",
    ".123..11..11.11..11.11..11.11..11.11..11....111.",
    ".123...1111...1111...1111..11..11.11..11....111.",
    ".123........................................111.",
    ".123........................................111.",
    ".1233333333333333333333333333333333333333333111.",
    ".1111111111111111111111111111111111111111111111.",
    "..111111111111111111111111111111111111111111111.",
]

README_ICON_ART = [
    "................................",
    "..11111111111111111111111.......",
    "..122222222222222222222211......",
    "..1222222222222222222222121.....",
    "..12211111111111111112221221....",
    "..122222222222222222222211111...",
    "..1223333333333333333332222211..",
    "..1222222222222222222222222211..",
    "..1221111111111111111111112211..",
    "..1222222222222222222222222211..",
    "..1221111111111111111222222211..",
    "..1222222222222222222222222211..",
    "..1221111111111111111111222211..",
    "..1222222222222222222222222211..",
    "..1221111111111112222222222211..",
    "..1222222222222222222222222211..",
    "..1222222222222222222222222211..",
    "..1111111111111111111111111111..",
    "...111111111111111111111111111..",
    "................................",
]


def _render_planar_image(art: list[str], invert: bool = False) -> bytes:
    """Encode ASCII 2-bitplane pixel art into an Amiga Intuition struct Image + planes."""
    h = len(art)
    w = len(art[0])
    row_words = (w + 15) // 16
    row_bytes = row_words * 2
    p0 = bytearray(row_bytes * h)
    p1 = bytearray(row_bytes * h)
    for y, line in enumerate(art):
        for x, ch in enumerate(line):
            pen = 0 if ch == "." else int(ch)
            if invert and pen != 0:
                pen = {1: 2, 2: 3, 3: 1}[pen]
            bi = y * row_bytes + (x >> 3)
            bit = 0x80 >> (x & 7)
            if pen & 1:
                p0[bi] |= bit
            if pen & 2:
                p1[bi] |= bit
    header = struct.pack(">hhhhhIBBI", 0, 0, w, h, 2, 1, 3, 0, 0)
    return header + bytes(p0) + bytes(p1)


def _encode_str(s: str) -> bytes:
    raw = s.encode("latin-1") + b"\x00"
    return struct.pack(">I", len(raw)) + raw


def make_info_bytes(
    icon_type: int,
    art: list[str],
    default_tool: str | None = None,
    tooltypes: list[str] | None = None,
    stack_size: int = 4096,
) -> bytes:
    """Build a valid Amiga Workbench .info (DiskObject) binary."""
    w = len(art[0])
    h = len(art)
    is_drawer = icon_type == 2
    has_deftool = default_tool is not None
    has_tt = tooltypes is not None and len(tooltypes) > 0

    # DiskObject (78 bytes): Magic, Version, Gadget(44), Type, Pad, ptrs, pos, DrawerData, ToolWin, Stack
    out = bytearray()
    out += struct.pack(">HH", 0xE310, 1)
    # struct Gadget (44 bytes): Flags=0x0006 (GADGIMAGE|GADGHIMAGE), Activation=3, GadgetType=1
    out += struct.pack(
        ">IhhhhHHHIIIIIHI",
        0,       # NextGadget
        0, 0,    # LeftEdge, TopEdge
        w, h,    # Width, Height
        0x0006,  # Flags: GADGIMAGE | GADGHIMAGE (2 images)
        0x0003,  # Activation: RELVERIFY | GADGIMMEDIATE
        0x0001,  # GadgetType: BOOLGADGET
        1,       # GadgetRender (non-zero -> Img0 follows)
        1,       # SelectRender (non-zero -> Img1 follows)
        0, 0, 0, # GadgetText, MutualExclude, SpecialInfo
        0, 0,    # GadgetID, UserData
    )
    out += struct.pack(
        ">BBIIiiIII",
        icon_type,
        0,
        1 if has_deftool else 0,
        1 if has_tt else 0,
        NO_ICON_POSITION,
        NO_ICON_POSITION,
        1 if is_drawer else 0,
        0,
        stack_size,
    )
    assert len(out) == 78

    if is_drawer:
        # struct DrawerData (56 bytes): NewWindow (48 bytes) + CurrentX/Y (8 bytes)
        out += struct.pack(
            ">hhhhBBIIIIIIIhhhhHii",
            60, 40, 360, 140,   # Left, Top, Width, Height
            255, 255,           # DetailPen, BlockPen
            0,                  # IDCMPFlags
            0x0002007F,         # Flags: standard Workbench drawer window
            0, 0, 0, 0, 0,      # FirstGadget, CheckMark, Title, Screen, BitMap
            94, 65, -1, -1,     # MinW, MinH, MaxW, MaxH
            0x0001,             # Type: WBENCHSCREEN
            0, 0,               # dd_CurrentX, dd_CurrentY
        )
        assert len(out) == 78 + 56

    out += _render_planar_image(art, invert=False)
    out += _render_planar_image(art, invert=True)

    if has_deftool:
        out += _encode_str(default_tool)

    if has_tt:
        out += struct.pack(">I", (len(tooltypes) + 1) * 4)
        for tt in tooltypes:
            out += _encode_str(tt)

    return bytes(out)


def verify_slave(path: Path) -> None:
    """Verify the assembled WHDLoad slave is a single-hunk, reloc-free WHDLOADS executable."""
    data = path.read_bytes()
    if len(data) < 64:
        sys.exit(f"ERROR: {path} is too small ({len(data)} bytes)")
    htype, nstr, nhunks, first, last = struct.unpack(">IIIII", data[:20])
    if htype != 0x3F3 or nstr != 0 or nhunks != 1 or first != 0 or last != 0:
        sys.exit(f"ERROR: {path} must be a 1-hunk executable (got htype={hex(htype)} nhunks={nhunks})")
    # Hunk 0 header: 20 bytes HUNK_HEADER + 4 bytes hunk size + 4 bytes HUNK_CODE + 4 bytes code longs
    code_type, code_longs = struct.unpack(">II", data[24:32])
    if code_type != 0x3E9:
        sys.exit(f"ERROR: {path} hunk 0 is not HUNK_CODE ({hex(code_type)})")
    code_start = 32
    code_end = code_start + code_longs * 4
    if data[code_start + 4 : code_start + 12] != b"WHDLOADS":
        sys.exit(f"ERROR: {path} missing WHDLOADS magic at offset 4")
    # Verify no HUNK_RELOC32 (0x3EC) follows the code hunk
    pos = code_end
    while pos + 4 <= len(data):
        tag = struct.unpack(">I", data[pos : pos + 4])[0]
        if tag == 0x3F2:  # HUNK_END
            break
        if tag == 0x3EC:  # HUNK_RELOC32
            sys.exit(f"ERROR: {path} contains HUNK_RELOC32; WHDLoad slaves must be 100% PC-relative")
        sys.exit(f"ERROR: unexpected hunk tag {hex(tag)} in {path}")


# ---- Standard LHA Level-1 (-lh0-) Archive Writer ----

def _crc16_arc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return crc


def _dos_timestamp(mtime: float) -> int:
    lt = time.gmtime(mtime)
    year = max(1980, min(2107, lt.tm_year)) - 1980
    dos_date = (year << 9) | (lt.tm_mon << 5) | lt.tm_mday
    dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec >> 1)
    return (dos_date << 16) | dos_time


def _lha_level1_entry(rel_path: str, payload: bytes, mtime: float) -> bytes:
    """Create one LHA Level-1 (-lh0-) archive entry compatible with Amiga LhA, lhasa, and Amiberry."""
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    fname = parts[-1].encode("latin-1")
    dirs = parts[:-1]

    ext_headers = bytearray()
    if dirs:
        dir_bytes = b"\xff".join(d.encode("latin-1") for d in dirs) + b"\xff"
        first_ext_size = 1 + len(dir_bytes) + 2
        ext_headers += bytes([0x02]) + dir_bytes + struct.pack("<H", 0)
    else:
        first_ext_size = 0

    skip_size = len(payload) + len(ext_headers)
    crc = _crc16_arc(payload)
    dos_ts = _dos_timestamp(mtime)

    body = bytearray()
    body += b"-lh0-"
    body += struct.pack("<III", skip_size, len(payload), dos_ts)
    body += bytes([0x20, 0x01, len(fname)])
    body += fname
    body += struct.pack("<H", crc)
    body += b"A"  # Amiga OS id
    body += struct.pack("<H", first_ext_size)

    hdr_size = len(body)
    assert hdr_size <= 255
    hdr_sum = sum(body) & 0xFF
    return bytes([hdr_size, hdr_sum]) + bytes(body) + bytes(ext_headers) + payload


def write_lha(src_root: Path, out_lha: Path) -> int:
    """Pack all files under src_root into a Level-1 LHA archive."""
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src_root):
        dirnames.sort()
        filenames.sort()
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = full.relative_to(src_root).as_posix()
            entries.append((rel, full))

    out = bytearray()
    for rel, full in entries:
        st = full.stat()
        out += _lha_level1_entry(rel, full.read_bytes(), st.st_mtime)
    out += b"\x00"
    out_lha.write_bytes(bytes(out))
    return len(entries)


README_TEXT = """\
Psycho-Nics Oscar (Amiga OCS Port) -- WHDLoad Edition
=====================================================

A native Motorola 68000 Amiga OCS port of Data East's 1987 arcade game
Psycho-Nics Oscar, featuring all 8 stages, arcade title screen and ending
cutscene, 4-channel Paula SFX + BGM, and a native WHDLoad v17 slave.

Requirements
------------
- Amiga with OCS/ECS/AGA chipset (PAL 50 Hz) and 1 MB Chip RAM
- WHDLoad v17 or later
- No Kickstart ROM image required (native bare-metal slave)
- Optional 512 KB Fast RAM (used automatically if available; falls back
  cleanly to 1 MB Chip RAM if absent)

Controls
--------
  Joystick / CD32 D-Pad / Arrows / WASD  : Move & aim (Up = climb / aim up)
  Joy Btn 1 / CD32 Red / Z / Ctrl / RAmiga : Shoot (Fire 1)
  Joy Up / CD32 Blue / X / Space / LAlt  : Jump (Fire 2; Up-to-jump off on CD32)
  Joy Btn 2 / CD32 Green or Yellow / C / Enter : Activate Oscar weapon power-up
  CD32 Play / P                          : Pause / Resume
  M                                      : Mute / Unmute audio
  I                                      : Toggle invincibility
  F1-F8                                  : Jump directly to Stage 1-8
  F9                                     : Stage 8 Ending & Staff Roll
  R                                      : Restart current stage
  CD32 Fwd+Rev+Play / F10 / Esc / LMB    : Quit cleanly to Workbench

WHDLoad Options (Splash Screen / ToolTypes)
-------------------------------------------
  PRELOAD    Preload all stage packs into Fast RAM for instant loading
  PAL        Force 50 Hz PAL mode on ECS/AGA machines (recommended)
  CUSTOM1=1  Enable arcade invincibility DIP switch
  CUSTOM2=n  Start directly on Stage n (1..8; 0 = Title Screen)
  QUITKEY=   Override default F10 ($59) quit key
"""


def main() -> None:
    ap = argparse.ArgumentParser(description="Build WHDLoad directory and .lha archive for oscar-amiga")
    ap.add_argument("build_dir", type=Path, help="amiga/build directory containing oscar-whd, slave, and .pak files")
    ap.add_argument("out_lha", type=Path, help="Output .lha path (e.g. build/oscar-whdload.lha)")
    args = ap.parse_args()

    bdir = args.build_dir
    slave_src = bdir / "PsychoNicsOscar.slave"
    exe_src = bdir / "oscar-whd"
    verify_slave(slave_src)
    if not exe_src.is_file():
        sys.exit(f"ERROR: missing {exe_src}")

    stage_root = bdir / "whdload"
    game_dir = stage_root / "PsychoNicsOscar"
    data_dir = game_dir / "data"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    data_dir.mkdir(parents=True)

    # Copy slave, native WHDLoad binary, and all compressed assets
    shutil.copy2(slave_src, game_dir / "PsychoNicsOscar.slave")
    shutil.copy2(exe_src, data_dir / "oscar-whd")
    for pak in ["title.pak", "ending.pak"] + [f"live{i}.pak" for i in range(1, 9)]:
        src = bdir / pak
        if not src.is_file():
            sys.exit(f"ERROR: missing {src}")
        shutil.copy2(src, data_dir / pak)

    # Write ReadMe and Workbench .info icons
    (game_dir / "ReadMe").write_bytes(README_TEXT.encode("latin-1"))
    (stage_root / "PsychoNicsOscar.info").write_bytes(
        make_info_bytes(icon_type=2, art=DRAWER_ICON_ART)
    )
    (game_dir / "PsychoNicsOscar.info").write_bytes(
        make_info_bytes(
            icon_type=4,
            art=GAME_ICON_ART,
            default_tool="WHDLoad",
            tooltypes=[
                "SLAVE=PsychoNicsOscar.slave",
                "PRELOAD",
                "PAL",
                ";CUSTOM1=1",
                ";CUSTOM2=1",
            ],
            stack_size=8192,
        )
    )
    (game_dir / "ReadMe.info").write_bytes(
        make_info_bytes(icon_type=4, art=README_ICON_ART, default_tool="More")
    )

    nfiles = write_lha(stage_root, args.out_lha)
    sz = args.out_lha.stat().st_size
    print(f"Wrote {args.out_lha} ({nfiles} files, {sz:,} bytes / {sz / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
