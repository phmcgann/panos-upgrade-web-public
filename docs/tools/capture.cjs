#!/usr/bin/env node
// Takes the screenshots in docs/images, and the clips the walkthrough video is cut from.
//
// No firewall is needed: everything comes from the demo in demo/, which plays the real
// interface against made-up clients and devices, and from a throwaway copy of the app
// with an empty database for the pages the demo doesn't have (login, users, activity).
// The demo's clock is driven from here, so a 14-minute upgrade takes seconds and every
// run gives the same pictures.
//
//   npm install --no-save playwright && npx playwright install chromium   (once)
//   node docs/tools/capture.cjs              screenshots of the demo  -> docs/images
//   node docs/tools/capture.cjs --app        ...and of the app's own pages (needs the Python
//                                            environment from "Development" in README.md)
//   node docs/tools/capture.cjs --clips      clips and stills for the video -> docs/walkthrough/assets
//                                            (needs ffmpeg; see docs/walkthrough/README.md)

const { chromium } = require("playwright");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");
const DEMO = path.join(ROOT, "demo");
const IMAGES = path.join(ROOT, "docs", "images");
const ASSETS = path.join(ROOT, "docs", "walkthrough", "assets");
const FLAGS = new Set(process.argv.slice(2));
const PYTHON = process.env.PYTHON || (fs.existsSync(path.join(ROOT, ".venv/bin/python")) ? path.join(ROOT, ".venv/bin/python") : "python3");

// The moment every run starts at, so dates in the pictures don't change from run to run
const START = new Date("2026-12-14T14:12:00Z");
const TIMEZONE = "America/New_York";
const FIREWALL = 8;      // qfd-main-pan-001: one standalone firewall, the shortest path through an upgrade
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2" };

// ---- the demo, served from this checkout ---------------------------------

function serveDemo() {
  const server = http.createServer((request, response) => {
    const name = decodeURIComponent(new URL(request.url, "http://x").pathname);
    const file = path.join(DEMO, name.endsWith("/") ? name + "index.html" : name);
    if (!file.startsWith(DEMO) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream" });
    fs.createReadStream(file).pipe(response);
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

// A visit to the demo: a page with its clock held, loaded on PAN-OS 11.2
async function openDemo(browser, origin, { width, height, scale, css }) {
  const context = await browser.newContext({
    viewport: { width, height }, deviceScaleFactor: scale,
    colorScheme: "light", timezoneId: TIMEZONE, locale: "en-US",
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => { throw error; });
  await page.clock.install({ time: START });
  await page.goto(origin);
  await page.locator('input[name="base"][value="11.2"]').check();
  await page.getByRole("button", { name: "Load the demo" }).click();
  // The guide is a floating tab that would sit on top of the content
  await page.addStyleTag({ content: `.guide { display: none !important; } ${css || ""}` });

  const demo = {
    page,
    go: async (route) => { await page.goto(`${origin}#${route}`); await page.clock.runFor(250); },
    wait: (ms) => page.clock.runFor(ms),
    running: () => page.locator('[data-action="skip-job"]').count(),
    // Lets every running job finish (the page open may be one of them, or a list)
    finish: async () => {
      for (let i = 0; i < 3000; i++) {
        if (!(await page.evaluate(() => window.Demo.Store.state.jobs.some((j) => window.Demo.Store.isActive(j))))) break;
        await page.clock.runFor(1000);
      }
      await page.clock.runFor(400);
    },
    lastJob: (deviceId) => page.evaluate((id) => {
      const jobs = window.Demo.Store.jobsOf({ deviceId: id });
      return jobs.length ? jobs[0].id : null;
    }, deviceId),
    // The version a dry run is offered first: the Preferred release of the device's own feature release
    preferred: (deviceId, feature) => page.evaluate(([id, wanted]) => {
      const store = window.Demo.Store;
      const device = store.device(id);
      const release = wanted || device.sw.split(".").slice(0, 2).join(".");
      const choices = store.versionChoices(device).flatMap((group) => group.versions.map((v) => v.version))
        .filter((v) => v.startsWith(release + "."));
      const labelled = window.Demo.VERSIONS.filter((v) => v.type === "Preferred").map((v) => v.version);
      return choices.find((v) => labelled.includes(v)) || choices[0];
    }, [deviceId, feature]),
    dryRun: async (deviceId, version) => {
      await demo.go(`/devices/${deviceId}`);
      await page.locator('form[data-action="dry-run"] select').selectOption(version);
      await page.getByRole("button", { name: "Start dry run" }).click();
      await page.clock.runFor(250);
    },
    upgrade: async (deviceId, name) => {
      await demo.go(`/devices/${deviceId}`);
      await page.locator('form[data-action="upgrade"] input[name="confirm_name"]').fill(name);
      await page.getByRole("button", { name: "Upgrade and reboot" }).click();
      await page.clock.runFor(250);
    },
    // Runs the open job on until its console holds this text
    until: async (text, step = 1000) => {
      for (let i = 0; i < 3000 && (await demo.running()); i++) {
        if ((await page.locator("[data-job-log]").innerText()).includes(text)) return true;
        await page.clock.runFor(step);
      }
      return false;
    },
    close: () => context.close(),
  };
  return demo;
}

// ---- screenshots for the guide --------------------------------------------

async function screenshots(browser, origin) {
  fs.mkdirSync(IMAGES, { recursive: true });
  // A bar that eases to its new width would be caught part-way there
  const demo = await openDemo(browser, origin, { width: 1200, height: 760, scale: 1.5, css: "* { transition: none !important; }" });
  const { page } = demo;
  const saved = [];
  // The top of the page down to the bottom of `to` (or the window's height), without the scrollbar
  const shot = async (name, to, pad = 28) => {
    await page.evaluate(() => window.scrollTo(0, 0));
    const options = { path: path.join(IMAGES, `${name}.png`), fullPage: true };
    if (to !== "page") {
      let bottom = 760;
      if (to) {
        const box = await (typeof to === "string" ? page.locator(to).first() : to).boundingBox();
        bottom = Math.ceil(box.y + box.height + pad);
      }
      options.clip = { x: 0, y: 0, width: 1200, height: bottom };
    }
    await page.screenshot(options);
    saved.push(name);
  };
  const element = async (name, locator) => {
    await locator.screenshot({ path: path.join(IMAGES, `${name}.png`) });
    saved.push(name);
  };

  // A client with a Panorama: check every device at once
  await demo.go("/clients/1");
  await page.getByRole("button", { name: "Check all devices" }).click();
  await demo.finish();
  await demo.go("/clients/1");
  await shot("client-devices", "table.devices");

  // One of its firewalls isn't ready, and the check says why
  await demo.go(`/jobs/${await demo.lastJob(7)}`);
  await shot("readiness-not-ready", "#results table");

  // One firewall, start to finish
  await demo.go(`/devices/${FIREWALL}`);
  await shot("device", ".run-form >> nth=1");
  await page.getByRole("button", { name: "Run readiness checks" }).click();
  await demo.finish();
  await shot("readiness-ready", "#results table");

  const version = await demo.preferred(FIREWALL);
  await demo.dryRun(FIREWALL, version);
  await demo.until("is beginning download");
  await demo.wait(5000);
  await shot("dry-run", ".console-wrap");
  await demo.finish();
  await shot("dry-run-passed", ".retry");

  await demo.go(`/devices/${FIREWALL}`);
  await page.locator('form[data-action="upgrade"] input[name="confirm_name"]').fill("qfd-main-pan-001");
  await element("upgrade-confirm", page.locator(".run-form").nth(1));
  await page.getByRole("button", { name: "Upgrade and reboot" }).click();
  await demo.until("Attempting upgrade to version");
  await demo.wait(14000);
  await shot("upgrade-install", ".console-wrap");
  await demo.until("Rebooting the target device");
  await demo.wait(12000);
  await shot("upgrade-reboot", ".console-wrap");
  await demo.finish();
  await shot("upgrade-passed", "#results table");

  await page.getByRole("link", { name: "View report" }).click();
  await demo.wait(300);
  await element("report", page.locator(".r-page").first());
  await element("report-details", page.locator(".r-page").nth(1));

  // A comparison that catches a problem: one tunnel is slow to come back
  await demo.dryRun(5, await demo.preferred(5));
  await demo.finish();
  await demo.upgrade(5, "brw-dal-pan-001");
  await demo.finish();
  await demo.go(`/jobs/${await demo.lastJob(5)}`);
  await shot("comparison-failed", "#results table");

  // An HA pair, passive member first
  await demo.dryRun(9, await demo.preferred(9));
  await demo.finish();
  await demo.upgrade(9, "lms-do-pan-001");
  await demo.until("Suspending active target device HA state");
  await demo.wait(9000);
  await shot("ha-pair", ".console-wrap");
  await demo.finish();

  // A firewall can't go past the Panorama that manages it
  await demo.dryRun(4, await demo.preferred(4, "12.1"));
  await demo.finish();
  await demo.upgrade(4, "brw-atl-pan-001");
  await shot("panorama-first", ".facts");

  await demo.go("/jobs");
  await shot("jobs", "table");
  await demo.go("/");
  await shot("clients", "main > :last-child");
  await demo.close();
  return saved;
}

// Screenshots are flat colour, so 256 colours is a third of the size and looks the same.
// Uses Pillow, which the app's own requirements already install; without it they stay as they are.
function shrink(names) {
  const script = `
import sys
from PIL import Image
for path in sys.argv[1:]:
    image = Image.open(path).convert("RGB")
    image.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(path, optimize=True)
`;
  const done = spawnSync(PYTHON, ["-c", script, ...names.map((name) => path.join(IMAGES, `${name}.png`))]);
  if (done.status !== 0) console.warn("Left the screenshots uncompressed: Pillow isn't available to " + PYTHON);
}

// ---- the app's own pages: a throwaway copy with an empty database -----------

async function appScreenshots(browser) {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "panos-upgrade-docs-"));
  const port = 18000 + Math.floor(Math.random() * 1000);
  const password = crypto.randomBytes(18).toString("base64url");
  const server = spawn(PYTHON, ["-m", "uvicorn", "app.main:create_app", "--factory", "--port", String(port)], {
    // Run from the throwaway folder, so the paths the pages show are the usual ./data ones
    cwd: data, stdio: "ignore",
    env: { ...process.env, PYTHONPATH: ROOT, APP_SECRET_KEY: crypto.randomBytes(36).toString("base64url"), ADMIN_USERNAME: "admin",
      ADMIN_PASSWORD: password, DATA_DIR: "data", BACKUP_DIR: "backups", BACKUP_INTERVAL_HOURS: "0", REPORT_BRAND: "" },
  });
  const origin = `http://127.0.0.1:${port}`;
  const saved = [];
  try {
    for (let i = 0; ; i++) {
      try { if ((await fetch(`${origin}/healthz`)).ok) break; } catch (error) { /* not up yet */ }
      if (i > 100) throw new Error(`The app didn't start. Is the Python environment set up? (${PYTHON})`);
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    const context = await browser.newContext({
      viewport: { width: 1200, height: 760 }, deviceScaleFactor: 1.5,
      colorScheme: "light", timezoneId: TIMEZONE, locale: "en-US",
    });
    const page = await context.newPage();
    const shot = async (name, to, pad = 28) => {
      const box = to ? await page.locator(to).first().boundingBox() : null;
      await page.screenshot({
        path: path.join(IMAGES, `${name}.png`), fullPage: true,
        clip: { x: 0, y: 0, width: 1200, height: box ? Math.ceil(box.y + box.height + pad) : 760 },
      });
      saved.push(name);
    };
    const submit = (name) => page.getByRole("button", { name, exact: true }).click();

    await page.goto(`${origin}/login`);
    await shot("login", "form", 60);
    await page.fill('input[name="username"]', "admin");
    await page.fill('input[name="password"]', password);
    await submit("Log in");
    await page.goto(`${origin}/account`);
    await page.fill('input[name="full_name"]', "Morgan Ellery");
    await page.locator('form[action="/account/name"] button').click();

    // Made-up colleagues, so the list has someone in it
    for (const [username, name, role] of [["priya.raman", "Priya Raman", "engineer"], ["tobias.lindgren", "Tobias Lindgren", "engineer"]]) {
      await page.goto(`${origin}/users/new`);
      await page.fill('input[name="username"]', username);
      await page.fill('input[name="full_name"]', name);
      await page.selectOption('select[name="role"]', role);
      await page.fill('input[name="password"]', crypto.randomBytes(18).toString("base64url"));
      await submit("Save");
    }
    await page.goto(`${origin}/users`);
    await shot("users", "table");

    // A client and a device, for the forms and for something in the activity log
    await page.goto(`${origin}/clients/new`);
    await page.fill('input[name="name"]', "Quillfeather Dental Group");
    await shot("client-form", "form.card");
    await submit("Save");
    await page.getByRole("link", { name: "Add firewall" }).click();
    await page.fill('input[name="name"]', "qfd-main-pan-001");
    await page.fill('input[name="hostname"]', "fw.quillfeather.example");
    await shot("device-form", "form.card");
    await submit("Save");

    await page.goto(`${origin}/backups`);
    await submit("Back up now");
    await shot("backups", "table");
    await page.goto(`${origin}/activity`);
    await shot("activity", "table");
    await context.close();
  } finally {
    server.kill();
    fs.rmSync(data, { recursive: true, force: true });
  }
  return saved;
}

// ---- clips for the walkthrough video ----------------------------------------

// A pointer drawn into the page, since a headless browser has none
const POINTER = `
  .demo-banner { display: none !important; }
  * { transition: none !important; animation: none !important; caret-color: transparent !important; }
  html { scrollbar-width: none; }
  .console { height: 264px !important; max-height: 264px !important; }
  #pointer { position: fixed; left: 0; top: 0; z-index: 9999; width: 26px; height: 26px; pointer-events: none; }
  #pointer-ring { position: fixed; left: 0; top: 0; z-index: 9998; width: 44px; height: 44px; margin: -22px 0 0 -22px;
    border-radius: 50%; border: 3px solid #7a2e3f; background: rgba(122, 46, 63, 0.18); pointer-events: none; opacity: 0; }`;

async function clips(browser, origin) {
  if (spawnSync("ffmpeg", ["-version"]).status !== 0) throw new Error("ffmpeg is needed to make the clips");
  const FPS = 30;
  // A small window, so the interface is large in the video. Every clip comes out 1920x1080.
  const SIZE = { width: 960, height: 540, scale: 2 };
  fs.rmSync(ASSETS, { recursive: true, force: true });
  fs.mkdirSync(ASSETS, { recursive: true });
  const demo = await openDemo(browser, origin, { ...SIZE, css: POINTER });
  const { page } = demo;
  await page.evaluate(() => {
    document.body.insertAdjacentHTML("beforeend", `<div id="pointer-ring"></div>
      <svg id="pointer" viewBox="0 0 26 26"><path d="M4 2 L4 21 L9.2 16.6 L12.6 24 L15.8 22.6 L12.5 15.4 L19.4 15.2 Z"
        fill="#23252b" stroke="#ffffff" stroke-width="1.6" stroke-linejoin="round"/></svg>`);
  });

  let frames = null;
  let pointer = { x: 700, y: 400 };
  const durations = {};
  const drawPointer = (ring) => page.evaluate(([x, y, r]) => {
    document.getElementById("pointer").style.transform = `translate(${x - 4}px, ${y - 2}px)`;
    const el = document.getElementById("pointer-ring");
    el.style.transform = `translate(${x}px, ${y}px) scale(${r ? 0.5 + r * 0.7 : 1})`;
    el.style.opacity = r ? String(1 - r) : "0";
  }, [pointer.x, pointer.y, ring || 0]);
  // One frame of video. `ms` is how far the demo's clock moves first.
  const frame = async (ms = 0, ring = 0) => {
    if (ms) await page.clock.runFor(ms);
    await drawPointer(ring);
    const log = page.locator("[data-job-log]");
    if (await log.count()) await log.evaluate((el) => { el.scrollTop = el.scrollHeight; });
    await page.screenshot({ path: path.join(frames.dir, `${String(frames.count++).padStart(5, "0")}.png`) });
  };
  const hold = async (seconds, ms = 0) => { for (let i = 0; i < Math.round(seconds * FPS); i++) await frame(ms); };
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const moveTo = async (locator, seconds = 0.7, ms = 0) => {
    const box = await locator.boundingBox();
    const from = { ...pointer };
    const to = { x: box.x + Math.min(box.width * 0.5, 90), y: box.y + box.height * 0.55 };
    const steps = Math.round(seconds * FPS);
    for (let i = 1; i <= steps; i++) {
      const t = ease(i / steps);
      pointer = { x: from.x + (to.x - from.x) * t, y: from.y + (to.y - from.y) * t };
      await frame(ms);
    }
  };
  // The ring that shows a click, then the click itself
  const click = async (locator) => {
    for (let i = 1; i <= 6; i++) await frame(0, i / 7);
    await locator.click();
    await page.clock.runFor(250);
    await frame();
  };
  const scrollTo = async (y, seconds = 0.6) => {
    const from = await page.evaluate(() => window.scrollY);
    const steps = Math.round(seconds * FPS);
    for (let i = 1; i <= steps; i++) {
      await page.evaluate((top) => window.scrollTo(0, top), from + (y - from) * ease(i / steps));
      await frame();
    }
  };
  const begin = (name) => { frames = { name, dir: fs.mkdtempSync(path.join(os.tmpdir(), `clip-${name}-`)), count: 0 }; };
  // Every clip is padded with its last frame to a set length, which is the length
  // docs/walkthrough/index.html gives it on the timeline
  const end = async (seconds) => {
    if (frames.count > seconds * FPS) throw new Error(`${frames.name} ran to ${frames.count / FPS}s, over its ${seconds}s`);
    while (frames.count < seconds * FPS) await frame();
    const out = path.join(ASSETS, `${frames.name}.mp4`);
    const made = spawnSync("ffmpeg", ["-y", "-loglevel", "error", "-framerate", String(FPS), "-i", path.join(frames.dir, "%05d.png"),
      "-vf", "scale=1920:1080:flags=lanczos", "-c:v", "libx264", "-preset", "slow", "-crf", "12", "-pix_fmt", "yuv420p", "-g", "15", "-movflags", "+faststart", out]);
    if (made.status !== 0) throw new Error(`ffmpeg failed on ${frames.name}: ${made.stderr}`);
    durations[frames.name] = Number((frames.count / FPS).toFixed(3));
    fs.rmSync(frames.dir, { recursive: true, force: true });
    console.log(`  ${frames.name}.mp4  ${durations[frames.name]}s`);
  };
  // Plays the open job to its end in about `seconds` of video, however long it "really" takes
  const playJob = async (seconds) => {
    const left = await page.evaluate(() => {
      const job = window.Demo.Store.state.jobs.find((j) => window.Demo.Store.isActive(j));
      return job ? (job.script.total - window.Demo.Sim.position(job)) / window.Demo.Store.state.speed : 0;
    });
    const total = Math.round(seconds * FPS);
    const step = Math.max(20, Math.round(left / total));
    // Bring the progress bar and the console into the window
    const top = await page.locator("[data-job-summary]").evaluate((el) => el.getBoundingClientRect().top + window.scrollY - 18);
    await scrollTo(top, 0.4);
    for (let i = 0; i < total * 3 && (await demo.running()); i++) await frame(step);
    await frame(400);
    await hold(0.5);
    await scrollTo(0, 0.5);
  };

  // 1. Clients, then one client's devices
  // The device list has nine columns, so this clip alone gets a wider window
  await page.setViewportSize({ width: 1280, height: 720 });
  begin("clients");
  await demo.go("/about");   // away and back, so the "demo is loaded" notice is gone
  await demo.go("/");
  await hold(1.0);
  const client = page.getByRole("link", { name: "Bramblewick Logistics" });
  await moveTo(client, 0.7);
  await click(client);
  await hold(0.5);
  await scrollTo(250, 1.1);
  await end(4.5);
  await page.setViewportSize({ width: SIZE.width, height: SIZE.height });

  // 2. Readiness check
  begin("readiness");
  await demo.go(`/devices/${FIREWALL}`);
  await hold(0.7);
  const check = page.getByRole("button", { name: "Run readiness checks" });
  await moveTo(check, 0.7);
  await click(check);
  await playJob(2.6);
  await end(6);

  // 3. Dry run
  const version = await demo.preferred(FIREWALL);
  begin("dry-run");
  await demo.go(`/devices/${FIREWALL}`);
  const picker = page.locator('form[data-action="dry-run"] select');
  await picker.scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, 120));
  await hold(0.5);
  await moveTo(picker, 0.6);
  for (let i = 1; i <= 6; i++) await frame(0, i / 7);
  await picker.selectOption(version);
  await hold(0.5);
  const dry = page.getByRole("button", { name: "Start dry run" });
  await moveTo(dry, 0.5);
  await click(dry);
  await playJob(3.2);
  await end(7.5);

  // 4. Upgrade and reboot
  begin("upgrade");
  await demo.go(`/devices/${FIREWALL}`);
  const confirm = page.locator('form[data-action="upgrade"] input[name="confirm_name"]');
  await confirm.scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, 160));
  await hold(0.5);
  await moveTo(confirm, 0.6);
  await click(confirm);
  const name = "qfd-main-pan-001";
  for (let i = 1; i <= name.length; i++) {
    await confirm.fill(name.slice(0, i));
    await frame();
    await frame();
  }
  await hold(0.3);
  const go = page.getByRole("button", { name: "Upgrade and reboot" });
  await moveTo(go, 0.5);
  await click(go);
  await playJob(6.5);
  await hold(0.5);
  // Down to the comparison
  const table = await page.locator("#results table").first().boundingBox();
  await scrollTo(Math.max(0, table.y + (await page.evaluate(() => window.scrollY)) - 150), 0.9);
  await end(15);

  // 5. The report, as stills to pan across
  await page.getByRole("link", { name: "View report" }).evaluate((el) => el.click());
  await page.clock.runFor(300);
  await page.evaluate(() => document.getElementById("pointer").remove());
  await page.locator(".r-page").first().screenshot({ path: path.join(ASSETS, "report-1.png") });
  await page.locator(".r-page").nth(1).screenshot({ path: path.join(ASSETS, "report-2.png") });
  await demo.close();

  // The brand's own files, so the video is set in the same type with the same logo
  for (const file of fs.readdirSync(path.join(ROOT, "app/static/fonts"))) {
    if (file.endsWith(".woff2")) fs.copyFileSync(path.join(ROOT, "app/static/fonts", file), path.join(ASSETS, file));
  }
  for (const file of ["lockup.svg", "lockup-on-dark.svg", "icon.svg"]) {
    fs.copyFileSync(path.join(ROOT, "app/static/brand", file), path.join(ASSETS, file));
  }
  fs.writeFileSync(path.join(ASSETS, "clips.json"), JSON.stringify({ fps: FPS, version, durations }, null, 2) + "\n");
}

// ---------------------------------------------------------------------------

(async () => {
  const server = await serveDemo();
  const origin = `http://127.0.0.1:${server.address().port}/`;
  const browser = await chromium.launch();
  try {
    if (FLAGS.has("--clips")) {
      console.log("Clips for the walkthrough:");
      await clips(browser, origin);
    } else {
      const saved = await screenshots(browser, origin);
      if (FLAGS.has("--app")) saved.push(...(await appScreenshots(browser)));
      shrink(saved);
      console.log(`${saved.length} screenshots in docs/images:\n  ${saved.join(", ")}`);
    }
  } finally {
    await browser.close();
    server.close();
  }
})().catch((error) => { console.error(error); process.exit(1); });
