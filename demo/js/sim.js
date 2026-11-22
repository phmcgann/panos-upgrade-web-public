// The demo's stand-in for the server: scripted readiness checks, dry runs and
// upgrades. A job is a timeline of console lines and progress written when the
// job starts. Where the job "is" depends only on the time since it started, so
// it carries on across page changes and reloads like a job on a real server.
//
// Nothing here opens a network connection. The wording and the order of events
// follow the real tool (app/jobs.py, app/assurance.py, app/upgrade_runner.py).
(function (Demo) {
  "use strict";

  const Store = Demo.Store;

  const BLOCKER = "blocker", WARNING = "warning";
  const FIREWALL_CHECKS = [
    ["candidate_config", "No uncommitted changes", BLOCKER],
    ["jobs", "No unfinished jobs", BLOCKER],
    ["active_support", "Active support license", BLOCKER],
    ["free_disk_space", "Free disk space for the image", BLOCKER],
    ["ha", "HA pair healthy and in sync", BLOCKER],
    ["panorama", "Connected to Panorama", WARNING],
    ["expired_licenses", "No expired licenses", WARNING],
    ["ntp_sync", "NTP synchronized", WARNING],
    ["planes_clock_sync", "Management and data plane clocks in sync", WARNING],
    ["content_version", "Latest content version installed", WARNING],
    ["dynamic_updates", "No dynamic update scheduled in the next hour", WARNING],
    ["mp_cpu_utilization", "Management CPU below 80%", WARNING],
    ["dp_cpu_utilization", "Data plane CPU below 80%", WARNING],
    ["environmentals", "Hardware environmentals OK", WARNING],
    ["device_root_certificate_issue", "Not affected by the 2024 root certificate expiry", WARNING],
    ["cdss_and_panorama_certificate_issue", "Not affected by the CDSS/Panorama certificate issue", WARNING],
  ];
  const PANORAMA_CHECKS = [
    ["candidate_config", "No uncommitted changes", BLOCKER],
    ["jobs", "No unfinished jobs", BLOCKER],
    ["active_support", "Active support license", BLOCKER],
    ["free_disk_space", "Free disk space for the image", BLOCKER],
    ["ha", "HA pair healthy", BLOCKER],
    ["target_version", "Target version supports all managed firewalls", BLOCKER],
    ["expired_licenses", "No expired licenses", WARNING],
    ["ntp_sync", "NTP synchronized", WARNING],
    ["resources", "Management CPU and memory OK", WARNING],
    ["managed_devices", "Managed firewalls connected and in sync", WARNING],
    ["log_collectors", "Log collectors connected", WARNING],
  ];
  const AREA_LABELS = {
    nics: "Interfaces", routes: "Routing table", fib_routes: "Forwarding table (FIB)", arp_table: "ARP table",
    bgp_peers: "BGP peers", ip_sec_tunnels: "IPsec tunnels", session_stats: "Session statistics",
    license: "Licenses", content_version: "Content version", mtu: "Interface MTU",
    advanced_routes: "Routing table (Advanced Routing)", advanced_fib: "Forwarding table (Advanced Routing)",
    advanced_bgp_peers: "BGP peers (Advanced Routing)",
    managed_devices: "Managed firewalls", system: "System info", plugins: "Plugins",
  };
  const UPGRADE_STAGES = [["checks", "Pre-checks"], ["install", "Install"], ["reboot", "Reboot"], ["post", "Post-checks"]];
  const DRY_RUN_STAGES = [["checks", "Readiness checks"], ["prepare", "Download and backup"]];
  const SHORT_LABELS = { "Pre-checks": "Checks", "Readiness checks": "Checks" };
  const VERDICT_SUMMARY = {
    ready: "Ready to upgrade", warnings: "Ready, with warnings to review", not_ready: "Not ready: fix the failed checks first",
  };
  const VERDICT_STATUS = { ready: "passed", warnings: "warnings", not_ready: "failed" };
  const HOLD = 95;

  // How long each part of a job plays for at normal demo speed, in milliseconds.
  // The console timestamps and the report show the real-life durations instead.
  const PLAY = { checks: 6500, download: 8000, prepare: 3500, install: 18000, reboot: 16000, post: 7000 };

  // ---- small helpers ----------------------------------------------------

  function rng(seed) { // mulberry32: the same job always plays the same way
    let a = seed >>> 0;
    return function () {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const between = (rand, low, high) => low + Math.floor(rand() * (high - low + 1));
  const mmss = (seconds) => { const s = Math.max(0, Math.floor(seconds)); return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`; };
  const minutes = (seconds) => { const m = Math.round(seconds / 60); return m <= 1 ? "1 minute" : `${m} minutes`; };
  const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;
  const stages = (dryRun) => (dryRun ? DRY_RUN_STAGES : UPGRADE_STAGES);
  const stageIndex = (dryRun, name) => stages(dryRun).findIndex(([n]) => n === name);
  const clockTime = (ms) => new Date(ms).toTimeString().slice(0, 8);
  const fileStamp = (ms) => {
    const d = new Date(ms), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}-${p(d.getMinutes())}-${p(d.getSeconds())}`;
  };

  // ---- the timeline of one job ------------------------------------------

  function Script(dryRun) {
    this.dryRun = dryRun;
    this.logs = [];    // {at, sim, text}
    this.lives = [];   // the live line under the console: {at, end, sim, simDur, state, attempts}
    this.stages = [];  // {name, at, sim}
    this.wall = 0;     // milliseconds of playback so far
    this.sim = 0;      // seconds of "real" time so far
    this.msPerSecond = 160;
  }
  Script.prototype.pace = function (playMs, simSeconds) { this.msPerSecond = playMs / Math.max(simSeconds, 1); };
  Script.prototype.wait = function (seconds) { this.sim += seconds; this.wall += seconds * this.msPerSecond; };
  Script.prototype.log = function (text) { this.logs.push({ at: Math.round(this.wall), sim: this.sim, text }); };
  Script.prototype.tool = function (text) { this.log(`  | ${text}`); }; // a line from pan-os-upgrade itself
  Script.prototype.stage = function (name) { // never moves back: an HA pair repeats stages
    const last = this.stages[this.stages.length - 1];
    if (last && stageIndex(this.dryRun, name) <= stageIndex(this.dryRun, last.name)) return;
    this.stages.push({ name, at: Math.round(this.wall), sim: this.sim });
  };
  Script.prototype.liveStart = function (state, simDur) {
    const live = { at: Math.round(this.wall), sim: this.sim, simDur, state, attempts: [] };
    this.lives.push(live);
    return live;
  };
  Script.prototype.liveEnd = function (live) { live.end = Math.round(this.wall); live.simDur = this.sim - live.sim; };

  // ---- what the fictional devices "answer" ------------------------------

  function firewallChecks(device, options) {
    const reasons = {};
    const outcomes = {};
    if (device.planted.pendingChanges) {
      outcomes.candidate_config = "fail";
      reasons.candidate_config = "Pending changes found on device.";
    }
    if (device.ha === "disabled") { outcomes.ha = "skipped"; reasons.ha = "HA is not enabled"; }
    if (!device.panoramaId) { outcomes.panorama = "skipped"; reasons.panorama = "Device not configured with Panorama."; }
    if (device.profile.content !== Demo.LATEST_CONTENT) {
      outcomes.content_version = "warn";
      reasons.content_version = `Installed content DB version (${device.profile.content}) is not the latest one (${Demo.LATEST_CONTENT}).`;
    }
    reasons.dynamic_updates = "Only WildFire real-time updates, which are always on";
    const release = Store.parseVersion(device.sw);
    if (release && (release[0] > 11 || (release[0] === 11 && release[1] >= 1))) {
      reasons.device_root_certificate_issue = "Fixed in PAN-OS 11.1 and later";
    }
    if (!options.target_version) reasons.free_disk_space = "";
    return FIREWALL_CHECKS.map(([key, label, severity]) => (
      { key, label, severity, outcome: outcomes[key] || "pass", reason: reasons[key] || "" }));
  }

  function panoramaChecks(device, options) {
    const managed = Store.state.devices.filter((d) => d.panoramaId === device.id);
    const outcomes = { ha: "skipped" };
    const reasons = {
      active_support: "Premium, expires March 14, 2028",
      free_disk_space: "21.4 GB free on /opt/panrepo",
      ha: "HA is not enabled",
      ntp_sync: "Synchronized with 198.51.100.123",
      resources: "CPU 7%, memory 41%",
      managed_devices: `${managed.length} firewalls connected and in sync`,
      log_collectors: "2 log collectors connected",
    };
    const target = Store.parseVersion(options.target_version);
    if (!target) {
      outcomes.target_version = "skipped";
      reasons.target_version = "No target version given";
    } else {
      const newer = [], later = [];
      for (const d of managed) {
        const v = Store.parseVersion(d.sw);
        if (!v) continue;
        if (v[0] > target[0] || (v[0] === target[0] && v[1] > target[1])) newer.push(`${d.name} (${d.sw})`);
        else if (Store.compareVersions(v, target) > 0) later.push(`${d.name} (${d.sw})`);
      }
      if (newer.length) {
        outcomes.target_version = "fail";
        reasons.target_version = `These firewalls run a newer release than ${options.target_version}: ${newer.join(", ")}`;
      } else if (later.length) {
        outcomes.target_version = "warn";
        reasons.target_version = `Same feature release, but these firewalls run a later version than ${options.target_version}: ${later.join(", ")}`;
      } else {
        reasons.target_version = `${options.target_version} is at least as new as every managed firewall`;
      }
    }
    return PANORAMA_CHECKS.map(([key, label, severity]) => (
      { key, label, severity, outcome: outcomes[key] || "pass", reason: reasons[key] || "" }));
  }

  function verdictOf(checks) {
    if (checks.some((c) => c.severity === BLOCKER && (c.outcome === "fail" || c.outcome === "error"))) return "not_ready";
    if (checks.some((c) => c.outcome === "warn" || c.outcome === "error")) return "warnings";
    return "ready";
  }

  function countsOf(checks) {
    const counts = { pass: 0, fail: 0, warn: 0, error: 0, skipped: 0 };
    for (const c of checks) counts[c.outcome] += 1;
    return counts;
  }

  // The state areas captured before and after. Each area holds what is needed
  // to describe it and compare it; a real snapshot holds every record.
  function snapshotOf(device, sw) {
    const p = device.profile;
    if (device.type === "panorama") {
      const managed = Store.state.devices.filter((d) => d.panoramaId === device.id);
      return {
        managed_devices: { count: managed.length },
        license: { count: p.licenses },
        system: { version: sw, plugins: Object.assign({}, p.plugins) },
      };
    }
    const tunnels = { count: p.tunnels };
    const data = { nics: { count: p.nics } };
    if (!p.advancedRouting) {
      data.routes = { count: p.routes };
      data.fib_routes = { count: p.fib };
    }
    data.arp_table = { count: p.arp };
    if (!p.advancedRouting) data.bgp_peers = { count: p.bgp };
    data.ip_sec_tunnels = tunnels;
    data.session_stats = { active: p.sessions };
    data.license = { count: p.licenses };
    data.content_version = { version: p.content };
    data.mtu = { count: p.mtu };
    if (p.advancedRouting) {
      data.advanced_routes = { count: p.routes };
      data.advanced_fib = { count: p.fib };
      data.advanced_bgp_peers = { count: p.bgp };
    }
    return data;
  }

  // The same device after its reboot: mostly the same, with believable drift
  function snapshotAfter(device, before, version, rand, settled) {
    const after = JSON.parse(JSON.stringify(before));
    if (device.type === "panorama") {
      after.system.version = version;
      if (Store.featureRelease(version) !== Store.featureRelease(before.system.version)) {
        // A feature release brings newer plugin versions with it
        const bump = (v) => { const parts = v.split(".").map(Number); parts[1] += 1; parts[2] = 0; return parts.join("."); };
        after.system.plugins.vm_series = bump(after.system.plugins.vm_series);
        after.system.plugins.cloudconnector = bump(after.system.plugins.cloudconnector);
      }
      return after;
    }
    if (before.session_stats.active) {
      after.session_stats.active = Math.round(before.session_stats.active * (0.72 + rand() * 0.2));
    }
    if (device.planted.arpChurn && !settled) {
      const gone = device.planted.arpChurn;
      after.arp_table.count = before.arp_table.count - gone;
      after.arp_table.missing = Array.from({ length: gone }, (_, i) => `ethernet1/3 10.43.12.${57 + i * 31}`);
    }
    if (device.planted.slowTunnel && !settled) {
      after.ip_sec_tunnels.degraded = [`${device.planted.slowTunnel}: active → init`];
    }
    return after;
  }

  function summarize(area, data) {
    if (area === "session_stats") return `${data.active} active sessions`;
    if (area === "content_version") return data.version;
    if (area === "system") return `PAN-OS ${data.version}`;
    return `${data.count} entries`;
  }
  const summaries = (data) => Object.fromEntries(Object.entries(data).map(([area, d]) => [area, summarize(area, d)]));

  // Follows app/compare.py: lost tunnels, peers and interfaces fail; ARP and MTU differences warn
  function compare(before, after) {
    const FAIL_ON_LOSS = new Set(["nics", "bgp_peers", "advanced_bgp_peers", "ip_sec_tunnels", "license", "managed_devices"]);
    const areas = [];
    for (const area of Object.keys(before)) {
      const old = before[area], now = after[area];
      let result;
      if (area === "session_stats") {
        const status = old.active && now.active < old.active * 0.5 ? "warn" : "pass";
        result = { status, summary: `${old.active} active sessions before, ${now.active} after` };
      } else if (area === "content_version" || area === "system") {
        result = old.version === now.version ? { status: "pass", summary: `${old.version} (unchanged)` }
          : { status: "info", summary: `${old.version} → ${now.version}` };
      } else if (area === "advanced_fib") {
        result = { status: "pass", summary: `${old.count} entries before, ${now.count} after` };
      } else {
        const missing = now.missing || [], degraded = now.degraded || [];
        const parts = [`${old.count} before, ${now.count} after`];
        let status = "pass";
        if (missing.length) { parts.push(`${missing.length} missing`); status = FAIL_ON_LOSS.has(area) ? "fail" : "warn"; }
        if (degraded.length) { parts.push(`${degraded.length} no longer healthy`); status = "fail"; }
        result = { status, summary: parts.join(", "), missing, degraded };
      }
      areas.push(Object.assign({ area, label: AREA_LABELS[area], missing: [], degraded: [], changed: [], added: [] }, result));
      if (area === "system") {
        const names = Object.keys(old.plugins).sort();
        const changed = names.filter((n) => old.plugins[n] !== now.plugins[n]).map((n) => `${n} ${old.plugins[n]} → ${now.plugins[n]}`);
        areas.push({
          area: "plugins", label: AREA_LABELS.plugins, status: changed.length ? "info" : "pass",
          summary: changed.length ? changed.join("; ") : `${names.length} plugins (unchanged)`,
          missing: [], degraded: [], changed, added: [],
        });
      }
    }
    const counts = { pass: 0, warn: 0, fail: 0, info: 0 };
    for (const a of areas) counts[a.status] += 1;
    return { verdict: counts.fail ? "fail" : "pass", counts, areas };
  }

  // Expected seconds per stage: from earlier upgrades of the model in this demo, or typical times
  function estimatesFor(device, dryRun) {
    const model = Demo.MODELS[device.model] || {};
    const seconds = dryRun ? { checks: 30, prepare: 180 }
      : { checks: 60, install: 300, reboot: model.rebootEstimate || 600, post: 180 };
    const timed = Store.state.jobs.filter((j) => j.kind === "upgrade" && (j.status === "passed" || j.status === "warnings")
      && Boolean(j.options.dry_run) === dryRun && j.model === device.model && j.result && j.result.final
      && !j.result.post_checks_only && !j.result.ha_pair).sort((a, b) => b.id - a.id).slice(0, 5)
      .map((j) => j.result.final.stage_seconds);
    for (const name of Object.keys(seconds)) {
      const values = timed.map((t) => t[name]).filter(Boolean).sort((a, b) => a - b);
      if (values.length) seconds[name] = values[Math.floor((values.length - 1) / 2)];
    }
    const what = dryRun ? "dry run" : "upgrade";
    const basis = timed.length > 1 ? `the last ${timed.length} ${what}s of a ${device.model}`
      : timed.length === 1 ? `the last ${what} of a ${device.model}` : `typical times for a ${device.model}`;
    return [seconds, basis];
  }

  // ---- pieces of a timeline ---------------------------------------------

  function connect(s, device, sw, rand) {
    const panorama = device.panoramaId ? Store.device(device.panoramaId) : null;
    s.log(`Connecting to ${device.name} ${panorama ? `through ${panorama.name}` : `at ${device.hostname}`}`);
    s.wait(between(rand, 2, 4));
    s.log(`Connected: ${device.model} running PAN-OS ${sw}, serial ${device.serial}`);
  }

  function runChecks(s, checks, rand) {
    checks.forEach((c, i) => {
      s.wait(between(rand, 1, 3));
      s.log(`[${i + 1}/${checks.length}] ${c.label}: ${c.outcome.toUpperCase()}${c.reason ? ` (${c.reason})` : ""}`);
    });
  }

  function takeSnapshot(s, data, rand) {
    s.log("Taking state snapshot");
    let advanced = false;
    for (const [area, value] of Object.entries(data)) {
      if (area.startsWith("advanced_") && !advanced) {
        advanced = true;
        s.log("  Advanced Routing is enabled; reading its route and forwarding tables");
      }
      s.wait(between(rand, 1, 2));
      s.log(`  ${AREA_LABELS[area]}: ${summarize(area, value)}`);
    }
  }

  // A device job with a percentage (a download or an install), shown on the live line
  function deviceJob(s, name, type, stage, jobNumber, seconds, playMs) {
    s.pace(playMs, seconds);
    const live = s.liveStart({ stage, label: name, type, job: jobNumber }, seconds);
    let done = 0;
    while (seconds - done > 300) { // the console gets a line every 5 minutes; the live line moves all the time
      s.wait(300);
      done += 300;
      s.tool(`${name}: ${type} job ${jobNumber} ${Math.floor((100 * done) / seconds)}% done, ${mmss(done)} so far`);
    }
    s.wait(seconds - done);
    s.liveEnd(live);
    s.tool(`${name}: ${type} job ${jobNumber} finished (OK) after ${mmss(seconds)}`);
  }

  function softwareCheck(s, member, version, rand, ctx) {
    const name = member.name;
    s.tool(`${name}: Refreshing list of available software versions`);
    s.wait(between(rand, 2, 4));
    s.tool(`${name}: version ${version} is available for download`);
    const release = Store.featureRelease(version);
    if (Store.featureRelease(member.sw) === release) {
      s.tool(`${name}: Already on the ${release} feature release, so no base image is needed.`);
    } else {
      const base = Demo.baseImage(release);
      if (!base || base.version === version || ctx.have(member, base.version)) {
        s.tool(`${name}: Base image ${base ? base.version : version} for ${version} is already downloaded`);
      } else {
        s.tool(`${name}: Base image ${base.version} for ${version} is not downloaded yet; downloading it.`);
        deviceJob(s, name, "Download", "download", ctx.nextDeviceJob(member), Math.round(Demo.imageSizeMb(base.version) / 5.4), PLAY.download * 0.6);
        ctx.got(member, base.version);
        s.pace(900, 60);
        s.tool(`${name}: Waiting 60 seconds for ${base.version} to load before downloading ${version}`);
        s.wait(60);
      }
    }
    s.pace(PLAY.prepare, 40);
    if (ctx.have(member, version)) {
      s.tool(`✅ ${name}: version ${version} already on target device.`);
    } else {
      s.tool(`🔍 ${name}: version ${version} is not on the target device`);
      s.tool(`🚀 ${name}: version ${version} is beginning download`);
      deviceJob(s, name, "Download", "download", ctx.nextDeviceJob(member), Math.round(Demo.imageSizeMb(version) / 4.8), PLAY.download);
      ctx.got(member, version);
      s.tool(`✅ ${name}: ${version} downloaded and sync status is ${member.ha === "disabled" ? "False" : "True"}`);
    }
    s.pace(PLAY.prepare, 40);
  }

  function preamble(s, member, version) {
    const name = member.name;
    s.tool(`📝 ${name}: ${member.serial} ${member.mgmtIp}`);
    s.tool(`📝 ${name}: HA mode: ${member.ha}`);
    if (member.ha !== "disabled") {
      s.tool(`📝 ${name}: Local state: ${member.ha}, Peer state: ${member.ha === "active" ? "passive" : "active"}`);
    }
    s.tool(`📝 ${name}: Current version: ${member.sw}`);
    s.tool(`📝 ${name}: Target version: ${version}`);
    s.tool(`✅ ${name}: Upgrade required from ${member.sw} to ${version}`);
  }

  function toolChecks(s, member, rand, stamp) {
    const name = member.name;
    if (member.type === "panorama") return;
    s.tool(`🚀 ${name}: Performing snapshot of network state information.`);
    s.wait(between(rand, 3, 5));
    s.tool(`✅ ${name}: Network snapshot created successfully on attempt 1.`);
    s.tool(`📝 ${name}: Network state snapshot collected and saved to assurance/snapshots/${name}/pre/${stamp}.json`);
    s.tool(`🚀 ${name}: Performing readiness checks of target firewall.`);
    s.wait(between(rand, 3, 5));
    for (const check of ["Check if active support is available", "Check if NTP is synchronized",
      "Check if there are pending changes on device", "Check if any license is expired",
      "Check if a there is enough space on the `/opt/panrepo` volume for downloading an PanOS image"]) {
      s.tool(`✅ ${name}: Passed Readiness Check: ${check}`);
    }
    s.tool(`📝 ${name}: Readiness checks completed`);
  }

  function backup(s, member, rand, stamp) {
    s.tool(`🚀 ${member.name}: Performing backup of configuration to local filesystem.`);
    s.wait(between(rand, 2, 4));
    s.tool(`📝 ${member.name}: Configuration backed up to assurance/configurations/${member.name}/pre/${stamp}.xml`);
  }

  function install(s, member, version, rand, ctx) {
    const name = member.name;
    const seconds = (Demo.MODELS[member.model] || { install: 280 }).install + between(rand, -12, 12);
    s.tool(`🚀 ${name}: Performing upgrade to version ${version}.`);
    s.tool(`📝 ${name}: The install will take several minutes, check for status details within the GUI.`);
    s.tool(`🚀 ${name}: Attempting upgrade to version ${version} (Attempt 1 of 3).`);
    s.stage("install");
    deviceJob(s, name, "Software install", "install", ctx.nextDeviceJob(member), seconds, PLAY.install);
    s.tool(`✅ ${name}: Upgrade completed successfully`);
    return seconds;
  }

  // Returns how long the reboot took. The device says nothing while it restarts,
  // so the tool checks once a minute and the bar is time against the estimate.
  function reboot(s, member, version, rand, expected) {
    const name = member.name;
    const back = (Demo.MODELS[member.model] || { reboot: 300 }).reboot + between(rand, -15, 15);
    const lastCheck = Math.ceil(back / 60) * 60;
    s.pace(PLAY.reboot, lastCheck);
    s.tool(`${name}: Rebooting the target device.`);
    s.stage("reboot");
    const live = s.liveStart({ stage: "reboot", label: name, type: "Reboot", expected }, lastCheck);
    let quiet = false, lastLog = 0;
    for (let elapsed = 60, attempt = 1; elapsed < lastCheck; elapsed += 60, attempt += 1) {
      s.wait(60);
      live.attempts.push(Math.round(s.wall));
      const error = elapsed < 180 ? "URLError: reason: [Errno 111] Connection refused" : "URLError: reason: timed out";
      if (elapsed < 600) {
        s.tool(`${name}: Not back yet (check ${attempt}, ${mmss(elapsed)} so far, waiting up to 60 minutes): ${error}`);
      } else if (!quiet) {
        quiet = true; lastLog = elapsed;
        s.tool(`${name}: Still not back after ${mmss(elapsed)} (check ${attempt}): ${error}. Still checking every 60 seconds; `
          + "from now on this is logged every 5 minutes.");
      } else if (elapsed - lastLog >= 300) {
        lastLog = elapsed;
        s.tool(`${name}: Still not back after ${mmss(elapsed)} (check ${attempt}, waiting up to 60 minutes): ${error}`);
      }
    }
    s.wait(60);
    const took = lastCheck + between(rand, 2, 9);
    s.sim += took - lastCheck;
    s.liveEnd(live);
    s.tool(`${name}: Current device version: ${version}`);
    s.tool(`${name}: Device rebooted to the target version successfully after ${mmss(took)}.`);
    return took;
  }

  // ---- building each kind of job ----------------------------------------

  function buildReadiness(job, device) {
    const rand = rng(job.seed);
    const s = new Script(false);
    const options = job.options;
    const checks = device.type === "panorama" ? panoramaChecks(device, options) : firewallChecks(device, options);
    s.pace(PLAY.checks, 55);
    connect(s, device, device.sw, rand);
    if (options.target_version) s.log(`Target version: ${options.target_version}`);
    runChecks(s, checks, rand);
    const data = snapshotOf(device, device.sw);
    takeSnapshot(s, data, rand);
    const verdict = verdictOf(checks), counts = countsOf(checks);
    s.wait(1);
    s.log(`Done. ${counts.pass} passed, ${counts.fail} failed, ${counts.warn} warnings, ${counts.error} errors, `
      + `${counts.skipped} skipped. ${VERDICT_SUMMARY[verdict]}.`);
    return {
      script: s,
      outcome: {
        status: VERDICT_STATUS[verdict], summary: VERDICT_SUMMARY[verdict],
        result: { verdict, counts, checks, sw_version: device.sw, snapshot_areas: summaries(data), snapshot_errors: {} },
        effects: [
          { t: "snapshot", deviceId: device.id, sw: device.sw, data, sim: s.sim, as: "snapshot_id" },
          { t: "device", id: device.id, patch: { readiness: verdict, readinessJob: true } },
        ],
      },
    };
  }

  function buildUpgrade(job, device, original) {
    const rand = rng(job.seed);
    const version = job.options.target_version;
    const dryRun = Boolean(job.options.dry_run);
    const steps = dryRun ? 2 : 3;
    const s = new Script(dryRun);
    const [estimates, basis] = estimatesFor(device, dryRun);
    const result = { dry_run: dryRun, target_version: version, from_version: device.sw, estimates, estimate_basis: basis };
    const effects = [];
    const done = (status, summary) => {
      s.log(summary);
      const starts = s.stages;
      const took = {};
      starts.forEach((st, i) => { took[st.name] = Math.round((i + 1 < starts.length ? starts[i + 1].sim : s.sim) - st.sim); });
      const last = starts[starts.length - 1];
      result.final = { stage: stages(dryRun)[stageIndex(dryRun, last.name)][1], stage_seconds: took };
      return { script: s, outcome: { status, summary, result, effects } };
    };

    // What each device has downloaded, and its job numbers, as the run goes on
    const downloaded = new Map();
    const deviceJobs = new Map();
    const ctx = {
      have: (m, v) => (downloaded.get(m.id) || m.downloaded).includes(v),
      got: (m, v) => {
        downloaded.set(m.id, (downloaded.get(m.id) || m.downloaded).concat(v));
        effects.push({ t: "downloaded", id: m.id, version: v });
      },
      nextDeviceJob: (m) => {
        const next = (deviceJobs.get(m.id) || m.lastDeviceJob || between(rng(m.id * 7919), 20, 90)) + 1;
        deviceJobs.set(m.id, next);
        effects.push({ t: "device", id: m.id, patch: { lastDeviceJob: next } });
        return next;
      },
    };

    s.stage("checks");
    s.pace(PLAY.checks, 55);
    s.log(`${dryRun ? "Dry run" : "Upgrade"} of ${device.name} to PAN-OS ${version}`);
    connect(s, device, device.sw, rand);

    const postChecks = (before, settled) => {
      s.pace(PLAY.post * 0.5, 20);
      s.log(`Step 3 of 3: checking ${device.name} after the upgrade`);
      connect(s, device, version, rand);
      const after = snapshotAfter(device, before, version, rand, settled);
      takeSnapshot(s, after, rand);
      const comparison = compare(before, after);
      result.to_version = version;
      result.comparison = comparison;
      effects.push({ t: "snapshot", deviceId: device.id, sw: version, data: after, sim: s.sim, as: "after_snapshot_id" });
      for (const area of comparison.areas) s.log(`  ${area.label}: ${area.status.toUpperCase()} (${area.summary})`);
      // Whatever was planted for the first run has now been seen
      effects.push({ t: "settle", id: device.id });
      const counts = comparison.counts;
      if (comparison.verdict === "fail") {
        return done("failed", `Upgraded to PAN-OS ${version}, but the before/after comparison FAILED in `
          + `${plural(counts.fail, "area")}. Review the differences.`);
      }
      if (counts.warn) {
        return done("warnings", `Upgraded to PAN-OS ${version}. Comparison PASSED, with ${plural(counts.warn, "warning")} to review.`);
      }
      return done("passed", `Upgraded to PAN-OS ${version}. Before/after comparison PASSED.`);
    };

    if (!dryRun && device.sw === version) {
      // A retry after the install and reboot went through: only the checks are left
      const before = Store.state.snapshots.find((x) => x.id === original.result.before_snapshot_id);
      s.log(`${device.name} already runs PAN-OS ${version}, so this retry skips the install and reboot and compares `
        + `the device with the snapshot taken before job #${original.id}.`);
      result.before_snapshot_id = before.id;
      result.from_version = before.sw;
      result.post_checks_only = true;
      result.readiness = original.result.readiness;
      s.stage("post");
      return postChecks(before.data, true);
    }

    // Step 1: the app's readiness checks, and the "before" snapshot
    s.log(`Step 1 of ${steps}: readiness checks and a snapshot of the current state`);
    const checks = device.type === "panorama" ? panoramaChecks(device, job.options) : firewallChecks(device, job.options);
    runChecks(s, checks, rand);
    const before = snapshotOf(device, device.sw);
    takeSnapshot(s, before, rand);
    const verdict = verdictOf(checks);
    result.readiness = { verdict, counts: countsOf(checks), checks };
    result.snapshot_areas = summaries(before);
    result.snapshot_errors = {};
    effects.push({ t: "snapshot", deviceId: device.id, sw: device.sw, data: before, sim: s.sim, as: "before_snapshot_id" });
    effects.push({ t: "device", id: device.id, patch: { readiness: verdict, readinessJob: true } });
    if (verdict === "not_ready") {
      return done("failed", "Stopped before changing anything: fix the failed readiness checks first.");
    }
    if (dryRun) s.stage("prepare");

    // Step 2: pan-os-upgrade does the download, backup, install and reboot
    s.pace(PLAY.prepare, 40);
    s.log(`Step 2 of ${steps}: pan-os-upgrade will ${dryRun ? "download the image and back up the configuration" : "install and reboot"}`);
    const peer = device.haPeerId ? Store.device(device.haPeerId) : null;
    if (peer) result.ha_pair = true;
    if (!dryRun) {
      const total = Object.values(estimates).reduce((a, b) => a + b, 0);
      s.log(`Expect about ${minutes(total)} in all, including a reboot of about ${minutes(estimates.reboot)} (based on ${basis}).`);
    }
    // Passive member first; the active one follows once its peer is done
    const members = peer ? [device, peer].sort((a, b) => Number(a.ha !== "passive") - Number(b.ha !== "passive")) : [device];
    if (peer) {
      s.tool(`HA is enabled; the peer (${device.panoramaId ? peer.serial : peer.hostname}) is upgraded in the same run, passive member first.`);
    }
    const stamp = fileStamp(job.createdAt + s.sim * 1000);
    const outcomes = {};
    const files = [];
    let rebootSeconds = 0;
    let toolName = "";

    members.forEach((member, index) => {
      const name = member.name;
      const isFirewall = member.type === "firewall";
      if (peer && index === 1 && !dryRun) s.tool("Upgrading the active HA member now that its peer is done.");
      s.wait(1);
      preamble(s, member, version);
      softwareCheck(s, member, version, rand, ctx);
      if (peer && !dryRun) {
        const role = member.ha;
        s.tool(`🚀 ${name}: Suspending ${role} target device HA state.`);
        s.wait(3);
        s.tool(`${role === "active" ? "🟥" : "🟩"} ${name}: ${role === "active" ? "Active" : "Passive"} target device HA state suspended.`);
        if (role === "active") s.tool(`📝 ${members[0].name}: HA state is now active; it carries the traffic while ${name} is upgraded.`);
      }
      toolChecks(s, member, rand, stamp);
      backup(s, member, rand, stamp);
      if (isFirewall) {
        files.push(`assurance/readiness_checks/${name}/pre/${stamp}.json`, `assurance/snapshots/${name}/pre/${stamp}.json`);
      }
      files.push(`assurance/configurations/${name}/pre/${stamp}.xml`);
      if (dryRun) {
        if (peer) s.tool(`${name}: Dry run, so HA is not suspended.`);
        s.tool(`📝 ${name}: Dry run complete: nothing was installed and the device was not rebooted.`);
        outcomes[name] = peer && member.ha === "active"
          ? { ok: true, detail: "Active HA member: a real run upgrades it after its peer" } : { ok: true, detail: "Finished" };
        return;
      }
      install(s, member, version, rand, ctx);
      const took = reboot(s, member, version, rand, estimates.reboot);
      if (member.id === device.id) rebootSeconds = took;
      outcomes[name] = { ok: true, detail: "Finished" };
      effects.push({ t: "device", id: member.id, patch: { sw: version, statusMessage: `${member.model} running PAN-OS ${version}` } });
      effects.push({ t: "downloaded", id: member.id, version: null });
      toolName = name;
      if (peer && member.ha === "active") {
        s.tool(`📝 ${name}: Back in the HA pair. Preemption is on, so it takes the active role again.`);
      }
    });

    files.push("logs/upgrade.log");
    result.upgrade = { ok: true, devices: outcomes };
    result.files = files.sort();
    if (dryRun) {
      return done("passed", `Dry run passed: PAN-OS ${version} is on the device and the configuration is backed up.`);
    }

    // Post-checks start as soon as the last device is back from its reboot
    result.upgrade.reboot_seconds = rebootSeconds;
    s.stage("post");
    s.pace(PLAY.post * 0.5, 130);
    if (device.type === "firewall") {
      const postStamp = fileStamp(job.createdAt + (s.sim + 122) * 1000);
      s.tool(`🚀 ${toolName}: Performing snapshot of network state information.`);
      s.tool(`📝 ${toolName}: Waiting 120 seconds for the device to settle before its post-upgrade snapshot.`);
      s.wait(120);
      s.tool(`✅ ${toolName}: Network snapshot created successfully on attempt 1.`);
      s.wait(between(rand, 3, 6));
      s.tool(`📝 ${toolName}: Snapshot comparison PDF report saved to assurance/snapshots/${toolName}/diff/${postStamp}_report.pdf`);
      for (const member of members) {
        result.files.push(`assurance/snapshots/${member.name}/post/${postStamp}.json`,
          `assurance/snapshots/${member.name}/diff/${postStamp}_report.pdf`);
      }
      result.files.sort();
    } else {
      s.wait(between(rand, 20, 30));
    }
    return postChecks(before, false);
  }

  // ---- starting, following and finishing jobs ---------------------------

  const Sim = { AREA_LABELS, UPGRADE_STAGES, DRY_RUN_STAGES, mmss, plural };

  function start(job, device, build) {
    job.createdAt = Store.now();
    job.seed = (Store.state.createdAt % 100000) * 31 + Store.state.nextJobId * 977 + device.id * 13;
    job.deviceId = device.id;
    job.deviceName = device.name;
    job.clientId = device.clientId;
    job.model = device.model;
    job.startedBy = Store.ENGINEER;
    job.status = "running";
    job.summary = "Running";
    const built = build(job);
    job.script = {
      logs: built.script.logs, lives: built.script.lives, stages: built.script.stages,
      total: Math.round(built.script.wall), simTotal: built.script.sim, outcome: built.outcome,
    };
    job.anchor = { wall: Date.now(), pos: 0 };
    return Store.addJob(job);
  }

  Sim.startReadiness = function (device, targetVersion) {
    const job = { kind: "readiness", options: targetVersion ? { target_version: targetVersion } : {} };
    return start(job, device, (j) => buildReadiness(j, device));
  };

  Sim.startUpgrade = function (device, version, dryRun, retryOf) {
    const job = { kind: "upgrade", options: { target_version: version, dry_run: dryRun } };
    const original = retryOf ? Store.job(retryOf) : null;
    if (original) job.options.retry_of = original.id;
    return start(job, device, (j) => buildUpgrade(j, device, original));
  };

  // Whether a retry of this job only needs the post-upgrade checks
  Sim.canSkipInstall = function (job) {
    return Boolean(job && job.kind === "upgrade" && !job.options.dry_run && job.result && job.result.before_snapshot_id
      && Store.state.snapshots.some((x) => x.id === job.result.before_snapshot_id));
  };

  // How far through its timeline a running job is, in playback milliseconds
  Sim.position = function (job) {
    if (!job.script) return 0;
    return Math.min(job.script.total, job.anchor.pos + (Date.now() - job.anchor.wall) * Store.state.speed);
  };

  Sim.setSpeed = function (speed) {
    for (const job of Store.state.jobs) {
      if (job.script) job.anchor = { wall: Date.now(), pos: Sim.position(job) };
    }
    Store.state.speed = speed;
    Store.save();
  };

  Sim.skipToEnd = function (job) {
    if (!job.script) return;
    job.anchor = { wall: Date.now(), pos: job.script.total };
  };

  function bands(job) {
    const dryRun = Boolean(job.options.dry_run);
    const estimates = (job.result && job.result.estimates) || (job.script && job.script.outcome.result.estimates) || {};
    const list = stages(dryRun).map(([name, label]) => ({ name, label, weight: Math.max(estimates[name] || 60, 1) }));
    const total = list.reduce((sum, b) => sum + b.weight, 0);
    let startAt = 0;
    for (const b of list) {
      b.start = startAt;
      b.width = (100 * b.weight) / total;
      b.short = SHORT_LABELS[b.label] || b.label;
      startAt += b.width;
    }
    return list;
  }

  // Everything the job page shows for a job: console lines so far, the overall bar, the live line
  Sim.view = function (job) {
    const upgrade = job.kind === "upgrade";
    const dryRun = upgrade && Boolean(job.options.dry_run);
    if (!job.script) {
      const view = { active: false, lines: null, live: null, overall: null, stages: null };
      if (upgrade && job.result && job.result.final) {
        view.stages = bands(job);
        view.overall = job.status === "passed" || job.status === "warnings"
          ? { percent: 100, state: "done", text: "Finished" }
          : { percent: job.result.final.percent || 0, state: "failed", text: `Stopped during ${String(job.result.final.stage || "the upgrade").toLowerCase()}` };
      }
      return view;
    }
    const script = job.script;
    const pos = Sim.position(job);
    const count = script.logs.findIndex((l) => l.at > pos);
    const view = { active: true, pos, lineCount: count === -1 ? script.logs.length : count, live: null, overall: null, stages: null };

    const live = script.lives.find((l) => l.at <= pos && pos < l.end);
    if (live) {
      const fraction = (pos - live.at) / Math.max(live.end - live.at, 1);
      const elapsed = fraction * live.simDur;
      view.live = Object.assign({ elapsed }, live.state);
      if (live.state.stage === "reboot") {
        const through = elapsed / live.state.expected;
        view.live.percent = through < HOLD / 100 ? Math.floor(through * 100) : null;
        view.live.over_estimate = through >= 1;
        view.live.attempt = live.attempts.filter((at) => at <= pos).length;
      } else {
        view.live.percent = Math.min(99, Math.floor(fraction * 100));
      }
    }
    if (upgrade) {
      const list = bands(job);
      let current = 0;
      script.stages.forEach((st, i) => { if (st.at <= pos) current = i; });
      const st = script.stages[current];
      const end = current + 1 < script.stages.length ? script.stages[current + 1].at : script.total;
      const band = list.find((b) => b.name === st.name);
      const through = Math.min(1, (pos - st.at) / Math.max(end - st.at, 1));
      const i = stageIndex(dryRun, st.name);
      view.stages = list;
      view.overall = {
        percent: Math.min(99, Math.floor(band.start + band.width * through)), state: "running",
        text: `Step ${i + 1} of ${list.length}: ${band.label}`,
      };
    }
    return view;
  };

  Sim.lineText = function (job, index) {
    const line = job.script.logs[index];
    return `${clockTime(job.createdAt + line.sim * 1000)}  ${line.text}\n`;
  };

  function finish(job) {
    const script = job.script;
    const outcome = script.outcome;
    job.log = script.logs.map((_, i) => Sim.lineText(job, i)).join("");
    job.status = outcome.status;
    job.summary = outcome.summary;
    job.result = outcome.result;
    job.finishedAt = job.createdAt + Math.round(script.simTotal * 1000);
    if (job.result.final) {
      const view = { stages: bands(Object.assign({}, job, { script: null })) };
      const last = view.stages.find((b) => b.label === job.result.final.stage);
      job.result.final.percent = Math.floor(last.start + last.width * 0.6);
      job.result.stage_started = Object.fromEntries(script.stages.map((st) => [st.name, job.createdAt + Math.round(st.sim * 1000)]));
    }
    for (const effect of outcome.effects) {
      const device = Store.device(effect.id || effect.deviceId);
      if (!device) continue;
      if (effect.t === "snapshot") {
        const snapshot = Store.addSnapshot({
          deviceId: device.id, jobId: job.id, sw: effect.sw, data: effect.data,
          takenAt: job.createdAt + Math.round(effect.sim * 1000),
        });
        job.result[effect.as] = snapshot.id;
      } else if (effect.t === "device") {
        const patch = Object.assign({}, effect.patch);
        if (patch.readinessJob) { delete patch.readinessJob; patch.readinessJobId = job.id; }
        Object.assign(device, patch);
      } else if (effect.t === "downloaded") {
        // A new version makes the downloaded images of older ones irrelevant
        device.downloaded = effect.version ? device.downloaded.concat(effect.version) : [];
      } else if (effect.t === "settle") {
        delete device.planted.slowTunnel;
        delete device.planted.arpChurn;
      }
    }
    delete job.script;
    delete job.anchor;
    // Move the demo's clock on by the time the playback saved
    Store.state.skew = Math.max(Store.state.skew, job.finishedAt - Date.now());
  }

  // Called a few times a second: finishes the jobs whose timelines have played out
  Sim.tick = function () {
    const finished = [];
    for (const job of Store.state.jobs) {
      if (job.script && Sim.position(job) >= job.script.total) {
        finish(job);
        finished.push(job.id);
      }
    }
    if (finished.length) Store.save();
    return finished;
  };

  Demo.Sim = Sim;
})(window.Demo = window.Demo || {});
