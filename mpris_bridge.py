"""Optional MPRIS bridge for OverTone.

Publishes OverTone's menu music as a standard MPRIS media player on the user's
D-Bus session bus, so desktop widgets, media keys, `playerctl`, KDE Connect and
similar tools can see it and control it.

Design rules (this file must never be able to break the plugin):
  * It is only imported when the user turns "Expose to system media controls" on.
  * Every failure (no D-Bus library, no session bus, permission error, ...) is
    raised to the caller, which logs it and carries on without the bridge.
  * The player itself lives in Steam's UI. This file never plays audio: it only
    mirrors state the frontend reports and queues the commands it receives, which
    the frontend picks up on its next sync.
"""

import asyncio
import hashlib
import importlib
import math
import os
import sys
import time
from collections import deque
from logging import getLogger

try:  # a builtin on normal Pythons; guarded in case a trimmed build lacks it
    import pwd
except ImportError:  # pragma: no cover
    pwd = None

# Vendored, pure-Python dependency. Appended (not inserted) so that anything
# already installed on the system is preferred.
_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_modules")
if os.path.isdir(_VENDOR) and _VENDOR not in sys.path:
    sys.path.append(_VENDOR)


def _ensure_xml_etree():
    """Decky's bundled Python has the `xml` package but not `xml.etree`, which dbus_next needs.

    If it's missing, attach the vendored copy of CPython's pure-Python xml.etree to the
    existing `xml` package. On a normal Python this does nothing.
    """
    try:
        import xml.etree.ElementTree  # noqa: F401
        return
    except ImportError:
        pass
    import xml
    ext = os.path.join(_VENDOR, "_xml_ext")
    if ext not in xml.__path__:
        xml.__path__.append(ext)
    importlib.invalidate_caches()
    import xml.etree.ElementTree  # noqa: F401


_ensure_xml_etree()

from dbus_next import Variant  # noqa: E402
from dbus_next.aio import MessageBus  # noqa: E402
from dbus_next.constants import NameFlag, PropertyAccess, RequestNameReply  # noqa: E402
from dbus_next.service import ServiceInterface, dbus_property, method  # noqa: E402

logger = getLogger("AUDIO_LOADER")


def Log(text):
    logger.info("[OverTone MPRIS] {}".format(text))


BUS_NAME = "org.mpris.MediaPlayer2.OverTone"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
NO_TRACK = "/org/mpris/MediaPlayer2/TrackList/NoTrack"

CONNECT_TIMEOUT = 5.0
# If the frontend stops syncing for this long (plugin unloaded, Steam restarted),
# the player disappears from the bus instead of lingering as a dead entry.
STALE_SECONDS = 6.0
MAX_QUEUED_COMMANDS = 8


def find_bus_address(user=None, user_home=None):
    """Best guess at the user's session bus address.

    Decky's backend runs as root, so the environment usually has no session bus;
    the user's bus lives at /run/user/<uid>/bus on systemd systems (SteamOS too).
    """
    env_addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS")

    uid = None
    if user and pwd is not None:
        try:
            uid = pwd.getpwnam(user).pw_uid
        except KeyError:
            uid = None
    if uid is None and user_home:
        try:
            uid = os.stat(user_home).st_uid
        except OSError:
            uid = None
    if uid is None:
        uid = os.getuid()

    user_path = "/run/user/{}/bus".format(uid)
    user_addr = "unix:path={}".format(user_path) if os.path.exists(user_path) else None

    # Running as root: the target user's bus beats whatever the environment says.
    candidates = [user_addr, env_addr] if os.getuid() == 0 else [env_addr, user_addr]
    for addr in candidates:
        if addr:
            return addr
    return None


# --- small, defensive coercion helpers: the state comes from another process --------

def _str(value, limit=200):
    return value[:limit] if isinstance(value, str) else ""


def _bool(value):
    return value is True


def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if not math.isfinite(value) or value < 0:
        return 0.0
    return float(value)


# --- D-Bus interfaces --------------------------------------------------------------

class _RootInterface(ServiceInterface):
    def __init__(self):
        super().__init__("org.mpris.MediaPlayer2")

    @method()
    def Raise(self):
        pass

    @method()
    def Quit(self):
        pass

    @dbus_property(access=PropertyAccess.READ)
    def CanQuit(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def CanRaise(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def HasTrackList(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> "s":
        return "OverTone"

    @dbus_property(access=PropertyAccess.READ)
    def SupportedUriSchemes(self) -> "as":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def SupportedMimeTypes(self) -> "as":
        return []


class _PlayerInterface(ServiceInterface):
    def __init__(self, bridge):
        super().__init__("org.mpris.MediaPlayer2.Player")
        self._bridge = bridge

    # Transport. These only queue a command; the frontend performs it.
    @method()
    def Next(self):
        self._bridge.enqueue("next")

    @method()
    def Previous(self):
        self._bridge.enqueue("previous")

    @method()
    def Pause(self):
        self._bridge.enqueue("pause")

    @method()
    def PlayPause(self):
        self._bridge.enqueue("playpause")

    @method()
    def Stop(self):
        # OverTone has no "stopped" state; the closest honest behavior is pausing.
        self._bridge.enqueue("pause")

    @method()
    def Play(self):
        self._bridge.enqueue("play")

    @method()
    def Seek(self, offset: "x"):
        pass

    @method()
    def SetPosition(self, track_id: "o", position: "x"):
        pass

    @method()
    def OpenUri(self, uri: "s"):
        pass

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":
        return self._bridge.playback_status

    @dbus_property(access=PropertyAccess.READ)
    def Rate(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def MinimumRate(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def MaximumRate(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def Volume(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def Metadata(self) -> "a{sv}":
        return self._bridge.metadata

    @dbus_property(access=PropertyAccess.READ)
    def Position(self) -> "x":
        return self._bridge.position_us()

    @dbus_property(access=PropertyAccess.READ)
    def CanGoNext(self) -> "b":
        return self._bridge.active and self._bridge.can_next

    @dbus_property(access=PropertyAccess.READ)
    def CanGoPrevious(self) -> "b":
        return self._bridge.active and self._bridge.can_previous

    @dbus_property(access=PropertyAccess.READ)
    def CanPlay(self) -> "b":
        return self._bridge.active

    @dbus_property(access=PropertyAccess.READ)
    def CanPause(self) -> "b":
        return self._bridge.active

    @dbus_property(access=PropertyAccess.READ)
    def CanSeek(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def CanControl(self) -> "b":
        return True


# --- the bridge --------------------------------------------------------------------

class MprisBridge:
    def __init__(self, user=None, user_home=None, bus_address=None, bus_name=BUS_NAME):
        self._user = user
        self._user_home = user_home
        self._bus_address = bus_address
        self._bus_name = bus_name

        self._bus = None
        self._player = None
        self._watchdog = None
        self._lock = asyncio.Lock()
        self._owns_name = False
        self._commands = deque(maxlen=MAX_QUEUED_COMMANDS)
        self._last_sync = 0.0

        # Mirrored state
        self.active = False
        self.playing = False
        self.can_next = False
        self.can_previous = False
        self._title = ""
        self._album = ""
        self._track_id = ""
        self._length = 0.0
        self._pos_base = 0.0
        self._pos_time = time.monotonic()

    # ---- lifecycle ----

    @property
    def healthy(self):
        return self._bus is not None and self._bus.connected

    async def _open_bus(self):
        """Connects to the session bus and exports the MPRIS interfaces on it."""
        address = self._bus_address or find_bus_address(self._user, self._user_home)
        if not address:
            raise RuntimeError("no D-Bus session bus found")

        bus = MessageBus(bus_address=address)
        await asyncio.wait_for(bus.connect(), CONNECT_TIMEOUT)
        try:
            player = _PlayerInterface(self)
            bus.export(OBJECT_PATH, _RootInterface())
            bus.export(OBJECT_PATH, player)
        except Exception:
            bus.disconnect()
            raise
        self._player = player
        return bus

    async def start(self):
        if self._bus is not None:
            return
        self._bus = await self._open_bus()
        self._watchdog = asyncio.ensure_future(self._watch())
        Log("connected to the session bus (not visible to other apps until music is active)")

    async def _reconnect(self):
        """The bus went away (session restarted, broker crashed...). Keep trying until it's back."""
        old, self._bus = self._bus, None
        self._owns_name = False
        if old is not None:
            try:
                old.disconnect()
            except Exception:
                pass
        delay = 1.0
        while True:
            try:
                self._bus = await self._open_bus()
                Log("reconnected to the session bus")
                await self._reconcile()  # reclaim the name right away if music is active
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                Log("reconnect failed ({}); retrying in {:.0f}s".format(e, delay))
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    async def stop(self):
        watchdog, self._watchdog = self._watchdog, None
        if watchdog is not None:
            watchdog.cancel()
        bus, self._bus = self._bus, None
        self._commands.clear()
        self.active = False
        if bus is not None:
            try:
                if self._owns_name:
                    await bus.release_name(self._bus_name)
            except Exception as e:
                Log("could not release the bus name cleanly: {}".format(e))
            self._owns_name = False
            try:
                bus.disconnect()
            except Exception:
                pass
        Log("stopped")

    async def _watch(self):
        """Drops off the bus when the frontend goes quiet; ends if the bus dies."""
        try:
            while True:
                await asyncio.sleep(2.0)
                if not self.healthy:
                    Log("lost the session bus; reconnecting")
                    await self._reconnect()
                    continue
                if self.active and time.monotonic() - self._last_sync > STALE_SECONDS:
                    self._set_inactive()
                    await self._reconcile()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            Log("watchdog stopped: {}".format(e))

    # ---- called by the plugin's mpris_sync ----

    def sync(self, state=None):
        """Applies the frontend's latest state (if any) and returns queued commands."""
        now = time.monotonic()
        self._last_sync = now
        if isinstance(state, dict):
            self._apply(state, now)
        commands = list(self._commands)
        self._commands.clear()
        return commands

    def enqueue(self, command):
        if self.active and self.healthy:
            self._commands.append(command)

    # ---- state ----

    @property
    def playback_status(self):
        return "Playing" if self.playing else "Paused"

    @property
    def metadata(self):
        if not self._track_id:
            return {"mpris:trackid": Variant("o", NO_TRACK)}
        digest = hashlib.sha1(self._track_id.encode("utf-8", "replace")).hexdigest()[:20]
        meta = {
            "mpris:trackid": Variant("o", "/org/overtone/track/" + digest),
            "xesam:title": Variant("s", self._title or "OverTone"),
        }
        if self._album:
            meta["xesam:album"] = Variant("s", self._album)
        if self._length > 0:
            meta["mpris:length"] = Variant("x", int(self._length * 1_000_000))
        return meta

    def position_us(self):
        pos = self._pos_base
        if self.playing and self.active:
            pos += time.monotonic() - self._pos_time
        if self._length > 0:
            pos = min(pos, self._length)
        return int(max(pos, 0.0) * 1_000_000)

    def _set_inactive(self):
        self.active = False
        self.playing = False
        self._commands.clear()

    def _apply(self, state, now):
        before = self._snapshot()

        self.active = _bool(state.get("active"))
        self.playing = self.active and _bool(state.get("playing"))
        self.can_next = _bool(state.get("canNext"))
        self.can_previous = _bool(state.get("canPrevious"))
        self._title = _str(state.get("title"))
        self._album = _str(state.get("album"))
        self._track_id = _str(state.get("trackId"), 400)
        self._length = _seconds(state.get("length"))
        self._pos_base = _seconds(state.get("position"))
        self._pos_time = now
        if not self.active:
            self._commands.clear()

        after = self._snapshot()
        if after != before:
            self._emit_changes(before, after)
        # Claim or release the bus name as activity starts or stops.
        asyncio.ensure_future(self._reconcile())

    def _snapshot(self):
        return {
            "PlaybackStatus": self.playback_status,
            "Metadata": (self._track_id, self._title, self._album, self._length),
            "CanGoNext": self.active and self.can_next,
            "CanGoPrevious": self.active and self.can_previous,
            "CanPlay": self.active,
            "CanPause": self.active,
        }

    def _emit_changes(self, before, after):
        if self._player is None or not self._owns_name:
            return
        changed = {}
        for key, value in after.items():
            if before.get(key) == value:
                continue
            changed[key] = self.metadata if key == "Metadata" else value
        if changed:
            try:
                self._player.emit_properties_changed(changed)
            except Exception as e:
                Log("could not signal a property change: {}".format(e))

    async def _reconcile(self):
        """Owns the bus name only while there is something to control."""
        async with self._lock:
            bus = self._bus
            if bus is None or not bus.connected:
                return
            try:
                if self.active and not self._owns_name:
                    reply = await bus.request_name(self._bus_name, NameFlag.DO_NOT_QUEUE)
                    if reply == RequestNameReply.PRIMARY_OWNER:
                        self._owns_name = True
                        Log("now visible as a media player")
                    else:
                        Log("the media player name is held by someone else; will retry")
                elif not self.active and self._owns_name:
                    await bus.release_name(self._bus_name)
                    self._owns_name = False
                    Log("no longer visible (music inactive)")
            except Exception as e:
                Log("name handling failed: {}".format(e))
