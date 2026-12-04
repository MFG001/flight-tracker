// Measures how smoothly planes move on the round screen, in real Chrome.
//
//   node scripts/measure-smoothness.mjs [--dist DIR] [--seconds 40] [--cpu 6] [--json]
//        [--count 110 --noise 0.02 --lag-jitter 1.2 --mlat 0.15] [--replay capture.jsonl]
//        [--range 20] [--background dark] [--trails] [--weather] [--sweep]
//
// Starts the display server with simulated adsb.fi traffic (scripts/
// sim_feed_server.py) or a recorded adsb.fi capture, opens the 720x720 kiosk
// page the way the Pi does (software drawing, 30 fps cap), and studies every
// drawn frame. --cpu slows Chrome down to stand in for the Pi.
//
// Screen pixels use the real scope scale (outer ring 296 px from center).
//   fps, gaps>50ms/min    frame rate and hitches (a hitch makes every plane hop)
//   jumpPx / backward     (simulated truth only) steps beyond normal motion / against travel
//   errorMean/P95Px       (simulated truth only) icon distance from the real position
//   speedWobbleP95        how far a plane's on-screen speed strays from its own steady speed
//   sideWobbleP95Px       sideways shake per frame
//   turnFlipsPerMin       nose turning one way then the other (wobble)
//   labelHopsPerMin       a tail-number box jumping to another side of its icon
//   labelBlinksPerMin     a tail-number box hiding or reappearing
//   orderSwapsPerMin      two overlapping icons swapping which one is on top
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import puppeteer from "puppeteer-core";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const arg = (name, fallback) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > 0 ? process.argv[i + 1] : fallback;
};
const flag = (name) => process.argv.includes(`--${name}`);
const dist = resolve(arg("dist", join(root, "dist")));
const seconds = Number(arg("seconds", 40));
const cpu = Number(arg("cpu", 1));
const port = Number(arg("port", 18000 + Math.floor(Math.random() * 1000)));
const asJson = flag("json");
const range = Number(arg("range", 20));
const chrome = process.env.CHROME ?? "/usr/bin/google-chrome";
const NM = 1 / 60;
const RING_PX = 296;

const work = mkdtempSync(join(tmpdir(), "ft-measure-"));
const truthFile = join(work, "truth.json");
const simArgs = [join(root, "scripts/sim_feed_server.py"), "--port", String(port), "--dist", dist, "--truth", truthFile,
  "--feed-age", arg("feed-age", "0"), "--count", arg("count", "9"), "--noise", arg("noise", "0"),
  "--lag-jitter", arg("lag-jitter", "0"), "--mlat", arg("mlat", "0"), "--range", String(range),
  "--background", arg("background", "scope")];
if (arg("replay", "")) simArgs.push("--replay", resolve(arg("replay", "")));
for (const name of ["trails", "weather", "sweep"]) if (flag(name)) simArgs.push(`--${name}`);
const server = spawn("python3", simArgs, { stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok, fail) => {
  server.stdout.on("data", (d) => String(d).includes("sim feed on") && ok());
  server.on("exit", () => fail(new Error("sim server stopped")));
  setTimeout(() => fail(new Error("sim server did not start")), 15000);
});
const truth = JSON.parse(readFileSync(truthFile, "utf8"));

function move(lat, lon, track, nm) {
  const rad = (track * Math.PI) / 180;
  return [lat + nm * NM * Math.cos(rad), lon + (nm * NM * Math.sin(rad)) / Math.cos((lat * Math.PI) / 180)];
}
function truthAt(row, t) {
  let [lat, lon, track] = [row.lat, row.lon, row.track];
  const steps = Math.floor(t);
  for (let i = 0; i < steps; i += 1) {
    [lat, lon] = move(lat, lon, track, row.gs / 3600);
    track = (track + row.turn + 360) % 360;
  }
  [lat, lon] = move(lat, lon, track, (row.gs * (t - steps)) / 3600);
  return [lat, lon, track];
}

const browser = await puppeteer.launch({
  executablePath: chrome,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--disable-gpu", "--disable-gpu-compositing", "--disable-background-timer-throttling"],
});
let result;
try {
  const page = await browser.newPage();
  await page.setViewport({ width: 720, height: 720, deviceScaleFactor: 1 });
  if (cpu > 1) await (await page.createCDPSession()).send("Emulation.setCPUThrottlingRate", { rate: cpu });
  await page.goto(`http://127.0.0.1:${port}/?kiosk=1&measure=1`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForFunction(() => window.__ftReady === true, { timeout: 60000 });
  await new Promise((r) => setTimeout(r, 8000)); // settle: first fixes, labels, sweep
  await page.evaluate(() => { window.__ftMeasure = []; });
  await new Promise((r) => setTimeout(r, seconds * 1000));
  const frames = await page.evaluate(() => window.__ftMeasure);
  if (arg("save", "")) writeFileSync(arg("save", ""), JSON.stringify({ truth, range, frames }));
  result = analyse(frames);
} finally {
  await browser.close();
  server.kill();
  rmSync(work, { recursive: true, force: true });
}

function pct(list, p) {
  if (!list.length) return 0;
  const s = [...list].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((s.length * p) / 100))];
}
function median(list) {
  return pct(list, 50);
}

function analyse(frames) {
  const pxPerNm = RING_PX / range;
  const gaps = [];
  for (let i = 1; i < frames.length; i += 1) gaps.push(frames[i].t - frames[i - 1].t);
  const spanSec = (frames[frames.length - 1].t - frames[0].t) / 1000;
  const perMin = (n) => (n * 60) / spanSec;
  const rows = new Map(truth.rows.map((r) => [r.hex, r]));
  const paths = new Map(); // id -> [{t, x, y, trk}]
  const errs = [], backs = [], jumps = [];
  for (const frame of frames) {
    for (const [id, lat, lon, trk] of frame.ac) {
      const cos = Math.cos((40.6399 * Math.PI) / 180);
      const x = (lon + 73.7787) * 60 * cos * pxPerNm;
      const y = -(lat - 40.6399) * 60 * pxPerNm;
      if (!paths.has(id)) paths.set(id, []);
      paths.get(id).push({ t: frame.t, wall: frame.wall, x, y, trk: trk ?? null, lat, lon });
    }
  }
  // Truth comparison (simulated traffic only).
  for (const [id, path] of paths) {
    const row = rows.get(id);
    if (!row) continue;
    for (let i = 0; i < path.length; i += 1) {
      const p = path[i];
      const [tl, tn, tr] = truthAt(row, p.wall / 1000 - truth.t0);
      const cos = Math.cos((p.lat * Math.PI) / 180);
      errs.push(Math.hypot((p.lat - tl) * 60, (p.lon - tn) * 60 * cos) * pxPerNm);
      if (!i) continue;
      const q = path[i - 1];
      const dt = (p.t - q.t) / 1000;
      if (dt <= 0 || dt > 0.5) continue;
      const rad = (tr * Math.PI) / 180;
      const dx = p.x - q.x, dy = -(p.y - q.y);
      const along = dy * Math.cos(rad) + dx * Math.sin(rad);
      const expect = (row.gs / 3600) * dt * pxPerNm;
      if (along < 0) backs.push(-along);
      jumps.push(Math.max(0, along - expect));
    }
  }
  // Truth-free smoothness, for any traffic.
  const speedDev = [], side = [];
  let flips = 0, moving = 0;
  for (const path of paths.values()) {
    const v = [];
    for (let i = 1; i < path.length; i += 1) {
      const dt = (path[i].t - path[i - 1].t) / 1000;
      if (dt <= 0 || dt > 0.25) { v.push(null); continue; }
      v.push({ vx: (path[i].x - path[i - 1].x) / dt, vy: (path[i].y - path[i - 1].y) / dt, i });
    }
    const speeds = v.filter(Boolean).map((s) => Math.hypot(s.vx, s.vy));
    const steady = median(speeds);
    if (!(steady > 0.3)) continue; // under 0.3 px/s: parked or barely moving on screen
    moving += 1;
    for (let k = 0; k < v.length; k += 1) {
      const s = v[k];
      if (!s) continue;
      // Compare with this plane's speed over the surrounding 3 s, not one number for the whole run.
      const lo = Math.max(0, k - 45), hi = Math.min(v.length, k + 45);
      const local = median(v.slice(lo, hi).filter(Boolean).map((u) => Math.hypot(u.vx, u.vy)));
      speedDev.push(Math.abs(Math.hypot(s.vx, s.vy) - local) / Math.max(1e-6, local));
      const ux = s.vx / Math.hypot(s.vx, s.vy), uy = s.vy / Math.hypot(s.vx, s.vy);
      const mvx = median(v.slice(lo, hi).filter(Boolean).map((u) => u.vx));
      const mvy = median(v.slice(lo, hi).filter(Boolean).map((u) => u.vy));
      const mn = Math.hypot(mvx, mvy) || 1;
      const dt = (path[s.i].t - path[s.i - 1].t) / 1000;
      side.push(Math.abs((s.vx * -mvy + s.vy * mvx) / mn) * dt);
      void ux; void uy;
    }
    let lastSign = 0;
    for (let i = 1; i < path.length; i += 1) {
      if (path[i].trk == null || path[i - 1].trk == null) continue;
      const d = ((path[i].trk - path[i - 1].trk + 540) % 360) - 180;
      if (Math.abs(d) < 0.05) continue;
      const sign = Math.sign(d);
      if (lastSign && sign !== lastSign) flips += 1;
      lastSign = sign;
    }
  }
  // Labels: side changes and hide/show.
  let hops = 0, blinks = 0;
  const lastLabel = new Map();
  for (const frame of frames) {
    for (const [id, ox, oy, hidden] of frame.labels ?? []) {
      const prev = lastLabel.get(id);
      if (prev) {
        if (prev.hidden !== hidden) blinks += 1;
        else if (!hidden && (prev.ox !== ox || prev.oy !== oy)) hops += 1;
      }
      lastLabel.set(id, { ox, oy, hidden });
    }
  }
  // Draw order of icons that overlap (within 18 px).
  let swaps = 0;
  const lastOrder = new Map();
  for (const frame of frames) {
    const pts = frame.ac.map(([id, lat, lon], index) => ({ id, index, x: lon * 60 * 0.758 * pxPerNm, y: lat * 60 * pxPerNm }));
    for (let a = 0; a < pts.length; a += 1) {
      for (let b = a + 1; b < pts.length; b += 1) {
        if (Math.hypot(pts[a].x - pts[b].x, pts[a].y - pts[b].y) > 18) continue;
        const key = pts[a].id < pts[b].id ? `${pts[a].id}|${pts[b].id}` : `${pts[b].id}|${pts[a].id}`;
        const top = pts[a].index > pts[b].index ? pts[a].id : pts[b].id;
        if (lastOrder.has(key) && lastOrder.get(key) !== top) swaps += 1;
        lastOrder.set(key, top);
      }
    }
  }
  const r = (v) => Math.round(v * 100) / 100;
  const out = {
    frames: frames.length,
    fps: r(frames.length / spanSec),
    gapsOver50msPerMin: r(perMin(gaps.filter((g) => g > 50).length)),
    worstGapMs: r(Math.max(...gaps)),
    p99GapMs: r(pct(gaps, 99)),
    workMsMean: r(frames.reduce((a, f) => a + f.work, 0) / frames.length),
    workMsP95: r(pct(frames.map((f) => f.work), 95)),
    onScope: r(frames.reduce((a, f) => a + f.ac.length, 0) / frames.length),
    movingPlanes: moving,
    speedWobbleP95: r(pct(speedDev, 95)),
    speedWobbleOver25Pct: r((100 * speedDev.filter((d) => d > 0.25).length) / Math.max(1, speedDev.length)),
    sideWobbleP95Px: r(pct(side, 95)),
    turnFlipsPerMin: r(perMin(flips)),
    labelHopsPerMin: r(perMin(hops)),
    labelBlinksPerMin: r(perMin(blinks)),
    orderSwapsPerMin: r(perMin(swaps)),
  };
  if (errs.length) {
    Object.assign(out, {
      jumpPx: r(Math.max(0, ...jumps)),
      backwardFrames: backs.filter((b) => b > 0.25).length,
      errorMeanPx: r(errs.reduce((a, b) => a + b, 0) / errs.length),
      errorP95Px: r(pct(errs, 95)),
    });
  }
  return out;
}

if (asJson) console.log(JSON.stringify(result));
else console.log(`dist=${dist} cpu=${cpu}x ${seconds}s\n` + JSON.stringify(result, null, 2));
