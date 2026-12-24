/** Santa sleigh on Christmas Eve: live window, visit cadence, flight pose, altitude. */
import { offsetNm } from "./geo";
import type { Aircraft, Home } from "./types";

export const SANTA_ID = "santa1";
export const SANTA_CALLSIGN = "RED1";
export const SANTA_TYPE = "SLEIGH";
export const SANTA_OWNER = "Santa";
export const SANTA_DEST = "North Pole";
export const SANTA_ALT_MIN_FT = 500;
export const SANTA_ALT_MAX_FT = 45000;
export const SANTA_GS_MIN_KT = 380;
export const SANTA_GS_MAX_KT = 620;
/** 95 px long (~95×30), keeping the approved sleigh aspect ratio. */
export const SANTA_ICON_LENGTH_PX = 95;
/** Half the sleigh length, plus a small gap so the label clears the runners. */
export const SANTA_CLEAR_PX = Math.ceil(SANTA_ICON_LENGTH_PX / 2) + 6;
/**
 * Rear runner of santa-sleigh.svg at 95 px wide sits about 24.4 px behind
 * the icon center. Near the sleigh a star reaches about 7 px from its center,
 * so the star center starts 3 px past the runner plus that radius.
 */
export const SANTA_REAR_PX = 25;
export const SANTA_STAR_RADIUS_PX = 7;
export const SANTA_TRAIL_START_PX = SANTA_REAR_PX + SANTA_STAR_RADIUS_PX + 3;
/** How far the sparkling trail reaches behind the sleigh, in screen pixels. */
export const SANTA_TRAIL_PX = 138;
const SANTA_TRAIL_STEP_MS = 80;
const SANTA_TRAIL_LOOKBACK_MS = 10 * 60 * 1000;
const SANTA_TRAIL_GAP_PX = 6;
const SANTA_TRAIL_MAX_STARS = 16;
export const VISIT_MS = 30 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;
const PATH_RADIUS = 0.58;

export interface SantaVisit {
  startMs: number;
  endMs: number;
}

export interface SantaPose {
  /** East offset as a fraction of range, about -0.58..0.58. */
  east: number;
  /** North offset as a fraction of range, about -0.58..0.58. */
  north: number;
  /** Screen-style x velocity: negative means flying left / west. */
  vx: number;
  vy: number;
  track: number;
  altFt: number;
  vsFpm: number;
  gsKt: number;
  facingLeft: boolean;
}

export interface SantaPreview {
  force: boolean;
  facingLeft: boolean | null;
  now: Date | null;
}

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Local calendar date is Christmas Eve (Dec 24), from 00:00 until midnight Dec 25. */
export function isChristmasEveLocal(when: Date): boolean {
  return when.getMonth() === 11 && when.getDate() === 24;
}

export function santaEnabled(config: { santa?: { enabled?: boolean } } | null | undefined): boolean {
  return config?.santa?.enabled !== false;
}

/**
 * Deterministic visit list for one local Christmas Eve.
 * Each visit lasts about 30 minutes, with a random break before the next.
 * Seeded by year so a refresh keeps the same schedule.
 */
export function christmasEveVisits(year: number): SantaVisit[] {
  const rand = mulberry32((year * 10000 + 1224) >>> 0);
  const visits: SantaVisit[] = [];
  let t = Math.floor(rand() * 8 * 60 * 1000);
  const minVisit = 28 * 60 * 1000;
  while (t < DAY_MS) {
    if (DAY_MS - t < minVisit) break;
    const duration = Math.round((28 + rand() * 4) * 60 * 1000);
    const end = Math.min(DAY_MS, t + duration);
    if (end > t) visits.push({ startMs: t, endMs: end });
    t = end;
    if (t >= DAY_MS) break;
    const brk = Math.round((8 + rand() * 18) * 60 * 1000);
    t += brk;
  }
  return visits;
}

export function msSinceLocalMidnight(when: Date): number {
  return ((when.getHours() * 60 + when.getMinutes()) * 60 + when.getSeconds()) * 1000 + when.getMilliseconds();
}

export function visitActiveAt(when: Date, visits: SantaVisit[] = christmasEveVisits(when.getFullYear())): boolean {
  if (!isChristmasEveLocal(when)) return false;
  const t = msSinceLocalMidnight(when);
  return visits.some((visit) => t >= visit.startMs && t < visit.endMs);
}

export function parseSantaPreview(search: string): SantaPreview {
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const santa = (params.get("santa") || "").trim().toLowerCase();
  const rawNow = params.get("santaNow");
  let now: Date | null = null;
  if (rawNow) {
    const parsed = new Date(rawNow);
    if (!Number.isNaN(parsed.getTime())) now = parsed;
  }
  if (santa === "preview-left") return { force: true, facingLeft: true, now };
  if (santa === "preview-right" || santa === "preview" || santa === "1") {
    return { force: true, facingLeft: santa === "preview-right" ? false : null, now };
  }
  return { force: false, facingLeft: null, now };
}

export function santaClock(preview: SantaPreview, wall: Date = new Date()): Date {
  return preview.now ?? wall;
}

export function santaShouldShow(
  config: { santa?: { enabled?: boolean } } | null | undefined,
  preview: SantaPreview,
  wall: Date = new Date(),
): boolean {
  if (!santaEnabled(config)) return false;
  if (preview.force) return true;
  return visitActiveAt(santaClock(preview, wall));
}

/** Continuous orbit with a slow radius wobble. Turning rate stays bounded. */
function orbitalPose(year: number, tMs: number): { east: number; north: number; vx: number; vy: number } {
  const spin = tMs / 1000;
  const phase = year * 0.37;
  const omega = 0.092;
  const wobble = 0.034;
  const angle = phase + spin * omega;
  const radius = PATH_RADIUS * (0.64 + 0.16 * Math.sin(spin * wobble + phase));
  const dRadius = PATH_RADIUS * 0.16 * wobble * Math.cos(spin * wobble + phase);
  const east = Math.cos(angle) * radius;
  const north = Math.sin(angle) * radius;
  const vx = -Math.sin(angle) * radius * omega + Math.cos(angle) * dRadius;
  const vy = Math.cos(angle) * radius * omega + Math.sin(angle) * dRadius;
  return { east, north, vx, vy };
}

function clampAlt(ft: number): number {
  return Math.max(SANTA_ALT_MIN_FT, Math.min(SANTA_ALT_MAX_FT, ft));
}

/** Smooth pose inside the round screen. Preview can lock left or right flight. */
export function santaPoseAt(when: Date, previewFacingLeft: boolean | null = null): SantaPose {
  const year = when.getFullYear();
  const t = isChristmasEveLocal(when) || previewFacingLeft != null
    ? (previewFacingLeft != null ? 12 * 60 * 60 * 1000 + when.getMilliseconds() : msSinceLocalMidnight(when))
    : msSinceLocalMidnight(when);
  const orbit = orbitalPose(year, t);
  let east = orbit.east;
  let north = orbit.north;
  let vx = orbit.vx;
  let vy = orbit.vy;
  if (previewFacingLeft === true) {
    east = -0.22;
    north = 0.20;
    vx = -1;
    vy = 0.04;
  } else if (previewFacingLeft === false) {
    east = 0.18;
    north = 0.22;
    vx = 1;
    vy = -0.03;
  }
  const track = ((Math.atan2(vx, vy) * 180) / Math.PI + 360) % 360;
  const wave = Math.sin((t / 1000) * 0.11 + year * 0.17);
  const climb = Math.cos((t / 1000) * 0.11 + year * 0.17);
  const altFt = Math.round(clampAlt(500 + (0.5 + 0.5 * wave) * (SANTA_ALT_MAX_FT - SANTA_ALT_MIN_FT)));
  const vsFpm = Math.round(climb * 1800);
  const speedWave = Math.sin((t / 1000) * 0.073 + year * 0.29);
  const gsKt = Math.round(SANTA_GS_MIN_KT + (0.5 + 0.5 * speedWave) * (SANTA_GS_MAX_KT - SANTA_GS_MIN_KT));
  return {
    east,
    north,
    vx,
    vy: -vy,
    track,
    altFt,
    vsFpm,
    gsKt,
    facingLeft: previewFacingLeft ?? vx < 0,
  };
}

export function santaAircraft(pose: SantaPose, home: Home, rangeNm: number): Aircraft {
  const spot = offsetNm(home.lat, home.lon, pose.north * rangeNm, pose.east * rangeNm);
  return {
    id: SANTA_ID,
    hex: null,
    callsign: SANTA_CALLSIGN,
    registration: null,
    typeCode: SANTA_TYPE,
    owner: SANTA_OWNER,
    destination: SANTA_DEST,
    lat: spot.lat,
    lon: spot.lon,
    altFt: pose.altFt,
    ground: false,
    gsKt: pose.gsKt,
    track: pose.track,
    vsFpm: pose.vsFpm,
    squawk: null,
    category: null,
    kind: "unknown",
    mark: "santa",
    military: false,
    emergency: false,
    watched: true,
    seenSec: 0,
  };
}

export function isSanta(item: { id?: string; mark?: string } | null | undefined): boolean {
  return Boolean(item && (item.id === SANTA_ID || item.mark === "santa"));
}

export interface SantaTrailPoint {
  t: number;
  lat: number;
  lon: number;
}

export function recordSantaTrail(points: SantaTrailPoint[], lat: number, lon: number, now: number, keepMs: number): SantaTrailPoint[] {
  const next = points.filter((point) => now - point.t <= keepMs);
  const last = next[next.length - 1];
  if (!last || last.lat !== lat || last.lon !== lon) next.push({ t: now, lat, lon });
  return next;
}

export interface SantaTrailSample {
  lat: number;
  lon: number;
  age: number;
}

/**
 * Star trail along Santa's recent flight path. Live Christmas Eve motion is
 * only a few pixels a second, so a short time window never clears the 95 px
 * sleigh. Walk the pose backward until the trail is SANTA_TRAIL_PX long.
 */
export function santaFlightTrail(
  when: Date,
  home: Home,
  rangeNm: number,
  ringPx: number,
  previewFacingLeft: boolean | null = null,
): SantaTrailSample[] {
  const headPose = santaPoseAt(when, previewFacingLeft);
  const reach = Math.max(40, ringPx);
  const newestFirst: SantaTrailSample[] = [];
  let lastEast = headPose.east;
  let lastNorth = headPose.north;
  const noseEast = headPose.vx;
  const noseNorth = -headPose.vy;
  let sawBehind = false;
  // Walk backward along the real path. Distance from the sleigh is not
  // monotonic on a curved Christmas Eve track, so a binary search can stop short.
  for (let back = SANTA_TRAIL_STEP_MS; back <= SANTA_TRAIL_LOOKBACK_MS; back += SANTA_TRAIL_STEP_MS) {
    const pose = santaPoseAt(new Date(when.getTime() - back), previewFacingLeft);
    const dEast = pose.east - headPose.east;
    const dNorth = pose.north - headPose.north;
    const distPx = Math.hypot(dEast, dNorth) * reach;
    // Keep stars on the sleigh side. A point ahead of the reindeer is never drawn.
    if (dEast * noseEast + dNorth * noseNorth >= 0) {
      if (sawBehind) break;
      continue;
    }
    if (distPx < SANTA_TRAIL_START_PX) continue;
    sawBehind = true;
    const gapPx = Math.hypot(pose.east - lastEast, pose.north - lastNorth) * reach;
    if (newestFirst.length && gapPx < SANTA_TRAIL_GAP_PX) continue;
    const sample = santaAircraft(pose, home, rangeNm);
    newestFirst.push({
      lat: sample.lat,
      lon: sample.lon,
      age: Math.min(1, distPx / SANTA_TRAIL_PX),
    });
    lastEast = pose.east;
    lastNorth = pose.north;
    if (distPx >= SANTA_TRAIL_PX || newestFirst.length >= SANTA_TRAIL_MAX_STARS) break;
  }
  newestFirst.reverse();
  return newestFirst;
}

export interface SantaIconOrientation {
  facingLeft: boolean;
  rotation: number;
}

/**
 * Keep the sleigh upright and the reindeer in front of screen-space velocity.
 * Base art faces right: +x is the nose, -x is the sleigh, -y is up.
 */
export function santaIconOrientation(dx: number, dy: number): SantaIconOrientation {
  if (dx < 0) return { facingLeft: true, rotation: Math.atan2(-dy, -dx) };
  const safeDx = dx === 0 && dy === 0 ? 1 : dx;
  return { facingLeft: false, rotation: Math.atan2(dy, safeDx) };
}

/** Nose, sleigh, and up vectors after the icon transform, in screen space. */
export function santaIconAxes(dx: number, dy: number): {
  facingLeft: boolean;
  rotation: number;
  nose: { x: number; y: number };
  sleigh: { x: number; y: number };
  up: { x: number; y: number };
} {
  const orient = santaIconOrientation(dx, dy);
  const c = Math.cos(orient.rotation);
  const s = Math.sin(orient.rotation);
  // Canvas applies the last transform first: scale(-1, 1) then rotate.
  const noseLocalX = orient.facingLeft ? -1 : 1;
  const sleighLocalX = orient.facingLeft ? 1 : -1;
  return {
    facingLeft: orient.facingLeft,
    rotation: orient.rotation,
    nose: { x: noseLocalX * c, y: noseLocalX * s },
    sleigh: { x: sleighLocalX * c, y: sleighLocalX * s },
    up: { x: s, y: -c },
  };
}
