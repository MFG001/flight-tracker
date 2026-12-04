/**
 * Smooth plane motion (1.0.23). Pure logic, unit-tested with node.
 *
 * The traffic feed reports each plane a few seconds apart, but the screen
 * draws 30 times a second. Between reports a plane is moved along its track at
 * its ground speed (dead reckoning). Up to 1.0.22 that estimate started again
 * at every poll from the last reported position, and the display server hands
 * the same cached list to polls that come every second, so every plane crawled
 * forward for a second and then snapped back, and jumped ahead when a fresh
 * report finally arrived.
 *
 * Now:
 *  - a report only counts as new when the position changed, and the estimate is
 *    anchored to the moment the position was true (poll time minus the feed
 *    age and the plane's own position age), not to the moment we asked;
 *  - when a new report disagrees with where the icon is, the icon is not moved.
 *    The difference is blended out in a straight ramp that is slower than the
 *    plane's own speed, so the icon keeps moving forward and never steps back;
 *  - the nose direction is blended the same way, so a turn does not snap.
 */
import type { Aircraft } from "./types";

/** Longest the estimate runs past the last report before the icon holds still. */
export const MAX_COAST_MS = 15000;
/** Never trust a position age or feed age beyond this. */
export const MAX_AGE_SEC = 20;
/** A correction larger than this is a real jump (new feed, wrong data): snap instead of gliding. */
export const SNAP_NM = 1.5;
/** The glide never gives back more than this share of the plane's speed. */
export const BLEND_SPEED_SHARE = 0.6;
/**
 * Shortest glide, and the longest a sideways or catch-up glide may take.
 * 1.0.24: the shortest glide went from 1.2 s to 2.5 s so small position noise
 * is spread over most of the gap to the next report instead of showing as a
 * short spurt or slowdown.
 */
export const BLEND_MIN_MS = 2500;
export const BLEND_MAX_MS = 12000;
/** 1.0.24: a glide that keeps a plane from stepping back may take up to this long before it is a jump. */
export const BLEND_AHEAD_MAX_MS = 30000;
/** Nose direction glide (1.0.24: 2.5 s, was 1.5 s). */
export const TURN_BLEND_MS = 2500;
/** 1.0.24: a reported track within this many degrees of the last one is averaged with it (noise, not a turn). */
export const TRACK_NOISE_DEG = 10;

const NM_PER_DEG = 60;

interface Track {
  /** Position at the moment it was true. */
  lat: number;
  lon: number;
  at: number;
  gsKt: number;
  trackDeg: number | null;
  /** Correction still to be blended out: display = estimate + offset * (1 - progress). */
  offN: number;
  offE: number;
  offStart: number;
  offMs: number;
  turnOff: number;
  turnStart: number;
}

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function moves(item: Aircraft): boolean {
  return !item.ground && finite(item.track) && finite(item.gsKt) && item.gsKt >= 1;
}

function wrap180(deg: number): number {
  return ((((deg + 180) % 360) + 360) % 360) - 180;
}

export class MotionSmoother {
  private tracks = new Map<string, Track>();

  /** Where the track estimates the plane is at `now`, before any correction. */
  private estimate(t: Track, now: number): { n: number; e: number } {
    const dt = Math.max(0, Math.min(MAX_COAST_MS, now - t.at)) / 1000;
    if (t.trackDeg == null || t.gsKt < 1) return { n: 0, e: 0 };
    const nm = t.gsKt * (dt / 3600);
    const rad = (t.trackDeg * Math.PI) / 180;
    return { n: nm * Math.cos(rad), e: nm * Math.sin(rad) };
  }

  private offsetAt(t: Track, now: number): { n: number; e: number } {
    if (t.offMs <= 0) return { n: 0, e: 0 };
    const left = 1 - Math.max(0, Math.min(1, (now - t.offStart) / t.offMs));
    return { n: t.offN * left, e: t.offE * left };
  }

  private displayed(t: Track, now: number): { lat: number; lon: number } {
    const est = this.estimate(t, now);
    const off = this.offsetAt(t, now);
    const cos = Math.max(0.2, Math.cos((t.lat * Math.PI) / 180));
    return {
      lat: t.lat + (est.n + off.n) / NM_PER_DEG,
      lon: t.lon + (est.e + off.e) / (NM_PER_DEG * cos),
    };
  }

  private displayedTrack(t: Track, now: number): number | null {
    if (t.trackDeg == null) return null;
    const left = 1 - Math.max(0, Math.min(1, (now - t.turnStart) / TURN_BLEND_MS));
    return (((t.trackDeg + t.turnOff * left) % 360) + 360) % 360;
  }

  /**
   * Call with each new traffic list. `now` is the clock the frames use;
   * `feedAgeSec` is how old the list already was when the server sent it.
   */
  update(list: Aircraft[], now: number, feedAgeSec = 0): void {
    const next = new Map<string, Track>();
    const feedAge = finite(feedAgeSec) ? Math.max(0, Math.min(MAX_AGE_SEC, feedAgeSec)) : 0;
    for (const item of list) {
      if (!item || !finite(item.lat) || !finite(item.lon)) continue;
      const old = this.tracks.get(item.id);
      const seen = finite(item.seenSec) ? Math.max(0, Math.min(MAX_AGE_SEC, item.seenSec)) : 0;
      const at = now - (feedAge + seen) * 1000;
      const gsKt = moves(item) ? (item.gsKt as number) : 0;
      let trackDeg = finite(item.track) ? (((item.track % 360) + 360) % 360) : null;
      if (old && old.lat === item.lat && old.lon === item.lon) {
        // The same report again (the server repeats its list between feed
        // updates): keep the estimate running exactly as it was.
        next.set(item.id, old);
        continue;
      }
      if (old && at < old.at) {
        // An older report than the one in use (out of order): ignore it.
        next.set(item.id, old);
        continue;
      }
      if (old && old.trackDeg != null && trackDeg != null) {
        // 1.0.24: adsb.fi tracks wander a degree or two from one report to the
        // next. Average small changes so the nose does not wobble; a real turn
        // (a bigger change) is taken as reported.
        const change = wrap180(trackDeg - old.trackDeg);
        if (Math.abs(change) < TRACK_NOISE_DEG) trackDeg = (((old.trackDeg + change / 2) % 360) + 360) % 360;
      }
      const fresh: Track = {
        lat: item.lat,
        lon: item.lon,
        at,
        gsKt,
        trackDeg,
        offN: 0,
        offE: 0,
        offStart: now,
        offMs: 0,
        turnOff: 0,
        turnStart: now,
      };
      if (old) {
        // Where the icon is right now versus where the new report puts it.
        const shown = this.displayed(old, now);
        const target = this.displayed(fresh, now);
        const cos = Math.max(0.2, Math.cos((item.lat * Math.PI) / 180));
        const offN = (shown.lat - target.lat) * NM_PER_DEG;
        const offE = (shown.lon - target.lon) * NM_PER_DEG * cos;
        const size = Math.hypot(offN, offE);
        if (size > SNAP_NM) {
          // A real jump: show it as one.
        } else if (size > 0.0005) {
          let ms = BLEND_MIN_MS;
          let aheadMs = 0;
          if (gsKt > 0 && fresh.trackDeg != null) {
            const rad = (fresh.trackDeg * Math.PI) / 180;
            const ahead = offN * Math.cos(rad) + offE * Math.sin(rad); // + = icon is ahead of the report
            const side = Math.abs(-offN * Math.sin(rad) + offE * Math.cos(rad));
            const nmPerMs = gsKt / 3600 / 1000;
            // Give back at most 60% of the speed when ahead (so it never steps
            // back). Sideways and catching up stay gentle but never take
            // longer than BLEND_MAX_MS (1.0.23 snapped a slow plane instead).
            if (ahead > 0) aheadMs = ahead / (BLEND_SPEED_SHARE * nmPerMs);
            const gentle = Math.max(ahead < 0 ? -ahead / nmPerMs : 0, side / (BLEND_SPEED_SHARE * nmPerMs));
            ms = Math.max(ms, aheadMs, Math.min(BLEND_MAX_MS, gentle));
          }
          if (aheadMs > BLEND_AHEAD_MAX_MS) {
            // Would take too long to glide without going backward: show it as a jump.
          } else {
            fresh.offN = offN;
            fresh.offE = offE;
            fresh.offStart = now;
            fresh.offMs = ms;
          }
        }
        const shownTrack = this.displayedTrack(old, now);
        if (shownTrack != null && fresh.trackDeg != null) {
          fresh.turnOff = wrap180(shownTrack - fresh.trackDeg);
        }
      }
      next.set(item.id, fresh);
    }
    this.tracks = next;
  }

  /** The aircraft as it should be drawn at `now`. Planes the smoother has not seen come back unchanged. */
  place(item: Aircraft, now: number): Aircraft {
    const t = this.tracks.get(item.id);
    if (!t || !finite(item.lat) || !finite(item.lon)) return item;
    const shown = this.displayed(t, now);
    const track = this.displayedTrack(t, now);
    const out: Aircraft = { ...item, lat: shown.lat, lon: shown.lon };
    if (track != null && finite(item.track)) out.track = track;
    return out;
  }

  clear(): void {
    this.tracks.clear();
  }
}
