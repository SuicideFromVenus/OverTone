import asyncio, os, sys, tempfile, time, subprocess, json
tmp = tempfile.mkdtemp()
os.environ["DECKY_HOME"] = tmp
os.environ["DECKY_USER_HOME"] = tmp
HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.environ.get("OVERTONE_DIR") or next(
    p for p in (os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "OverTone")) if os.path.exists(os.path.join(p, "main.py")))
sys.path.insert(0, PLUGIN)

import mpris_bridge
from mpris_bridge import MprisBridge
from dbus_next.aio import MessageBus

NAME = "org.mpris.MediaPlayer2.OverTone"
fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (" " + str(extra) if extra else ""))
    if not cond: fails.append(label)

async def names(client):
    r = await client.call(__import__("dbus_next").Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus", interface="org.freedesktop.DBus", member="ListNames"))
    return r.body[0]

STATE = dict(active=True, playing=True, title="Neon Drive", album="Synthwave Pack", trackId="Synthwave Pack::menu_music.mp3", length=200.0, position=10.0, canNext=True, canPrevious=True)

async def main():
    client = await MessageBus().connect()

    # ---- bridge ----
    b = MprisBridge()
    await b.start()
    check("bridge starts on the session bus", b.healthy)
    check("NOT visible before music is active", NAME not in await names(client))

    b.sync(dict(STATE)); await asyncio.sleep(0.3)
    check("visible once active", NAME in await names(client))

    intro = await client.introspect(NAME, "/org/mpris/MediaPlayer2")
    obj = client.get_proxy_object(NAME, "/org/mpris/MediaPlayer2", intro)
    player = obj.get_interface("org.mpris.MediaPlayer2.Player")
    props = obj.get_interface("org.freedesktop.DBus.Properties")

    allp = await props.call_get_all("org.mpris.MediaPlayer2.Player")
    check("PlaybackStatus Playing", allp["PlaybackStatus"].value == "Playing")
    md = allp["Metadata"].value
    check("title in metadata", md["xesam:title"].value == "Neon Drive")
    check("album in metadata", md["xesam:album"].value == "Synthwave Pack")
    check("length in microseconds", md["mpris:length"].value == 200_000_000)
    check("trackid is a valid object path", md["mpris:trackid"].value.startswith("/org/overtone/track/"))
    check("CanControl/CanPlay/CanPause/Next/Prev", all(allp[k].value for k in ["CanControl","CanPlay","CanPause","CanGoNext","CanGoPrevious"]))
    check("CanSeek false", allp["CanSeek"].value is False)
    p1 = allp["Position"].value; await asyncio.sleep(1.0)
    p2 = (await props.call_get("org.mpris.MediaPlayer2.Player", "Position")).value
    check("position advances while playing", 0.8e6 < p2 - p1 < 1.6e6, p2 - p1)
    check("position starts near 10s", 9.9e6 < p1 < 11e6, p1)

    root = (await props.call_get_all("org.mpris.MediaPlayer2"))
    check("Identity is OverTone", root["Identity"].value == "OverTone")

    # commands queue and are returned on next sync
    await player.call_play_pause(); await player.call_next(); await player.call_previous(); await player.call_pause(); await player.call_play(); await player.call_stop()
    cmds = b.sync(None)
    check("commands queued in order", cmds == ["playpause","next","previous","pause","play","pause"], cmds)
    check("queue is drained", b.sync(None) == [])

    # property change signal
    got = []
    props.on_properties_changed(lambda iface, changed, inval: got.append((iface, {k: v.value for k, v in changed.items()})))
    s2 = dict(STATE, playing=False, position=50.0)
    b.sync(s2); await asyncio.sleep(0.3)
    check("PropertiesChanged: Paused", any(c.get("PlaybackStatus") == "Paused" for _, c in got), got)
    pa = (await props.call_get("org.mpris.MediaPlayer2.Player", "Position")).value; await asyncio.sleep(0.6)
    pb = (await props.call_get("org.mpris.MediaPlayer2.Player", "Position")).value
    check("position frozen while paused", pa == pb and 49.9e6 < pa < 50.1e6, (pa, pb))

    got.clear()
    b.sync(dict(STATE, title="Second Song", trackId="Synthwave Pack::two.mp3")); await asyncio.sleep(0.3)
    check("PropertiesChanged: Metadata on track change", any(c.get("Metadata", {}).get("xesam:title").value == "Second Song" for _, c in got if "Metadata" in c), got)

    # garbage state never raises
    for junk in [{"active": "yes", "length": "x", "position": float("nan"), "title": 5}, {}, {"active": True, "length": -5, "position": 1e99}]:
        try: b.sync(junk); ok = True
        except Exception as e: ok = False
        check("garbage state tolerated %r" % (list(junk)[:2],), ok)
    await asyncio.sleep(0.2)

    # inactive => name released, commands refused
    b.sync(dict(STATE, active=False)); await asyncio.sleep(0.3)
    check("released when inactive", NAME not in await names(client))
    b.enqueue("next"); check("commands refused while inactive", b.sync(None) == [])

    # reactivate, then go stale
    b.sync(dict(STATE)); await asyncio.sleep(0.3)
    check("visible again", NAME in await names(client))
    mpris_bridge.STALE_SECONDS = 1.0
    await asyncio.sleep(4.5)
    check("watchdog releases name when frontend goes quiet", NAME not in await names(client))

    # external client (what Kaleidoscope's media source does): busctl GetAll
    b.sync(dict(STATE)); await asyncio.sleep(0.3)
    proc = await asyncio.create_subprocess_exec("busctl", "--user", "call", NAME, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "GetAll", "s", "org.mpris.MediaPlayer2.Player", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    so, se = await proc.communicate()
    so, se = so.decode(), se.decode()
    check("busctl GetAll works for an outside client", proc.returncode == 0 and "Neon Drive" in so and "Playing" in so, se[:200])

    await b.stop()
    check("stop() leaves the bus clean", NAME not in await names(client))

    # ---- main.py integration ----
    sys.modules.pop("mpris_bridge", None)
    import main as plugin_main
    check("importing main.py does NOT import the bridge", "mpris_bridge" not in sys.modules)

    class H: pass
    h = H(); h.config = {"expose_media_controls": False}
    await plugin_main.mpris_apply(h)
    check("flag off: no bridge, bridge module never imported", getattr(h, "mpris", None) is None and "mpris_bridge" not in sys.modules)
    check("flag off: mpris_sync is a harmless no-op", await plugin_main.Plugin.mpris_sync(h, {"active": True}) == {"enabled": False, "commands": []})

    h.config = {"expose_media_controls": True}
    await plugin_main.mpris_apply(h)
    check("flag on: bridge starts", getattr(h, "mpris", None) is not None and h.mpris.healthy)
    r = await plugin_main.Plugin.mpris_sync(h, dict(STATE))
    check("mpris_sync returns enabled + commands", r == {"enabled": True, "commands": []}, r)
    h.config = {"expose_media_controls": False}
    await plugin_main.mpris_apply(h)
    check("flag toggled off live: bridge stopped", h.mpris is None)
    await plugin_main.Plugin._unload(h)

    # default behavior: no key in the config at all => bridge runs
    hd = H(); hd.config = {}
    await plugin_main.mpris_apply(hd)
    check("DEFAULT (key absent): bridge starts", getattr(hd, "mpris", None) is not None and hd.mpris.healthy)
    check("starter config enables it", plugin_main.starter_config_data["expose_media_controls"] is True)
    await plugin_main.Plugin._unload(hd)

    # failure path: unreachable bus must never raise
    h2 = H(); h2.config = {"expose_media_controls": True}
    saved = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/bus"
    try:
        await plugin_main.mpris_apply(h2); raised = False
    except Exception: raised = True
    check("unreachable bus: no exception, bridge disabled", (not raised) and h2.mpris is None)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = saved

    # failure path: missing library must never raise
    h3 = H(); h3.config = {"expose_media_controls": True}
    sys.modules.pop("mpris_bridge", None)
    real_path = list(sys.path)
    import builtins
    real_import = builtins.__import__
    def fake_import(name, *a, **k):
        if name == "dbus_next" or name.startswith("dbus_next."): raise ImportError("simulated missing dbus_next")
        return real_import(name, *a, **k)
    for m in [m for m in sys.modules if m.startswith("dbus_next")]: sys.modules.pop(m)
    builtins.__import__ = fake_import
    try:
        try:
            await plugin_main.mpris_apply(h3); raised = False
        except Exception: raised = True
    finally:
        builtins.__import__ = real_import
    check("missing library: no exception, bridge disabled", (not raised) and h3.mpris is None)

    client.disconnect()
    print("\n%d failure(s)" % len(fails))
    sys.exit(1 if fails else 0)

asyncio.run(main())
