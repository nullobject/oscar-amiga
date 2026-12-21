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
  - `src/` — 256x240, 4- or 5-bitplane playfield that scrolls both ways, with
    blitter sprites and the tiles that cover them, double-buffered and drawn at
    25 fps (each picture stands for two game frames). The per-sprite work is
    68000 assembly (`bobs.s`). `blit.c/.h` come from the eloquent-inmates
    engine. It runs with the system's interrupts off.
  - `src/scene.c` — the playfield. Its three buffers hold only the part of the
    map a picture can show, so they are the same size (292K of chip RAM in all)
    for every stage. Across, a new tile column is blitted in over the one that
    left. Down, a map of 32 tile rows (the stages that scroll across) is all in
    the buffer; a taller one (the vertical stages are 128 rows) goes through a
    ring of 16 rows that is stored twice, so that the picture is one unbroken
    piece of memory wherever the ring's seam is.
  - `src/stage.c`, `tools/pack_stage.py` — per-stage loading. A stage's map,
    tiles, front tiles, bobs and palette are one pack file, `stage<n>.pak`, and
    nothing of a stage is linked into the program. `stage_change()` frees the
    stage in memory, all of it, and then loads the one asked for by number, so
    only one is ever in memory (two do not fit in 1MB together with the
    buffers) and the rest of the chip RAM stays free. The display is dark and
    the system has its interrupts back while the file is read (`disk_begin()`,
    `disk_end()`).
  - `src/recording.c` — the demo's data, kept apart from the stages': a
    recording of the arcade playing a stage (`stage<n>.rec`). The demo replays
    stage 1 played by the autopilot, then the attract mode's own demo of stage
    7, which scrolls up as well as across, changing the stage in between.
  - `src/hud.c`, `hudcell.s`, `copper.c` — the HUD: a 256x32 strip of 8x8
    character cells with 32 colours of its own, split from the playfield by the
    copper and shown above it (`-DHUD_BOTTOM`: below it; `-DNOHUD`: not at all).
    Its cells hold the arcade's text words and its colours are the arcade's
    text colours, so the game's HUD code can write to it as it writes to its
    text RAM. It is double-buffered and flipped with the playfield. The
    prototype replays the arcade's HUD, recorded with the gameplay.
  - `tools/convert_stage.py`, `tools/convert_sprites.py` — build a stage's Amiga
    assets from the ROMs and from a recording of the arcade playing it
  - `tools/screenshot.sh`, `tools/compare*.py`, `tools/bench.sh` — check the
    prototype in fs-uae against reference renders of the whole display,
    playfield and HUD (`compare_frame.py` for a frozen frame; `compare_live.py`
    matches screenshots of the running program, to catch tearing and a HUD that
    is out of step with its picture), and time it

## Regenerating the data

From the repository root, with the ROMs in `roms/`:

```sh
mkdir -p out/frames out/stages
python3 -I tools/run1.py roms out/frames 600 60          # boot -> out/frames/boot.state
python3 -I tools/run3.py roms out/frames/play0 out/frames/boot.state 900 900 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/stages.py                               # per-stage palettes
python3 -I tools/run2.py roms out/frames/attract7 out/frames/boot.state 7000 7000   # attract mode, as its stage 7 demo starts
cd amiga && make assets && make run
```

`make assets` converts both stages, records both runs and packs them
(`build/stage1.pak` and `build/stage7.pak`, and the recordings `stage1.rec`
and `stage7.rec`); `COLOURS=16` makes them 16 colours,
and the program is built for the plane count of the packs. Recorded frames are
numbered through the whole replay: 0-1099 are stage 1, 1100-2999 stage 7. The
reference pictures for every odd frame go to `build/refs/` and
`build/hudrefs/`. `tools/bench.sh` times the replay in fs-uae.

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

A change of stage keeps the display dark for 27 video frames, about half a
second, reading from fs-uae's hard drive (`load_frames_*`). The display comes
back on the stage's first complete picture.

## Floppy disk

`make adf` (in `amiga/`) writes `build/oscar.adf`, a bootable 880K disk image
with the program, the two stages and their recordings (687K of it used), for
trying the demo on a real machine with 1MB of chip RAM. It is made from the
ROMs' data, so it stays out of the repository like the rest of `build/`. Write
it to a disk with a Greaseweazle (`gw write --format amiga.amigados
build/oscar.adf`), or boot it in fs-uae at a real drive's speed with `make
run-adf`. The left mouse button quits to the CLI, and `result.txt` is written
to the disk if it is not write-protected.

From a floppy a stage takes about 25 seconds to load (1189 and 1271 video
frames in fs-uae), and the display is dark for that long at the start and at
each change of stage. The timings and the memory figures are the same as from
the hard drive.

The MAME driver (`src/mame/dataeast/oscar.cpp`, `decbac06.cpp`, `decmxc06.cpp`,
`decrmc3.cpp`) is the hardware reference.
