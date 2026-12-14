// The demo's "database": one object in this browser's localStorage.
// Every visitor gets their own copy. Reset wipes it, and so does time: a
// visit lasts 24 hours from when it started.
(function (Demo) {
  "use strict";

  const KEY = "panos-upgrade-demo:v2";
  const OLD_KEYS = ["panos-upgrade-demo:v1"]; // copies from before the software lists held real releases
  const SCHEMA = 1;
  const MAX_FINISHED_JOBS = 60;
  const DRY_RUN_VALID_MS = 7 * 24 * 3600 * 1000;
  const ENGINEER = "Demo Engineer";
  const VISIT_HOURS = 24; // a visit is wiped this long after it started
  const VISIT_MS = VISIT_HOURS * 3600 * 1000;

  let state = null;
  let memoryOnly = false; // localStorage unavailable (private mode, blocked): keep going in memory

  // Past its 24 hours, or without a usable start time. Measured on the real
  // clock, not the demo's, which runs ahead as upgrades play back.
  function tooOld(visit) {
    const started = visit ? visit.createdAt : null;
    return typeof started !== "number" || !Number.isFinite(started) || Date.now() - started >= VISIT_MS;
  }

  function load() {
    try {
      OLD_KEYS.forEach((key) => window.localStorage.removeItem(key));
      const raw = window.localStorage.getItem(KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return parsed && parsed.schema === SCHEMA ? parsed : null; // an old one is wiped by expire()
    } catch (err) {
      memoryOnly = true;
      return null;
    }
  }

  function save() {
    if (!state || memoryOnly) return;
    try {
      window.localStorage.setItem(KEY, JSON.stringify(state));
    } catch (err) {
      // Full or blocked storage: carry on in memory for this visit
      memoryOnly = true;
    }
  }

  const Store = {
    ENGINEER,
    VISIT_HOURS,
    get state() { return state; },
    get memoryOnly() { return memoryOnly; },
    // When this visit will be wiped, on the real clock
    get expiresAt() { return state ? state.createdAt + VISIT_MS : null; },
    save,

    init() { state = load(); return state; },

    // Wipes a visit that has had its 24 hours. True when it did.
    expire() {
      if (!state || !tooOld(state)) return false;
      Store.reset();
      return true;
    },

    start(baseKey) {
      if (!Demo.BASES[baseKey]) return null;
      const inventory = Demo.buildInventory(baseKey);
      state = {
        schema: SCHEMA, base: baseKey, createdAt: Date.now(), skew: 0, speed: 1,
        nextJobId: 1, nextSnapshotId: 1,
        clients: inventory.clients, devices: inventory.devices, jobs: [], snapshots: [],
      };
      save();
      return state;
    },

    reset() {
      state = null;
      try { window.localStorage.removeItem(KEY); } catch (err) { /* nothing stored */ }
    },

    // The demo's clock. Upgrades play back faster than they really take, so the
    // clock is moved on by the time "saved" and later timestamps stay in order.
    now() { return Date.now() + (state ? state.skew : 0); },

    client(id) { return state.clients.find((c) => c.id === Number(id)); },
    device(id) { return state.devices.find((d) => d.id === Number(id)); },
    job(id) { return state.jobs.find((j) => j.id === Number(id)); },
    devicesOf(clientId) { return state.devices.filter((d) => d.clientId === Number(clientId)); },
    jobsOf(filter) {
      return state.jobs.filter((j) => (!filter.clientId || j.clientId === Number(filter.clientId))
        && (!filter.deviceId || j.deviceId === Number(filter.deviceId))).sort((a, b) => b.id - a.id);
    },
    snapshotsOf(deviceId) {
      return state.snapshots.filter((s) => s.deviceId === Number(deviceId)).sort((a, b) => b.id - a.id);
    },
    activeJob(deviceId) { return state.jobs.find((j) => j.deviceId === Number(deviceId) && Store.isActive(j)); },
    isActive(job) { return job.status === "running" || job.status === "queued"; },

    addJob(job) {
      job.id = state.nextJobId++;
      state.jobs.push(job);
      // Keep storage small: the oldest finished jobs go first
      const finished = state.jobs.filter((j) => !Store.isActive(j));
      if (finished.length > MAX_FINISHED_JOBS) {
        const drop = new Set(finished.slice(0, finished.length - MAX_FINISHED_JOBS).map((j) => j.id));
        state.jobs = state.jobs.filter((j) => !drop.has(j.id));
        state.snapshots = state.snapshots.filter((s) => !drop.has(s.jobId));
      }
      save();
      return job;
    },

    addSnapshot(snapshot) {
      snapshot.id = state.nextSnapshotId++;
      state.snapshots.push(snapshot);
      return snapshot;
    },
  };

  // ---- PAN-OS versions and the rules for starting an upgrade ----------------
  // These follow app/upgrade_rules.py in the real tool.

  const VERSION_PATTERN = /^(\d+)\.(\d+)\.(\d+)(?:-h(\d+))?$/;

  Store.parseVersion = function (version) {
    const match = VERSION_PATTERN.exec(String(version || "").trim());
    return match ? [Number(match[1]), Number(match[2]), Number(match[3]), Number(match[4] || 0)] : null;
  };

  Store.compareVersions = function (a, b) {
    for (let i = 0; i < 4; i++) if (a[i] !== b[i]) return a[i] - b[i];
    return 0;
  };

  Store.featureRelease = function (version) {
    const parsed = Store.parseVersion(version);
    return parsed ? `${parsed[0]}.${parsed[1]}` : null;
  };

  function newerRelease(a, b) {
    const x = Store.parseVersion(a), y = Store.parseVersion(b);
    return x && y && (x[0] > y[0] || (x[0] === y[0] && x[1] > y[1]));
  }

  function shortDate(value) {
    const day = new Date(`${value}T12:00:00`);
    return Number.isNaN(day.getTime()) ? value
      : day.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  }

  // Versions the device could move to, grouped by feature release, newest first
  Store.versionChoices = function (device) {
    const current = Store.parseVersion(device.sw);
    const panorama = device.type === "firewall" && device.panoramaId ? Store.device(device.panoramaId) : null;
    const groups = new Map();
    for (const entry of Demo.VERSIONS) {
      const parsed = Store.parseVersion(entry.version);
      if (!parsed || (current && Store.compareVersions(parsed, current) <= 0)) continue;
      const notes = [];
      if (entry.type) notes.push(entry.type);
      if (device.downloaded.includes(entry.version)) notes.push("downloaded");
      if (panorama && newerRelease(entry.version, panorama.sw)) notes.push(`needs ${panorama.name} upgraded first`);
      const release = `${parsed[0]}.${parsed[1]}`;
      if (!groups.has(release)) groups.set(release, []);
      groups.get(release).push({
        version: entry.version,
        label: [entry.version, `released ${shortDate(entry.released)}`].concat(notes).join(" · "),
      });
    }
    return [...groups.entries()].map(([release, versions]) => ({ release, versions }));
  };

  // In the software list now, or used by an earlier job of this visitor: the
  // list is refreshed over time, and a version it has since dropped still works
  Store.knownVersion = function (version) {
    return Demo.VERSIONS.some((v) => v.version === version)
      || Boolean(state && state.jobs.some((j) => j.options && j.options.target_version === version));
  };

  // The latest dry run of this version that passed recently enough to unlock the upgrade
  Store.passedDryRun = function (device, version) {
    const since = Store.now() - DRY_RUN_VALID_MS;
    return Store.jobsOf({ deviceId: device.id }).find((j) => j.kind === "upgrade" && j.status === "passed"
      && j.options.dry_run && j.options.target_version === version && (j.finishedAt || 0) >= since);
  };

  Store.unlockedVersions = function (device) {
    const current = Store.parseVersion(device.sw);
    const seen = new Set();
    for (const job of Store.jobsOf({ deviceId: device.id })) {
      const version = job.options && job.options.target_version;
      const parsed = Store.parseVersion(version);
      if (!parsed || seen.has(version) || (current && Store.compareVersions(parsed, current) <= 0)) continue;
      if (Store.passedDryRun(device, version)) seen.add(version);
    }
    return [...seen];
  };

  // Returns [problems that stop the request, warnings to show with it]
  Store.checkUpgrade = function (device, version, dryRun, allowSame) {
    const problems = [], warnings = [];
    const target = Store.parseVersion(version);
    if (!target) return [[`“${version}” is not a PAN-OS version. Use the form 11.1.6 or 11.1.6-h3.`], []];
    if (!Store.knownVersion(version)) {
      return [[`${version} isn't in the demo's software list. Pick one of the listed versions.`], []];
    }
    const running = Store.activeJob(device.id);
    if (running) problems.push(`${device.name} already has a job running (#${running.id}). Wait for it to finish.`);

    const current = Store.parseVersion(device.sw);
    const order = current ? Store.compareVersions(target, current) : 1;
    if (order < 0) problems.push(`${version} is older than the running ${device.sw}; downgrades aren't supported here.`);
    else if (order === 0 && !allowSame) problems.push(`${device.name} already runs ${version}.`);

    const panorama = device.type === "firewall" && device.panoramaId ? Store.device(device.panoramaId) : null;
    if (panorama && newerRelease(version, panorama.sw)) {
      const message = `${panorama.name} runs ${panorama.sw}. A firewall can't run a newer feature release than `
        + `the Panorama that manages it, so upgrade ${panorama.name} first.`;
      (dryRun ? warnings : problems).push(message);
    }
    if (!dryRun && !Store.passedDryRun(device, version)) {
      problems.push(`Run a dry run of ${version} on ${device.name} first. The upgrade unlocks once a dry run passes (valid for 7 days).`);
    }
    return [problems, warnings];
  };

  Demo.Store = Store;
})(window.Demo = window.Demo || {});
