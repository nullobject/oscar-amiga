# Oscar OCS display prototype. Same toolchain as eloquent-inmates: vbcc (+kick13),
# NDK 1.3 (NDK_INC), fs-uae. The stages' pack files in build/, and the demo's
# recordings, come from tools/convert_stage.py, tools/convert_sprites.py and
# tools/pack_stage.py (see their docstrings). The engine loads a stage's pack
# when the stage starts, in place of the stage before.
# DEFS=-DBENCH: play the replay once, write build/result.txt and build/work.txt
#   (every picture's drawing time, by phase) and exit.
# DEFS=-DFREEZE=n: stop on recorded frame n, odd (compare with build/refs/). Frames are
#   numbered through the whole replay: 0-1099 are stage 1, 1100-2999 stage 7.
# DEFS="-DLOOP_FIRST=n -DLOOP_END=m": play only recorded frames n (odd) up to m.
# DEFS=-DLOOPS=n: play it n times, then write build/result.txt and exit.
# DEFS=-DLOGIC=n: burn n raster lines twice per drawn frame, standing in for game logic.
# DEFS=-DNOBLIT: start no blits, to time the CPU's share of the drawing.
# DEFS=-DNOPRI: wait for the blitter without giving it priority, for comparison.
# DEFS=-DHUD_BOTTOM: the HUD strip below the playfield, not above it. DEFS=-DNOHUD: no HUD.
# DEFS=-DOSINT: leave the system's interrupts on while it runs, for comparison.
CONFIG = +kick13
EXE = build/oscar
SRC = src/main.c src/scene.c src/stage.c src/recording.c src/blit.c src/copper.c src/hud.c
OBJ = $(patsubst src/%.c,build/%.o,$(SRC)) build/bobs.o build/hudcell.o build/assets.o
PACKS = build/stage1.pak build/stage7.pak build/stage1.rec build/stage7.rec
KICK13 ?= $(HOME)/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom
OPT_scene = -O3
OPT_hud = -O2

# Rebuild when DEFS changes (make only sees timestamps otherwise).
build/defs.stamp: FORCE
	@echo '$(DEFS)' | cmp -s - $@ || echo '$(DEFS)' > $@
FORCE:

.DEFAULT_GOAL := all

# Regenerate the stages' data from the ROMs: `make assets COLOURS=16` (or 32).
# Needs ../roms and the saved states under ../out (see ../README.md). The replay
# is stage 1 played by the autopilot (recorded frames 0-1099), then the attract
# mode's own demo of stage 7 (1100-2999).
COLOURS ?= 32
PY ?= python3 -I
assets:
	rm -rf build/refs build/hudrefs
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/play0.state 0 amiga/build/stage1 $(COLOURS)
	cd .. && $(PY) amiga/tools/convert_sprites.py roms out/frames/play0.state 1100 amiga/build/stage1 500 0
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/attract7.state 6 amiga/build/stage7 $(COLOURS) 1930 none
	cd .. && $(PY) amiga/tools/convert_sprites.py roms out/frames/attract7.state 1900 amiga/build/stage7 30 1100 none
	$(PY) tools/pack_stage.py build/stage1 build/stage1.pak
	$(PY) tools/pack_stage.py build/stage7 build/stage7.pak
all: $(EXE) $(PACKS) build/s/startup-sequence
$(PACKS) build/config.h build/config.inc build/hud.font build/hudfont.h:
	@echo "$@ is missing: run 'make assets' first (see ../README.md)"; false
build/s/startup-sequence:
	mkdir -p build/s
	echo sys:oscar > $@

$(EXE): $(OBJ)
	vc $(CONFIG) -lamiga -lauto -o $@ $^

build/%.o: src/%.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	vc $(CONFIG) -c99 $(OPT_$*) $(DEFS) -c -I$(NDK_INC) -Isrc -Ibuild -o $@ $<

# -DNOBLIT and -DNOPRI in DEFS also reach the assembly.
build/bobs.o: src/bobs.s build/config.inc build/defs.stamp
	vasmm68k_mot -quiet -Fhunk $(if $(findstring NOBLIT,$(DEFS)),-DNOBLIT=1) $(if $(findstring NOPRI,$(DEFS)),-DNOPRI=1) -o $@ $<

build/hudcell.o: src/hudcell.s build/hudfont.h
	vasmm68k_mot -quiet -Fhunk -o $@ $<

build/assets.o: src/assets.s build/hud.font
	vasmm68k_mot -quiet -Fhunk -o $@ $<

# The target machine: an A500 with 1MB of chip RAM (A500 Plus, A600, or a late
# A500 with its trapdoor RAM switched to chip), Kickstart 1.3.
FSUAE_ARGS ?= --chip_memory=1024 --slow_memory=0
export FSUAE_ARGS
run: all
	SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --kickstart_file="$(KICK13)" --hard_drive_0=build --automatic_input_grab=0 $(FSUAE_ARGS)

# A bootable floppy image for a real machine (1MB of chip RAM), the way
# eloquent-inmates makes its own. It holds data converted from the ROMs: keep it
# out of the repository (build/ is ignored). Write it to a disk with a
# Greaseweazle: `gw write --format amiga.amigados build/oscar.adf`.
# `make run-adf` boots it in fs-uae at a real drive's speed.
ADF = build/oscar.adf
adf: all
	rm -f $(ADF)
	xdftool $(ADF) create + format "Oscar" ofs + boot install
	xdftool $(ADF) write $(EXE) oscar
	xdftool $(ADF) makedir s
	xdftool $(ADF) write build/s/startup-sequence s/startup-sequence
	for f in $(PACKS); do xdftool $(ADF) write $$f $$(basename $$f) || exit 1; done
	xdftool $(ADF) info

run-adf: adf
	SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --kickstart_file="$(KICK13)" --floppy_drive_0=$(ADF) --floppy_drive_speed=100 --automatic_input_grab=0 $(FSUAE_ARGS)

clean:
	rm -f build/*.o $(EXE) $(ADF)

.PHONY: all run clean assets adf run-adf
