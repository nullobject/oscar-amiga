#!/usr/bin/env bash
# Build the BENCH variant, play the whole replay once in fs-uae (A500 with 1MB chip RAM unless FSUAE_ARGS says otherwise), print build/result.txt.
# build/work.txt then has every picture's drawing time. BENCH_DEFS adds to the build's DEFS (e.g. -DLOGIC=125).
# Only stops the fs-uae it started.   usage: tools/bench.sh [timeout_seconds]
set -euo pipefail
make replay DEFS="-DBENCH ${BENCH_DEFS:-}" >/dev/null
rm -f build/result.txt
kick="${FSUAE_KICKSTART:-$HOME/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom}"
SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --hard_drive_0=build --automatic_input_grab=0 \
  --fullscreen=0 --kickstart_file="$kick" ${FSUAE_ARGS---chip_memory=1024 --slow_memory=0} >/dev/null 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
for _ in $(seq "${1:-150}"); do
  sleep 1
  [ -s build/result.txt ] && { sleep 2; cat build/result.txt; exit 0; }
done
echo "no result.txt" >&2; exit 1
