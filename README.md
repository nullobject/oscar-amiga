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
twice per picture. A 512K chip + 512K slow machine can run the prototype
(`make DEFS=-DSAVE_RESTORE`) but has almost no chip RAM left over.

## Layout

- `tools/` — analysis tools for the arcade game (Python 3, numpy, Pillow)
  - `dis6809.py`, `autotrace.py` — 6809 disassembler that follows jump tables
  - `m6809.py`, `oscar_emu.py` — emulator for the two game CPUs and the video
    hardware (no sound CPU); renders frames and saves machine states
  - `run2.py`, `run3.py`, `load.py`, `stages.py`, `maps.py`, `quant.py` — attract
    and autopilot runs, per-frame statistics, CPU load, per-stage palettes,
    full-level map renders, 32-colour test
- `amiga/` — the OCS prototype (vbcc `+kick13`, NDK 1.3, fs-uae)
  - `src/` — 256x240, 4- or 5-bitplane scrolling playfield with blitter sprites,
    double-buffered and drawn at 25 fps (each picture stands for two game
    frames). `blit.c/.h` come from the eloquent-inmates engine.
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

The MAME driver (`src/mame/dataeast/oscar.cpp`, `decbac06.cpp`, `decmxc06.cpp`,
`decrmc3.cpp`) is the hardware reference.
