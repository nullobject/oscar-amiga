# Psycho-Nics Oscar — Amiga OCS port (AmigaPorts m68k-amigaos-gcc 16.2 or vbcc fallback, vasmm68k_mot, fs-uae).
# Run `make help` for targets.
#
# Common overrides:
#   COLOURS=32 (default) or 16 (5-bitplane vs 4-bitplane)
#   DEFS=...   extra C/asm defines:
#     oscar-play: -DBENCH, -DTEST_ALL_STAGES, -DTEST_ATTRACT, -DDEBUG_KEYS, -DINVINCIBLE, -DAUTOPLAY, -DNOHUD
#     replay:     -DBENCH, -DFREEZE=n, -DLOOP_FIRST=n -DLOOP_END=m, -DLOOPS=n,
#                 -DLOGIC=n, -DNOBLIT, -DNOPRI, -DNOHUD, -DOSINT
#   GCC=...    the m68k-amigaos-gcc to compile & link with; empty (make GCC=) for vbcc
#   FSUAE_ARGS / PLAY_FSUAE_ARGS / KICK13

CONFIG = +kick13
COLOURS ?= 32
BPP = $(if $(filter 16,$(COLOURS)),4,5)
PY ?= python3 -I
KICK13 ?= $(HOME)/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom

# The target machine: an A500 with 1MB of chip RAM (A500 Plus, A600, or a late
# A500 with its trapdoor RAM switched to chip), Kickstart 1.3.
FSUAE_ARGS ?= --chip_memory=1024 --slow_memory=0
PLAY_FSUAE_ARGS ?= $(FSUAE_ARGS)
export FSUAE_ARGS

# Full AmigaPorts m68k-amigaos-gcc SDK (includes GCC 16.2, libnix, NDK 1.3, vasmm68k_mot).
# Pass GCC= (empty) to build with vbcc instead.
GCC ?= $(firstword \
         $(wildcard $(HOME)/.local/opt/m68k-amigaos-gcc/bin/m68k-amigaos-gcc) \
         $(wildcard /opt/amiga/bin/m68k-amigaos-gcc) \
         m68k-amigaos-gcc)
GCC_BIN := $(if $(findstring /,$(GCC)),$(dir $(GCC)),)
VASM ?= $(firstword $(wildcard $(GCC_BIN)vasmm68k_mot) vasmm68k_mot)
AS68K ?= $(firstword $(wildcard $(GCC_BIN)m68k-amigaos-as) m68k-amigaos-as)

# Only used by vbcc fallback builds (make GCC=).
VBCC ?= /opt/amiga/vbcc

ifeq ($(GCC),)
export VBCC
CC68K = vc
CFLAGS = $(CONFIG) -c99
OPT_scene = -O3
OPT_hud = -O2 -size
OPT_blit = -O2
OPT_copper = -O2 -size
OPT_live = -O2 -size
INCLUDES = -I$(NDK_INC) -Isrc -Ibuild
CHIP_GAS =
LINK_DOS = vc $(CONFIG) -lamiga -lauto -o $@ $^
LINK_WHD = $(VBCC)/bin/vlink -bamigahunk -s -o $@ $^ -L$(VBCC)/targets/m68k-kick13/lib -lvc
else
CC68K = $(GCC)
# Not -O3: the program gets 28K bigger, and stage 1 no longer fits in 1MB.
CFLAGS = -m68000 -mcrt=nix13 -std=gnu11 -O2 -fomit-frame-pointer -fno-strict-aliasing -Wno-endif-labels -fno-tree-loop-distribute-patterns
WHD_CFLAGS = $(CFLAGS) -ffreestanding -fno-builtin
INCLUDES = -Isrc -Ibuild
CHIP_GAS = --gas
LINK_DOS = $(GCC) -m68000 -mcrt=nix13 -s -o $@ $^
LINK_WHD = $(GCC) -m68000 -nostdlib -nostartfiles -s -o $@ $^ -lgcc
endif
COMPILE = $(CC68K) $(CFLAGS)
WHD_COMPILE = $(CC68K) $(if $(GCC),$(WHD_CFLAGS),$(CFLAGS))

.DEFAULT_GOAL := all

# Rebuild when GCC, DEFS or COLOURS changes (make only sees timestamps otherwise).
build/defs.stamp: FORCE
	@mkdir -p build
	@command -v $(CC68K) > /dev/null || { echo "No C compiler: $(CC68K) not found. Install AmigaPorts m68k-amigaos-gcc (see README.md), or use make GCC=/path/to/m68k-amigaos-gcc, or make GCC= for vbcc" >&2; exit 1; }
	@echo 'GCC=$(GCC) $(DEFS)' | cmp -s - $@ || echo 'GCC=$(GCC) $(DEFS)' > $@
build/compiler.stamp: FORCE
	@mkdir -p build
	@echo '$(if $(GCC),gcc,vbcc)' | cmp -s - $@ || echo '$(if $(GCC),gcc,vbcc)' > $@
build/colours.stamp: FORCE
	@mkdir -p build
	@echo '$(COLOURS)' | cmp -s - $@ || echo '$(COLOURS)' > $@
FORCE:

# ---- Shared config, HUD font, and core engine objects ----
build/config.h build/config.inc &: build/colours.stamp
	@mkdir -p build
	@printf '#define NB_BPP %s\n' $(BPP) > build/config.h
	@printf 'NB_BPP equ %s\n' $(BPP) > build/config.inc

build/hud.font build/hudfont.h build/hudfont.inc &: tools/hudconv.py ../tools/oscar_emu.py ../roms/ed00
	@mkdir -p build
	cd .. && $(PY) amiga/tools/hudconv.py roms amiga/build

build/%.o: src/%.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(COMPILE) $(OPT_$*) $(DEFS) -c $(INCLUDES) -o $@ $<

# -DNOBLIT and -DNOPRI in DEFS also reach the assembly.
build/bobs.o: src/bobs.s build/config.inc build/defs.stamp
	$(VASM) -quiet -Fhunk $(if $(findstring NOBLIT,$(DEFS)),-DNOBLIT=1) $(if $(findstring NOPRI,$(DEFS)),-DNOPRI=1) -o $@ $<

build/hudcell.o: src/hudcell.s build/hudfont.inc
	$(VASM) -quiet -Fhunk -o $@ $<

ifeq ($(GCC),)
build/assets.o: src/assets.s build/hud.font build/compiler.stamp
	$(VASM) -quiet -Fhunk -o $@ $<
else
build/assets.o: src/assets_gas.s build/hud.font build/compiler.stamp
	$(AS68K) -m68000 -o $@ $<
endif

# ---- Playable 8-stage port (oscar-play) ----
PLAY_EXE = build/oscar-play
PLAY_OBJ = build/play_main.o build/live_stage.o build/lzss_asm.o build/sprites_asm.o build/audio.o build/sfx_data.o build/bgm_waves.o build/overlay.o \
           build/scene.o build/blit.o build/copper.o build/hud.o \
           build/bobs.o build/hudcell.o build/assets.o \
           build/trans/game_rt.o build/trans/game_main.o build/trans/game_sub.o

build/trans/game_main.s build/trans/game_sub.s &: ../tools/trans6809.py ../disasm/oscar.sym ../out/cov.pkl
	mkdir -p build/trans
	cd .. && $(PY) tools/trans6809.py roms disasm/oscar.sym out/cov.pkl amiga/build/trans

build/trans/game_main.o: build/trans/game_main.s
	$(VASM) -quiet -nosym -opt-allbra -Fhunk -o $@ $<

build/trans/game_sub.o: build/trans/game_sub.s
	$(VASM) -quiet -nosym -opt-allbra -Fhunk -o $@ $<

build/trans/game_rt.o: src/game_rt.s
	mkdir -p build/trans
	$(VASM) -quiet -nosym -DLIVE_GAME=1 -Fhunk -o $@ $<

build/live_stage.o: src/stage.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(COMPILE) $(OPT_live) -DLIVE_GAME $(DEFS) -c $(INCLUDES) -o $@ $<

build/play_main.o: src/play_main.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(COMPILE) $(OPT_live) -DLIVE_GAME $(DEFS) -c $(INCLUDES) -o $@ $<

build/bgm_data.h build/bgm_waves.s &: tools/extract_bgm.py ../roms/ed12 build/compiler.stamp
	@mkdir -p build
	cd .. && $(PY) amiga/tools/extract_bgm.py $(CHIP_GAS) roms/ed12 amiga/build/bgm_data.h amiga/build/bgm_waves.s

build/bgm_waves.o: build/bgm_waves.s build/compiler.stamp
	$(if $(GCC),$(AS68K) -m68000 -o $@ $<,$(VASM) -quiet -nosym -Fhunk -o $@ $<)

build/sfx_data.s build/sfx_data.h &: tools/render_sfx.py ../roms/ed12 build/compiler.stamp
	@mkdir -p build
	cd .. && $(PY) amiga/tools/render_sfx.py $(CHIP_GAS) roms/ed12 amiga/build/sfx_data.s amiga/build/sfx_data.h

build/sfx_data.o: build/sfx_data.s build/compiler.stamp
	$(if $(GCC),$(AS68K) -m68000 -o $@ $<,$(VASM) -quiet -nosym -Fhunk -o $@ $<)

build/audio.o: src/audio.c $(wildcard src/*.h) build/config.h build/hudfont.h build/bgm_data.h build/sfx_data.h build/defs.stamp
	$(COMPILE) $(OPT_live) -DLIVE_GAME $(DEFS) -c $(INCLUDES) -o $@ $<

build/overlay.o: src/overlay.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(COMPILE) $(OPT_live) -DLIVE_GAME $(DEFS) -c $(INCLUDES) -o $@ $<

build/sprites_asm.o: src/sprites_asm.s
	@mkdir -p build
	$(VASM) -quiet -nosym -opt-allbra -Fhunk -o $@ $<

build/lzss_asm.o: src/lzss_asm.s
	@mkdir -p build
	$(VASM) -quiet -nosym -opt-allbra -Fhunk -o $@ $<

$(PLAY_EXE): $(PLAY_OBJ)
	$(LINK_DOS)

LIVE_PACKS = build/live1.pak build/live2.pak build/live3.pak build/live4.pak \
             build/live5.pak build/live6.pak build/live7.pak build/live8.pak
LIVE_ASSET_TOOLS = tools/convert_stage.py tools/build_stage_sprites.py tools/enemy_spec.py \
                   tools/hudconv.py tools/pack_stage.py ../tools/oscar_emu.py \
                   ../tools/annotate.py ../tools/dis6809.py

build/live%.pak: $(LIVE_ASSET_TOOLS) ../out/stages/stagepal.pkl build/colours.stamp | build/config.h build/hud.font
	mkdir -p build/live_stage$*
	@echo "=== Building live$*.pak (stage $$(($* - 1))) ==="
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl pkl $$(($* - 1)) amiga/build/live_stage$* $(COLOURS)
	cd .. && $(PY) amiga/tools/build_stage_sprites.py roms out/stages/stagepal.pkl pkl $$(($* - 1)) amiga/build/live_stage$*
	$(PY) tools/pack_stage.py build/live_stage$* $@

build/live-verify.stamp: $(LIVE_PACKS) src/scene.c tools/verify_live_sprites.py tools/enemy_spec.py tools/build_stage_sprites.py ../tools/oscar_emu.py
	cd .. && $(PY) amiga/tools/verify_live_sprites.py roms out/stages/stagepal.pkl amiga/build
	@touch $@

build/title.pak: tools/convert_title.py ../tools/oscar_emu.py build/colours.stamp
	@mkdir -p build
	cd .. && $(PY) amiga/tools/convert_title.py roms amiga/build/title.pak $(COLOURS) out/frames/boot.state

build/ending.pak: tools/convert_ending.py tools/convert_title.py tools/extract_bgm.py ../tools/oscar_emu.py ../roms/ed12 build/colours.stamp
	@mkdir -p build
	cd .. && $(PY) amiga/tools/convert_ending.py roms amiga/build/ending.pak $(COLOURS) out/frames/boot.state

all: $(PLAY_EXE) build/title.pak build/ending.pak $(LIVE_PACKS) build/live-verify.stamp

run: all
	mkdir -p build/s
	echo sys:oscar-play > build/s/startup-sequence
	SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --kickstart_file="$(KICK13)" --hard_drive_0=build --automatic_input_grab=0 $(PLAY_FSUAE_ARGS)

# Two-disk bootable OFS floppy set for oscar-play (LZSS-compressed live1..8.pak):
#   Disk 1 (Oscar1): Boot + oscar-play + title/ending + Stages 1-4 (~745K)
#   Disk 2 (Oscar2): title/ending + Stages 5-8 (~515K)
PLAY_ADF1 = build/oscar-disk1.adf
PLAY_ADF2 = build/oscar-disk2.adf
adf: all
	rm -f $(PLAY_ADF1) $(PLAY_ADF2)
	mkdir -p build/s
	echo sys:oscar-play > build/s/startup-sequence
	xdftool $(PLAY_ADF1) create + format "Oscar1" ofs + boot install
	xdftool $(PLAY_ADF1) write $(PLAY_EXE) oscar-play
	xdftool $(PLAY_ADF1) write build/title.pak title.pak
	xdftool $(PLAY_ADF1) write build/ending.pak ending.pak
	xdftool $(PLAY_ADF1) makedir s
	xdftool $(PLAY_ADF1) write build/s/startup-sequence s/startup-sequence
	for n in 1 2 3 4; do xdftool $(PLAY_ADF1) write build/live$$n.pak live$$n.pak || exit 1; done
	xdftool $(PLAY_ADF1) info
	xdftool $(PLAY_ADF2) create + format "Oscar2" ofs
	xdftool $(PLAY_ADF2) write build/title.pak title.pak
	xdftool $(PLAY_ADF2) write build/ending.pak ending.pak
	for n in 5 6 7 8; do xdftool $(PLAY_ADF2) write build/live$$n.pak live$$n.pak || exit 1; done
	xdftool $(PLAY_ADF2) info

run-adf: adf
	SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --kickstart_file="$(KICK13)" --floppy_drive_0=$(PLAY_ADF1) --floppy_drive_1=$(PLAY_ADF2) --floppy_drive_speed=100 --automatic_input_grab=0 $(PLAY_FSUAE_ARGS)

# ---- Native WHDLoad v17 package (no Kickstart ROM required) ----
WHD_SLAVE = build/PsychoNicsOscar.slave
WHD_EXE = build/oscar-whd
WHD_LHA = build/oscar-whdload.lha
WHD_OBJ = build/whd_crt0.o build/whd_rt.o build/whd_play_main.o build/live_stage.o build/lzss_asm.o build/sprites_asm.o \
          build/whd_audio.o build/sfx_data.o build/bgm_waves.o build/overlay.o \
          build/scene.o build/blit.o build/copper.o build/hud.o \
          build/bobs.o build/hudcell.o build/assets.o \
          build/trans/game_rt.o build/trans/game_main.o build/trans/game_sub.o

build/whd_crt0.o: src/whd_crt0.s
	@mkdir -p build
	$(VASM) -quiet -nosym -Fhunk -o $@ $<

build/whd_rt.o: src/whd_rt.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(WHD_COMPILE) $(OPT_live) -DLIVE_GAME -DWHDLOAD $(DEFS) -c $(INCLUDES) -o $@ $<

build/whd_play_main.o: src/play_main.c $(wildcard src/*.h) build/config.h build/hudfont.h build/defs.stamp
	$(WHD_COMPILE) $(OPT_live) -DLIVE_GAME -DWHDLOAD $(DEFS) -c $(INCLUDES) -o $@ $<

build/whd_audio.o: src/audio.c $(wildcard src/*.h) build/config.h build/hudfont.h build/bgm_data.h build/sfx_data.h build/defs.stamp
	$(WHD_COMPILE) $(OPT_live) -DLIVE_GAME -DWHDLOAD $(DEFS) -c $(INCLUDES) -o $@ $<

$(WHD_SLAVE): src/whd_slave.s
	@mkdir -p build
	$(VASM) -quiet -nosym -Fhunkexe -o $@ $<

$(WHD_EXE): $(WHD_OBJ)
	$(LINK_WHD)

$(WHD_LHA): $(WHD_SLAVE) $(WHD_EXE) build/title.pak build/ending.pak $(LIVE_PACKS) build/live-verify.stamp tools/make_whdload.py
	$(PY) tools/make_whdload.py build $@

whdload: $(WHD_LHA)

bench: all
	./tools/bench_play.sh

# Regenerate Arcade-vs-Amiga visual tile & sprite atlases in ../out/atlas/ (pass STAGE=1..8 for one stage).
atlas: $(LIVE_PACKS) tools/atlas.py tools/enemy_spec.py tools/build_stage_sprites.py
	cd .. && $(PY) amiga/tools/atlas.py roms out/stages/stagepal.pkl amiga/build out/atlas $(STAGE)

# ---- 2-stage replay harness (renderer benchmarks + pixel-exact visual regression) ----
REPLAY_EXE = build/oscar
REPLAY_SRC = src/main.c src/scene.c src/stage.c src/recording.c src/blit.c src/copper.c src/hud.c
REPLAY_OBJ = $(patsubst src/%.c,build/%.o,$(REPLAY_SRC)) build/bobs.o build/hudcell.o build/assets.o
REPLAY_PACKS = build/stage1.pak build/stage7.pak build/stage1.rec build/stage7.rec

ASSET_TOOLS = tools/convert_stage.py tools/convert_sprites.py tools/hudconv.py tools/pack_stage.py ../tools/oscar_emu.py
build/stage1.pak build/stage1.rec &: $(ASSET_TOOLS) ../out/stages/stagepal.pkl ../out/frames/play0.state build/colours.stamp | build/config.h build/hud.font
	mkdir -p build/stage1
	rm -rf build/refs build/hudrefs
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/play0.state 0 amiga/build/stage1 $(COLOURS)
	cd .. && $(PY) amiga/tools/convert_sprites.py roms out/frames/play0.state 1100 amiga/build/stage1 500 0
	$(PY) tools/pack_stage.py build/stage1 build/stage1.pak

build/stage7.pak build/stage7.rec &: $(ASSET_TOOLS) ../out/stages/stagepal.pkl ../out/frames/attract7.state build/colours.stamp | build/stage1.pak
	mkdir -p build/stage7
	cd .. && $(PY) amiga/tools/convert_stage.py roms out/stages/stagepal.pkl out/frames/attract7.state 6 amiga/build/stage7 $(COLOURS) 1930 none
	cd .. && $(PY) amiga/tools/convert_sprites.py roms out/frames/attract7.state 1900 amiga/build/stage7 30 1100 none
	$(PY) tools/pack_stage.py build/stage7 build/stage7.pak

$(REPLAY_EXE): $(REPLAY_OBJ)
	$(LINK_DOS)

replay: $(REPLAY_EXE) $(REPLAY_PACKS)
	@mkdir -p build/s
	@echo sys:oscar > build/s/startup-sequence

bench-replay:
	./tools/bench.sh

clean:
	rm -rf build

help:
	@echo "Targets:"
	@echo "  all          Build oscar-play, title/ending/stage1-8 packs, and verify sprites (default)"
	@echo "  run          Build and boot oscar-play in fs-uae (HD)"
	@echo "  adf          Build 2-disk bootable OFS floppy set (oscar-disk1.adf + oscar-disk2.adf)"
	@echo "  run-adf      Build and boot the 2-disk floppy set in fs-uae"
	@echo "  whdload      Build native WHDLoad v17 package (build/oscar-whdload.lha)"
	@echo "  bench        Run full oscar-play performance & FPS regression gates (BENCH_FAST=1 skips wall-clock)"
	@echo "  atlas        Generate Arcade-vs-Amiga sprite, tile/front-mask, and stage atlases in ../out/atlas/ (STAGE=n optional)"
	@echo "  replay       Build 2-stage replay harness (oscar + stage1/7 packs & refs) for visual regression"
	@echo "  bench-replay Run renderer-only raster-line benchmark on the 2-stage replay"
	@echo "  clean        Remove build/"
	@echo "Compiler: $(or $(GCC),vbcc). GCC=/path/to/m68k-amigaos-gcc chooses another, GCC= (empty) is vbcc"

.PHONY: all run adf run-adf whdload bench atlas replay bench-replay clean help
