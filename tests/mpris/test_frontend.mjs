import { createMprisBridge } from "./.out/mprisBridge.js";
let fails = 0;
const check = (l, c, x = "") => { console.log((c ? "PASS " : "FAIL ") + l + (x ? " " + x : "")); if (!c) fails++; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const base = { active: true, playing: true, title: "A", album: "P", trackId: "P::a", length: 100, position: 5, canNext: true, canPrevious: true };

function harness(over = {}) {
  const h = { snap: { ...base }, calls: [], toggles: 0, nexts: 0, prevs: 0, queue: [], enabled: true, throwOnCall: false };
  h.deps = {
    tickMs: 20, resyncMs: 400,
    call: async (m, a) => { h.calls.push({ m, a }); if (h.throwOnCall) throw new Error("boom"); const cmds = h.queue; h.queue = []; return { success: true, result: { enabled: h.enabled, commands: cmds } }; },
    snapshot: () => h.snap,
    controls: { togglePlayPause: () => { h.toggles++; h.snap = { ...h.snap, playing: !h.snap.playing }; }, next: () => h.nexts++, previous: () => h.prevs++ },
    ...over,
  };
  return h;
}

// 1. never enabled => zero calls
{ const h = harness(); const b = createMprisBridge(h.deps); await sleep(100); check("disabled: makes no backend calls", h.calls.length === 0); b.dispose(); }

// 2. inactive: one initial report, then silence
{ const h = harness(); h.snap = { ...base, active: false, playing: false }; const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(150); const n = h.calls.length; await sleep(250);
  check("inactive: single initial sync", n === 1, n);
  check("inactive: stays silent afterwards (<= one resync)", h.calls.length - n <= 1, h.calls.length - n); b.dispose(); }

// 3. active: polls for commands every tick; state sent only when changed
{ const h = harness(); const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(200);
  check("active: first call carries state", h.calls[0].a.state && h.calls[0].a.state.title === "A");
  check("active: later calls poll without state", h.calls.slice(1, 6).every((c) => c.a.state === null) && h.calls.length > 4, h.calls.length);
  // a playing track's position advances, which must NOT count as a change
  h.snap = { ...h.snap, position: h.snap.position + 0.3 };
  h.snap = { ...h.snap, title: "B", trackId: "P::b" }; h.calls.length = 0; await sleep(80);
  check("track change is reported", h.calls.some((c) => c.a.state && c.a.state.title === "B")); b.dispose(); }

// 4. commands map onto the existing controls correctly
{ const h = harness(); const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(80);
  h.queue = ["next"]; await sleep(80); check("next -> next()", h.nexts === 1, h.nexts);
  h.queue = ["previous"]; await sleep(80); check("previous -> previous()", h.prevs === 1, h.prevs);
  h.queue = ["playpause"]; await sleep(80); check("playpause toggles", h.toggles === 1 && h.snap.playing === false, h.toggles);
  h.queue = ["pause"]; await sleep(80); check("pause while paused is a no-op", h.toggles === 1, h.toggles);
  h.queue = ["play"]; await sleep(80); check("play while paused resumes", h.toggles === 2 && h.snap.playing === true, h.toggles);
  h.queue = ["play"]; await sleep(80); check("play while playing is a no-op", h.toggles === 2, h.toggles);
  h.queue = ["pause"]; await sleep(80); check("pause while playing pauses", h.toggles === 3 && h.snap.playing === false, h.toggles);
  h.queue = ["bogus"]; await sleep(80); check("unknown command ignored", h.toggles === 3 && h.nexts === 1);
  b.dispose(); }

// 5. a seek/loop restart (position jump) is reported
{ const h = harness(); const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(100); h.calls.length = 0; h.snap = { ...h.snap, position: 0.1 }; await sleep(80);
  check("position jump is reported", h.calls.some((c) => c.a.state && c.a.state.position === 0.1)); b.dispose(); }

// 6. backend not enabled => polling stops entirely
{ const h = harness(); h.enabled = false; const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(200);
  check("backend disabled: stops after the first call", h.calls.length === 1, h.calls.length); b.dispose(); }

// 7. backend errors never throw, polling continues
{ const h = harness(); h.throwOnCall = true; const orig = console.warn; console.warn = () => {}; const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(150); h.throwOnCall = false; await sleep(100); console.warn = orig;
  check("errors tolerated and polling recovers", h.calls.length > 3, h.calls.length); b.dispose(); }

// 8. a snapshot that throws never breaks the loop
{ const h = harness(); let n = 0; const real = h.deps.snapshot; h.deps.snapshot = () => { if (n++ < 3) throw new Error("nope"); return real(); }; const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(150);
  check("snapshot errors tolerated", h.calls.length > 0); b.dispose(); }

// 9. no overlapping calls
{ const h = harness(); let inflight = 0, maxIn = 0; h.deps.call = async (m, a) => { inflight++; maxIn = Math.max(maxIn, inflight); await sleep(60); inflight--; return { success: true, result: { enabled: true, commands: [] } }; };
  const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(250); check("never more than one call in flight", maxIn === 1, maxIn); b.dispose(); }

// 10. dispose / disable stops everything
{ const h = harness(); const b = createMprisBridge(h.deps); b.setEnabled(true); await sleep(80); b.setEnabled(false); const n = h.calls.length; await sleep(120);
  check("setEnabled(false) stops polling", h.calls.length === n); b.dispose(); }

console.log("\n" + fails + " failure(s)"); process.exit(fails ? 1 : 0);
