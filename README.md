# oscar-amiga

Reverse engineering Data East's *Psycho-Nics Oscar* (1987 arcade) and porting
it to the Amiga OCS chipset — including a static MC6809→MC68000 game-logic
transcoder, all 8 playable stages, 4-channel Paula arcade SFX + BGM extracted
from the 6502 sound ROM, and a 2-disk bootable floppy set.

The arcade ROMs are **not** in this repository, nor is anything generated from
them (disassemblies, transcoded assembly, converted graphics, BGM data,
recordings, or `.adf` images). Put the MAME `oscar` ROM set, unzipped, in
`roms/`.

## Target

An Amiga with the OCS/ECS chipset and **1MB of chip RAM**: A500 Plus, A600, or a
late A500 whose trapdoor expansion is switched to chip RAM (Kickstart 1.3).
The display is 32 colours (5 bitplanes), double-buffered and drawn at 25 fps
with the transcoded arcade game logic running two 50 Hz ticks per picture.

## Quick Start (Playable 8-Stage Port)

With the unzipped MAME `oscar` ROM set in `roms/` and the AmigaPorts
`m68k-amigaos-gcc` 16.2 toolchain ([below](#compilers)), `xdftool`, and
`fs-uae` installed:

```sh
# 1. One-time boot/play states, stage palettes, and coverage under out/ (from repo root)
mkdir -p out/frames out/stages
python3 -I tools/run1.py roms out/frames 600 60
python3 -I tools/run3.py roms out/frames/play0 out/frames/boot.state 900 900 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/stages.py
python3 -I tools/covtrace.py roms out/cov.pkl - 600

# 2. Build everything (stage packs, sprites, audio, transcoded logic) and play in FS-UAE
cd amiga && make run

# Or build and boot the 2-disk OFS floppy set (oscar-disk1.adf + oscar-disk2.adf)
make run-adf

# Or build the native WHDLoad v17 package (build/oscar-whdload.lha, no Kickstart ROM required)
make whdload
```

`all` (default), `run`, `adf`, `run-adf`, `whdload`, and `bench` automatically build (and
rebuild when tools or `COLOURS` change) all required assets, sprite packs, and
binaries — use `make -j` to build the 8 stages in parallel, `make help` to list
all targets, and `make clean` to wipe `amiga/build/` completely.

### Compilers

The C is compiled and linked with the full
[AmigaPorts/m68k-amigaos-gcc](https://github.com/AmigaPorts/m68k-amigaos-gcc)
16.2 toolchain (`-mcrt=nix13` for AmigaDOS / ADF builds, `-nostdlib -lgcc` for
WHDLoad), which bundles GCC 16.2, `libnix`, NDK 1.3 headers, and `vasmm68k_mot`
— no separate `vbcc` or `NDK_INC` installation is required.

`make` automatically looks in `~/.local/opt/m68k-amigaos-gcc`, `/opt/amiga`, or
`PATH`; pass `make GCC=/path/to/m68k-amigaos-gcc` to override.

Install the prebuilt Linux release tarball into `~/.local/opt/m68k-amigaos-gcc`:

```sh
mkdir -p ~/.local/opt/m68k-amigaos-gcc
curl -fsSL https://github.com/AmigaPorts/m68k-amigaos-gcc/releases/download/v16.2-rc29/m68k-amigaos-gcc-16.2-rc29-x86_64-linux.tar.xz \
  | tar -xJ -C ~/.local/opt/m68k-amigaos-gcc --strip-components=1
```

`make GCC=` compiles and links with `vbcc` (`+kick13` + `vlink` + `NDK_INC`)
instead. The pictures are the same, but they take about 7% more raster lines and
leave less Chip RAM free.

### Controls (`oscar-play`)

CD32 7-button controllers on Port 2 are auto-detected via their hardware shift-register signature (when detected, Up aims/climbs without auto-jumping); standard 1- and 2-button joysticks fall back cleanly.

| Input | Action |
| --- | --- |
| Joystick Port 2 / CD32 D-Pad / Arrow keys / WASD | Move & aim (Up = climb / aim up, Down = crouch) |
| Joy Button 1 / CD32 **Red** / `Z` / `Left Ctrl` / `Right Amiga` | Shoot (Fire 1) |
| Joy Up / CD32 **Blue** / `X` / `Space` / `Left Alt` | Jump (Fire 2; Up-to-jump disabled on CD32 pad) |
| Joy Button 2 / CD32 **Green** or **Yellow** / `C` / `Enter` | Activate weapon power-up (Oscar menu bar) |
| CD32 **Play** / `P` | Pause / Resume (pauses BGM & freezes playfield cleanly) |
| `M` | Mute / Unmute Paula SFX & BGM |
| `I` | Toggle arcade invincibility DIP (testing) |
| `F1`–`F8` | Jump directly to Stage 1–8 |
| `F9` | Jump to Stage 8 Ending cutscene & Staff Roll |
| `R` | Restart current stage |
| CD32 **Fwd+Rev+Play** / `Esc` / Left Mouse Button | Quit to CLI / Workbench |

## Layout

- `tools/` — arcade analysis tools, emulator, and 6809→68000 transcoder (Python 3, numpy, Pillow)
  - `dis6809.py`, `autotrace.py` — 6809 disassembler that follows jump tables
  - `covtrace.py`, `annotate.py`, `ramxref.py`, `checklabels.py`, `spawnlist.py`,
    `enemytypes.py`, `enemysheet.py` — labelled
    listings with code and data separated, from `disasm/oscar.sym` and a trace of
    what the emulated machine executes and reads (see `disasm/README.md`)
  - `m6809.py`, `oscar_emu.py` — emulator for the two game CPUs and the video
    hardware; renders frames and saves machine states
  - `trans6809.py` — static MC6809→MC68000 transcoder for both arcade CPUs
    (`du10` main + `du11` sub) with inter-procedural RAM/ROM domain propagation,
    jump-table dispatch, 64-byte paged ROM packing, and 68000 peepholes;
    verified 1,100/1,100 frames bit-exact against `oscar_emu.py` (`src/verify_main.c`)
  - `run2.py`, `run3.py`, `load.py`, `stages.py`, `maps.py`, `quant.py` — attract
    and autopilot runs, per-frame statistics, CPU load, per-stage palettes,
    full-level map renders, 32-colour test
- `disasm/` — labels and notes for the two 6809 programs (no ROM contents)
- `amiga/` — the Amiga OCS port and replay prototype (GCC 16.2 or `vbcc +kick13`, NDK 1.3, `fs-uae`)
  - `src/play_main.c`, `src/game_rt.s`, `src/sprites_asm.s`, `src/overlay.c` —
    playable 8-stage engine (`oscar-play`): runs the transcoded 68000 main + sub
    CPUs in lockstep, translates live MXC06 sprite RAM directly to 16×16, 16×32,
    and 32×32 Amiga bobs (including 0-Chip-RAM blitter solid-white hit flashes),
    syncs the live arcade HUD, displays the authentic 256×240 arcade Title Screen
    artwork (`title.pak`) and High Score table, cycles live arcade Attract Mode
    demos (Stages 1, 3, 5, 7) when idle, plays the authentic Stage 8 Ending
    cutscene (`ending.pak` — valley escape, Citadel explosion, Oscar
    transformation, and `"THE END"`) followed by the 14-page shimmering `"STAFF"`
    credits roll, and renders Stage Intro / Stage Clear / Game Over / Insert
    Disk overlays
  - `src/audio.c`, `tools/extract_bgm.py` — 4-channel interrupt-free Paula audio
    engine (~5.4 KB Chip RAM): 16 YM2203-matched arcade SFX driven by `$3D80`
    sound commands plus 3-voice BGM extracted at build time from `roms/ed12`
    (Stage Themes 1, 2, 8; Boss 1–7 & Final Boss themes; Stage Clear fanfare;
    Ending & Staff Roll theme `0x2F`; Game Over jingle) with dedicated SFX
    channel + dynamic channel handback
  - `src/lzss_asm.s`, `src/stage.c`, `tools/pack_stage.py` — per-stage loading
    with v4 in-place LZSS decompression (~60% smaller on disk, zero extra RAM)
    and multi-disk floppy probing (`DF0:` / `DF1:` / `Oscar1:` / `Oscar2:`).
    `stage_change()` frees the previous stage before loading the next so only
    one stage is resident in 1 MB Chip RAM at a time.
  - `src/scene.c`, `src/bobs.s`, `src/blit.c`, `src/hud.c`, `src/hudcell.s`,
    `src/copper.c` — 5-bitplane scrolling playfield (292K Chip RAM), 68000
    assembly blitter bob engine, and copper-split top + bottom arcade HUD
    strips (16px top + 220px playfield + 16px bottom inside standard 256-line PAL)
  - `src/whd_slave.s`, `src/whd_crt0.s`, `src/whd_rt.c`, `src/whd.h`,
    `tools/make_whdload.py` — native WHDLoad v17 slave (`PsychoNicsOscar.slave`,
    single-hunk PC-relative, no Kickstart ROM required), bare-metal Chip/Fast
    memory & `resload` file-I/O shim (`oscar-whd`), Workbench `.info` icons,
    and Level-1 `.lha` packager (`oscar-whdload.lha`) with `PRELOAD`, `PAL`,
    `QuitKey` (default `F10`), and splash options (`Invincibility`, `Start Stage`)
  - `src/main.c`, `src/recording.c` — original 2-stage replay demo (`oscar`)
  - `tools/convert_stage.py`, `tools/build_stage_sprites.py`,
    `tools/convert_title.py`, `tools/convert_ending.py`,
    `tools/convert_sprites.py` — build per-stage Amiga tiles, palettes, sprites,
    LUTs, the LZSS-compressed arcade title screen (`title.pak`), and the
    animated Stage 8 ending cutscene (`ending.pak`) directly from `roms/`
  - `tools/screenshot.sh`, `tools/compare*.py`, `tools/bench.sh` — automated
    visual regression checks and raster-line benchmarking in `fs-uae`

## Regenerating the data

From the repository root, with the ROMs in `roms/`:

```sh
mkdir -p out/frames out/stages
python3 -I tools/run1.py roms out/frames 600 60          # boot -> out/frames/boot.state
python3 -I tools/run3.py roms out/frames/play0 out/frames/boot.state 900 900 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/stages.py                               # per-stage palettes
python3 -I tools/run2.py roms out/frames/attract7 out/frames/boot.state 7000 7000   # attract mode, as its stage 7 demo starts
cd amiga && make replay
```

`make replay` builds the 2-stage replay harness (`build/oscar`) and automatically
converts both stages, records both runs, and packs them (`build/stage1.pak` and
`build/stage7.pak`, plus `stage1.rec` and `stage7.rec`); `COLOURS=16` makes them
16 colours, and the program is built for the plane count of the packs. Recorded frames are
numbered through the whole replay: 0-1099 are stage 1, 1100-2999 stage 7. The
reference pictures for every odd frame go to `build/refs/` and
`build/hudrefs/`. `make bench-replay` (or `tools/bench.sh`) times the replay in fs-uae.

## Timing

A picture has two video frames, 626 raster lines, for its drawing and two ticks
of game logic. `tools/bench.sh` plays the replay once (1500 pictures: 550 of
stage 1, 950 of stage 7) and prints `build/result.txt`: the drawing lines in
total (`work_sum`), the worst picture (`work_max`, `at_frame`), how many
pictures needed more than 626 lines for the drawing alone (`over_626`), and how
many stayed up two, three or more video frames (`took2`, `took3`, ...), then
the same for each stage. `build/work.txt` lists every picture: its lines, split
into new tiles, erase, bobs and front tiles, and its bob and front cell counts.
`BENCH_DEFS=-DLOGIC=125 tools/bench.sh` adds stand-in game logic, and
`BENCH_DEFS=-DNOBLIT` leaves only the CPU's share of the drawing.

A picture's drawing starts on the first line below the display. The blitter
and the CPU are much faster in the blank lines than while five bitplanes are
being fetched, so where the start falls moves the figures: left to drift with
the bookkeeping before it, the same drawing measured ten lines a picture more
or less. (That is also why work for the CPU is worth moving out of the display
lines: a few hundred cycles more before a tile column's blits were five lines.)

On the A500 with 1MB of chip RAM and 32 colours:

| | stage 1 | stage 7 |
| --- | --- | --- |
| drawing, average | 154 lines | 125 lines |
| worst picture | 551 (frame 773, the boss's ring of flashes) | 301 (frame 2457) |
| pictures over 626 lines | 0 | 0 |
| late pictures with `-DLOGIC=125` | 9 (the boss) | 0 |
| without the HUD (`-DNOHUD`) | 139, worst 514 | 111, worst 283 |

Scrolling costs nothing until a tile column or row enters the window. A column
is about 75 lines on the picture it arrives in and 30 on the next, when the
other display buffer gets it. A row of a tall map is 60 and 25; a map that is
all in the buffer (stage 1) scrolls up and down for nothing. In stage 7's
recording 42 columns and 12 rows arrive.

The HUD strip is 14 of the lines a picture (and 36 of the 550). Drawing its
cells is the small part, under 4 lines a picture on average and 37 at most,
when the weapon bar changes (`hud_sum`, `hud_max`, and the last column of
`work.txt`). The rest is its 32 lines of five-bitplane display, which take bus
cycles from the blitter and the CPU on every frame.

## Memory

Chip RAM on the 1MB A500 (which has no other memory), from `result.txt`'s
`chip_free_*` and `stage<n>` lines:

| | free |
| --- | --- |
| the program started | 841K |
| display buffers allocated, no stage | 518K |
| stage 1 loaded | 273K |
| stage 1 and its recording (the demo) | 194K |
| stage 7 loaded | 322K |
| stage 7 and its recording (the demo) | 223K |

Stage 1 takes 245K (216K of graphics, 18K of map and lists, 12K of tables the
scene builds for it) and stage 7 196K (168K, 17K, 11K). The recordings, 79K
and 99K, are the demo's and a game would not have them. With a stage loaded
the free memory is one block but for 500 bytes, and after a stage is freed
the figure is back to the byte where it was before the stage was loaded:
`BENCH_DEFS="-DLOOP_FIRST=1081 -DLOOP_END=1121 -DLOOPS=25" tools/bench.sh`
changes stage 50 times and prints the least and the most that was free in
between (`empty_least`, `empty_most`). Linked into the program, the two
stages would take 441K of the 518K, and no third would fit. (The figures are
the bench build's, whose log of every picture takes 14K.)

A change of stage keeps the display dark for about 20 video frames, under half a
second, reading from fs-uae's hard drive (`load_frames_*`). The display comes
back on the stage's first complete picture.

## Playable Port (`oscar-play`) Performance, Memory & Floppy Set

On a stock A500 with **1 MB Chip RAM, 0 Slow RAM** (`--chip_memory=1024 --slow_memory=0`),
32 colours, live HUD, and 4-channel Paula SFX + BGM active:

- **Stage 1 combat benchmark (`make bench`, or `make DEFS=-DBENCH`, 550 pictures / 1,102 ticks):**
  - **550 / 550 pictures locked at 25 fps** (`took2=550`, `took3=0`, `took4=0`)
  - Transcoded 68000 logic: **181 raster lines/picture** average (`t1=77`, `t2=104`), **243 max**
  - Amiga drawing (HUD + tiles + erase + bobs + front): **191 lines/picture** average (`total_max=569` vs 626 budget)
  - 0 missing sprites; 1,100/1,100 frames verified bit-exact against `oscar_emu.py`
- **2-disk bootable OFS floppy set (`make adf` / `make run-adf`):**
  - `build/oscar-disk1.adf` (`Oscar1`, ~88% used, 107 KB free): bootblock + `oscar-play` + LZSS-compressed `live1..4.pak`
  - `build/oscar-disk2.adf` (`Oscar2`, ~58% used, 380 KB free): LZSS-compressed `live5..8.pak`
  - Works with two floppy drives (`DF0:` + `DF1:` automatic load) or a single drive (prompts to swap disks cleanly)
  - All 8 stages verified booting directly from `DF0:` + `DF1:` on 1 MB Chip-only (`480/480` locked 25 fps, `0` missing sprites, `10–45 KB` Chip RAM free per stage)
  - Write to real floppies with a Greaseweazle (`gw write --format amiga.amigados build/oscar-disk1.adf` and `build/oscar-disk2.adf`), or boot in `fs-uae` at real drive speed with `make run-adf`
- **Useful `DEFS` build flags for `oscar-play`:**
  - `DEFS=-DBENCH` — run 550 autopilot pictures on Stage 1 and write `build/play_result.txt`
  - `DEFS=-DTEST_ALL_STAGES` — load and play 60 pictures of each Stage 1–8 and write per-stage stats
  - `DEFS=-DTEST_ATTRACT` — run 120 pictures of each arcade attract stage (1, 3, 5, 7) and log stats
  - `DEFS=-DINVINCIBLE` — start with invincibility enabled (still toggleable live with `I`)
  - `DEFS=-DAUTOPLAY` — drive player with built-in autopilot

The MAME driver (`src/mame/dataeast/oscar.cpp`, `decbac06.cpp`, `decmxc06.cpp`,
`decrmc3.cpp`) is the hardware reference.

## License

The original source code, tools, and documentation in this repository are
licensed under the [GNU General Public License v3.0](LICENSE) (`GPL-3.0`).
Files that carry an explicit permissive header (such as `amiga/src/blit.c` and
`amiga/src/blit.h`) remain available under their stated terms as well.

*Psycho-Nics Oscar* and its original arcade ROMs, artwork, and audio remain the
property of their respective rights holders and are not included in this
repository.
