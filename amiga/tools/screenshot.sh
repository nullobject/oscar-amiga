#!/usr/bin/env bash
# Boot build/ in fs-uae (A500 with 1MB chip RAM unless FSUAE_ARGS says otherwise) and save the emulator's own framebuffer dump
# (the whole frame, overscan included: the display with its HUD strip is taller than fs-uae's cropped one).
# Adapted from eloquent-inmates' tools/screenshot.sh (Hyprland key injection).
# Only stops the fs-uae it started.
# usage: [SHOTS=n] tools/screenshot.sh <out-without-ext> [wait_seconds]
set -euo pipefail
out="${1:?usage: screenshot.sh <out> [wait_seconds]}"
wait_s="${2:-20}"
shotdir="$(mktemp -d)"
kick="${FSUAE_KICKSTART:-$HOME/Documents/FS-UAE/Kickstarts/kickstart-1.3.rom}"
SDL_VIDEODRIVER=x11 fs-uae --amiga_model=A500 --hard_drive_0=build --automatic_input_grab=0 \
  --fullscreen=0 --screenshots_output_dir="$shotdir" --keyboard_key_f11=action_screenshot \
  --kickstart_file="$kick" ${FSUAE_ARGS---chip_memory=1024 --slow_memory=0} >"$shotdir/fsuae.log" 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
sleep "$wait_s"
addr="$(hyprctl clients -j | python3 -c \
  "import sys,json; print(next(c['address'] for c in json.load(sys.stdin) if c.get('pid')==$pid))")"
hypr_dispatch() {
  local res
  if res="$(hyprctl dispatch "$1" 2>&1)" && [[ "$res" != error* ]]; then return 0; fi
  res="$(hyprctl dispatch $2 2>&1)" && [[ "$res" != error* ]]
}
hypr_dispatch "hl.dsp.focus{ window = 'address:$addr' }" "focuswindow address:$addr"
sleep 1
shots="${SHOTS:-1}"   # SHOTS=n takes n screenshots, a little apart: <out>-1.png ... <out>-n.png
for i in $(seq "$shots"); do
  hypr_dispatch "hl.dsp.send_shortcut{ mods = 0, key = 'F11', window = 'address:$addr' }" "sendshortcut , F11, address:$addr"
  sleep 1.7
done
n="$(ls "$shotdir"/*-full-*.png 2>/dev/null | wc -l)"
[ "$n" -ge 1 ] || { echo "FAILED - no screenshot in $shotdir" >&2; tail -5 "$shotdir/fsuae.log" >&2; exit 1; }
if [ "$shots" = 1 ]; then
  cp "$(ls -t "$shotdir"/*-full-*.png | head -1)" "$out.png"
  echo "captured $out.png"
else
  i=1
  for f in $(ls -tr "$shotdir"/*-full-*.png); do cp "$f" "$out-$i.png"; i=$((i + 1)); done
  echo "captured $n screenshots as $out-N.png"
fi
