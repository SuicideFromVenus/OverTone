#!/usr/bin/env bash
# Runs the bridge in an interpreter that only has the stdlib modules Decky Loader v3.3.1 bundles
# (tests/mpris/decky_bundled_modules.txt), then talks to it like a desktop widget would.
# Needs: python3, dbus-daemon, busctl. Run via: dbus-run-session -- bash tests/mpris/decky_env_check.sh [plugin_dir]
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; PLUGIN="$(cd "${1:-$HERE/../..}" && pwd)"
OUT=$(mktemp)
python3 "$HERE/blocked_bridge.py" "$PLUGIN" "$HERE/decky_bundled_modules.txt" 6 > "$OUT" 2>&1 &
BP=$!
for i in $(seq 1 40); do grep -q -E "READY|ERROR" "$OUT" 2>/dev/null && break; sleep 0.2; done
N=org.mpris.MediaPlayer2.OverTone; P=/org/mpris/MediaPlayer2; fail=0
chk() { if [ "$2" = "1" ]; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }
chk "bridge starts without the modules Decky lacks" "$(grep -q READY "$OUT" && echo 1)"
chk "visible on the bus"            "$(busctl --user list --no-pager 2>/dev/null | grep -q "$N" && echo 1)"
chk "Introspect works (XML output)" "$(busctl --user introspect $N $P --no-pager 2>&1 | grep -q PlayPause && echo 1)"
chk "properties readable"           "$(busctl --user call $N $P org.freedesktop.DBus.Properties GetAll s org.mpris.MediaPlayer2.Player 2>&1 | grep -q 'Neon Drive' && echo 1)"
for m in PlayPause Next Previous Pause Play; do busctl --user call $N $P org.mpris.MediaPlayer2.Player $m >/dev/null 2>&1; done
sleep 0.6; wait $BP
chk "commands delivered in order"   "$(grep -E '^CMD' "$OUT" | tr '\n' ' ' | grep -q 'CMD playpause CMD next CMD previous CMD pause CMD play' && echo 1)"
grep ERROR "$OUT"; rm -f "$OUT"
[ $fail -eq 0 ] && echo "decky-env: all passed" || echo "decky-env: FAILED"; exit $fail
