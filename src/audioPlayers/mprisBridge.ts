// Frontend half of OverTone's optional system media controls (MPRIS).
//
// Does nothing unless enabled. While enabled it:
//   * reports the player's state to the backend when it changes (and every few
//     seconds as a resync), and
//   * while music is active, polls the backend for commands sent by media keys,
//     desktop widgets, `playerctl`, etc. and runs them through OverTone's own
//     playPause / next / previous functions, so fades, "paused by you" and
//     "paused for a game" all keep working exactly as they do from the UI.
//
// It never touches the audio element or the player's logic directly.

export interface MprisSnapshot {
  active: boolean; // music selected, Gaming Mode UI, and no game running
  playing: boolean;
  title: string;
  album: string;
  trackId: string;
  length: number; // seconds, 0 if unknown
  position: number; // seconds
  canNext: boolean;
  canPrevious: boolean;
}

export interface MprisDeps {
  call: (method: string, args: Record<string, unknown>) => Promise<{ success: boolean; result?: any }>;
  snapshot: () => MprisSnapshot;
  controls: {
    togglePlayPause: () => void;
    next: () => void;
    previous: () => void;
  };
  tickMs?: number;
  resyncMs?: number;
}

const DEFAULT_TICK_MS = 750;
const DEFAULT_RESYNC_MS = 5000;
const JUMP_SECONDS = 1.5;
// When the backend bridge isn't available (yet), probe again after this long instead of giving up.
const BACKOFF_DISABLED_MS = 15000;
const BACKOFF_ERROR_MS = 5000;

export function createMprisBridge(deps: MprisDeps) {
  const tickMs = deps.tickMs ?? DEFAULT_TICK_MS;
  const resyncMs = deps.resyncMs ?? DEFAULT_RESYNC_MS;

  let timer: ReturnType<typeof setInterval> | null = null;
  let busy = false;
  let lastSent: MprisSnapshot | null = null;
  let lastSentAt = 0;
  let retryAt = 0;

  const sameShape = (a: MprisSnapshot, b: MprisSnapshot) =>
    a.active === b.active &&
    a.playing === b.playing &&
    a.title === b.title &&
    a.album === b.album &&
    a.trackId === b.trackId &&
    a.canNext === b.canNext &&
    a.canPrevious === b.canPrevious &&
    Math.abs(a.length - b.length) < 0.5;

  function positionJumped(snap: MprisSnapshot, now: number): boolean {
    if (!lastSent) return true;
    const expected = lastSent.position + (lastSent.playing ? (now - lastSentAt) / 1000 : 0);
    return Math.abs(snap.position - expected) > JUMP_SECONDS;
  }

  function run(command: string) {
    try {
      const playing = deps.snapshot().playing;
      switch (command) {
        case "playpause":
          deps.controls.togglePlayPause();
          break;
        case "play":
          if (!playing) deps.controls.togglePlayPause();
          break;
        case "pause":
          if (playing) deps.controls.togglePlayPause();
          break;
        case "next":
          deps.controls.next();
          break;
        case "previous":
          deps.controls.previous();
          break;
      }
    } catch (e) {
      console.warn("OverTone: media control failed", command, e);
    }
  }

  function stopTimer() {
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  }

  async function tick() {
    if (busy) return;
    if (Date.now() < retryAt) return;
    let snap: MprisSnapshot;
    try {
      snap = deps.snapshot();
    } catch (e) {
      return;
    }
    const now = Date.now();
    const changed = !lastSent || !sameShape(lastSent, snap) || now - lastSentAt >= resyncMs || positionJumped(snap, now);

    // Nothing new to report and nothing that could send us a command (commands
    // only exist while the player is active): stay completely quiet.
    if (!changed && !snap.active) return;

    busy = true;
    let ranCommand = false;
    try {
      const res = await deps.call("mpris_sync", { state: changed ? snap : null });
      if (!res || !res.success) {
        // A failed call (Decky reconnecting, UI reloading...) is usually transient: retry shortly.
        lastSent = null;
        retryAt = Date.now() + BACKOFF_ERROR_MS;
        return;
      }
      if (!res.result || !res.result.enabled) {
        // The backend bridge isn't running yet (no session bus at boot, ...). The backend keeps
        // retrying on its own, so keep probing slowly and resend full state once it's up.
        lastSent = null;
        retryAt = Date.now() + BACKOFF_DISABLED_MS;
        return;
      }
      retryAt = 0;
      if (changed) {
        lastSent = snap;
        lastSentAt = now;
      }
      const commands: string[] = Array.isArray(res.result.commands) ? res.result.commands : [];
      for (const command of commands) {
        run(command);
        ranCommand = true;
      }
    } catch (e) {
      console.warn("OverTone: media controls sync failed", e);
      lastSent = null;
      retryAt = Date.now() + BACKOFF_ERROR_MS;
    } finally {
      busy = false;
    }
    // Report the result of a command promptly instead of waiting for the next tick.
    if (ranCommand && timer !== null) setTimeout(tick, 150);
  }

  return {
    setEnabled(on: boolean) {
      if (!on) {
        stopTimer();
        lastSent = null;
        return;
      }
      if (timer !== null) return;
      lastSent = null;
      retryAt = 0;
      timer = setInterval(tick, tickMs);
      tick();
    },
    dispose() {
      stopTimer();
      lastSent = null;
    },
  };
}
