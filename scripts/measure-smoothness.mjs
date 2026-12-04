// Measures how smoothly planes move on the round screen, in real Chrome.
//
//   node scripts/measure-smoothness.mjs [--dist DIR] [--seconds 40] [--cpu 4] [--json]
//
// Starts the display server with simulated adsb.fi traffic (scripts/
// sim_feed_server.py; every aircraft really flies a smooth path), opens the
// 720x720 kiosk page the way the Pi does (software drawing, 30 fps cap), and
// compares every drawn frame with where each aircraft really is.
//
// Reported per run (in screen pixels at the 20 NM range):
//   fps / worst gap    frame rate and the longest wait between two frames
//   jump               largest sideways-or-forward step beyond normal motion
//   backward           largest step against the direction of travel
//   error              how far the icon is from the real position (mean, p95)
//   stutter            share of frames whose step is off by more than 1 px
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import puppeteer from "puppeteer-core";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const arg = (name, fallback) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > 0 ? process.argv[i + 1] : fallback;
};
const dist = resolve(arg("dist", join(root, "dist")));
const seconds = Number(arg("seconds", 40));
const cpu = Number(arg("cpu", 1));
const port = Number(arg("port", 18000 + Math.floor(Math.random() * 1000)));
const asJson = process.argv.includes("--json");
const feedAge = arg("feed-age", "0");
const chrome = process.env.CHROME ?? "/usr/bin/google-chrome";
const NM = 1 / 60;

const work = mkdtempSync(join(tmpdir(), "ft-measure-"));
const truthFile = join(work, "truth.json");
const server = spawn(
  "python3",
  [join(root, "scripts/sim_feed_server.py"), "--port", String(port), "--dist", dist, "--truth", truthFile, "--feed-age", feedAge],
  { stdio: ["ignore", "pipe", "inherit"] },
);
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
  await page.goto(`http://127.0.0.1:${port}/?kiosk=1&measure=1`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForFunction(() => window.__ftReady === true, { timeout: 25000 });
  await new Promise((r) => setTimeout(r, 8000)); // settle: first fixes, labels, sweep
  await page.evaluate(() => { window.__ftMeasure = []; });
  await new Promise((r) => setTimeout(r, seconds * 1000));
  const frames = await page.evaluate(() => window.__ftMeasure);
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

function analyse(frames) {
  const pxPerNm = 360 / 20; // 20 NM range, 360 px radius on the 720 px screen
  const gaps = [];
  for (let i = 1; i < frames.length; i += 1) gaps.push(frames[i].t - frames[i - 1].t);
  const spanSec = (frames[frames.length - 1].t - frames[0].t) / 1000;
  const rows = new Map(truth.rows.map((r) => [r.hex, r]));
  const last = new Map();
  const errs = [], backs = [], jumps = [], offs = [];
  let steps = 0, stutter = 0;
  for (const frame of frames) {
    for (const [id, lat, lon] of frame.ac) {
      const row = rows.get(id);
      if (!row) continue;
      const [tl, tn, tr] = truthAt(row, frame.wall / 1000 - truth.t0);
      const cos = Math.cos((lat * Math.PI) / 180);
      errs.push(Math.hypot((lat - tl) * 60, (lon - tn) * 60 * cos) * pxPerNm);
      const prev = last.get(id);
      last.set(id, { lat, lon, wall: frame.wall, t: frame.t });
      if (!prev) continue;
      const dt = (frame.t - prev.t) / 1000;
      if (dt <= 0 || dt > 0.5) continue;
      const dN = (lat - prev.lat) * 60 * pxPerNm;
      const dE = (lon - prev.lon) * 60 * cos * pxPerNm;
      const rad = (tr * Math.PI) / 180;
      const along = dN * Math.cos(rad) + dE * Math.sin(rad);
      const side = -dN * Math.sin(rad) + dE * Math.cos(rad);
      const expect = (row.gs / 3600) * dt * pxPerNm;
      steps += 1;
      const off = Math.hypot(along - expect, side);
      offs.push(off);
      if (off > 1) stutter += 1;
      if (along < 0) backs.push(-along);
      jumps.push(Math.max(0, along - expect));
    }
  }
  const r = (v) => Math.round(v * 100) / 100;
  return {
    frames: frames.length,
    fps: r(frames.length / spanSec),
    worstGapMs: r(Math.max(...gaps)),
    p95GapMs: r(pct(gaps, 95)),
    workMsMean: r(frames.reduce((a, f) => a + f.work, 0) / frames.length),
    jumpPx: r(Math.max(...jumps)),
    backwardPx: r(backs.length ? Math.max(...backs) : 0),
    backwardFrames: backs.filter((v) => v > 0.25).length,
    errorMeanPx: r(errs.reduce((a, b) => a + b, 0) / errs.length),
    errorP95Px: r(pct(errs, 95)),
    stutterPct: r((100 * stutter) / Math.max(1, steps)),
  };
}

if (asJson) console.log(JSON.stringify(result));
else console.log(`dist=${dist} cpu=${cpu}x feed-age=${feedAge}s ${seconds}s\n` + JSON.stringify(result, null, 2));
