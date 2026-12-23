/** Santa sleigh on Dec 23–Dec 24 local time: live window, visit cadence, flight pose, altitude. */
import { offsetNm } from "./geo";
import type { Aircraft, Home, Units } from "./types";
import { blockAltitude } from "./format";

export const SANTA_ID = "santa1";
export const SANTA_CALLSIGN = "SANTA1";
export const SANTA_TYPE = "SLEIGH";
export const SANTA_ALT_MIN_FT = 500;
export const SANTA_ALT_MAX_FT = 45000;
/** 69 px long, keeping the approved sleigh aspect ratio. */
export const SANTA_ICON_LENGTH_PX = 69;
export const VISIT_MS = 30 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;
const PATH_CYCLE_MS = 42_000;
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

/** Local calendar is Dec 23 or Dec 24, from Dec 23 00:00 until midnight Dec 25. */
export function isSantaLiveLocal(when: Date): boolean {
  return when.getMonth() === 11 && (when.getDate() === 23 || when.getDate() === 24);
}

/** Local calendar date is Christmas Eve (Dec 24). */
export function isChristmasEveLocal(when: Date): boolean {
  return when.getMonth() === 11 && when.getDate() === 24;
}

export function santaEnabled(config: { santa?: { enabled?: boolean } } | null | undefined): boolean {
  return config?.santa?.enabled !== false;
}

/**
 * Deterministic visit list for one local day in the Santa window.
 * Each visit lasts about 30 minutes, with a random break before the next.
 * Seeded by year and calendar day so a refresh keeps the same schedule.
 */
function santaDayVisits(year: number, monthDay: number): SantaVisit[] {
  const rand = mulberry32((year * 10000 + monthDay) >>> 0);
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

/** Deterministic visit list for local Christmas Eve (Dec 24). */
export function christmasEveVisits(year: number): SantaVisit[] {
  return santaDayVisits(year, 1224);
}

/** Visit list for the local Santa day: Dec 23 or Dec 24. */
export function santaVisitsForLocalDay(when: Date): SantaVisit[] {
  const monthDay = when.getDate() === 23 ? 1223 : 1224;
  return santaDayVisits(when.getFullYear(), monthDay);
}

export function msSinceLocalMidnight(when: Date): number {
  return ((when.getHours() * 60 + when.getMinutes()) * 60 + when.getSeconds()) * 1000 + when.getMilliseconds();
}

export function visitActiveAt(when: Date, visits: SantaVisit[] = santaVisitsForLocalDay(when)): boolean {
  if (!isSantaLiveLocal(when)) return false;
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

function waypoint(year: number, index: number): { east: number; north: number } {
  const rand = mulberry32((year * 10007 + index * 9176 + 19) >>> 0);
  const angle = rand() * Math.PI * 2;
  const radius = PATH_RADIUS * (0.28 + rand() * 0.72);
  return { east: Math.cos(angle) * radius, north: Math.sin(angle) * radius };
}

function smootherstep(t: number): number {
  const x = Math.max(0, Math.min(1, t));
  return x * x * x * (x * (x * 6 - 15) + 10);
}

function clampAlt(ft: number): number {
  return Math.max(SANTA_ALT_MIN_FT, Math.min(SANTA_ALT_MAX_FT, ft));
}

/** Smooth pose inside the round screen. Preview can lock left or right flight. */
export function santaPoseAt(when: Date, previewFacingLeft: boolean | null = null): SantaPose {
  const year = when.getFullYear();
  const t = isSantaLiveLocal(when) || previewFacingLeft != null
    ? (previewFacingLeft != null ? 12 * 60 * 60 * 1000 + when.getMilliseconds() : msSinceLocalMidnight(when))
    : msSinceLocalMidnight(when);
  const cycle = PATH_CYCLE_MS;
  const index = Math.floor(t / cycle);
  const u = smootherstep((t % cycle) / cycle);
  const a = waypoint(year, index);
  const b = waypoint(year, index + 1);
  let east = a.east + (b.east - a.east) * u;
  let north = a.north + (b.north - a.north) * u;
  const dist = Math.hypot(east, north);
  if (dist > PATH_RADIUS) {
    east *= PATH_RADIUS / dist;
    north *= PATH_RADIUS / dist;
  }
  let vx = b.east - a.east;
  let vy = b.north - a.north;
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
  return {
    east,
    north,
    vx,
    vy: -vy,
    track,
    altFt,
    vsFpm,
    gsKt: 420,
    facingLeft: previewFacingLeft ?? vx < 0,
  };
}

export function santaAircraft(pose: SantaPose, home: Home, rangeNm: number): Aircraft {
  const spot = offsetNm(home.lat, home.lon, pose.north * rangeNm, pose.east * rangeNm);
  return {
    id: SANTA_ID,
    hex: null,
    callsign: `${SANTA_CALLSIGN} (${SANTA_TYPE})`,
    registration: null,
    typeCode: SANTA_TYPE,
    owner: "SLEIGH",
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

export function santaListName(): string {
  return `${SANTA_CALLSIGN} (${SANTA_TYPE})`;
}

export function santaMapIdent(altFt: number | null, units: Units): string {
  return `${santaListName()}  ${blockAltitude(altFt, false, units)}`;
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
