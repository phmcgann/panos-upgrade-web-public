// Routing, buttons and forms, and the clock that moves running jobs along.
(function (Demo) {
  "use strict";

  const Store = Demo.Store, Sim = Demo.Sim, Views = Demo.Views, h = Views.h;
  const main = document.getElementById("app");
  const nav = document.querySelector("[data-nav]");
  const controls = document.querySelector("[data-demo-controls]");
  const guide = document.querySelector("[data-guide]");
  const SPEEDS = [1, 3, 10];
  const FIRST_DEVICE = 8; // the standalone firewall: the shortest path through an upgrade

  let flashes = [];
  let shownRoute = null;
  let resetArmed = false;
  let guideOpen = false; // open on the home page, a small tab everywhere else until asked for

  const flash = (message, kind) => flashes.push({ message, kind: kind || "info" });
  const go = (hash) => { if (window.location.hash === hash) render(); else window.location.hash = hash; };

  // ---- routing ----------------------------------------------------------

  function currentRoute() {
    const hash = window.location.hash.replace(/^#/, "") || "/";
    const [path, query] = hash.split("?");
    return { parts: path.split("/").filter(Boolean), params: new URLSearchParams(query || ""), hash };
  }

  function page(route) {
    const [section, id, sub] = route.parts;
    if (!section || section === "clients") {
      if (!id) return ["Clients", Views.clients()];
      const client = Store.client(id);
      return client ? [client.name, Views.clientDetail(client)] : null;
    }
    if (section === "devices") {
      const device = Store.device(id);
      return device ? [device.name, Views.deviceDetail(device)] : null;
    }
    if (section === "jobs") {
      if (!id) return ["Jobs", Views.jobs(route.params.get("client"))];
      const job = Store.job(id);
      if (!job) return null;
      if (sub === "report") {
        if (Store.isActive(job)) return null;
        if (!Store.state.reportOpened) { Store.state.reportOpened = true; Store.save(); }
        return [`Report: ${job.deviceName}`, Demo.Report(job)];
      }
      return [`${job.deviceName} job ${job.id}`, Views.job(job)];
    }
    if (section === "about") return ["About this demo", Views.about()];
    return null;
  }

  function render() {
    const route = currentRoute();
    const product = Demo.BRAND.product;
    document.querySelectorAll("[data-product]").forEach((el) => { el.textContent = product; });
    const started = Boolean(Store.state);
    nav.hidden = !started;
    let title, html;
    if (!started) {
      [title, html] = ["Demo", Views.start()];
    } else {
      [title, html] = page(route) || ["Not found", Views.notFound()];
    }
    document.title = `${title} · ${product} demo`;
    document.body.classList.toggle("report-open", route.parts[2] === "report" && started);
    const notices = flashes.map((f) => `<div class="flash flash-${h(f.kind)}" role="status">${h(f.message)}</div>`).join("");
    flashes = [];
    main.innerHTML = notices + html;
    const log = main.querySelector("[data-job-log]");
    if (log) log.scrollTop = log.scrollHeight;
    if (shownRoute !== route.hash) {
      shownRoute = route.hash;
      guideOpen = started && route.parts.length === 0 && window.matchMedia("(min-width: 900px)").matches;
      window.scrollTo(0, 0);
    }
    renderControls();
    renderGuide();
    tick();
  }

  // ---- the demo strip and the guide -------------------------------------

  function renderControls() {
    if (!Store.state) { controls.innerHTML = ""; return; }
    const speed = Store.state.speed;
    controls.innerHTML = `
      <span class="demo-speed" role="group" aria-label="Playback speed">
        <span>Speed</span>
        ${SPEEDS.map((s) => `<button type="button" data-action="speed" data-speed="${s}" aria-pressed="${s === speed}">${s}×</button>`).join("")}
      </span>
      ${resetArmed
        ? '<span class="demo-reset">Wipe your copy and start again? <button type="button" data-action="reset-confirm">Yes, reset</button> <button type="button" data-action="reset-cancel">Cancel</button></span>'
        : '<button type="button" data-action="reset">Reset demo</button>'}`;
  }

  function renderGuide() {
    if (!Store.state) { guide.hidden = true; return; }
    guide.hidden = false;
    const jobs = Store.state.jobs;
    const steps = [
      ["Run a readiness check", jobs.some((j) => j.kind === "readiness" && !Store.isActive(j)),
        "Read-only: checks the device and saves a snapshot of its state."],
      ["Start a dry run", jobs.some((j) => j.kind === "upgrade" && j.options.dry_run && j.status === "passed"),
        "Pick a target version. It downloads the image and backs up the config."],
      ["Upgrade and reboot", jobs.some((j) => j.kind === "upgrade" && !j.options.dry_run && !Store.isActive(j)),
        "Unlocked by the dry run. Type the device's name to confirm."],
      ["Open the report", Boolean(Store.state.reportOpened), "The client-ready summary of the job."],
    ];
    const next = steps.findIndex((s) => !s[1]);
    const open = guideOpen;
    guide.classList.toggle("open", open);
    const first = Store.device(FIRST_DEVICE);
    guide.innerHTML = `
      <button type="button" class="guide-toggle" data-action="toggle-guide" aria-expanded="${open}">
        <span>Demo guide</span><span class="muted small">${next === -1 ? "All done" : `${steps.filter((s) => s[1]).length} of ${steps.length}`}</span>
      </button>
      ${open ? `<div class="guide-body">
        <p class="small">Start with <a href="#/devices/${first.id}">${h(first.name)}</a>, a single firewall, and take it through an upgrade:</p>
        <ol class="guide-steps">${steps.map(([label, done, hint], i) => `<li class="${done ? "done" : i === next ? "next" : ""}">
          <span class="guide-mark" aria-hidden="true">${done ? "✓" : i + 1}</span>
          <span><strong>${h(label)}</strong>${i === next ? `<span class="muted small"> ${h(hint)}</span>` : ""}</span></li>`).join("")}</ol>
        <p class="small guide-more-title">Then try</p>
        <ul class="guide-more small">
          <li><a href="#/devices/9">An HA pair</a>, upgraded passive member first</li>
          <li><a href="#/devices/7">A firewall that isn't ready</a></li>
          <li><a href="#/devices/5">A comparison that catches a problem</a></li>
          <li><a href="#/devices/4">A feature-release jump</a>, which needs <a href="#/devices/1">Panorama</a> upgraded first</li>
        </ul>
      </div>` : ""}`;
  }

  // ---- starting jobs ----------------------------------------------------

  // A firewall reached through a Panorama can't be reached while that Panorama reboots
  function panoramaBusy(device) {
    const panorama = device.panoramaId ? Store.device(device.panoramaId) : null;
    const job = panorama ? Store.activeJob(panorama.id) : null;
    return job && job.kind === "upgrade" && !job.options.dry_run
      ? `${panorama.name} is being upgraded (job #${job.id}), and ${device.name} is reached through it. Wait for it to finish.` : null;
  }

  function startReadiness(device, version) {
    const active = Store.activeJob(device.id);
    const problem = active ? `${device.name} already has a job running (#${active.id}). Wait for it to finish.` : panoramaBusy(device);
    if (problem) return { problem };
    if (version && !Store.knownVersion(version)) {
      return { problem: `${version} isn't in the demo's software list. Pick one of the suggested versions.` };
    }
    return { job: Sim.startReadiness(device, version) };
  }

  function startUpgrade(device, version, dryRun, retryOf) {
    const original = retryOf ? Store.job(retryOf) : null;
    let [problems, warnings] = Store.checkUpgrade(device, version, dryRun, Sim.canSkipInstall(original));
    const busy = panoramaBusy(device);
    if (busy) problems = problems.concat(busy);
    if (problems.length) return { problems, warnings };
    return { job: Sim.startUpgrade(device, version, dryRun, retryOf), warnings, problems: [] };
  }

  // ---- buttons and forms ------------------------------------------------

  function testDevice(device) {
    return new Promise((resolve) => {
      device.status = "testing";
      const cell = main.querySelector(`tr[data-device-id="${device.id}"] [data-field="status"]`);
      if (cell) cell.innerHTML = Views.connectionCell(device);
      window.setTimeout(() => {
        device.status = "ok";
        device.statusMessage = `${device.model} running PAN-OS ${device.sw}`;
        Store.save();
        const now = main.querySelector(`tr[data-device-id="${device.id}"] [data-field="status"]`);
        if (now) now.innerHTML = Views.connectionCell(device);
        resolve();
      }, 500 + Math.random() * 900);
    });
  }

  const actions = {
    "start-demo"(el) {
      if (!Store.start(new FormData(el).get("base"))) return;
      flash("The demo is loaded. The guide in the corner suggests where to start.");
      shownRoute = null;
      go("#/");
    },
    reset() { resetArmed = true; renderControls(); },
    "reset-cancel"() { resetArmed = false; renderControls(); },
    "reset-confirm"() {
      resetArmed = false;
      Store.reset();
      shownRoute = null;
      go("#/");
    },
    speed(el) { Sim.setSpeed(Number(el.dataset.speed)); renderControls(); },
    "toggle-guide"() { guideOpen = !guideOpen; renderGuide(); },
    print() { window.print(); },

    "test-device"(el) {
      el.disabled = true;
      testDevice(Store.device(el.dataset.device)).then(() => { el.disabled = false; });
    },
    "test-all"(el) {
      el.disabled = true;
      Promise.all(Store.devicesOf(el.dataset.client).map(testDevice)).then(() => { el.disabled = false; });
    },
    "import-firewalls"(el) {
      const panorama = Store.device(el.dataset.device);
      const managed = Store.state.devices.filter((d) => d.panoramaId === panorama.id).length;
      flash(`${panorama.name} manages ${managed} firewalls, and all ${managed} are already imported.`);
      render();
    },
    "refresh-versions"(el) {
      const device = Store.device(el.dataset.device);
      main.querySelectorAll("[data-version-status]").forEach((s) => { s.textContent = "Reading the device's software list…"; });
      window.setTimeout(() => {
        device.softwareCheckedAt = Store.now();
        Store.save();
        if (currentRoute().hash === `/devices/${device.id}`) render();
      }, 900);
    },
    "fix-pending"(el) {
      const device = Store.device(el.dataset.device);
      delete device.planted.pendingChanges;
      Store.save();
      flash(`The pending change on ${device.name} is committed (simulated). Run the readiness check again.`);
      render();
    },
    "skip-job"(el) { Sim.skipToEnd(Store.job(el.dataset.job)); tick(); },
    "download-json"(el) {
      const job = Store.job(el.dataset.job);
      const data = { demo: true, note: "Fictional data from the PAN-OS Upgrade Web demo.", job };
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const link = Object.assign(document.createElement("a"), { href: url, download: `demo-job-${job.id}-${job.deviceName}.json` });
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    },

    readiness(el) {
      const device = Store.device(el.dataset.device);
      const version = el.tagName === "FORM" ? String(new FormData(el).get("target_version") || "").trim() : "";
      const started = startReadiness(device, version);
      if (started.problem) { flash(started.problem, "error"); return render(); }
      go(`#/jobs/${started.job.id}`);
    },
    "client-readiness"(el) {
      const client = Store.client(el.dataset.client);
      const version = String(new FormData(el).get("target_version") || "").trim();
      let count = 0;
      for (const device of Store.devicesOf(client.id)) {
        const started = startReadiness(device, version);
        if (started.job) count += 1; else flash(`Skipped ${device.name} (${started.problem})`, "warn");
      }
      if (!count) return render();
      flash(`Started readiness checks on ${count} devices.`);
      go(`#/jobs?client=${client.id}`);
    },
    "client-dry-run"(el) {
      const client = Store.client(el.dataset.client);
      const version = String(new FormData(el).get("target_version") || "").trim();
      const covered = new Set();
      let count = 0;
      for (const device of Store.devicesOf(client.id)) {
        if (device.type === "panorama") continue;
        if (covered.has(device.id)) { flash(`Skipped ${device.name} (its HA peer's dry run covers it)`, "warn"); continue; }
        const started = startUpgrade(device, version, true);
        if (!started.job) { flash(`Skipped ${device.name} (${started.problems[0]})`, "warn"); continue; }
        count += 1;
        if (device.haPeerId) covered.add(device.haPeerId);
      }
      if (!count) return render();
      flash(`Started dry runs of ${version} on ${count} firewalls.`);
      go(`#/jobs?client=${client.id}`);
    },
    "dry-run"(el) {
      const device = Store.device(el.dataset.device);
      const started = startUpgrade(device, String(new FormData(el).get("target_version") || "").trim(), true);
      started.problems.forEach((p) => flash(p, "error"));
      (started.warnings || []).forEach((w) => flash(w, "warn"));
      if (!started.job) return render();
      go(`#/jobs/${started.job.id}`);
    },
    upgrade(el) {
      const device = Store.device(el.dataset.device);
      const form = new FormData(el);
      const version = String(form.get("target_version") || "").trim();
      const started = String(form.get("confirm_name") || "").trim() !== device.name
        ? { problems: [`Type the device name, ${device.name}, to confirm the upgrade.`] }
        : startUpgrade(device, version, false, el.dataset.retryOf);
      started.problems.forEach((p) => flash(p, "error"));
      if (!started.job) return render();
      go(`#/jobs/${started.job.id}`);
    },
  };

  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-action]");
    if (!form) return;
    event.preventDefault();
    actions[form.dataset.action](form);
  });
  document.addEventListener("click", (event) => {
    const el = event.target.closest("button[data-action], a[data-action]");
    if (!el || !actions[el.dataset.action]) return;
    event.preventDefault();
    actions[el.dataset.action](el);
  });

  // ---- the clock --------------------------------------------------------

  function tick() {
    if (!Store.state) return;
    const finished = Sim.tick();
    const route = currentRoute();
    const [section, id, sub] = route.parts;
    const openJob = section === "jobs" && id && !sub ? Store.job(id) : null;
    if (finished.length) {
      renderGuide();
      const typing = main.contains(document.activeElement) && /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName);
      if ((openJob && finished.includes(openJob.id)) || !typing) return render();
    }
    if (openJob && Store.isActive(openJob)) Views.updateJob(main, openJob);
  }

  // A visit is wiped 24 hours after it started: checked when the page opens and
  // when its tab is shown again, so it never happens in the middle of a click.
  function expireVisit() {
    if (!Store.expire()) return false;
    flash(`Your earlier visit started more than ${Store.VISIT_HOURS} hours ago, so your copy of the demo was wiped. Pick a starting point to begin again.`);
    resetArmed = false;
    shownRoute = null;
    return true;
  }

  Store.init();
  expireVisit();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && expireVisit()) go("#/");
  });
  window.addEventListener("hashchange", render);
  window.setInterval(tick, 200);
  render();
})(window.Demo = window.Demo || {});
