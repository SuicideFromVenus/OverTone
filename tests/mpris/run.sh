#!/usr/bin/env bash
# Tests for the system media controls (MPRIS) bridge. Run from anywhere: bash tests/mpris/run.sh
# Needs: python3 with `aiohttp`, dbus-daemon, node, and a built dist/ (pnpm build).
set -u
cd "$(dirname "$0")/../.."
fail=0
step() { echo; echo "== $1 =="; }

step "backend (real D-Bus session)"
dbus-run-session -- python3 tests/mpris/test_backend.py 2>&1 | grep -E "FAIL|failure|Traceback" || true
dbus-run-session -- python3 tests/mpris/test_backend.py >/dev/null 2>&1 || fail=1

step "backend in a Decky-like Python (only the stdlib modules Decky bundles)"
dbus-run-session -- bash tests/mpris/decky_env_check.sh 2>&1 | grep -v "fd limit"
dbus-run-session -- bash tests/mpris/decky_env_check.sh >/dev/null 2>&1 || fail=1

step "frontend module"
rm -rf tests/mpris/.out && mkdir -p tests/mpris/.out && echo '{"type":"module"}' > tests/mpris/.out/package.json
pnpm exec tsc src/audioPlayers/mprisBridge.ts --target ES2019 --module es2020 --moduleResolution node --strict --skipLibCheck --outDir tests/mpris/.out >/dev/null || fail=1
node tests/mpris/test_frontend.mjs 2>&1 | grep -E "FAIL|failure" ; node tests/mpris/test_frontend.mjs >/dev/null 2>&1 || fail=1

step "built bundle (dist/index.js)"
for mode in "default" "EXPOSE=0" "BACKEND_DOWN=1"; do
  out=$(env ${mode/default/X=1} node tests/mpris/bundle_smoke.cjs dist/index.js 2>&1 | grep -E "^(PASS|FAIL|HARNESS)")
  echo "$mode: $(echo "$out" | grep -c PASS) passed, $(echo "$out" | grep -c -E "FAIL|HARNESS") failed"
  echo "$out" | grep -E "FAIL|HARNESS"
  echo "$out" | grep -q -E "FAIL|HARNESS" && fail=1
done

echo; [ $fail -eq 0 ] && echo "ALL MPRIS TESTS PASSED" || echo "SOMETHING FAILED"
exit $fail
