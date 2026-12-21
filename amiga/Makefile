# Oscar OCS display prototype. Same toolchain as eloquent-inmates: vbcc (+kick13),
# NDK 1.3 (NDK_INC), fs-uae. The assets in build/ come from tools/convert_stage.py
# and tools/convert_sprites.py (run from the folder above; see their docstrings).
# DEFS=-DBENCH: play the recording once, write build/result.txt and build/work.txt
#   (every picture's drawing time, by phase) and exit.
# DEFS=-DFREEZE=n: stop on recorded frame n, odd (compare with build/refs/).
# DEFS="-DLOOP_FIRST=n -DLOOP_END=m": play only recorded frames n (odd) up to m.
# DEFS=-DLOGIC=n: burn n raster lines twice per drawn frame, standing in for game logic.
# DEFS=-DNOBLIT: start no blits, to time the CPU's share of the drawing.
# DEFS=-DNOPRI: wait for the blitter without giving it priority, for comparison.
# DEFS=-DHUD_BOTTOM: the HUD strip below the playfield, not above it. DEFS=-DNOHUD: no HUD.
# DEFS=-DOSINT: leave the system's interrupts on while it runs, for comparison.
CONFIG = +kick13
EXE = build/oscar
SRC = src/main.c src/scene.c src/blit.c src/copper.c src/hud.c
OBJ = $(patsubst src/%.c,build/%.o,$(SRC)) build/bobs.o build/hudcell.o build/assets.o
ASSETS = build/stage.bank build/stage.map build/stage.pal build/stage.h build/stage.front build/front.tab build/front.bank build/bobs.bank build/bobs.tab build/replay.bin build/replay.h build/hud.font build/hudplay.bin build/hudfont.h
KICK13 ?= $(HOME)/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom
OPT_scene = -O3
OPT_hud = -O2

# Rebuild when DEFS changes (make only sees timestamps otherwise).
build/defs.stamp: FORCE
	@echo '$(DEFS)' | cmp -s - $@ || echo '$(DEFS)' > $@
FORCE:

.DEFAULT_GOAL := all

# Regenerate the stage and sprite data from the ROMs: `make assets COLOURS=16`
# (or 32). Needs ../roms and the saved states under ../out (see ../README.md).
COLOURS ?= 32
PY ?= python3 -I
assets:
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/play0.state 0 amiga/build $(COLOURS)
	cd .. && $(PY) amiga/tools/convert_sprites.py roms out/frames/play0.state 1100 amiga/build 500
all: $(EXE)
	mkdir -p build/s
	echo sys:oscar > build/s/startup-sequence

$(EXE): $(OBJ)
	vc $(CONFIG) -lamiga -lauto -o $@ $^

build/%.o: src/%.c $(wildcard src/*.h) build/stage.h build/replay.h build/hudfont.h build/defs.stamp
	vc $(CONFIG) -c99 $(OPT_$*) $(DEFS) -c -I$(NDK_INC) -Isrc -Ibuild -o $@ $<

# -DNOBLIT and -DNOPRI in DEFS also reach the assembly.
build/bobs.o: src/bobs.s build/stage.h build/defs.stamp
	vasmm68k_mot -quiet -Fhunk $(if $(findstring NOBLIT,$(DEFS)),-DNOBLIT=1) $(if $(findstring NOPRI,$(DEFS)),-DNOPRI=1) -o $@ $<

build/hudcell.o: src/hudcell.s build/hudfont.h
	vasmm68k_mot -quiet -Fhunk -o $@ $<

build/assets.o: src/assets.s $(ASSETS)
	vasmm68k_mot -quiet -Fhunk -o $@ $<

# The target machine: an A500 with 1MB of chip RAM (A500 Plus, A600, or a late
# A500 with its trapdoor RAM switched to chip), Kickstart 1.3.
FSUAE_ARGS ?= --chip_memory=1024 --slow_memory=0
export FSUAE_ARGS
run: all
	SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --kickstart_file="$(KICK13)" --hard_drive_0=build --automatic_input_grab=0 $(FSUAE_ARGS)

clean:
	rm -f build/*.o $(EXE)

.PHONY: all run clean assets
