# AGENTS.md

Guidance for AI coding agents working in `oscar-amiga` — a reverse-engineering project and native Amiga OCS port of Data East's *Psycho-Nics Oscar* (1987 arcade), featuring a static MC6809→MC68000 transcoder, all 8 playable stages, 4-channel Paula SFX + BGM, and a 2-disk bootable OFS floppy set.

## Critical Rules

1. **Never commit ROMs or ROM-derived artifacts.**
   `roms/`, `mame/`, `out/`, and `amiga/build/` are gitignored and must remain untracked. Never copy ROM bytes, disassembled ROM code, transcoded assembly, converted graphics, BGM/SFX data, `.pak`, `.rec`, or `.adf` files into tracked files.
2. **Target hardware is a strict 1 MB Chip-only Amiga 500 (Kickstart 1.3, PAL 50 Hz).**
   Always test and size against `--chip_memory=1024 --slow_memory=0` (0 Fast/Slow RAM). Everything runs at **25 fps** double-buffered: 2 video frames (**626 raster lines** total budget) for two 50 Hz arcade logic ticks plus full OCS blitter rendering and split-screen Copper HUD.
3. **Preserve dual-compiler builds (GCC 16.2 default + `vbcc` fallback).**
   C sources compile and link with the full AmigaPorts `m68k-amigaos-gcc` 16.2 SDK (`-mcrt=nix13` for AmigaDOS / ADF, `-nostdlib -lgcc` for WHDLoad) by default, with no `vbcc` or external `NDK_INC` required. Changes to `amiga/src/*.c` and `*.h` must also build cleanly with `make GCC=` (`vbcc` fallback).

## Repository Layout

- `tools/` — Python 3 (`numpy`, `Pillow`) arcade analysis, emulator, and transcoder:
  - `m6809.py`, `oscar_emu.py` — dual-6809 + video hardware reference emulator
  - `dis6809.py`, `autotrace.py`, `covtrace.py`, `annotate.py`, `ramxref.py`, `checklabels.py` — disassembly and coverage analysis
  - `trans6809.py` — static MC6809→MC68000 transcoder for `du10` (main) and `du11` (sub)
  - `run1.py`, `run2.py`, `run3.py`, `stages.py`, `maps.py`, `spawnlist.py`, `enemytypes.py`, `enemysheet.py` — trace/data generators
- `disasm/` — `oscar.sym` (labels/comments only, no ROM code) and machine architecture notes in `disasm/README.md`
- `amiga/Makefile` — build system for `oscar-play`, floppy images, WHDLoad `.lha`, replay harness, and benchmarks
- `amiga/src/` — C and Motorola 68000 assembly (`vasmm68k_mot`) for:
  - **Playable 8-stage port (`oscar-play` / `oscar-whd`)**: `play_main.c`, `game_rt.s`, `sprites_asm.s`, `overlay.c`, `audio.c`, `lzss_asm.s`, plus WHDLoad slave/runtime (`whd_slave.s`, `whd_crt0.s`, `whd_rt.c`, `whd.h`) and shared engine files
  - **Shared OCS engine**: `scene.c`, `stage.c`, `blit.c`, `copper.c`, `hud.c`, `bobs.s`, `hudcell.s`, `assets.s`, `assets_gas.s`, `common.h`, `compiler.h`
  - **2-stage replay & verification harnesses**: `main.c`, `recording.c`, `verify_main.c`
- `amiga/tools/` — asset converters (`convert_stage.py`, `build_stage_sprites.py`, `enemy_spec.py`, `pack_stage.py`, `convert_title.py`, `convert_ending.py`, `hudconv.py`, `extract_bgm.py`, `render_sfx.py`), WHDLoad packager (`make_whdload.py`), sprite/budget verifier (`verify_live_sprites.py`), and FS-UAE test/benchmark scripts (`bench_play.sh`, `bench.sh`, `screenshot.sh`, `compare*.py`)

## Build & Run Commands

All Python scripts are invoked with `python3 -I` (isolated mode). Most `make` commands run from `amiga/`.

### Prerequisites (one-time, from repo root, requires unzipped MAME `oscar` ROMs in `roms/`)

```sh
mkdir -p out/frames out/stages
python3 -I tools/run1.py roms out/frames 600 60
python3 -I tools/stages.py
```

`trans6809.py` also requires `out/cov.pkl` (see `disasm/README.md` for regenerating full coverage traces and `out/*.lst` listings).

### Common `amiga/` Make Targets

```sh
cd amiga
make -j                 # Build oscar-play, title/ending/live1..8.pak, and run verify_live_sprites.py
make run                # Build and boot oscar-play in FS-UAE from hard drive (build/)
make adf                # Build 2-disk bootable OFS floppies (build/oscar-disk1.adf, build/oscar-disk2.adf)
make run-adf            # Build and boot the 2-disk floppy set in FS-UAE at 100% drive speed
make whdload            # Build native WHDLoad v17 package (build/oscar-whdload.lha)
make bench              # Full performance, 8-stage Chip RAM, and wall-clock 25 fps regression gate
BENCH_FAST=1 make bench # Same as make bench, skipping the real-time wall-clock step
make replay             # Build 2-stage replay harness (build/oscar) + reference frames
make bench-replay       # Raster-line benchmark on the 2-stage replay harness
make GCC= all           # Build with vbcc instead of GCC 16.2
make clean              # Remove amiga/build/
```

### Useful `DEFS` Overrides

Pass via `make DEFS="..."` (the Makefile tracks `GCC`, `DEFS`, and `COLOURS` in stamp files and triggers rebuilds automatically):

- `oscar-play`: `-DBENCH`, `-DBENCH_PICS=n`, `-DTEST_ALL_STAGES`, `-DTEST_ATTRACT`, `-DINVINCIBLE`, `-DAUTOPLAY`, `-DSTART_STAGE=n`, `-DFREEZE=n`, `-DSHOW_TITLE`, `-DSHOW_HISCORES`, `-DSHOW_INTRO`, `-DSHOW_ENDING`, `-DSHOW_ENDING_FRAME=n`, `-DSHOW_CREDITS=p`, `-DNOHUD`
- Replay (`oscar`): `-DBENCH`, `-DFREEZE=n`, `-DLOGIC=n`, `-DNOBLIT`, `-DNOPRI`, `-DNOHUD`, `-DLOOP_FIRST=n -DLOOP_END=m -DLOOPS=n`
- Bitplane depth: `COLOURS=32` (default, 5 bitplanes) or `COLOURS=16` (4 bitplanes)

## Architecture & Implementation Invariants

### Dual-Compiler C / 68000 Assembly ABI

- Use `REG("d0", uint16_t x)` from `amiga/src/compiler.h` for register-argument C↔assembly declarations (GCC expects `__asm` after the parameter; vbcc expects `__reg` before).
- Use `COMPILER_BARRIER()` around hardware register writes / interrupt toggles so GCC does not reorder ordinary memory accesses past them.
- **Do not change GCC optimization from `-O2` to `-O3`**: `-O3` increases code size by ~28 KB and causes Stage 1 to run out of 1 MB Chip RAM.
- **Chip RAM hunks & `libnix` tunables**: `m68k-amigaos-ld` requires GNU `as` `.section .datachip`/`.bsschip` (`assets_gas.s`, `--gas` in `extract_bgm.py`/`render_sfx.py`) to set `MEMF_CHIP` (`0x40000000`) on hunks, whereas `vbcc`/`vlink` uses `vasmm68k_mot`'s `data_c`/`bss_c`. Keep `__MEMORY_STEP` and `__BUFSIZE` small under `#ifdef __libnix__` in `play_main.c`/`main.c` so `libnix` doesn't reserve 16 KB+ of Chip RAM at startup.
- `vbcc` does not reliably inline `static inline` functions; keep hot timing/hardware helpers (such as `READ_BEAM_LINE_SAFE`) as macros.
- Keep `vasmm68k_mot` assembly completely free of assembler warnings.

### Amiga OCS Hardware, Interrupts & Timing

- **Beam reading**: Never read `VPOSR`/`VHPOSR` with a single unguarded read across raster line 255→256. Use `READ_BEAM_LINE_SAFE(var)` from `amiga/src/common.h`.
- **Interrupts & disk I/O**: Kickstart OS interrupts are disabled during gameplay, replaced only by the lightweight 50 Hz Level-3 VERTB audio ISR (`audio_vbl_install()` / `audio_vbl_remove()`). Always bracket AmigaDOS file I/O with `disk_begin()` and `disk_end()` (which silence audio, blank display, wait for and release the blitter, and restore OS interrupts).
- **Split Copper HUD**: Standard 256-line PAL display (lines 44–299: 16px top HUD + 2px gap + 220px playfield + 2px gap + 16px bottom HUD) with separate bitplane pointers/palettes so the HUD costs the playfield zero colours.
- **DMA contention**: Blitter and CPU run much faster during vertical blanking than during 5-bitplane fetch lines. Moving CPU bookkeeping out of active display lines materially reduces raster-line usage.

### Memory & Floppy Budgets

- **Single-stage residency**: Only one stage fits in 1 MB Chip RAM alongside display buffers, HUD, and audio. `stage_change()` must free the previous stage completely before allocating the next, leaving zero leaks or fragmentation (the 16 KB runtime H-flip bob cache is pre-allocated alongside display buffers via `scene_init_flip_cache()`).
- **LZSS v4 packs**: Stage packs (`live1..8.pak`) use in-place LZSS compression (`amiga/tools/pack_stage.py` matching `amiga/src/lzss_asm.s`) so decompression requires zero extra Chip RAM.
- **Floppy capacity**: `oscar-disk1.adf` (`Oscar1`: bootblock, `oscar-play`, `title.pak`, `ending.pak`, `live1..4.pak`) and `oscar-disk2.adf` (`Oscar2`: `title.pak`, `ending.pak`, `live5..8.pak`) must fit within standard 880 KB OFS limits.

### Static 6809→68000 Transcoder (`tools/trans6809.py` & `amiga/src/game_rt.s`)

- Fixed register mapping (preserved across main/sub CPUs):
  - `d0.b` = A, `d1.b` = B, `d3.w` = X, `d4.w` = Y, `d5.w` = U
  - `d2`, `d6`, `d7`, `a0`, `a1` = scratch
  - `a2` = active 64-byte ROM page table base (adjusted for `(a2,d2.w)`)
  - `a3` = 6809 S stack pointer inside `oscar_ram`
  - `a4` = `oscar_ram` (`$0000–$3FFF`)
  - `a5` = active packed ROM data base (`_oscar_main_rom` or `_oscar_sub_rom`)
  - `a6` = active `ed09` bank base minus `$4000` (main `$4000–$7FFF`)
- **68000 alignment**: Virtual 6809 16-bit loads/stores may hit odd addresses (e.g. 25-byte `helpers`/`enemy_shots` records) and must use byte operations to avoid 68000 address-error traps.
- **Symbol hygiene**: Changes to `disasm/oscar.sym` must keep 0 bad decodes and 0 code/data overlaps (`python3 -I tools/annotate.py roms main disasm/oscar.sym --cov out/cov.pkl --report`, and similarly for `sub`).
- **Bit-exactness**: Changes to `trans6809.py` or `game_rt.s` must remain bit-exact with `tools/oscar_emu.py`.

## Verification Checklist

Run the relevant checks before finishing changes:

- **Build & sprite/RAM verification**: `cd amiga && make -j` — builds everything and runs `amiga/tools/verify_live_sprites.py` across all 8 stages (checks pixel-exact sprite decoding, runtime H-flips, and per-stage 1 MB floppy Chip RAM limits).
- **Performance & 8-stage regression gate**: `cd amiga && make bench` (or `BENCH_FAST=1 make bench` during iteration) — verifies 0 missing sprites, 0 severe drops (`took4`/`took5` = 0), `vbl/pic <= 2.04`, all 8 stages boot with `chip_free >= 2048`, and real-time 25 fps wall-clock timing. `bench_play.sh` restores the normal `DEFS=""` binary on exit.
- **Floppy packaging check** (when changing binary size, `pack_stage.py`, or asset converters): `cd amiga && make adf` — verify both OFS disks build cleanly with free space remaining.
- **Visual checks** (when changing rendering, copper, HUD, title, or ending): capture screenshots with `amiga/tools/screenshot.sh` (Hyprland + FS-UAE) and compare using `amiga/tools/compare_frame.py` / `compare_live.py` against replay refs (`make replay`).
- **Dual-compiler check** (when editing C/headers/Makefile): `cd amiga && make GCC= all` then restore with `make all`.
