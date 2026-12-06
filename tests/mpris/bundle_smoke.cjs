// Runs the real dist/index.js with stubbed Decky/Steam globals and a fake backend.
const fs = require("fs"), vm = require("vm");
const file = process.argv[2];
const code = fs.readFileSync(file, "utf8");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let initFn = null;
const noop = () => {};
const deep = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : deep()), apply: () => deep(), construct: () => deep() });

const DFL = new Proxy({}, { get: (t, k) => {
  if (k === "definePlugin") return (fn) => { initFn = fn; return {}; };
  if (k === "staticClasses") return deep();
  if (k === "findModuleChild" || k === "findModule" || k === "findInReactTree") return () => deep();
  if (k === "afterPatch" || k === "replacePatch" || k === "beforePatch") return () => ({ unpatch: noop });
  return deep();
}});
const React = { createContext: () => ({}), useContext: () => ({}), useState: (v) => [v, noop], useEffect: noop, useRef: () => ({}), useMemo: (f) => f(), useCallback: (f) => f, createElement: () => ({}), Fragment: {}, memo: (x) => x, forwardRef: (x) => x };

// fake backend
const MODE = process.env.EXPOSE || "default";
const backend = { config: { selected_music: "Neon", selected_track: "", music_volume: 0.5 }, calls: [], queue: [], enabled: MODE !== "0" && !process.env.BACKEND_DOWN };
if (MODE === "0") backend.config.expose_media_controls = false; else if (MODE === "1") backend.config.expose_media_controls = true;
const packs = [{ name: "Neon", music: true, files: { menu_music: ["menu_music.mp3"] }, mappings: {}, ignore: [], truncatedPackPath: "Neon", hasIntro: false, id: "x" }];
const serverApi = {
  callPluginMethod: async (m, a) => {
    backend.calls.push({ m, a });
    switch (m) {
      case "get_sound_packs": return { success: true, result: packs };
      case "get_config": return { success: true, result: backend.config };
      case "set_config": Object.assign(backend.config, a.configObj); if ("expose_media_controls" in a.configObj) backend.enabled = !!a.configObj.expose_media_controls; return { success: true, result: true };
      case "mpris_sync": { const c = backend.queue; backend.queue = []; return { success: true, result: { enabled: backend.enabled, commands: backend.enabled ? c : [] } }; }
      default: return { success: true, result: true };
    }
  },
  routerHook: { addRoute: noop, removeRoute: noop },
  toaster: { toast: noop },
};

const audios = [];
class FakeAudio { constructor(src) { this.src = src; this.paused = true; this.currentTime = 12; this.duration = 180; this.volume = 1; this.loop = false; audios.push(this); }
  play() { this.paused = false; this.onplay && this.onplay(); return Promise.resolve(); }
  pause() { this.paused = true; this.onpause && this.onpause(); }
  addEventListener() {} load() {} }

const sandbox = { DFL, SP_REACT: React, window: {}, console, setTimeout, setInterval, clearInterval, clearTimeout, Audio: FakeAudio, Date, Math, Promise, JSON, Number, Event, EventTarget,
  SteamClient: { GameSessions: { RegisterForAppLifetimeNotifications: () => ({ unregister: noop }) }, UI: { RegisterForUIModeChanged: (cb) => { setImmediate(() => cb(4)); return { unregister: noop }; } }, System: { RegisterForOnResumeFromSuspend: () => ({ unregister: noop }) } },
  navigator: {}, location: { href: "" }, document: { createElement: () => ({}), body: {}, addEventListener: noop, head: {} }, localStorage: { getItem: () => null, setItem: noop },
  fetch: async () => ({ json: async () => ({}) }), URL, URLSearchParams, TextEncoder, TextDecoder, Symbol, Object, Array, Map, Set, WeakMap, Error, Reflect, Proxy, RegExp, String, Boolean, parseInt, parseFloat, isNaN, isFinite, encodeURIComponent, decodeURIComponent, Intl, queueMicrotask, structuredClone: (x) => x };
sandbox.window = Object.assign(sandbox, { SP_REACT: React, DFL });
sandbox.globalThis = sandbox; sandbox.self = sandbox;
vm.createContext(sandbox);

(async () => {
  let ok = true; const check = (l, c, x) => { console.log((c ? "PASS " : "FAIL ") + l + (x !== undefined ? " " + JSON.stringify(x) : "")); if (!c) ok = false; };
  vm.runInContext("var __r = " + code.replace(/^\s*var\s+\w+\s*=\s*/, "") , sandbox, { filename: "dist/index.js" });
  check("bundle loads and registers the plugin", typeof initFn === "function");
  const plugin = initFn(serverApi);
  await sleep(400);
  const syncs = () => backend.calls.filter((c) => c.m === "mpris_sync");
  if (process.env.BACKEND_DOWN) {
    await sleep(2500);
    check("backend bridge down: music plays normally", audios.length === 1 && !audios[0].paused);
    check("backend bridge down: polling stops after a single call", syncs().length === 1, syncs().length);
  } else if (MODE === "0") {
    check("explicitly OFF: zero mpris_sync calls from the real bundle", syncs().length === 0, syncs().length);
    check("explicitly OFF: music still starts as before", audios.length === 1 && audios[0].paused === false, audios.length);
  } else {
    await sleep(900);
    check("ON (" + MODE + "): music starts", audios.length === 1 && !audios[0].paused);
    check("ON (" + MODE + "): a sync reported the real track", syncs().some((c) => c.a.state && c.a.state.active && c.a.state.title === "Neon" && c.a.state.length === 180 && c.a.state.position === 12), syncs()[0] && syncs()[0].a.state);
    backend.queue = ["playpause"]; await sleep(1100);
    check("PlayPause command pauses the REAL player", audios[0].paused === true);
    backend.queue = ["play"]; await sleep(1100);
    check("Play command resumes it", audios[0].paused === false);
    backend.queue = ["next"]; await sleep(1100);
    check("Next command goes through the real nextTrack()", audios.length >= 2, audios.length);
    const before = syncs().length;
    plugin.onDismount(); await sleep(1500);
    check("dismount stops all polling", syncs().length - before <= 1, syncs().length - before);
  }
  process.exit(ok ? 0 : 1);
})().catch((e) => { console.error("HARNESS ERROR", e); process.exit(2); });
