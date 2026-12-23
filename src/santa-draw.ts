/** Draw the approved Santa sleigh icon and the sparkling star-light trail. */
import { SANTA_ICON_LENGTH_PX } from "./santa";

const RED = "#FF2424";
const GREEN = "#00E65A";
const WHITE = "#FFFFFF";

let icon: HTMLImageElement | HTMLCanvasElement | null = null;
let iconReady = false;
let iconFailed = false;
let iconUrl = "";

export function setSantaIconUrl(url: string): void {
  iconUrl = url;
}

export function preloadSantaIcon(): void {
  if (icon || typeof Image === "undefined" || !iconUrl) return;
  icon = new Image();
  icon.decoding = "async";
  icon.onload = () => {
    try {
      const raster = document.createElement("canvas");
      raster.width = 965;
      raster.height = 300;
      const paint = raster.getContext("2d");
      if (paint && icon) {
        paint.drawImage(icon, 0, 0, 965, 300);
        icon = raster;
      }
    } catch {
      // Keep the SVG image if rasterizing is not available.
    }
    iconReady = true;
  };
  icon.onerror = () => {
    iconFailed = true;
  };
  icon.src = iconUrl;
}

export function santaIconReady(): boolean {
  preloadSantaIcon();
  return iconReady && Boolean(icon);
}

/** Paint the sleigh upright. Faces right by default; flying left mirrors it. */
export function paintSantaIcon(ctx: CanvasRenderingContext2D, facingLeft: boolean, lengthPx = SANTA_ICON_LENGTH_PX): void {
  preloadSantaIcon();
  const width = lengthPx;
  const height = lengthPx * (300 / 965);
  ctx.save();
  if (facingLeft) ctx.scale(-1, 1);
  if (iconReady && icon && !iconFailed) {
    ctx.drawImage(icon, -width / 2, -height / 2, width, height);
  } else {
    ctx.fillStyle = RED;
    ctx.beginPath();
    ctx.ellipse(0, 0, width * 0.42, height * 0.38, 0, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.restore();
}

function starPath(ctx: CanvasRenderingContext2D, x: number, y: number, r: number): void {
  ctx.beginPath();
  ctx.moveTo(x, y - r);
  ctx.quadraticCurveTo(x + r * 0.18, y - r * 0.18, x + r, y);
  ctx.quadraticCurveTo(x + r * 0.18, y + r * 0.18, x, y + r);
  ctx.quadraticCurveTo(x - r * 0.18, y + r * 0.18, x - r, y);
  ctx.quadraticCurveTo(x - r * 0.18, y - r * 0.18, x, y - r);
  ctx.closePath();
}

const TRAIL_COLORS = [RED, GREEN, WHITE, WHITE, GREEN, RED];

export function paintSantaTrail(
  ctx: CanvasRenderingContext2D,
  points: { x: number; y: number; age: number }[],
  now: number,
): void {
  if (points.length < 2) return;
  ctx.save();
  for (let i = 0; i < points.length; i += 1) {
    // Draw every other sample so the trail stays light and spaced out.
    if (i % 2 === 1) continue;
    const point = points[i];
    const fade = Math.max(0, 1 - point.age);
    if (fade <= 0.04) continue;
    const twinkle = 0.62 + 0.38 * Math.sin(now / 180 + i * 1.7);
    const alpha = fade * twinkle;
    const color = TRAIL_COLORS[i % TRAIL_COLORS.length];
    // Full star size tapers from about 6 px near the sleigh to about 3 px at the tail.
    const starSize = 3 + 3 * fade;
    const starR = starSize / 2;
    ctx.shadowColor = color;
    ctx.shadowBlur = 1.4;
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    starPath(ctx, point.x, point.y, starR);
    ctx.fill();
    ctx.shadowBlur = 0;
    const dust = fade > 0.55 ? 2 : 1;
    for (let d = 0; d < dust; d += 1) {
      const seed = (i * 17 + d * 31) % 97;
      const ox = ((seed * 13) % 11) - 5;
      const oy = ((seed * 7) % 9) - 4;
      const dustR = 0.5 + ((seed % 3) * 0.25);
      ctx.globalAlpha = alpha * (0.35 + ((seed % 5) / 14));
      ctx.fillStyle = TRAIL_COLORS[(i + d) % TRAIL_COLORS.length];
      ctx.beginPath();
      ctx.arc(point.x + ox * (0.55 + 0.45 * fade), point.y + oy * (0.55 + 0.45 * fade), dustR, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.restore();
}

export function paintSantaLabel(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  title: string,
  altitude: string,
  selected: boolean,
): void {
  const r = 6;
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
  ctx.fillStyle = selected ? "rgba(42, 28, 8, 0.92)" : "rgba(6, 10, 14, 0.82)";
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = selected ? "#e8a23a" : "rgba(255,255,255,0.14)";
  ctx.stroke();
  ctx.font = '600 11px "IBM Plex Sans", sans-serif';
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillStyle = "#f4f7fb";
  ctx.fillText(title, x + 6, y + 11);
  ctx.fillStyle = GREEN;
  ctx.fillText(altitude, x + 6, y + 24);
}
