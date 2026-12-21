# oscar-amiga

Reverse engineering Data East's *Psycho-Nics Oscar* (1987 arcade) and prototyping
a port to the Amiga OCS chipset.

The arcade ROMs are **not** in this repository, nor is anything generated from
them (disassemblies, converted graphics, recordings). Put the MAME `oscar` ROM
set, unzipped, in `roms/`.

## Target

An Amiga with the OCS/ECS chipset and **1MB of chip RAM**: A500 Plus, A600, or a
late A500 whose trapdoor expansion is switched to chip RAM. The display is 32
colours, double-buffered and drawn at 25 fps with the game logic meant to run
twice per picture.

## Layout

- `tools/` — analysis tools for the arcade game (Python 3, numpy, Pillow)
  - `dis6809.py`, `autotrace.py` — 6809 disassembler that follows jump tables
  - `covtrace.py`, `annotate.py`, `ramxref.py`, `checklabels.py`, `spawnlist.py`,
    `enemytypes.py`, `enemysheet.py` — labelled
    listings with code and data separated, from `disasm/oscar.sym` and a trace of
    what the emulated machine executes and reads (see `disasm/README.md`)
  - `m6809.py`, `oscar_emu.py` — emulator for the two game CPUs and the video
    hardware (no sound CPU); renders frames and saves machine states
  - `run2.py`, `run3.py`, `load.py`, `stages.py`, `maps.py`, `quant.py` — attract
    and autopilot runs, per-frame statistics, CPU load, per-stage palettes,
    full-level map renders, 32-colour test
- `disasm/` — labels and notes for the two 6809 programs (no ROM contents)
- `amiga/` — the OCS prototype (vbcc `+kick13`, NDK 1.3, fs-uae)
  - `src/` — 256x240, 4- or 5-bitplane scrolling playfield with blitter sprites
    and the tiles that cover them, double-buffered and drawn at 25 fps (each
    picture stands for two game frames). The per-sprite work is 68000 assembly
    (`bobs.s`). `blit.c/.h` come from the eloquent-inmates engine. It runs with
    the system's interrupts off.
  - `tools/convert_stage.py`, `tools/convert_sprites.py` — build the Amiga
    assets from the ROMs and from a recording of real gameplay
  - `tools/screenshot.sh`, `tools/compare*.py`, `tools/bench.sh` — check the
    prototype in fs-uae against reference renders (`compare_live.py` matches
    screenshots of the running program, to catch tearing), and time it

## Regenerating the data

From the repository root, with the ROMs in `roms/`:

```sh
mkdir -p out/frames out/stages
python3 -I tools/run1.py roms out/frames 600 60          # boot -> out/frames/boot.state
python3 -I tools/run3.py roms out/frames/play0 out/frames/boot.state 900 900 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/stages.py                               # per-stage palettes
python3 -I amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/play0.state 0 amiga/build
python3 -I amiga/tools/convert_sprites.py roms out/frames/play0.state 1100 amiga/build 500
cd amiga && make run
```

Once the saved states exist, `make assets COLOURS=16` (or `32`) in `amiga/`
re-runs the two converters; the plane count follows the converted stage.
`tools/bench.sh` times the gameplay replay in fs-uae.

## Timing

A picture has two video frames, 626 raster lines, for its drawing and two ticks
of game logic. `tools/bench.sh` plays the 550-picture recording once and prints
`build/result.txt`: the drawing lines in total (`work_sum`), the worst picture
(`work_max`, `at_frame`), how many pictures needed more than 626 lines for the
drawing alone (`over_626`), and how many stayed up two, three or more video
frames (`took2`, `took3`, ...). `build/work.txt` lists every picture: its lines,
split into tile columns, erase, bobs and front tiles, and its bob and front cell
counts. `BENCH_DEFS=-DLOGIC=125 tools/bench.sh` adds stand-in game logic, and
`BENCH_DEFS=-DNOBLIT` leaves only the CPU's share of the drawing.

On the A500 with 1MB of chip RAM and 32 colours the drawing averages 138 lines a
picture and the worst, in the boss's ring of flashes (recorded frames 767-785),
is 509. With `-DLOGIC=125` nine of those boss pictures stay up three frames.

The MAME driver (`src/mame/dataeast/oscar.cpp`, `decbac06.cpp`, `decmxc06.cpp`,
`decrmc3.cpp`) is the hardware reference.
