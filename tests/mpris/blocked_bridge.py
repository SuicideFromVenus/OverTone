"""Runs the MPRIS bridge in an interpreter that mimics Decky's bundled Python.

Decky ships a trimmed standard library (PyInstaller). Given a list of the modules it bundles
(one per line, see DECKY_MODULES), this blocks every stdlib module that is NOT in that list, so an
import that would fail inside Decky fails here too.

Usage: python3 blocked_bridge.py <plugin_dir> <bundled_modules.txt> <seconds>
Prints the commands the bridge received, one per line, then exits 0 (or 1 with the error).
"""
import importlib.abc, os, sys, time, asyncio

plugin_dir, modules_file, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
allowed = set(open(modules_file).read().split()) | set(sys.builtin_module_names)
# Already imported by the interpreter itself at startup, so they exist in Decky too.
allowed |= set(sys.modules)

import importlib.machinery, sysconfig

STDLIB_DIRS = [sysconfig.get_paths()["stdlib"], sysconfig.get_paths()["platstdlib"]]

def under_stdlib(p):
    return any(p == d or p.startswith(d.rstrip(os.sep) + os.sep) for d in STDLIB_DIRS)

class Blocker(importlib.abc.MetaPathFinder):
    """Stdlib modules Decky doesn't bundle behave as if the stdlib folders didn't exist: they are
    only importable if something else on the path provides them (e.g. a vendored copy)."""
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] not in sys.stdlib_module_names or name in allowed:
            return None
        search = [p for p in (path if path is not None else sys.path) if not under_stdlib(p)]
        spec = importlib.machinery.PathFinder.find_spec(name, search)
        if spec is None:
            raise ModuleNotFoundError("No module named '%s' (not bundled in Decky)" % name, name=name)
        return spec

sys.meta_path.insert(0, Blocker())
sys.path.insert(0, plugin_dir)

STATE = dict(active=True, playing=True, title="Neon Drive", album="Synthwave", trackId="S::a.mp3",
             length=200.0, position=10.0, canNext=True, canPrevious=True)

async def main():
    from mpris_bridge import MprisBridge
    b = MprisBridge()
    await b.start()
    b.sync(dict(STATE))
    print("READY", flush=True)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for c in b.sync(None):
            print("CMD " + c, flush=True)
        await asyncio.sleep(0.2)
    await b.stop()

try:
    asyncio.run(main())
except BaseException as e:
    print("ERROR %s: %s" % (type(e).__name__, e), flush=True)
    sys.exit(1)
