import { trailAlpha } from "./trails";
import { bearingDeg, chooseZoom, haversineNm, NM_TO_M, project } from "./geo";
import { mapLabelIdent } from "./format";
import { leaderAnchor, placeLabels, type Box, type LabelMemory } from "./labelplace";
import { paintAircraftIconFast, rotorAngle, type IconSetId, type MaverickMark } from "./icons";
import { isSanta, SANTA_CALLSIGN, SANTA_CLEAR_PX, SANTA_ICON_LENGTH_PX, santaIconOrientation } from "./santa";
import { paintSantaIcon, paintSantaTrail } from "./santa-draw";
import { formatRing, ringDistances, ringLabelMask } from "./rings";
import type { Aircraft, BackgroundId, TileRequest, Units } from "./types";

/** 1.0.25: an incomplete map picture (a tile still missing) is retried at most this often. */
export const PLATE_RETRY_MS = 1000;
/**
 * 1.0.30: while the range is changing, the map and weather picture is redrawn
 * at most this often; in between, the last one is shown scaled to the new range.
 */
export const ZOOM_PLATE_MS = 350;

export interface RadarWeather {
  enabled: boolean;
  opacity: number;
  frameId: string | null;
  maxZoom: number;
}

/** One active FAA TFR near the view: outlines as [lat, lon] rings, with a short label. */
export interface TfrShape {
  id: string;
  type: string;
  label: string;
  alt: string;
  rings: number[][][];
  /** Effective start and end, UTC epoch seconds (from the FAA detail). Null when not given. */
  start?: number | null;
  end?: number | null;
  /** Place and dates from the FAA list, e.g. "San Diego, CA, Saturday, ...". */
  description?: string;
  /** The NOTAM text from the FAA detail. */
  notam?: string;
}

export interface RadarScene {
  style: BackgroundId;
  rangeNm: number;
  centerLat: number;
  centerLon: number;
  mapUpDeg: number;
  aircraft: Aircraft[];
  selectedId: string | null;
  homeLat: number;
  homeLon: number;
  homeName: string;
  weather: RadarWeather;
  units: Units;
  capture: boolean;
  minZoom: number;
  maxZoom: number;
  labels: boolean;
  sweep: boolean;
  sweepPeriodMs: number;
  rings?: number;
  trails: { id: string; points: { lat: number; lon: number; age: number }[] }[];
  /** Santa's sparkling trail, drawn even when normal aircraft trails are off. */
  santaTrail?: { lat: number; lon: number; age: number }[];
  santaFacingLeft?: boolean;
  santaPrevLat?: number;
  santaPrevLon?: number;
  santaNow?: number;
  iconSet: IconSetId;
  watchOn: boolean;
  /** Traffic just outside the ring: edge ticks only, never icons or a wake. */
  beyond?: Aircraft[];
  /** Active TFRs near the view. Drawn under the rings and aircraft. */
  tfrs?: TfrShape[];
  /** True while the shown range is still moving toward a newly picked range. */
  zooming?: boolean;
}

export type TileGetter = (req: TileRequest) => HTMLImageElement | null;

interface LabelHit {
  id: string;
  box: Box;
}

const SCOPE = "#04140e";

// TFR colors, the same as SkyVector: red (the CSS color "red") when the TFR is
// active now, orange-red #FF6000 when it starts later. No start time: active.
const TFR_LINE = "#FF0000";
const TFR_FILL = "rgba(255, 0, 0, 0.12)";
const TFR_TAG = "rgba(4, 8, 16, 0.86)";
const TFR_LATER = "#FF6000";
const TFR_LATER_FILL = "rgba(255, 96, 0, 0.12)";

/** True when the TFR has not started yet at `nowSec` (UTC epoch seconds). */
export function tfrUpcoming(tfr: TfrShape, nowSec: number): boolean {
  return typeof tfr.start === "number" && nowSec < tfr.start;
}

function tfrColor(tfr: TfrShape, nowSec: number): string {
  return tfrUpcoming(tfr, nowSec) ? TFR_LATER : TFR_LINE;
}

function tfrFill(tfr: TfrShape, nowSec: number): string {
  return tfrUpcoming(tfr, nowSec) ? TFR_LATER_FILL : TFR_FILL;
}

interface TfrLabelSpots {
  /** Label centers inside the round screen, best first. */
  candidates: { x: number; y: number }[];
  boxW: number;
  boxH: number;
  /** Box around every candidate label, for skipping aircraft labels that cannot touch one. */
  area: Box;
  /** The last spot picked (null: none fits) and when, in performance.now() milliseconds. */
  chosen: { x: number; y: number } | null;
  pickedAt: number;
}

/** 1.0.30: how often a TFR label's spot is picked again while the view stays the same. */
export const TFR_LABEL_PICK_MS = 250;

const tfrSignatures = new WeakMap<TfrShape, string>();

/** Identifies a TFR's outline. The same TFR arrives as a new object on every poll. */
function tfrSignature(tfr: TfrShape): string {
  let sig = tfrSignatures.get(tfr);
  if (sig === undefined) {
    let sum = 0;
    let count = 0;
    for (const ring of tfr.rings) {
      for (const pt of ring) {
        count += 1;
        sum += pt[0] * 31.7 + pt[1] * 17.3 + count;
      }
    }
    sig = `${tfr.id}|${tfr.rings.length}|${count}|${sum.toFixed(5)}`;
    tfrSignatures.set(tfr, sig);
  }
  return sig;
}

export interface PlateStats {
  mapDrawn: number;
  weatherDrawn: number;
  /** Share of the ring with radar echoes (0..1), or null when not measured. */
  weatherEchoes: number | null;
}

/** Share of pixels inside a centred circle whose alpha shows a real echo. */
export function echoFraction(rgba: Uint8ClampedArray, size: number, ringPx: number, minAlpha = 90): number {
  const c = size / 2;
  let inside = 0;
  let wet = 0;
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      if (Math.hypot(x + 0.5 - c, y + 0.5 - c) > ringPx) continue;
      inside += 1;
      if (rgba[(y * size + x) * 4 + 3] >= minAlpha) wet += 1;
    }
  }
  return inside ? wet / inside : 0;
}

export class RadarView {
  readonly canvas: HTMLCanvasElement;
  nmPerPx = 0.1;
  private w = 720;
  private h = 720;
  private dpr = 1;
  labelHits: LabelHit[] = [];
  /** TFR label boxes from the last frame, for tapping a TFR label. */
  tfrLabelHits: { id: string; box: Box }[] = [];
  private plate: HTMLCanvasElement | null = null;
  private plateKey = "";
  private plateStats: PlateStats = { mapDrawn: 0, weatherDrawn: 0, weatherEchoes: null };
  private labelMemory = new Map<string, LabelMemory>();
  private fps = 60;
  /** Drop the sweep glow below this frame rate. main.ts lowers it when frames are capped. */
  liteSweepBelow = 28;
  private fpsStamp = 0;
  private fpsCount = 0;
  private liteSweep = false;
  private outerRing = 200;
  private plateIncomplete = false;
  private plateBuiltAt = -Infinity;
  private plateWantKey = "";
  /** What the picture shows apart from its scale, and its scale (screen px per NM). */
  private plateBase = "";
  private platePxPerNm = 0;
  /** 1.0.30: TFR label candidates for the current view, kept between frames. */
  private tfrLabelView = "";
  private tfrLabelSpots = new Map<string, TfrLabelSpots>();

  constructor(canvas: HTMLCanvasElement) {
    this.canvas = canvas;
  }

  /**
   * 1.0.25: forget every cached picture. Called after the browser lost and
   * restored the screen's drawing surface, so nothing stale or empty is reused.
   */
  resetCaches(): void {
    this.plate = null;
    this.plateKey = "";
    this.plateWantKey = "";
    this.plateBuiltAt = -Infinity;
    this.plateBase = "";
    this.platePxPerNm = 0;
    this.overlay = null;
    this.overlayKey = "";
    this.labelSprites.clear();
    this.labelWidths.clear();
    this.boxCache.clear();
    this.tfrLabelView = "";
    this.tfrLabelSpots.clear();
  }

  resize(cssW: number, cssH: number, dpr: number): void {
    this.w = cssW;
    this.h = cssH;
    this.dpr = dpr;
    this.canvas.width = Math.max(1, Math.round(cssW * dpr));
    this.canvas.height = Math.max(1, Math.round(cssH * dpr));
    this.canvas.style.width = `${cssW}px`;
    this.canvas.style.height = `${cssH}px`;
  }

  /** Developer measuring only (?measure=1): where each label sits beside its icon. */
  labelState(): [string, number, number, number][] {
    return [...this.labelMemory].map(([id, m]) => [id, m.ox, m.oy, m.hidden ? 1 : 0]);
  }

  /** Hit-test the tail-number label only (not the aircraft icon). The visual
   *  box may be shorter than a finger; the target is at least 44 px tall.
   *  Overlapping pads resolve to the nearest visual box. */
  hitTest(x: number, y: number): string | null {
    let best: string | null = null;
    let bestD = Infinity;
    for (const hit of this.labelHits) {
      const vis = hit.box;
      const padY = Math.max(0, (44 - vis.h) / 2);
      const padX = 4;
      if (x < vis.x - padX || x > vis.x + vis.w + padX || y < vis.y - padY || y > vis.y + vis.h + padY) continue;
      const dx = x < vis.x ? vis.x - x : x > vis.x + vis.w ? x - (vis.x + vis.w) : 0;
      const dy = y < vis.y ? vis.y - y : y > vis.y + vis.h ? y - (vis.y + vis.h) : 0;
      const d = Math.hypot(dx, dy);
      if (d < bestD) {
        bestD = d;
        best = hit.id;
      }
    }
    return best;
  }

  /** The TFR whose label is under (x, y), with the same finger padding as an aircraft label. */
  hitTestTfr(x: number, y: number): string | null {
    let best: string | null = null;
    let bestD = Infinity;
    for (const hit of this.tfrLabelHits) {
      const vis = hit.box;
      const padY = Math.max(0, (44 - vis.h) / 2);
      const padX = 4;
      if (x < vis.x - padX || x > vis.x + vis.w + padX || y < vis.y - padY || y > vis.y + vis.h + padY) continue;
      const dx = x < vis.x ? vis.x - x : x > vis.x + vis.w ? x - (vis.x + vis.w) : 0;
      const dy = y < vis.y ? vis.y - y : y > vis.y + vis.h ? y - (vis.y + vis.h) : 0;
      const d = Math.hypot(dx, dy);
      if (d < bestD) {
        bestD = d;
        best = hit.id;
      }
    }
    return best;
  }

  draw(scene: RadarScene, tiles: TileGetter, now: number): PlateStats {
    const ctx = this.canvas.getContext("2d");
    if (!ctx) return { mapDrawn: 0, weatherDrawn: 0, weatherEchoes: null };
    const w = this.w;
    const h = this.h;
    const cx = w / 2;
    const cy = h / 2;
    const radius = Math.min(w, h) / 2;
    const safeR = radius * 0.9;
    const ringR = Math.max(40, safeR - 28);
    this.outerRing = ringR;
    this.nmPerPx = scene.rangeNm / ringR;
    const screenPxPerMeter = ringR / (scene.rangeNm * NM_TO_M);
    const scope = scene.style === "scope";
    const zoom = chooseZoom(
      scene.centerLat,
      screenPxPerMeter,
      scope ? 0 : scene.minZoom,
      scope ? 19 : scene.maxZoom,
    );

    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, radius - 0.5, 0, Math.PI * 2);
    ctx.clip();

    // 1.0.7: the map scale is in the key. Before, only the tile zoom level
    // was, so after a range change the map and weather radar stayed drawn at
    // the scale of the first animation frame (wrong place, and weather beyond
    // the old range missing) until a new radar frame or a pan rebuilt it.
    const tfrPart = scene.tfrs && scene.tfrs.length ? scene.tfrs.map(
      (t) => `${t.id}:${tfrUpcoming(t, Date.now() / 1000) ? "later" : "now"}:${t.rings.length}`).join(",") : "";
    const plateKey = [
      w, h, this.dpr, scene.style, zoom.z, zoom.pxPerWorldPx.toFixed(5), scene.mapUpDeg.toFixed(2),
      scene.centerLat.toFixed(4), scene.centerLon.toFixed(4),
      scene.weather.enabled ? scene.weather.frameId : "",
      scene.weather.opacity, scene.labels, tfrPart,
    ].join("|");
    // 1.0.30: during a range change the picture was rebuilt on every frame
    // (map, weather and TFR outlines), which on a Pi made each frame take a
    // large fraction of a second and could leave the page too busy to answer
    // the kiosk guard. Now the last picture is scaled to the moving range and
    // rebuilt at most every ZOOM_PLATE_MS, and once more when the range settles.
    const plateBase = [
      w, h, this.dpr, scene.style, scene.mapUpDeg.toFixed(2), scene.centerLat.toFixed(4), scene.centerLon.toFixed(4),
      scene.weather.enabled ? scene.weather.frameId : "", scene.weather.opacity, scene.labels, tfrPart,
    ].join("|");
    const pxPerNm = ringR / scene.rangeNm;
    const clock = typeof performance !== "undefined" ? performance.now() : Date.now();
    let plate: HTMLCanvasElement;
    let plateScale = 1;
    if (
      scene.zooming && this.plate && this.plateBase === plateBase && this.platePxPerNm > 0 &&
      this.plate.width === this.canvas.width && this.plate.height === this.canvas.height &&
      clock - this.plateBuiltAt < ZOOM_PLATE_MS
    ) {
      plate = this.plate;
      plateScale = pxPerNm / this.platePxPerNm;
    } else {
      plate = this.ensurePlate(plateKey, ctx, scene, tiles, scope, zoom.z, zoom.pxPerWorldPx, cx, cy, radius, ringR, plateBase, pxPerNm);
    }
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    if (plateScale !== 1) {
      if (plateScale < 1) {
        // The smaller picture leaves an edge: give it the plain background, not black.
        ctx.fillStyle = scope ? "#050607" : scene.style === "light" ? "#d5dde4" : "#070b10";
        ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);
      }
      ctx.translate(cx * this.dpr, cy * this.dpr);
      ctx.scale(plateScale, plateScale);
      ctx.translate(-cx * this.dpr, -cy * this.dpr);
    }
    ctx.drawImage(plate, 0, 0);
    ctx.restore();
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, radius - 0.5, 0, Math.PI * 2);
    ctx.clip();

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate((-scene.mapUpDeg * Math.PI) / 180);
    this.drawTrails(ctx, scene, zoom.z, zoom.pxPerWorldPx);
    ctx.restore();
    this.drawSantaTrail(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy, now);
    this.drawAircraftIcons(ctx, scene, zoom.z, zoom.pxPerWorldPx, now, false, cx, cy);
    this.drawSantaIcon(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy);

    this.drawRingsAndCompass(ctx, cx, cy, ringR, scene, scope);
    this.drawHome(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy);
    // TFR labels go under the aircraft labels, at a spot that avoids last frame's aircraft labels.
    this.drawTfrs(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy, true);
    this.labelHits = [];
    this.drawSelectionLine(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy);
    this.drawLabelsAndHits(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy, ringR, now);
    if (scene.sweep) this.paintSweep(ctx, scene, now, cx, cy, ringR, zoom.z, zoom.pxPerWorldPx);
    this.drawAircraftIcons(ctx, scene, zoom.z, zoom.pxPerWorldPx, now, true, cx, cy);
    // Paint the sleigh again above labels and any leftover trail marks.
    this.drawSantaIcon(ctx, scene, zoom.z, zoom.pxPerWorldPx, cx, cy);
    ctx.restore();
    ctx.restore();
    return this.plateStats;
  }

  private ensurePlate(
    key: string,
    _ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    tiles: TileGetter,
    scope: boolean,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
    radius: number,
    ringR: number,
    base = "",
    pxPerNm = 0,
  ): HTMLCanvasElement {
    if (this.plate && this.plateKey === key && this.plate.width === this.canvas.width && this.plate.height === this.canvas.height) {
      return this.plate;
    }
    // 1.0.25: while a map or weather tile is missing (no network, an upstream
    // error, or radar with no coverage) the picture is incomplete. Before, it
    // was rebuilt into a brand-new full-screen picture on every frame, about
    // 30 a second for as long as the tile stayed missing. That churned
    // hundreds of megabytes on the Pi and could take the page down (a white
    // screen until the watchdog restarted the browser). Now one picture is
    // reused and an incomplete one is retried at most once a second.
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (
      this.plate && this.plateKey === "" && this.plateWantKey === key && now - this.plateBuiltAt < PLATE_RETRY_MS &&
      this.plate.width === this.canvas.width && this.plate.height === this.canvas.height
    ) {
      return this.plate;
    }
    const plate = this.plate ?? document.createElement("canvas");
    if (plate.width !== this.canvas.width) plate.width = this.canvas.width;
    if (plate.height !== this.canvas.height) plate.height = this.canvas.height;
    this.plateBuiltAt = now;
    this.plateWantKey = key;
    this.plateBase = base;
    this.platePxPerNm = pxPerNm;
    const paint = plate.getContext("2d");
    if (!paint) return plate;
    paint.setTransform(1, 0, 0, 1, 0, 0);
    paint.clearRect(0, 0, plate.width, plate.height);
    paint.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    this.plateIncomplete = false;
    paint.beginPath();
    paint.arc(cx, cy, radius - 0.5, 0, Math.PI * 2);
    paint.clip();
    if (scope) {
      const glow = paint.createRadialGradient(cx, cy, ringR * 0.2, cx, cy, radius);
      glow.addColorStop(0, "#12171c");
      glow.addColorStop(1, "#050607");
      paint.fillStyle = glow;
    } else {
      paint.fillStyle = scene.style === "light" ? "#d5dde4" : "#070b10";
    }
    paint.fillRect(0, 0, this.w, this.h);
    paint.save();
    paint.translate(cx, cy);
    paint.rotate((-scene.mapUpDeg * Math.PI) / 180);
    let mapDrawn = 0;
    let weatherDrawn = 0;
    if (!scope) {
      mapDrawn = this.drawTiles(paint, tiles, "map", scene.style, z, pxPerWorld, scene.centerLat, scene.centerLon, radius, false);
      if (scene.labels) {
        this.drawTiles(paint, tiles, "map", scene.style, z, pxPerWorld, scene.centerLat, scene.centerLon, radius, true);
      }
    }
    if (scene.weather.enabled && scene.weather.frameId) {
      const screenPxPerMeter = ringR / (scene.rangeNm * NM_TO_M);
      const wz = chooseZoom(scene.centerLat, screenPxPerMeter, 2, scene.weather.maxZoom);
      paint.save();
      paint.globalAlpha = scene.weather.opacity;
      weatherDrawn = this.drawTiles(
        paint, tiles, "weather", scene.weather.frameId, wz.z, wz.pxPerWorldPx,
        scene.centerLat, scene.centerLon, radius, false,
      );
      paint.restore();
    }
    paint.restore();
    this.drawTfrs(paint, scene, z, pxPerWorld, cx, cy, false);
    this.plate = plate;
    this.plateKey = this.plateIncomplete ? "" : key;
    // 1.0.7: how much of the ring has radar echoes, so the screen can say
    // "no rain in range" instead of looking like weather is broken. Only
    // measured once the picture is complete (cheap: a 96 px probe).
    const echoes = scene.weather.enabled && scene.weather.frameId && !this.plateIncomplete
      ? this.probeEchoes(scene, tiles, cx, cy, radius, ringR)
      : null;
    this.plateStats = { mapDrawn, weatherDrawn, weatherEchoes: echoes };
    return plate;
  }

  /**
   * Active TFRs: a dashed outline with a light fill and one small label each.
   * Outlines go into the cached picture (under the rings and aircraft). Labels
   * are drawn each frame under the aircraft labels, at a spot that avoids the
   * aircraft labels from the frame before. The picture is clipped to the round
   * screen, and every label is kept wholly inside that circle, clear of the
   * range readout at the top and the status, clock and METAR at the bottom.
   */
  private drawTfrs(paint: CanvasRenderingContext2D, scene: RadarScene, z: number, pxPerWorld: number, cx: number, cy: number, labels: boolean): void {
    const list = scene.tfrs;
    if (labels) this.tfrLabelHits = [];
    if (!list || list.length === 0) return;
    paint.save();
    paint.lineJoin = "round";
    const radius = Math.min(this.w, this.h) / 2;
    const hud = [this.elementBox(["rangectl"], 3), this.elementBox(["chips"], 3), this.elementBox(["status", "clock", "metar", "attrib"], 3)];
    const placed: Box[] = [];
    const edge = 6;
    const inCircle = (lx: number, ly: number, bw: number, bh: number): boolean => {
      // All four corners of the label must be inside the circle.
      for (const [sx, sy] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
        if (Math.hypot(lx + (sx * bw) / 2 - cx, ly + (sy * bh) / 2 - cy) > radius - edge) return false;
      }
      return true;
    };
    const clear = (lx: number, ly: number, bw: number, bh: number): boolean => {
      const box = { x: lx - bw / 2, y: ly - bh / 2, w: bw, h: bh };
      return !hud.some((other) => boxesOverlap(box, other)) && !placed.some((other) => boxesOverlap(box, other));
    };
    const toPx = (pt: number[]): { x: number; y: number } => {
      const { dx, dy } = this.worldDelta(pt[0], pt[1], scene.centerLat, scene.centerLon, z, pxPerWorld);
      return this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
    };
    if (labels) {
      // 1.0.30: the label search (outline points, a grid over the shape, and
      // spots just outside it) only changes when the view or the TFR changes,
      // so it is kept between frames. Before, it was redone 30 times a second,
      // which on a Pi took about a quarter of the page's time and left too
      // little for range changes and new weather pictures (the screen froze).
      const view = [this.w, this.h, this.dpr, z, pxPerWorld.toFixed(6), scene.centerLat.toFixed(6),
        scene.centerLon.toFixed(6), scene.mapUpDeg.toFixed(3), cx, cy, radius].join("|");
      if (view !== this.tfrLabelView) {
        this.tfrLabelView = view;
        this.tfrLabelSpots.clear();
      }
    }
    for (const tfr of list) {
      const color = tfrColor(tfr, Date.now() / 1000);
      const text = tfr.alt ? `${tfr.label} · ${tfr.alt}` : tfr.label;
      const spotKey = labels ? `${tfrSignature(tfr)}|${text}` : "";
      let spots = labels ? this.tfrLabelSpots.get(spotKey) : undefined;
      if (labels) {
        paint.font = `600 16px "IBM Plex Sans", sans-serif`;
        paint.textAlign = "center";
        paint.textBaseline = "middle";
      }
      if (!spots) {
        paint.beginPath();
        const points: { x: number; y: number }[] = [];
        for (const ring of tfr.rings) {
          ring.forEach((pt, index) => {
            const spot = toPx(pt);
            if (index === 0) paint.moveTo(spot.x, spot.y);
            else paint.lineTo(spot.x, spot.y);
            points.push(spot);
          });
          paint.closePath();
        }
        if (points.length === 0) continue;
        if (!labels) {
          paint.fillStyle = tfrFill(tfr, Date.now() / 1000);
          paint.fill();
          paint.setLineDash([10, 6]);
          paint.lineWidth = 2.5;
          paint.strokeStyle = color;
          paint.stroke();
          paint.setLineDash([]);
          continue;
        }

        const boxW = paint.measureText(text).width + 16;
        const boxH = 24;
        // Candidates: just inside the top of the outline, then the other
        // outline points from the top, then a grid over the part of the shape
        // on the screen, then a short way outside the outline in each
        // direction. They are then ordered by distance from the middle of the
        // shape, so the label sits on or next to its TFR. Among spots with the
        // same aircraft-label cover, the one nearest the middle wins, so a TFR
        // label does not sit on the aircraft.
        const candidates: { x: number; y: number }[] = [];
        const onScreen = points
          .filter((p) => Math.hypot(p.x - cx, p.y - cy) < radius - edge)
          .sort((a, b) => a.y - b.y);
        for (const p of onScreen) candidates.push({ x: p.x, y: p.y + boxH / 2 + 5 });
        // Keep the search small on a busy picture.
        if (onScreen.length > 24) candidates.splice(24, onScreen.length - 24);
        const xs = points.map((p) => p.x);
        const ys = points.map((p) => p.y);
        const gx0 = Math.max(Math.min(...xs), cx - radius);
        const gx1 = Math.min(Math.max(...xs), cx + radius);
        const gy0 = Math.max(Math.min(...ys), cy - radius);
        const gy1 = Math.min(Math.max(...ys), cy + radius);
        for (let gy = gy0; gy <= gy1; gy += 18) {
          for (let gx = gx0; gx <= gx1; gx += 18) {
            if (paint.isPointInPath(gx * this.dpr, gy * this.dpr)) candidates.push({ x: gx, y: gy });
          }
        }
        const mx = (gx0 + gx1) / 2;
        const my = (gy0 + gy1) / 2;
        const halfW = (gx1 - gx0) / 2;
        const halfH = (gy1 - gy0) / 2;
        // The middle of the shape, and spots on the way from it toward the
        // middle of the screen, for a shape near the edge where the label
        // cannot fit at the middle.
        candidates.push({ x: mx, y: my });
        for (const f of [0.15, 0.3, 0.45, 0.6, 0.75, 0.9]) {
          candidates.push({ x: mx + (cx - mx) * f, y: my + (cy - my) * f });
        }
        for (const [dx, dy] of [[0, -1], [-1, 0], [1, 0], [0, 1], [-0.7, -0.7], [0.7, -0.7], [-0.7, 0.7], [0.7, 0.7]]) {
          candidates.push({ x: mx + dx * (halfW + boxW / 2 + 6), y: my + dy * (halfH + boxH / 2 + 6) });
        }
        // Only spots whose label fits wholly inside the round screen can win; that never changes for this view.
        // A spot whose label would cross the edge of the round screen is moved
        // toward the middle of the screen just far enough to fit, instead of
        // being dropped (which used to push edge TFRs' labels well away).
        const fitted: { x: number; y: number }[] = [];
        for (const c of candidates) {
          if (inCircle(c.x, c.y, boxW, boxH)) {
            fitted.push(c);
            continue;
          }
          // Straight sideways or up/down first, so the label stays level with
          // its shape; toward the middle of the screen only if that is not enough.
          let moved: { x: number; y: number } | null = null;
          for (const f of [0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6]) {
            const qx = { x: c.x + (cx - c.x) * f, y: c.y };
            if (inCircle(qx.x, qx.y, boxW, boxH)) {
              moved = qx;
              break;
            }
            const qy = { x: c.x, y: c.y + (cy - c.y) * f };
            if (inCircle(qy.x, qy.y, boxW, boxH)) {
              moved = qy;
              break;
            }
          }
          if (!moved) {
            for (const f of [0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5]) {
              const q = { x: c.x + (cx - c.x) * f, y: c.y + (cy - c.y) * f };
              if (inCircle(q.x, q.y, boxW, boxH)) {
                moved = q;
                break;
              }
            }
          }
          if (moved) fitted.push(moved);
        }
        const inside = fitted
          .map((c, i) => ({ c, i, d: Math.hypot(c.x - mx, c.y - my) }))
          .sort((a, b) => a.d - b.d || a.i - b.i)
          .map((e) => e.c);
        let left = Infinity;
        let top = Infinity;
        let right = -Infinity;
        let bottom = -Infinity;
        for (const c of inside) {
          left = Math.min(left, c.x - boxW / 2);
          top = Math.min(top, c.y - boxH / 2);
          right = Math.max(right, c.x + boxW / 2);
          bottom = Math.max(bottom, c.y + boxH / 2);
        }
        spots = { candidates: inside, boxW, boxH, area: { x: left, y: top, w: right - left, h: bottom - top }, chosen: null, pickedAt: -Infinity };
        this.tfrLabelSpots.set(spotKey, spots);
      }
      const { candidates, boxW, boxH } = spots;
      // Only the aircraft labels that reach the candidate area can cover a candidate.
      const near = this.labelHits.filter((hit) => boxesOverlap(hit.box, spots!.area));
      const covered = (x: number, y: number): number => {
        const box = { x: x - boxW / 2, y: y - boxH / 2, w: boxW, h: boxH };
        let area = 0;
        for (const hit of near) {
          const o = hit.box;
          const w = Math.min(box.x + box.w, o.x + o.w) - Math.max(box.x, o.x);
          const h = Math.min(box.y + box.h, o.y + o.h) - Math.max(box.y, o.y);
          if (w > 0 && h > 0) area += w * h;
        }
        return area;
      };
      // The spot is picked again a few times a second (aircraft labels move
      // slowly), not on every frame; a spot that is no longer clear is re-picked at once.
      const pickNow = typeof performance !== "undefined" ? performance.now() : Date.now();
      let chosen: { x: number; y: number } | undefined = spots.chosen ?? undefined;
      if (!chosen || pickNow - spots.pickedAt >= TFR_LABEL_PICK_MS || !clear(chosen.x, chosen.y, boxW, boxH)) {
        chosen = undefined;
        let chosenCover = Infinity;
        for (const c of candidates) {
          if (!clear(c.x, c.y, boxW, boxH)) continue;
          const cover = covered(c.x, c.y);
          if (cover < chosenCover) {
            chosen = c;
            chosenCover = cover;
          }
          if (cover === 0) break;
        }
        spots.chosen = chosen ?? null;
        spots.pickedAt = pickNow;
      }
      if (!chosen) continue;  // no room for the label on the round screen; the outline is still drawn
      const lx = chosen.x;
      const ly = chosen.y;
      placed.push({ x: lx - boxW / 2, y: ly - boxH / 2, w: boxW, h: boxH });
      this.tfrLabelHits.push({ id: tfr.id, box: { x: lx - boxW / 2, y: ly - boxH / 2, w: boxW, h: boxH } });
      paint.beginPath();
      roundRect(paint, lx - boxW / 2, ly - boxH / 2, boxW, boxH, 12);
      paint.fillStyle = TFR_TAG;
      paint.fill();
      paint.lineWidth = 1.5;
      paint.strokeStyle = color;
      paint.stroke();
      paint.fillStyle = color;
      paint.fillText(text, lx, ly + 1);
    }
    paint.restore();
  }

  /** Fraction (0..1) of the area inside the outer ring that shows radar echoes. */
  private probeEchoes(scene: RadarScene, tiles: TileGetter, cx: number, cy: number, radius: number, ringR: number): number | null {
    const size = 96;
    const k = size / Math.max(1, this.w);
    const probe = document.createElement("canvas");
    probe.width = size;
    probe.height = size;
    const paint = probe.getContext("2d", { willReadFrequently: true });
    if (!paint) return null;
    paint.setTransform(k, 0, 0, k, 0, 0);
    paint.translate(cx, cy);
    paint.rotate((-scene.mapUpDeg * Math.PI) / 180);
    const screenPxPerMeter = ringR / (scene.rangeNm * NM_TO_M);
    const wz = chooseZoom(scene.centerLat, screenPxPerMeter, 2, scene.weather.maxZoom);
    const drawn = this.drawTiles(
      paint, tiles, "weather", scene.weather.frameId ?? "", wz.z, wz.pxPerWorldPx,
      scene.centerLat, scene.centerLon, radius, false,
    );
    if (drawn === 0) return null;
    let data: Uint8ClampedArray;
    try {
      data = paint.getImageData(0, 0, size, size).data;
    } catch {
      return null;
    }
    return echoFraction(data, size, (ringR * k));
  }

  private noteFps(now: number): void {
    this.fpsCount += 1;
    if (this.fpsStamp === 0) this.fpsStamp = now;
    if (now - this.fpsStamp < 1000) return;
    this.fps = this.fpsCount;
    this.fpsCount = 0;
    this.fpsStamp = now;
    this.liteSweep = this.fps > 0 && this.fps < this.liteSweepBelow;
  }

  private paintSweep(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    now: number,
    cx: number,
    cy: number,
    ringR: number,
    z: number,
    pxPerWorld: number,
  ): void {
    const period = Math.max(2000, scene.sweepPeriodMs);
    const head = scene.capture ? 0.85 : ((now % period) / period) * Math.PI * 2;
    if (!scene.capture) this.noteFps(now);
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, ringR + 6, 0, Math.PI * 2);
    ctx.clip();
    const trail = ctx.createConicGradient(head, cx, cy);
    trail.addColorStop(0, "rgba(51, 255, 102, 0.5)");
    trail.addColorStop(0.01, "rgba(51, 255, 102, 0)");
    trail.addColorStop(0.88, "rgba(51, 255, 102, 0)");
    trail.addColorStop(0.95, "rgba(51, 255, 102, 0.1)");
    trail.addColorStop(0.99, "rgba(51, 255, 102, 0.28)");
    trail.addColorStop(1, "rgba(51, 255, 102, 0.5)");
    ctx.fillStyle = trail;
    ctx.fillRect(cx - ringR - 4, cy - ringR - 4, (ringR + 4) * 2, (ringR + 4) * 2);
    ctx.translate(cx, cy);
    ctx.rotate(head);
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(ringR, 0);
    ctx.strokeStyle = "rgba(0, 0, 0, 0.78)";
    ctx.lineWidth = 5;
    ctx.stroke();
    ctx.strokeStyle = "#33FF66";
    ctx.lineWidth = 2.2;
    if (!this.liteSweep) {
      ctx.shadowColor = "rgba(0, 0, 0, 0.65)";
      ctx.shadowBlur = 3;
    }
    ctx.stroke();
    ctx.restore();
    if (this.liteSweep) return;
    for (const aircraft of scene.aircraft) {
      const { dx, dy } = this.worldDelta(aircraft.lat, aircraft.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
      const spot = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
      if (Math.hypot(spot.x - cx, spot.y - cy) > ringR) continue;
      const bearing = Math.atan2(spot.y - cy, spot.x - cx);
      let behind = (head - bearing) % (Math.PI * 2);
      if (behind < 0) behind += Math.PI * 2;
      const flash = Math.exp(-behind / 0.65);
      if (flash < 0.08) continue;
      const glow = ctx.createRadialGradient(spot.x, spot.y, 0, spot.x, spot.y, 18);
      glow.addColorStop(0, `rgba(51, 255, 102, ${0.9 * flash})`);
      glow.addColorStop(1, "rgba(51, 255, 102, 0)");
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(spot.x, spot.y, 18, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  private drawTiles(
    ctx: CanvasRenderingContext2D,
    tiles: TileGetter,
    kind: "map" | "weather",
    style: string,
    z: number,
    pxPerWorld: number,
    lat: number,
    lon: number,
    radius: number,
    labels: boolean,
  ): number {
    if (pxPerWorld <= 0) return 0;
    const world = 256 * 2 ** z;
    const center = project(lat, lon);
    const cpx = center.x * world;
    const cpy = center.y * world;
    const reach = radius / pxPerWorld + 4;
    const minX = Math.floor((cpx - reach) / 256);
    const maxX = Math.floor((cpx + reach) / 256);
    const minY = Math.max(0, Math.floor((cpy - reach) / 256));
    const maxY = Math.min(2 ** z - 1, Math.floor((cpy + reach) / 256));
    const span = 2 ** z;
    const size = 256 * pxPerWorld + 0.6;
    let drawn = 0;
    let requested = 0;
    for (let ty = minY; ty <= maxY; ty += 1) {
      for (let tx = minX; tx <= maxX; tx += 1) {
        requested += 1;
        if (requested > 64) return drawn;
        const wrapped = ((tx % span) + span) % span;
        const image = tiles({ kind, style, z, x: wrapped, y: ty, labels });
        if (!image) {
          this.plateIncomplete = true;
          continue;
        }
        const dx = (tx * 256 - cpx) * pxPerWorld;
        const dy = (ty * 256 - cpy) * pxPerWorld;
        ctx.drawImage(image, dx, dy, size, size);
        drawn += 1;
      }
    }
    return drawn;
  }

  private worldDelta(lat: number, lon: number, centerLat: number, centerLon: number, z: number, pxPerWorld: number): { dx: number; dy: number } {
    const world = 256 * 2 ** z;
    const c = project(centerLat, centerLon);
    const p = project(lat, lon);
    return {
      dx: (p.x - c.x) * world * pxPerWorld,
      dy: (p.y - c.y) * world * pxPerWorld,
    };
  }

  private toScreen(dx: number, dy: number, mapUp: number, cx: number, cy: number): { x: number; y: number } {
    const a = (-mapUp * Math.PI) / 180;
    return {
      x: cx + dx * Math.cos(a) - dy * Math.sin(a),
      y: cy + dx * Math.sin(a) + dy * Math.cos(a),
    };
  }

  private drawSantaIcon(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
  ): void {
    const santa = scene.aircraft.find((item) => isSanta(item));
    if (!santa) return;
    const { dx, dy } = this.worldDelta(santa.lat, santa.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
    if (!Number.isFinite(dx) || Math.hypot(dx, dy) > this.outerRing) return;
    const spot = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
    const motion = this.santaScreenMotion(scene, santa, z, pxPerWorld, cx, cy, spot);
    const orient = santaIconOrientation(motion.dx, motion.dy);
    ctx.save();
    ctx.translate(spot.x, spot.y);
    paintSantaIcon(ctx, orient.facingLeft, SANTA_ICON_LENGTH_PX, orient.rotation);
    ctx.restore();
  }

  /** Screen-space velocity after projection and map rotation. */
  private santaScreenMotion(
    scene: RadarScene,
    santa: { lat: number; lon: number; track: number | null },
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
    spot: { x: number; y: number },
  ): { dx: number; dy: number } {
    if (scene.santaPrevLat != null && scene.santaPrevLon != null) {
      const prevDelta = this.worldDelta(scene.santaPrevLat, scene.santaPrevLon, scene.centerLat, scene.centerLon, z, pxPerWorld);
      const prev = this.toScreen(prevDelta.dx, prevDelta.dy, scene.mapUpDeg, cx, cy);
      const dx = spot.x - prev.x;
      const dy = spot.y - prev.y;
      if (Math.hypot(dx, dy) > 0.2) return { dx, dy };
    }
    const track = typeof santa.track === "number" && Number.isFinite(santa.track) ? santa.track : 90;
    const rad = ((track - scene.mapUpDeg) * Math.PI) / 180;
    return { dx: Math.sin(rad), dy: -Math.cos(rad) };
  }

  private drawSantaTrail(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
    now: number,
  ): void {
    const trail = scene.santaTrail;
    if (!trail || trail.length < 2) return;
    const santa = scene.aircraft.find((item) => isSanta(item));
    let head: { x: number; y: number } | null = null;
    let noseX = 1;
    let noseY = 0;
    if (santa) {
      const { dx, dy } = this.worldDelta(santa.lat, santa.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
      head = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
      const motion = this.santaScreenMotion(scene, santa, z, pxPerWorld, cx, cy, head);
      const speed = Math.hypot(motion.dx, motion.dy) || 1;
      noseX = motion.dx / speed;
      noseY = motion.dy / speed;
    }
    // Keep stars behind the sleigh. The icon is 95 px long, so anything inside
    // that footprint would sit on the silhouette, runners, or reindeer.
    const clearPx = SANTA_CLEAR_PX;
    const points = trail
      .map((point) => {
        const { dx, dy } = this.worldDelta(point.lat, point.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
        const spot = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
        return { x: spot.x, y: spot.y, age: point.age };
      })
      .filter((point) => {
        if (!head) return true;
        const dx = point.x - head.x;
        const dy = point.y - head.y;
        if (Math.hypot(dx, dy) < clearPx) return false;
        return dx * noseX + dy * noseY < 0;
      });
    paintSantaTrail(ctx, points, scene.santaNow ?? now);
  }

  private drawTrails(ctx: CanvasRenderingContext2D, scene: RadarScene, z: number, pxPerWorld: number): void {
    if (!scene.trails.length) return;
    ctx.save();
    ctx.lineCap = "round";
    for (const trail of scene.trails) {
      for (let index = 1; index < trail.points.length; index += 1) {
        const prev = trail.points[index - 1];
        const point = trail.points[index];
        const a = this.worldDelta(prev.lat, prev.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
        const b = this.worldDelta(point.lat, point.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
        ctx.beginPath();
        ctx.moveTo(a.dx, a.dy);
        ctx.lineTo(b.dx, b.dy);
        // Fades from the aircraft back to the oldest point. 1.0.3: wider and
        // brighter so it reads on the 720 px screen at arm's length.
        const alpha = trailAlpha(point.age).toFixed(3);
        ctx.strokeStyle = scene.style === "light" ? `rgba(20, 50, 40, ${alpha})` : `rgba(150, 255, 200, ${alpha})`;
        ctx.lineWidth = 2.2;
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  /**
   * 1.0.24: icons are placed in screen pixels (moved, never turned) so the
   * pre-turned pictures from paintAircraftIconFast can be stamped quickly.
   */
  private drawAircraftIcons(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    now: number,
    emergencyOnly: boolean,
    cx: number,
    cy: number,
  ): void {
    for (const aircraft of drawOrder(scene.aircraft, scene.selectedId)) {
      const emergency = Boolean(aircraft.emergency);
      if (emergencyOnly !== emergency) continue;
      const { dx, dy } = this.worldDelta(aircraft.lat, aircraft.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
      const dist = Math.hypot(dx, dy);
      if (!Number.isFinite(dist) || dist > this.outerRing) continue;
      const spot = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
      ctx.save();
      ctx.translate(spot.x, spot.y);
      // A missing or junk track draws nose-up instead of a NaN transform (which paints nothing).
      const track = typeof aircraft.track === "number" && Number.isFinite(aircraft.track) ? aircraft.track : 0;
      const selected = aircraft.id === scene.selectedId;
      const flashOn = emergency && (scene.capture || Math.floor(now / 500) % 2 === 0);
      if (selected) {
        ctx.beginPath();
        ctx.arc(0, 0, isSanta(aircraft) ? Math.ceil(SANTA_ICON_LENGTH_PX * 0.38) : 16, 0, Math.PI * 2);
        ctx.strokeStyle = "rgba(232, 162, 58, 0.95)";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      } else if (scene.watchOn && !emergency) {
        ctx.beginPath();
        ctx.arc(0, 0, 15, 0, Math.PI * 2);
        ctx.strokeStyle = "#3DDCFF";
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
      if (isSanta(aircraft)) {
        // Drawn again after labels so the 95 px sleigh stays visible.
      } else {
        paintAircraftIconFast(
          ctx,
          aircraft.kind ?? "unknown",
          scene.iconSet,
          {
            fill: flashOn ? "#e10600" : "#ffffff",
            military: Boolean(aircraft.military) && !emergency,
            emergency: flashOn,
            mark: aircraft.mark as MaverickMark | undefined,
            rotorRad: rotorAngle(now, Boolean(aircraft.ground)),
          },
          track - scene.mapUpDeg,
        );
      }
      ctx.restore();
    }
  }

  private overlay: HTMLCanvasElement | null = null;
  private overlayKey = "";

  /**
   * 1.0.24: range rings, ring labels, compass ticks and N/E/S/W only change
   * with the range, heading, style or the HUD, so they are painted once into
   * a see-through picture and copied each frame. Stroking them (outlined text
   * included) on every frame was the second-largest cost on the Pi.
   */
  private drawRingsAndCompass(ctx: CanvasRenderingContext2D, cx: number, cy: number, ringR: number, scene: RadarScene, scope: boolean): void {
    const pill = this.elementBox(["rangectl"], 3);
    const southHud = this.elementBox(["status", "clock", "metar", "attrib"], 3);
    const boxKey = (b: Box | null) => (b ? `${Math.round(b.x)},${Math.round(b.y)},${Math.round(b.w)},${Math.round(b.h)}` : "-");
    const key = [
      this.w, this.h, this.dpr, scene.style, scene.rangeNm.toFixed(4), scene.rings ?? 4, scene.mapUpDeg.toFixed(2),
      boxKey(pill), boxKey(southHud), typeof document !== "undefined" && document.fonts ? document.fonts.status : "",
    ].join("|");
    if (typeof document === "undefined") {
      this.drawRings(ctx, cx, cy, ringR, scene);
      this.drawCompass(ctx, cx, cy, ringR, scene.mapUpDeg, scope);
      return;
    }
    if (!this.overlay || this.overlayKey !== key || this.overlay.width !== this.canvas.width || this.overlay.height !== this.canvas.height) {
      const layer = this.overlay ?? document.createElement("canvas");
      // 1.0.30: setting a canvas size, even to the same value, throws its
      // picture away and allocates a new one. During a range change this ran
      // on every frame; now it only happens when the screen size changes.
      if (layer.width !== this.canvas.width) layer.width = this.canvas.width;
      if (layer.height !== this.canvas.height) layer.height = this.canvas.height;
      const paint = layer.getContext("2d");
      if (!paint) {
        this.drawRings(ctx, cx, cy, ringR, scene);
        this.drawCompass(ctx, cx, cy, ringR, scene.mapUpDeg, scope);
        return;
      }
      paint.setTransform(1, 0, 0, 1, 0, 0);
      paint.clearRect(0, 0, layer.width, layer.height);
      paint.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      this.drawRings(paint, cx, cy, ringR, scene);
      this.drawCompass(paint, cx, cy, ringR, scene.mapUpDeg, scope, pill, southHud);
      this.overlay = layer;
      this.overlayKey = key;
    }
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(this.overlay, 0, 0);
    ctx.restore();
  }

  private drawRings(ctx: CanvasRenderingContext2D, cx: number, cy: number, ringR: number, scene: RadarScene): void {
    const scope = scene.style === "scope";
    ctx.save();
    ctx.font = '600 11px "IBM Plex Mono", ui-monospace, monospace';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const distances = ringDistances(scene.rangeNm, scene.rings ?? 4);
    const showLabel = ringLabelMask(distances.length, ringR);
    distances.forEach((nm, index) => {
      const r = (ringR * (index + 1)) / distances.length;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      const outer = index === distances.length - 1;
      if (scope) {
        ctx.strokeStyle = outer ? "rgba(130, 255, 190, 0.85)" : "rgba(80, 255, 170, 0.38)";
        ctx.lineWidth = outer ? 1.6 : 1;
        ctx.stroke();
      } else {
        ctx.strokeStyle = "rgba(0, 0, 0, 0.55)";
        ctx.lineWidth = 2.4;
        ctx.stroke();
        ctx.strokeStyle = scene.style === "light" ? "rgba(255,255,255,0.9)" : "rgba(255,255,255,0.78)";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      if (!showLabel[index]) return;
      const label = formatRing(nm);
      const ang = (-55 * Math.PI) / 180;
      const labelR = Math.max(12, r - 12);
      const x = cx + labelR * Math.sin(ang);
      const y = cy - labelR * Math.cos(ang);
      ctx.lineWidth = 3;
      ctx.strokeStyle = "rgba(0,0,0,0.72)";
      ctx.strokeText(label, x, y);
      ctx.fillStyle = scope ? "#b8ffd4" : "#f4f7fb";
      ctx.fillText(label, x, y);
    });
    ctx.restore();
  }

  private drawCompass(
    ctx: CanvasRenderingContext2D,
    cx: number,
    cy: number,
    ringR: number,
    mapUp: number,
    scope: boolean,
    pillBox?: Box | null,
    southBox?: Box | null,
  ): void {
    const names: Record<number, string> = { 0: "N", 90: "E", 180: "S", 270: "W" };
    const radius = Math.min(this.w, this.h) / 2;
    const safeR = radius * 0.9;
    // 1.0.13: N/S/E/W sit just outside the tick ring, between the ticks and
    // the screen edge, still inside the safe circle. There was enough room
    // (ticks end at ringR+10, safe circle is 28px beyond the ring) so the
    // compass ring is not shrunk. The range pill covers the ring at 12
    // o'clock, but not the band outside it, so north can be drawn above
    // the pill; skip a letter only if its box would actually hit the pill
    // or the bottom status/time/METAR stack.
    const fontPx = 14;
    const letterR = cardinalRadius(ringR, safeR, fontPx);
    const pill = pillBox !== undefined ? pillBox : this.elementBox(["rangectl"], 3);
    const southHud = southBox !== undefined ? southBox : this.elementBox(["status", "clock", "metar", "attrib"], 3);
    ctx.save();
    ctx.font = `600 ${fontPx}px "IBM Plex Sans", sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    const halfW = fontPx * 0.55;
    const halfH = fontPx * 0.55;
    for (let deg = 0; deg < 360; deg += 10) {
      const screen = (deg - mapUp) * (Math.PI / 180);
      const inner = deg % 90 === 0 ? ringR + 1 : deg % 30 === 0 ? ringR + 4 : ringR + 6;
      const outer = Math.min(ringR + 10, ringR + safeR - ringR - 4);
      ctx.beginPath();
      ctx.moveTo(cx + inner * Math.sin(screen), cy - inner * Math.cos(screen));
      ctx.lineTo(cx + outer * Math.sin(screen), cy - outer * Math.cos(screen));
      ctx.strokeStyle = deg === 0 ? "#e8a23a" : scope ? "rgba(150,255,200,0.55)" : "rgba(255,255,255,0.72)";
      ctx.stroke();
      const name = names[deg];
      if (!name) continue;
      const lx = cx + letterR * Math.sin(screen);
      const ly = cy - letterR * Math.cos(screen);
      const box = { x: lx - halfW, y: ly - halfH, w: halfW * 2, h: halfH * 2 };
      if (boxesOverlap(box, pill) || boxesOverlap(box, southHud)) continue;
      ctx.strokeStyle = "rgba(0,0,0,0.75)";
      ctx.strokeText(name, lx, ly);
      ctx.fillStyle = deg === 0 ? "#ffcc6a" : scope ? "#d8ffe8" : "#f7fbff";
      ctx.fillText(name, lx, ly);
    }
    ctx.restore();
  }

  /** Axis-aligned box of HUD elements, in canvas pixels, or null if none are visible. */
  private boxCache = new Map<string, { at: number; box: Box | null }>();

  /** 1.0.24: HUD boxes are read from the page at most twice a second, not on every frame. */
  private elementBox(ids: string[], pad = 4): Box | null {
    const key = `${ids.join(",")}|${pad}`;
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    const hit = this.boxCache.get(key);
    if (hit && now - hit.at < 500) return hit.box;
    const box = this.readElementBox(ids, pad);
    this.boxCache.set(key, { at: now, box });
    return box;
  }

  private readElementBox(ids: string[], pad = 4): Box | null {
    const canvas = this.canvas.getBoundingClientRect();
    if (canvas.width < 2 || canvas.height < 2) return null;
    const scaleX = this.w / canvas.width;
    const scaleY = this.h / canvas.height;
    let left = Infinity;
    let top = Infinity;
    let right = -Infinity;
    let bottom = -Infinity;
    let any = false;
    for (const id of ids) {
      const el = document.getElementById(id);
      if (!el || el.hidden) continue;
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") continue;
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) continue;
      any = true;
      left = Math.min(left, rect.left);
      top = Math.min(top, rect.top);
      right = Math.max(right, rect.right);
      bottom = Math.max(bottom, rect.bottom);
    }
    if (!any) return null;
    return {
      x: (left - canvas.left) * scaleX - pad,
      y: (top - canvas.top) * scaleY - pad,
      w: (right - left) * scaleX + pad * 2,
      h: (bottom - top) * scaleY + pad * 2,
    };
  }

  private drawHome(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
  ): void {
    const { dx, dy } = this.worldDelta(scene.homeLat, scene.homeLon, scene.centerLat, scene.centerLon, z, pxPerWorld);
    const p = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
    ctx.save();
    ctx.translate(p.x, p.y);
    ctx.rotate(Math.PI / 4);
    ctx.fillStyle = "#e8a23a";
    ctx.strokeStyle = "rgba(0,0,0,0.8)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.rect(-5, -5, 10, 10);
    ctx.fill();
    ctx.stroke();
    ctx.restore();
    ctx.font = '600 11px "IBM Plex Sans", sans-serif';
    ctx.textAlign = "center";
    ctx.lineWidth = 3;
    ctx.strokeStyle = "rgba(0,0,0,0.75)";
    ctx.strokeText(fitText(ctx, scene.homeName, 72), p.x, p.y + 16);
    ctx.fillStyle = "#ffcc6a";
    ctx.fillText(fitText(ctx, scene.homeName, 72), p.x, p.y + 16);
  }

  private drawLabelsAndHits(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
    ringR: number,
    now: number,
  ): void {
    const hud = this.bottomHudBox();
    type LabelDraft = {
      id: string;
      x: number;
      y: number;
      w: number;
      h: number;
      selected: boolean;
      emergency: boolean;
      distNm: number;
      ident: string;
      stale: boolean;
    };
    const drafts: LabelDraft[] = [];
    const ranked = [...scene.aircraft, ...(scene.beyond ?? [])]
      .map((aircraft) => ({ aircraft, distNm: haversineNm(scene.centerLat, scene.centerLon, aircraft.lat, aircraft.lon) }))
      .sort((a, b) => a.distNm - b.distNm || (a.aircraft.id < b.aircraft.id ? -1 : 1));
    for (const { aircraft, distNm } of ranked) {
      const { dx, dy } = this.worldDelta(aircraft.lat, aircraft.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
      const screen = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
      const distPx = Math.hypot(dx, dy);
      if (distNm > scene.rangeNm && distNm < scene.rangeNm * 1.45) {
        const brg = bearingDeg(scene.centerLat, scene.centerLon, aircraft.lat, aircraft.lon);
        const ang = ((brg - scene.mapUpDeg) * Math.PI) / 180;
        const emergency = Boolean(aircraft.emergency) && (scene.capture || Math.floor(now / 500) % 2 === 0);
        this.drawOutsideTick(ctx, cx, cy, ringR, ang, emergency ? "#e10600" : "#ffffff");
        continue;
      }
      if (distPx > ringR) continue;
      const selected = aircraft.id === scene.selectedId;
      const stale = (aircraft.seenSec ?? 0) > 25;
      // 1.0.13: the map box shows only the tail number (registration, else
      // callsign, else hex). Flight data lives on the detail card.
      const ident = isSanta(aircraft) ? SANTA_CALLSIGN : mapLabelIdent(aircraft);
      const boxW = this.labelWidth(ctx, ident);
      const boxH = 20;
      const labelH = boxH;
      drafts.push({
        id: aircraft.id,
        x: screen.x,
        y: screen.y,
        w: boxW,
        h: labelH,
        selected,
        emergency: Boolean(aircraft.emergency),
        distNm,
        ident,
        stale,
      });
    }
    const placed = placeLabels(drafts, {
      cx,
      cy,
      radius: ringR - 4,
      obstacles: hud ? [hud] : [],
      memory: this.labelMemory,
      now: scene.capture ? undefined : now,
    });
    const byId = new Map(placed.map((item) => [item.id, item]));
    // 1.0.24: when a label has to move to another side of its icon it slides
    // there in about a quarter second instead of jumping.
    const step = this.labelGlideAt ? Math.min(250, Math.max(0, now - this.labelGlideAt)) : 0;
    this.labelGlideAt = now;
    const ease = scene.capture ? 1 : 1 - Math.exp(-step / LABEL_GLIDE_MS);
    const shownNow = new Map<string, { ox: number; oy: number }>();
    for (const draft of drafts) {
      const result = byId.get(draft.id);
      if (!result) continue;
      const was = this.labelShown.get(draft.id);
      let ox = result.ox;
      let oy = result.oy;
      if (was && (was.ox !== ox || was.oy !== oy)) {
        ox = was.ox + (ox - was.ox) * ease;
        oy = was.oy + (oy - was.oy) * ease;
        if (Math.abs(ox - result.ox) < 0.3 && Math.abs(oy - result.oy) < 0.3) {
          ox = result.ox;
          oy = result.oy;
        }
      }
      shownNow.set(draft.id, { ox, oy });
      const box = { x: draft.x + ox, y: draft.y + oy, w: result.box.w, h: result.box.h };
      if (draft.id === "santa1") {
        const pad = SANTA_CLEAR_PX;
        const padY = Math.ceil(SANTA_ICON_LENGTH_PX * (300 / 965) / 2) + 6;
        if (box.x < draft.x + pad && box.x + box.w > draft.x - pad && box.y < draft.y + padY && box.y + box.h > draft.y - padY) {
          if (box.x + box.w / 2 >= draft.x) box.x = draft.x + pad;
          else box.x = draft.x - pad - box.w;
        }
      }
      ctx.save();
      if (result.leader) {
        const tip = leaderAnchor(draft.x, draft.y, box);
        ctx.beginPath();
        ctx.moveTo(draft.x, draft.y);
        ctx.lineTo(tip.x, tip.y);
        ctx.strokeStyle = draft.selected ? "rgba(232, 162, 58, 0.7)" : "rgba(255, 255, 255, 0.35)";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.globalAlpha = draft.stale ? 0.45 : 1;
      // 1.0.24: the box is painted once into a small picture and stamped on
      // whole pixels, so the text stays sharp and costs one copy per frame.
      const sprite = this.labelSprite(draft.ident, box.w, box.h, draft.selected, draft.emergency);
      if (sprite) {
        ctx.drawImage(sprite, Math.round(box.x) - 1, Math.round(box.y) - 1, box.w + 2, box.h + 2);
      } else {
        paintLabelBox(ctx, Math.round(box.x), Math.round(box.y), box.w, box.h, draft.ident, draft.selected, draft.emergency);
      }
      ctx.restore();
      this.labelHits.push({ id: draft.id, box });
    }
    this.labelShown = shownNow;
  }

  private labelWidths = new Map<string, number>();
  private labelShown = new Map<string, { ox: number; oy: number }>();
  private labelGlideAt = 0;
  private labelSprites = new Map<string, HTMLCanvasElement | null>();

  private labelWidth(ctx: CanvasRenderingContext2D, ident: string): number {
    let w = this.labelWidths.get(ident);
    if (w === undefined) {
      ctx.save();
      ctx.font = LABEL_FONT;
      w = Math.min(118, Math.max(52, Math.ceil(ctx.measureText(ident).width) + 14));
      ctx.restore();
      if (this.labelWidths.size > 600) this.labelWidths.clear();
      this.labelWidths.set(ident, w);
    }
    return w;
  }

  private labelSprite(ident: string, w: number, h: number, selected: boolean, emergency: boolean): HTMLCanvasElement | null {
    const key = `${ident}|${w}|${h}|${selected ? 1 : 0}|${emergency ? 1 : 0}|${this.dpr}`;
    let sprite = this.labelSprites.get(key);
    if (sprite !== undefined) return sprite;
    if (this.labelSprites.size > 400) this.labelSprites.clear();
    sprite = null;
    if (typeof document !== "undefined") {
      const canvas = document.createElement("canvas");
      canvas.width = Math.ceil((w + 2) * this.dpr);
      canvas.height = Math.ceil((h + 2) * this.dpr);
      const paint = canvas.getContext("2d");
      if (paint) {
        paint.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
        paintLabelBox(paint, 1, 1, w, h, ident, selected, emergency);
        sprite = canvas;
      }
    }
    // Fonts may still be loading: only keep the picture once they are in.
    if (sprite && typeof document !== "undefined" && document.fonts && document.fonts.status !== "loaded") {
      return sprite;
    }
    this.labelSprites.set(key, sprite);
    return sprite;
  }

  private hudCache: { at: number; box: Box | null } = { at: -Infinity, box: null };

  /** 1.0.24: the HUD box is read from the page at most twice a second, not on every frame. */
  private bottomHudBox(): Box | null {
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (now - this.hudCache.at < 500) return this.hudCache.box;
    const box = this.readBottomHudBox();
    this.hudCache = { at: now, box };
    return box;
  }

  private readBottomHudBox(): Box | null {
    const canvas = this.canvas.getBoundingClientRect();
    if (canvas.width < 2 || canvas.height < 2) return null;
    const scaleX = this.w / canvas.width;
    const scaleY = this.h / canvas.height;
    let left = Infinity;
    let top = Infinity;
    let right = -Infinity;
    let bottom = -Infinity;
    let any = false;
    for (const id of ["status", "clock", "metar", "attrib", "copyright"]) {
      const el = document.getElementById(id);
      if (!el || el.hidden) continue;
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") continue;
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) continue;
      any = true;
      left = Math.min(left, rect.left);
      top = Math.min(top, rect.top);
      right = Math.max(right, rect.right);
      bottom = Math.max(bottom, rect.bottom);
    }
    if (!any) return null;
    const pad = 4;
    return {
      x: (left - canvas.left) * scaleX - pad,
      y: (top - canvas.top) * scaleY - pad,
      w: (right - left) * scaleX + pad * 2,
      h: (bottom - top) * scaleY + pad * 2,
    };
  }

  private drawSelectionLine(
    ctx: CanvasRenderingContext2D,
    scene: RadarScene,
    z: number,
    pxPerWorld: number,
    cx: number,
    cy: number,
  ): void {
    if (!scene.selectedId) return;
    const selected = scene.aircraft.find((item) => item.id === scene.selectedId);
    if (!selected) return;
    const { dx, dy } = this.worldDelta(selected.lat, selected.lon, scene.centerLat, scene.centerLon, z, pxPerWorld);
    const screen = this.toScreen(dx, dy, scene.mapUpDeg, cx, cy);
    ctx.save();
    ctx.setLineDash([3, 4]);
    ctx.strokeStyle = "rgba(232, 162, 58, 0.85)";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(screen.x, screen.y);
    ctx.stroke();
    ctx.restore();
  }

  private drawOutsideTick(ctx: CanvasRenderingContext2D, cx: number, cy: number, ringR: number, ang: number, color: string): void {
    const x = cx + ringR * Math.sin(ang);
    const y = cy - ringR * Math.cos(ang);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(ang);
    ctx.beginPath();
    ctx.moveTo(0, -7);
    ctx.lineTo(4, 4);
    ctx.lineTo(-4, 4);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
    ctx.restore();
  }
}

/**
 * 1.0.24: icons are painted in a fixed order (by id, the selected one last),
 * not in the order the feed lists them. adsb.fi reshuffles its list from one
 * answer to the next, so two overlapping planes kept swapping which one was on
 * top.
 */
export function drawOrder<T extends { id: string }>(list: T[], selectedId: string | null): T[] {
  return [...list].sort((a, b) => {
    const sa = a.id === selectedId ? 1 : 0;
    const sb = b.id === selectedId ? 1 : 0;
    return sa - sb || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
  });
}

/** 1.0.24: time constant of a label sliding to its new side. */
export const LABEL_GLIDE_MS = 70;

const LABEL_FONT = '600 12px "IBM Plex Sans", sans-serif';

function paintLabelBox(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  ident: string,
  selected: boolean,
  emergency: boolean,
): void {
  roundRect(ctx, x, y, w, h, 6);
  ctx.fillStyle = selected ? "rgba(42, 28, 8, 0.92)" : "rgba(6, 10, 14, 0.82)";
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = selected ? "#e8a23a" : emergency ? "#e10600" : "rgba(255,255,255,0.14)";
  ctx.stroke();
  ctx.font = LABEL_FONT;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillStyle = emergency && !selected ? "#ffd0c8" : "#f4f7fb";
  ctx.fillText(fitText(ctx, ident, w - 10), x + 6, y + h / 2);
}

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function fitText(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let trimmed = text;
  while (trimmed.length > 1 && ctx.measureText(`${trimmed}…`).width > maxWidth) trimmed = trimmed.slice(0, -1);
  return `${trimmed}…`;
}

/** Radius of the N/S/E/W labels: just outside the tick ring (ringR+10), inside the safe circle. */
export function cardinalRadius(ringR: number, safeR: number, fontPx = 14): number {
  return Math.min(ringR + 20, safeR - fontPx / 2 - 2);
}

function boxesOverlap(a: Box | null, b: Box | null): boolean {
  if (!a || !b) return false;
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

/** Half-width, in degrees either side of 12 o'clock, of the top range selector over the compass letters. */
export const TOP_PILL_HALF_DEG = 22;

/** Screen angle from 12 o'clock in -180..180 degrees. */
export function angleFromTop(screenDeg: number): number {
  return ((((screenDeg % 360) + 540) % 360) - 180);
}
