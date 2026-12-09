import json, tempfile, asyncio
import shutil
import os, sys
from logging import getLogger

sys.path.append(os.path.dirname(__file__))

from audio_utils import store_read as util_store_read, store_write as util_store_write, get_steam_path, get_pack_path, index_audio_files, AUDIO_LOADER_VERSION, DECKY_HOME, DECKY_USER_HOME
from audio_remoteinstall import install

starter_config_data = {
  "selected_pack": "Default",
  "selected_music": "None",
  "selected_track": "",
  "sound_volume": 1,
  "music_volume": 0.5,
  "music_shuffle": False,
  "music_repeat": "one",
  "random_sound_on_launch": False,
  "random_music_on_launch": False,
  "expose_media_controls": True
}
starter_config_string = json.dumps(starter_config_data)

logger = getLogger("AUDIO_LOADER")

def Log(text : str):
    logger.info(text)

MPRIS_RETRY_DELAYS = (2, 5, 10, 20, 30)  # seconds; the last value repeats


async def _mpris_retry_loop(holder):
    """Keeps trying to start the bridge until it works, it's switched off, or the plugin unloads.

    Decky starts before the user's session bus exists at boot, so the first attempt often fails.
    """
    attempt = 0
    while True:
        await asyncio.sleep(MPRIS_RETRY_DELAYS[min(attempt, len(MPRIS_RETRY_DELAYS) - 1)])
        attempt += 1
        if getattr(holder, "mpris", None) is not None:
            return
        if not bool(getattr(holder, "config", {}).get("expose_media_controls", True)):
            return
        await mpris_apply(holder)
        if getattr(holder, "mpris", None) is not None:
            return


def _schedule_mpris_retry(holder):
    task = getattr(holder, "mpris_retry", None)
    if task is not None and not task.done():
        return
    holder.mpris_retry = asyncio.ensure_future(_mpris_retry_loop(holder))


def _cancel_mpris_retry(holder):
    task = getattr(holder, "mpris_retry", None)
    holder.mpris_retry = None
    if task is not None and not task.done():
        task.cancel()


async def mpris_apply(holder):
    """Starts or stops the system media-controls (MPRIS) bridge to match the config.

    On by default. There is no UI toggle; setting "expose_media_controls" to false in
    config.json switches it off. Everything here is isolated: any failure (no session
    bus, library missing, ...) is logged and leaves OverTone running as normal.
    """
    bridge = None
    try:
        want = bool(getattr(holder, "config", {}).get("expose_media_controls", True))
        current = getattr(holder, "mpris", None)
        if want and current is None:
            from mpris_bridge import MprisBridge
            from audio_utils import DECKY_USER
            bridge = MprisBridge(user=DECKY_USER, user_home=DECKY_USER_HOME)
            await bridge.start()
            holder.mpris = bridge
            holder.mpris_last_error = None
            Log("OverTone - system media controls enabled")
        elif not want and current is not None:
            _cancel_mpris_retry(holder)
            holder.mpris = None
            await current.stop()
            Log("OverTone - system media controls disabled")
        elif not want:
            _cancel_mpris_retry(holder)
    except Exception as e:
        # Only log when the reason changes, so the retry loop doesn't spam the journal.
        reason = str(e)
        if reason != getattr(holder, "mpris_last_error", None):
            holder.mpris_last_error = reason
            Log("OverTone - system media controls unavailable: {} (will keep retrying)".format(reason))
        holder.mpris = None
        if bool(getattr(holder, "config", {}).get("expose_media_controls", True)):
            _schedule_mpris_retry(holder)
        if bridge is not None:
            try:
                await bridge.stop()
            except Exception:
                pass

async def create_symlink(src : str, dst : str):
    if os.path.exists(dst):
        Log("OverTone - {} symlink already exists".format(dst))
        return
    os.symlink(src, dst, True)
    Log("OverTone - Symlink created".format(dst))

async def create_folder(path):
    if os.path.exists(path):
        Log("OverTone - {} folder already exists".format(path))
        return
    os.mkdir(path)
    Log("OverTone - {} folder created".format(path))

async def create_config(path):
    if os.path.exists(path):
        Log("OverTone - Config file already exists at {}".format(path))
        return
    with open(path, 'w') as fp:
        fp.write(starter_config_string)

class Result:
    def __init__(self, success : bool, message : str = "Success"):
        self.success = success
        self.message = message

        if not self.success:
            Log(f"Result failed! {message}")

    def raise_on_failure(self):
        if not self.success:
            raise Exception(self.message)

    def to_dict(self):
        return {"success": self.success, "message": self.message}

class Pack:
    def __init__(self, packPath : str, json : dict, truncatedPackPath: str):
        self.name = json["name"]
        self.description = json["description"] if ("description" in json) else ""
        self.version = json["version"] if ("version" in json) else "v1.0"
        self.author = json["author"] if ("author" in json) else "Unknown"
        self.require = int(json["manifest_version"]) if ("manifest_version" in json) else 1
        self.ignore = json["ignore"] if ("ignore" in json) else []
        self.mappings = json["mappings"] if ("mappings" in json) else {}
        self.music = bool(json["music"]) if ("music" in json) else False
        self.id = json["id"] if ("id" in json) else self.name


        if (AUDIO_LOADER_VERSION < self.require):
            raise Exception("OverTone - {} requires OverTone version {} but only version {} is installed".format(self.name, self.require, AUDIO_LOADER_VERSION))

        self.packPath = packPath
        self.truncatedPackPath = truncatedPackPath

        self.files = index_audio_files(packPath)

        self.has_intro = False
        if (self.music == True):
            self.has_intro = "intro_music" in self.files or any(os.path.splitext(k)[0] == "intro_music" for k in self.mappings)

    async def delete(self) -> Result:
        try:
            shutil.rmtree(self.packPath)
        except Exception as e:
            return Result(False, str(e))

        return Result(True)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "author": self.author,
            "ignore": self.ignore,
            "mappings": self.mappings,
            "files": self.files,
            "music": self.music,
            "hasIntro": self.has_intro,
            "packPath": self.packPath,
            "truncatedPackPath": self.truncatedPackPath,
            "id": self.id
        }

class Plugin:
    async def dummy_function(self) -> bool:
        return True

    async def get_loader_version(self) -> int:
        return AUDIO_LOADER_VERSION

    async def get_sound_packs(self) -> list:
        return [x.to_dict() for x in self.soundPacks]

    async def download_theme_from_url(self, id : str, url : str) -> dict:
        return (await install(id, url)).to_dict()

    async def get_config(self) -> object:
        configPath = os.path.join(get_pack_path(), 'config.json')

        Log("OverTone - Fetching config file at {}".format(configPath))
        if (os.path.exists(configPath)):
            Log("OverTone - Found config file")
            with open(configPath, "r") as fp:
                data = json.load(fp)
                self.config = data
                return data

    async def set_config(self, configObj: object):
        configPath = os.path.join(get_pack_path(), 'config.json')

        Log("OverTone - Setting config file at {}".format(configPath))
        if (os.path.exists(configPath)):
            Log("OverTone - Found config file")
            # Merge into the existing config so keys the caller didn't send are never lost
            merged = dict(starter_config_data)
            try:
                with open(configPath, "r") as fp:
                    merged.update(json.load(fp))
            except Exception as e:
                Log("OverTone - Could not read existing config, rewriting it: {}".format(e))
            merged.update(configObj)
            self.config = merged
            if "expose_media_controls" in configObj:
                await mpris_apply(self)
            json_string = json.dumps(merged)
            with open(configPath, "w") as fp:
                fp.write(json_string)
                return True

    # async def download_pack(self, uuid: str) -> dict:
    #     return (await self.remote.install(uuid)).to_dict()

    async def delete_pack(self, name: str) -> Result:
        pack = None

        for x in self.soundPacks:
            if x.name == name:
                pack = x
                break

        if (pack == None):
            return Result(False, f"Could not find {name}")

        result = await pack.delete()
        if not result.success:
            return result.to_dict()

        self.soundPacks.remove(pack)
        return Result(True).to_dict()

    async def parse_packs(self):
        packsDir = get_pack_path()
        self.soundPacks = []
        possiblePacks = [str(p) for p in os.listdir(packsDir)]

        for p in possiblePacks:
            if not os.path.isdir(os.path.join(packsDir, p)):
                continue

            packPath = os.path.join(packsDir, p)
            packDataPath = os.path.join(packPath, "pack.json")

            if not os.path.exists(packDataPath):
                continue

            Log("OverTone - Analyzing sound pack {}".format(p))

            try:
                with open(packDataPath, "r") as f:
                    pack = json.load(f)

                packData = Pack(packPath, pack, p)

                if (packData.name not in [p.name for p in self.soundPacks]):
                    self.soundPacks.append(packData)
                    Log("OverTone - Sound pack {} added".format(packData.name))
            except Exception as e:
                Log("OverTone - Error parsing sound pack: {}".format(e))

    async def mpris_sync(self, state = None) -> dict:
        # Called by the frontend while the setting is on: reports player state, returns queued commands.
        bridge = getattr(self, "mpris", None)
        if bridge is None:
            return {"enabled": False, "commands": []}
        try:
            return {"enabled": True, "commands": bridge.sync(state)}
        except Exception as e:
            Log("OverTone - media controls sync failed: {}".format(e))
            return {"enabled": False, "commands": []}

    async def _unload(self):
        _cancel_mpris_retry(self)
        bridge = getattr(self, "mpris", None)
        if bridge is not None:
            self.mpris = None
            try:
                await bridge.stop()
            except Exception:
                pass

    async def store_read(self, key : str) -> str:
        return util_store_read(key)

    async def store_write(self, key : str, val : str) -> dict:
        util_store_write(key, val)
        return Result(True).to_dict()

    async def _load(self):
        packsPath = get_pack_path()

        configPath = os.path.join(get_pack_path(), 'config.json')

        Log("OverTone - Finding sound packs...")
        self.soundPacks = []

        if (not os.path.exists(packsPath)):
            await create_folder(packsPath)

        if (not os.path.exists(os.path.join(get_steam_path(), 'steamui', 'sounds_custom'))):
            await create_symlink(get_pack_path(), os.path.join(get_steam_path(), 'steamui', 'sounds_custom'))

        if (not os.path.exists(configPath)):
            await create_config(configPath)

        await self.parse_packs(self)
        await self.get_config(self)


        Log("OverTone - Config existing is {}".format(os.path.exists(configPath)))


    async def _main(self):
        self.soundPacks = []
        self.config = dict(starter_config_data)

        Log("Initializing OverTone...")
        await self._load(self)
        await mpris_apply(self)
        Log("OverTone initialized.")
        Log(str(self.soundPacks))
