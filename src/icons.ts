import type { AircraftKind } from "./types";
import paths from "./maverick-paths.json";

/** Maverick is the only aircraft icon set. */
export type IconSetId = "maverick";

export type MaverickMark = "light" | "twin" | "bizjet" | "heavy" | "fighter" | "rotor" | "lighter" | "drone" | "unknown";

export const MAVERICK_LEGEND: { mark: MaverickMark; kind: AircraftKind; label: string }[] = [
  { mark: "light", kind: "light", label: "Light" },
  { mark: "twin", kind: "light", label: "Twin" },
  { mark: "bizjet", kind: "jet", label: "Business/Regional" },
  { mark: "heavy", kind: "jet", label: "Airliner/Heavy" },
  { mark: "fighter", kind: "jet", label: "Fighter" },
  { mark: "rotor", kind: "rotor", label: "Helicopter" },
  { mark: "lighter", kind: "lighter", label: "Airship" },
  { mark: "drone", kind: "uav", label: "Drone" },
  { mark: "unknown", kind: "unknown", label: "Unknown" },
];

export const ICON_KINDS: AircraftKind[] = ["jet", "light", "rotor", "uav", "lighter", "unknown"];

const MAVERICK_PATHS: Record<Exclude<MaverickMark, "rotor" | "lighter" | "unknown">, string> = paths;

/** Longest side of the source art is 92. On the screen that side is 28 px. */
const MAVERICK_SCALE = 28 / 92;

/** Helicopter icons are drawn 22% larger than the other kinds. */
export const ROTOR_ICON_SCALE = 1.22;
/** Airborne main-rotor rate, revolutions per second. */
export const ROTOR_RPS_AIR = 1;
/** Grounded helicopters keep a slow idle spin so the rotor still reads as a rotor. */
export const ROTOR_RPS_GROUND = 0.25;

export function rotorAngle(nowMs: number, ground: boolean): number {
  const rps = ground ? ROTOR_RPS_GROUND : ROTOR_RPS_AIR;
  return ((nowMs / 1000) * rps * Math.PI * 2) % (Math.PI * 2);
}

export function iconSetId(_value: string | null | undefined): IconSetId {
  return "maverick";
}

export function paintAircraftIcon(
  ctx: CanvasRenderingContext2D,
  kind: AircraftKind,
  _set: IconSetId,
  options: { fill: string; military: boolean; emergency: boolean; mark?: MaverickMark; rotorRad?: number },
): void {
  const dark = "rgba(10, 16, 22, 0.94)";
  const accent = options.emergency ? "#e10600" : options.military ? "#14944A" : dark;
  const mark = options.mark ?? markFromKind(kind);
  ctx.save();
  if (kind === "rotor" || mark === "rotor") {
    ctx.scale(ROTOR_ICON_SCALE, ROTOR_ICON_SCALE);
  }
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.beginPath();
  drawMaverick(ctx, mark);
  ctx.fillStyle = options.fill;
  ctx.fill("nonzero");
  ctx.lineWidth = 1.35;
  ctx.strokeStyle = dark;
  ctx.stroke();
  if (accent !== dark) {
    ctx.lineWidth = 2.15;
    ctx.strokeStyle = accent;
    ctx.stroke();
  }
  if (kind === "rotor" || mark === "rotor") {
    paintRotorBlades(ctx, options.rotorRad ?? 0, accent, dark);
  }
  ctx.restore();
}

/**
 * 1.0.24: the same Maverick icon, painted once per nose direction into a small
 * picture and then stamped on every frame. On the Pi every frame is drawn
 * without the graphics chip, and tracing ~85 detailed outlines 30 times a
 * second was the biggest cost on the screen; in busy skies the frame rate fell
 * to about 9 a second and planes hopped. Stamping a turned picture is still
 * slow without the graphics chip, so each direction (every 2 degrees) gets
 * its own picture and is only moved, never turned, when stamped. Helicopters
 * keep the live outline so their rotor still turns.
 */
export const SPRITE_PX = 36;
export const SPRITE_STEP_DEG = 2;
const sprites = new Map<string, HTMLCanvasElement | OffscreenCanvas | null>();
/**
 * 1.0.25: at most this many cached icon pictures (about 6 MB). 1.0.24 allowed
 * 4000 (about 20 MB plus per-picture overhead) on a Pi that also runs the
 * browser without the graphics chip.
 */
export const SPRITE_LIMIT = 1200;

/** 1.0.25: drop every cached icon picture (after the drawing surface was lost). */
export function clearSpriteCache(): void {
  sprites.clear();
}

/** 1.0.25: how many icon pictures are cached (tests and the screen log). */
export function spriteCacheSize(): number {
  return sprites.size;
}

/** Painted at the screen's own pixel size so stamping it never has to shrink it. */
function spriteScale(): number {
  if (typeof window === "undefined" || typeof document === "undefined") return 1;
  const dpr = document.body?.classList.contains("kiosk") ? 1 : Math.min(window.devicePixelRatio || 1, 2);
  return Math.max(1, Math.round(dpr));
}

/** Nose direction rounded to the picture step, 0..359. */
export function spriteBucket(deg: number): number {
  if (!Number.isFinite(deg)) return 0;
  const step = Math.round((((deg % 360) + 360) % 360) / SPRITE_STEP_DEG) * SPRITE_STEP_DEG;
  return step % 360;
}

function makeSprite(
  kind: AircraftKind,
  options: { fill: string; military: boolean; emergency: boolean; mark?: MaverickMark },
  deg: number,
  scale: number,
  reuse?: HTMLCanvasElement | OffscreenCanvas | null,
): HTMLCanvasElement | OffscreenCanvas | null {
  const size = SPRITE_PX * scale;
  let canvas: HTMLCanvasElement | OffscreenCanvas;
  if (reuse && reuse.width === size && reuse.height === size) {
    // 1.0.26: repaint a picture that just left the cache instead of making a
    // new one, so a long run does not keep allocating small canvases.
    canvas = reuse;
    const old = canvas.getContext("2d") as CanvasRenderingContext2D | null;
    if (old) {
      old.setTransform(1, 0, 0, 1, 0, 0);
      old.clearRect(0, 0, size, size);
    }
  } else if (typeof OffscreenCanvas !== "undefined") canvas = new OffscreenCanvas(size, size);
  else if (typeof document !== "undefined") {
    canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
  } else return null;
  const paint = canvas.getContext("2d") as CanvasRenderingContext2D | null;
  if (!paint) return null;
  paint.setTransform(scale, 0, 0, scale, size / 2, size / 2);
  paint.rotate((deg * Math.PI) / 180);
  paintAircraftIcon(paint, kind, "maverick", options);
  return canvas;
}

/**
 * Paint an aircraft at the current origin with its nose at `deg` (screen
 * degrees, 0 = up). The context must not be turned; it may be moved.
 */
export function paintAircraftIconFast(
  ctx: CanvasRenderingContext2D,
  kind: AircraftKind,
  set: IconSetId,
  options: { fill: string; military: boolean; emergency: boolean; mark?: MaverickMark; rotorRad?: number },
  deg: number,
): void {
  const mark = options.mark ?? markFromKind(kind);
  if (kind === "rotor" || mark === "rotor") {
    ctx.save();
    ctx.rotate((deg * Math.PI) / 180);
    paintAircraftIcon(ctx, kind, set, options);
    ctx.restore();
    return;
  }
  const scale = spriteScale();
  const bucket = spriteBucket(deg);
  const key = `${kind}|${mark}|${options.fill}|${options.military ? 1 : 0}|${options.emergency ? 1 : 0}|${scale}|${bucket}`;
  let sprite = sprites.get(key);
  if (sprite === undefined) {
    // 1.0.26: least recently used out (1.0.24 and 1.0.25 emptied the whole
    // cache and painted every picture again), and its canvas is reused.
    let reuse: HTMLCanvasElement | OffscreenCanvas | null = null;
    while (sprites.size >= SPRITE_LIMIT) {
      const oldest = sprites.keys().next().value as string | undefined;
      if (oldest === undefined) break;
      reuse = sprites.get(oldest) ?? reuse;
      sprites.delete(oldest);
    }
    sprite = makeSprite(kind, { ...options, mark }, bucket, scale, reuse);
    sprites.set(key, sprite);
  } else if (sprites.size > SPRITE_LIMIT / 2) {
    sprites.delete(key);
    sprites.set(key, sprite);
  }
  if (!sprite) {
    ctx.save();
    ctx.rotate((deg * Math.PI) / 180);
    paintAircraftIcon(ctx, kind, set, options);
    ctx.restore();
    return;
  }
  ctx.drawImage(sprite as CanvasImageSource, -SPRITE_PX / 2, -SPRITE_PX / 2, SPRITE_PX, SPRITE_PX);
}

function markFromKind(kind: AircraftKind): MaverickMark {
  if (kind === "light") return "light";
  if (kind === "jet") return "heavy";
  if (kind === "rotor") return "rotor";
  if (kind === "uav") return "drone";
  if (kind === "lighter") return "lighter";
  return "unknown";
}

function drawMaverick(ctx: CanvasRenderingContext2D, mark: MaverickMark): void {
  if (mark === "rotor") {
    drawMaverickRotor(ctx);
    return;
  }
  if (mark === "lighter") {
    drawMaverickAirship(ctx);
    return;
  }
  if (mark === "unknown") {
    drawDiamond(ctx);
    return;
  }
  traceMaverickPath(ctx, MAVERICK_PATHS[mark]);
}

function traceMaverickPath(ctx: CanvasRenderingContext2D, d: string): void {
  const tokens = d.match(/[MLCZ]|-?(?:\d+\.\d+|\d+|\.\d+)/gi);
  if (!tokens) return;
  let index = 0;
  let command = "";
  let cx = 0;
  let cy = 0;
  let sx = 0;
  let sy = 0;
  const take = () => parseFloat(tokens[index += 1, index - 1]) * MAVERICK_SCALE;
  while (index < tokens.length) {
    const token = tokens[index];
    if (/^[MLCZ]$/i.test(token)) {
      command = token.toUpperCase();
      index += 1;
      if (command === "Z") {
        ctx.closePath();
        cx = sx;
        cy = sy;
        continue;
      }
    }
    if (command === "M") {
      cx = take();
      cy = take();
      ctx.moveTo(cx, cy);
      sx = cx;
      sy = cy;
      command = "L";
    } else if (command === "L") {
      cx = take();
      cy = take();
      ctx.lineTo(cx, cy);
    } else if (command === "C") {
      const x1 = take();
      const y1 = take();
      const x2 = take();
      const y2 = take();
      const x = take();
      const y = take();
      ctx.bezierCurveTo(x1, y1, x2, y2, x, y);
      cx = x;
      cy = y;
    }
  }
}

/** Helicopter fuselage used by Maverick (unchanged from the previous Linecut body). */
function drawMaverickRotor(ctx: CanvasRenderingContext2D): void {
  ctx.moveTo(0, -7.6);
  ctx.bezierCurveTo(3.3, -7.6, 3.5, -3.2, 3.1, 1.2);
  ctx.lineTo(1.25, 3.2);
  ctx.lineTo(1.05, 11.6);
  ctx.lineTo(3.6, 13);
  ctx.lineTo(3.3, 14.3);
  ctx.lineTo(0, 13.1);
  ctx.lineTo(-3.3, 14.3);
  ctx.lineTo(-3.6, 13);
  ctx.lineTo(-1.05, 11.6);
  ctx.lineTo(-1.25, 3.2);
  ctx.lineTo(-3.1, 1.2);
  ctx.bezierCurveTo(-3.5, -3.2, -3.3, -7.6, 0, -7.6);
  ctx.closePath();
}

/** Airship envelope used by Maverick (unchanged from the previous Linecut body). */
function drawMaverickAirship(ctx: CanvasRenderingContext2D): void {
  ctx.ellipse(0, -1.2, 4.7, 13, 0, 0, Math.PI * 2);
  ctx.moveTo(-1.1, 8.2);
  ctx.lineTo(-6.4, 12.6);
  ctx.lineTo(-1.15, 12.6);
  ctx.closePath();
  ctx.moveTo(1.1, 8.2);
  ctx.lineTo(6.4, 12.6);
  ctx.lineTo(1.15, 12.6);
  ctx.closePath();
}

function drawDiamond(ctx: CanvasRenderingContext2D): void {
  ctx.moveTo(0, -8);
  ctx.lineTo(6.5, 0);
  ctx.lineTo(0, 8);
  ctx.lineTo(-6.5, 0);
  ctx.closePath();
}

/** Main rotor disc (static) and blades (rotated around the hub). The hub is
 *  slightly forward of the icon origin. */
function paintRotorBlades(
  ctx: CanvasRenderingContext2D,
  angle: number,
  accent: string,
  _dark: string,
): void {
  const y = -2.4;
  const r = 11;
  ctx.beginPath();
  ctx.arc(0, y, r, 0, Math.PI * 2);
  ctx.lineWidth = 1.15;
  ctx.strokeStyle = accent;
  ctx.stroke();
  ctx.save();
  ctx.translate(0, y);
  ctx.rotate(angle);
  ctx.beginPath();
  ctx.moveTo(-r + 1, 0);
  ctx.lineTo(r - 1, 0);
  ctx.moveTo(0, -r + 1);
  ctx.lineTo(0, r - 1);
  ctx.lineWidth = 1.15;
  ctx.strokeStyle = accent;
  ctx.stroke();
  ctx.restore();
}
