#!/usr/bin/env bash
# Automated performance & real-FPS regression gate for oscar-play on a 1 MB Chip-only A500.
# Runs:
#   1. Stage 1 BENCH (550 pictures, warp) — checks hardware vbl_frames, drops, sprites
#   2. All 8 Stages TEST_ALL_STAGES (480 pictures, warp) — checks all 8 stages & Chip RAM floor
#   3. Real-time wall-clock FPS sanity check (--warp_mode=0, 50 vs 200 pictures)
#      Set BENCH_FAST=1 to skip step 3.
# Always rebuilds standard playable build/oscar-play (DEFS="") on exit.
set -euo pipefail

cd "$(dirname "$0")/.."
KICK="${FSUAE_KICKSTART:-$HOME/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom}"
FS_ARGS="${PLAY_FSUAE_ARGS:-${FSUAE_ARGS:---chip_memory=1024 --slow_memory=0}}"
EXTRA_DEFS="${BENCH_DEFS:-}"
MAX_VBL_PER_PIC="${MAX_VBL_PER_PIC:-2.04}"
MIN_CHIP_FREE="${MIN_CHIP_FREE:-2048}"

cur_pid=""
cleanup() {
  [ -n "$cur_pid" ] && kill "$cur_pid" 2>/dev/null || true
  make -s all DEFS="" >/dev/null 2>&1 || true
  mkdir -p build/s
  echo sys:oscar-play > build/s/startup-sequence
}
trap cleanup EXIT

run_play() {
  local defs="$1" warp="$2" timeout_s="${3:-90}"
  make -s all DEFS="$defs" >/dev/null
  mkdir -p build/s
  echo sys:oscar-play > build/s/startup-sequence
  rm -f build/play_result.txt
  local wflag=""
  [ "$warp" = "1" ] && wflag="--warp_mode=1"
  local t0
  t0=$(date +%s%N)
  SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-x11}" fs-uae --amiga_model=A500 --kickstart_file="$KICK" \
    --hard_drive_0=build --automatic_input_grab=0 --fullscreen=0 \
    $FS_ARGS $wflag >build/fsuae.log 2>&1 &
  cur_pid=$!
  local t1=0
  local ticks=$((timeout_s * 5))
  for _ in $(seq 1 "$ticks"); do
    if [ -s build/play_result.txt ]; then
      t1=$(date +%s%N)
      sleep 0.2
      break
    fi
    sleep 0.2
  done
  kill "$cur_pid" 2>/dev/null || true
  wait "$cur_pid" 2>/dev/null || true
  cur_pid=""
  if [ ! -s build/play_result.txt ]; then
    echo "FAIL: no build/play_result.txt produced for DEFS='$defs'" >&2
    if [ -s build/fsuae.log ]; then
      echo "--- tail build/fsuae.log ---" >&2
      tail -n 40 build/fsuae.log >&2
    fi
    exit 1
  fi
  LAST_SEC=$(python3 -c "print(f'{($t1 - $t0)/1e9:.3f}')")
}

check_result() {
  local label="$1" expect_pics="$2" check_stages="${3:-0}"
  python3 - "$label" "$expect_pics" "$check_stages" "$MAX_VBL_PER_PIC" "$MIN_CHIP_FREE" <<'PY'
import re, sys

label, expect_pics, check_stages, max_vpp, min_chip = (
    sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5])
)
txt = open("build/play_result.txt").read()
print(f"=== {label} ===")
print(txt.strip())

def grab(pat, required=True):
    m = re.search(pat, txt)
    if not m:
        if required:
            sys.exit(f"FAIL [{label}]: missing pattern {pat}")
        return None
    return [int(x) for x in m.groups()]

pics, ticks, bobs, missing = grab(r"pictures (\d+) ticks (\d+) bobs_sum (\d+).*?missing_sprites (\d+)")
dropped = grab(r"dropped (\d+)", required=False)
flip_fails = grab(r"flip_fails (\d+)", required=False)
t2, t3, t4, t5, vbl = grab(r"took2 (\d+) took3 (\d+) took4 (\d+) took5 (\d+) vbl_frames (\d+)")

errs = []
if pics != expect_pics:
    errs.append(f"pictures={pics} != {expect_pics}")
if missing != 0:
    errs.append(f"missing_sprites={missing}")
if dropped and dropped[0] != 0:
    errs.append(f"dropped={dropped[0]}")
if flip_fails and flip_fails[0] != 0:
    errs.append(f"flip_fails={flip_fails[0]}")
if t4 != 0 or t5 != 0:
    errs.append(f"severe drops: took4={t4} took5={t5}")
expected_vbl = 2 * t2 + 3 * t3 + 4 * t4 + 5 * t5
if abs(vbl - expected_vbl) > 2:
    errs.append(f"vbl_frames={vbl} mismatches took buckets ({expected_vbl})")
vpp = vbl / max(pics, 1)
fps = 50.0 / vpp if vpp > 0 else 0.0
if vpp > max_vpp:
    errs.append(f"vbl/pic={vpp:.3f} ({fps:.2f} fps) exceeds max {max_vpp:.2f}")

if check_stages:
    stages = re.findall(r"stage (\d+): ok=(\d+) chip_free=(\d+).*?missing=(\d+)", txt)
    if len(stages) != 8:
        errs.append(f"expected 8 stage lines, got {len(stages)}")
    for st, ok, cf, ms in stages:
        if int(ok) != 1:
            errs.append(f"stage {st} ok={ok}")
        if int(ms) != 0:
            errs.append(f"stage {st} missing={ms}")
        if int(cf) < min_chip:
            errs.append(f"stage {st} chip_free={cf} < {min_chip}")

if errs:
    sys.exit(f"FAIL [{label}]: " + "; ".join(errs))
print(f"PASS [{label}]: {fps:.2f} fps ({vbl} VBLs / {pics} pics, took3={t3})")
PY
}

# 1. Stage 1 full BENCH (550 pictures, warp)
run_play "-DBENCH $EXTRA_DEFS" 1 "${BENCH_TIMEOUT_STAGE1:-90}"
check_result "Stage 1 BENCH (550p)" 550 0

# 2. All 8 Stages (480 pictures, warp)
run_play "-DTEST_ALL_STAGES $EXTRA_DEFS" 1 "${BENCH_TIMEOUT_ALL:-120}"
check_result "All 8 Stages (480p)" 480 1

# 3. Real-time wall-clock FPS gate (50 vs 200 pictures -> delta = 150 pics = 6.000 s at 25.00 fps)
if [ "${BENCH_FAST:-0}" != "1" ]; then
  run_play "-DBENCH -DBENCH_PICS=50 $EXTRA_DEFS" 0 45
  t50="$LAST_SEC"
  check_result "Real-time 50p" 50 0
  run_play "-DBENCH -DBENCH_PICS=200 $EXTRA_DEFS" 0 60
  t200="$LAST_SEC"
  check_result "Real-time 200p" 200 0
  python3 - "$t50" "$t200" <<'PY'
import sys
t50, t200 = float(sys.argv[1]), float(sys.argv[2])
dt = t200 - t50
fps = 150.0 / dt if dt > 0 else 0.0
print(f"=== Wall-clock gate (150 pics delta: {t50:.3f}s -> {t200:.3f}s) ===")
if not (5.30 <= dt <= 6.70):
    sys.exit(f"FAIL [Wall-clock]: 150 pics took {dt:.3f}s ({fps:.2f} fps; expected 6.000s = 25.00 fps)")
print(f"PASS [Wall-clock]: {dt:.3f}s -> {fps:.2f} fps (expected 6.000s = 25.00 fps)")
PY
fi
echo "ALL BENCH-PLAY GATES PASSED."
