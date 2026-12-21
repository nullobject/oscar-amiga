# Disassembly labels

`oscar.sym` names routines, tables and variables in the arcade board's two 6809
programs. It holds addresses, names and comments only. The listings built from it
contain ROM code, so they go to `out/` and are never committed.

## Building the listings

```sh
# what the program really executes and reads: boot, two autopilot plays, the attract mode
python3 -I tools/covtrace.py roms out/cov.pkl - 600
python3 -I tools/covtrace.py roms out/cov.pkl out/frames/boot.state 4000 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/covtrace.py roms out/cov.pkl out/frames/boot.state 4000 coin=700 start=760 play=800 dsw1=BF pattern=mixed
python3 -I tools/covtrace.py roms out/cov.pkl out/frames/boot.state 16000
# the same plays again, ending the stage every 1500 frames to pass through all eight
python3 -I tools/covtrace.py roms out/cov.pkl out/frames/boot.state 14000 coin=700 start=760 play=800 dsw1=BF clear=1500
python3 -I tools/covtrace.py roms out/cov.pkl out/frames/boot.state 14000 coin=700 start=760 play=800 dsw1=BF clear=1500 pattern=mixed

for p in main sub bank0 bank1 bank2 bank3; do
  python3 -I tools/annotate.py roms $p disasm/oscar.sym --cov out/cov.pkl --out out/$p.lst
done
python3 -I tools/annotate.py roms main disasm/oscar.sym --cov out/cov.pkl --report
python3 -I tools/ramxref.py roms disasm/oscar.sym out/cov.pkl 0000 07FF     # who touches each variable
python3 -I tools/checklabels.py roms disasm/oscar.sym out/frames/boot.state 3000 coin=700 start=760 play=800 dsw1=BF
python3 -I tools/spawnlist.py roms disasm/oscar.sym                         # enemy placements per type
python3 -I tools/enemysheet.py roms disasm/oscar.sym out/frames/play0.state out/enemies
```

In a listing, `?` after the address marks an instruction that no traced run
executed. Data blocks say which routines read them, or that nothing did.

## How code and data are told apart

Code is what can be reached from the vectors, through `JMP/JSR [r,table]` jump
tables, from the `ptrs` tables and code labels in `oscar.sym`, and from every
address the emulator executed. Everything else is data. Two rules keep the two
apart: a byte the program read as data (other than by the ROM checksum and copy
loops, which sweep across code) is never a jump table target, and neither is a
byte the symbol file calls data. `annotate.py --report` counts bytes that are
both decoded as code and read as data; it is 0 for both programs.

All 69 indirect `JMP`/`JSR` dispatch tables across both programs are now
resolved with exact counts in `oscar.sym`, and there are 0 bad decodes and 0
code/data overlaps in both `main` and `sub`. About half of `main`'s
instructions and 31% of `sub`'s have been executed dynamically. The
stage-skipping runs pass through all eight stages, though the autopilot does
not get far into each, so most enemy types beyond stage 1 are reached
statically through their jump tables.

## The machine, as far as it is labelled

Two CPUs share RAM 0000-1FFF. The **main** CPU owns the video hardware: it moves
the player and the player's shots, scrolls, draws the map edges, builds the
sprite list and tests collisions with the player. The **sub** CPU has no video
access: it spawns and moves the enemies, their shots, the lifts and the sparks,
and tests the player's shots against the enemies. Bank ROM ed09 (4000-7FFF on
main) is map data only.

### Frame (`frame` on main, `irq_frame` on sub)

| main | sub |
| --- | --- |
| `sub_cmd` = 0, raise the sub IRQ | wait for `sub_cmd` = 1 |
| `player_update` (movement, then `scroll_follow`) | |
| `sub_cmd` = 1 | `spawn`, `enemies_update`, `enemy_shots_update`, `lifts_update`, `sparks_update` |
| `area_advance`, `shots_fire`, `helpers_update`, `helpers_fire`, `shots_update`, `map_edges` | `sub_ack` = 1 |
| wait for `sub_ack` >= 1, `sprites_build`, `vblank_wait` | `shots_hit_enemies` |
| `hit_enemies`, `hit_enemy_shots` | `sub_ack` = 2 |
| wait for `sub_ack` = 2, `input_read` | |

### Object tables

| label | address | records | owner |
| --- | --- | --- | --- |
| `helpers` | 009F | 3 x 25 | main |
| `shots` | 00EA | 3 x 24 | main; sub tests them against enemies |
| `bombs` | 0132 | 2 x 24 | main |
| `helper_shots` | 0162 | 3 x 24 | main |
| `enemy_shots` | 01AA | 12 x 25 | sub; main draws and tests against the player |
| `enemies` | 02D6 | 17 x 30 | sub (44 types); main draws and tests against shots and player |
| `lifts` | 04D4 | 11 x 19 | sub, stages 4-7 |
| `sparks` | 05D2 | 16 bytes each | sub |

Byte 0 of every record is its flags: 80 in use, 40 dying (the death animation
runs on a counter and then frees the record), 08 hidden, 04 pickup (a killed enemy
that carried an item turns into the item: `pickup_tab` on byte 2 takes over from the type routine). Byte 1 is
the type.

`shots` and `enemy_shots`: 2-4 world Y (16.8), 5-7 world X, 8-9 screen Y, 10-11
screen X, 12-13 Y speed (8.8), 14-15 X speed, 20/21 animation and death counters.

`enemies`: 2 the item it carries (0 = none), 3-5 world Y, 6-8 world X, 9-10 screen Y, 11-12 screen X,
13-14 Y speed, 15-16 X speed, 22 death counter; the rest is per type.

Screen position = (scroll + 256 - world position) & 511 on both axes, which is
the value the sprite hardware wants (it draws at 240 minus that).
`checklabels.py` confirms this for the player and every live shot, enemy shot
and enemy over a 3000-frame play.

### Sprite list (`sprites_build`)

Rebuilt from scratch every frame into `sprite_ram`, 8 bytes an entry, in a fixed
order that is also the drawing priority: lifts, enemy shots, enemies, shots,
bombs, helper shots and helpers behind the player, the player, helper shots and
helpers in front, sparks. Word 0 is 8000 | size and flip bits | screen Y, word 1
the sprite code, word 2 colour << 12 | screen X. `sprites_now` counts entries;
entries left from the previous frame (`sprites_prev`) are cleared. Enemies are
drawn by one routine per type (`enemy_draw_tab`, `enemy_dying_draw_tab`).
`vblank_wait` latches the list with a write to SPRITE_DMA.

### Scrolling

`scroll_y` (84) and `scroll_x` (87) are 16.8 fixed point. `scroll_follow` moves
them so the player stays between the margins of the stage record and inside its
scroll limits, then derives the player's screen position. `player_update` keeps
the previous values in `scroll_y_prev` / `scroll_x_prev`, and `map_edges` uses
the difference to draw the newly uncovered tile column or row through one of
four routines chosen by `scroll_mode`. `vblank_wait` writes the two words to the
BAC06 scroll registers. `stage_load` and `map_draw_full` set up an area: 32-byte
record at `stage_records`, then the whole 4 x 256-cell tilemap.

### Enemy placement and types

`spawn_lists` (sub) holds, per stage, one list for each 256-pixel strip along the
scroll axis: a count, then Y / 8, X / 8, flags and carried item, type for each
enemy. `spawn_from_list` starts an entry in a free `enemies` record when the
scroll edge (`spawn_edge`) reaches its cell. `tools/spawnlist.py` decodes the
lists, `tools/enemytypes.py` watches the table during a run, and
`tools/enemysheet.py` puts one enemy of each type on screen, measures it and
saves a picture to `out/`. The 44 update and draw routines are labelled
`enemy_NN_update` / `enemy_NN_draw` with where each type is placed; they still
need names that say what each enemy is. Types 0E, 0F, 21, 23, 24, 25 and 26 draw
6 to 23 sprite entries and are the bosses or their parts.

Enemies test the ground through `terrain_at`, which reads `terrain_map`: a
coarse solid/empty map of the stage, 32 bytes a row, copied to shared RAM by
`terrain_load` at stage setup.
