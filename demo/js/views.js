// The demo's pages. Each one mirrors a template of the real tool
// (app/templates/*.html) and uses the same class names, so the real
// stylesheet styles it. Forms carry data-action instead of posting anywhere.
(function (Demo) {
  "use strict";

  const Store = Demo.Store, Sim = Demo.Sim;

  function h(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  const time = (ms) => `<time datetime="${new Date(ms).toISOString()}">${h(new Date(ms).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }))}</time>`;

  // ---- badges and labels, as in _job_status.html ------------------------

  function statusBadge(status, kind) {
    const labels = kind === "upgrade"
      ? { queued: "Queued", running: "Running", passed: "Passed", warnings: "Warnings", failed: "Failed", error: "Error" }
      : { queued: "Queued", running: "Running", passed: "Ready", warnings: "Warnings", failed: "Not ready", error: "Error" };
    const kinds = { passed: "ok", warnings: "warn", failed: "error", error: "error", running: "info", queued: "info" };
    return `<span class="badge ${kinds[status] || "muted"}">${h(labels[status] || status)}</span>`;
  }
  function readinessBadge(verdict, jobId) {
    if (!verdict) return '<span class="muted">Not checked</span>';
    const labels = { ready: "Ready", warnings: "Warnings", not_ready: "Not ready" };
    const kinds = { ready: "ok", warnings: "warn", not_ready: "error" };
    const exists = jobId && Store.job(jobId);
    return exists ? `<a href="#/jobs/${jobId}" class="badge ${kinds[verdict]}">${labels[verdict]}</a>`
      : `<span class="badge ${kinds[verdict]}">${labels[verdict]}</span>`;
  }
  function outcomeBadge(outcome) {
    const labels = { pass: "Pass", fail: "Fail", warn: "Warning", error: "Error", skipped: "Skipped" };
    const kinds = { pass: "ok", fail: "error", warn: "warn", error: "error", skipped: "muted" };
    return `<span class="badge ${kinds[outcome]}">${labels[outcome]}</span>`;
  }
  function compareBadge(status) {
    const labels = { pass: "Pass", fail: "Fail", warn: "Warning", info: "Changed" };
    const kinds = { pass: "ok", fail: "error", warn: "warn", info: "info" };
    return `<span class="badge ${kinds[status]}">${labels[status]}</span>`;
  }
  function jobLabel(job) {
    if (job.kind === "readiness") return "Readiness check";
    return `${job.options.dry_run ? "Dry run" : "Upgrade"} to ${h(job.options.target_version)}`;
  }
  function connectionCell(device) {
    if (device.status === "ok") return `<span class="badge ok" title="${h(device.statusMessage)}">OK</span>`;
    if (device.status === "testing") return '<span class="muted">Testing…</span>';
    return '<span class="muted">Not checked</span>';
  }

  function versionPicker(device, required) {
    const groups = Store.versionChoices(device);
    const count = groups.reduce((n, g) => n + g.versions.length, 0);
    const status = device.softwareCheckedAt
      ? `${count ? count : "No"} newer version${count === 1 ? "" : "s"} than ${h(device.sw)} in the device's list (read ${time(device.softwareCheckedAt)}).`
      : `${count ? count : "No"} newer version${count === 1 ? "" : "s"} than ${h(device.sw)} in the device's list.`;
    return `<span class="version-picker" data-version-picker>
      <select name="target_version" ${required ? "required" : ""} aria-label="Target PAN-OS version">
        <option value="">${required ? "Choose a version" : "No target version"}</option>
        ${groups.map((g) => `<optgroup label="PAN-OS ${h(g.release)}">${g.versions.map((v) => (
          `<option value="${h(v.version)}">${h(v.label)}</option>`)).join("")}</optgroup>`).join("")}
      </select>
      <span class="hint small" data-version-status>${status}</span>
      <button type="button" class="link-button small" data-action="refresh-versions" data-device="${device.id}">Refresh list</button>
    </span>`;
  }

  // ---- the start page: only in the demo ---------------------------------

  // "Nov 20, 2026" from a YYYY-MM-DD day or a timestamp
  function day(value) {
    const date = typeof value === "number" ? new Date(value) : new Date(`${value}T12:00:00`);
    return date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  }

  // Where the software lists come from, and how fresh they are
  function releasesNote() {
    const r = Demo.RELEASES;
    if (!r) return "";
    return `The PAN-OS releases in the software lists are real: ${Demo.VERSIONS.length} current releases, `
      + `the newest from ${h(day(r.newest))} (list read ${h(day(r.generated))}).`;
  }

  function start() {
    const bases = Object.entries(Demo.BASES);
    if (!bases.length) {
      return `<div class="start"><h1>The demo can't start</h1>
        <p class="lede">Its list of PAN-OS releases (<code>versions.js</code>) didn't load. Reload the page, or put
          that file back next to <code>index.html</code>.</p></div>`;
    }
    const preselected = Math.min(1, bases.length - 1);
    const cards = bases.map(([key, base], i) => `
      <label class="scenario">
        <input type="radio" name="base" value="${h(key)}" ${i === preselected ? "checked" : ""}>
        <span class="scenario-body">
          <strong>PAN-OS ${h(key)}</strong>
          <span class="muted small">Devices on ${h(base.current)}, one still on ${h(base.lagging)}</span>
          <span class="small">${h(base.blurb)}</span>
        </span>
      </label>`).join("");
    return `
    <div class="start">
      <p class="eyebrow">Interactive demo</p>
      <h1>Upgrade a firewall, without a firewall</h1>
      <p class="lede">This is a working copy of the PAN-OS Upgrade Web interface with the devices taken out.
        Pick where a fictional estate starts, then run readiness checks, a dry run and an upgrade, and read the
        report it produces at the end.</p>
      <form class="card start-card" data-action="start-demo">
        <h2>Where does the estate start?</h2>
        <p class="hint">Three made-up clients are loaded on the release you pick: a Panorama with six firewalls,
          a single standalone firewall, and a standalone HA pair.</p>
        <div class="scenarios">${cards}</div>
        <button class="primary">Load the demo</button>
      </form>
      <ul class="start-notes muted small">
        <li>The clients, hostnames, serial numbers and addresses are all fictional.</li>
        <li>${releasesNote()}</li>
        <li>Nothing leaves this page. Your copy is kept in this browser only. It is wiped ${Store.VISIT_HOURS} hours after you start, or sooner with <strong>Reset demo</strong>.</li>
        <li>Time is compressed: a 12-minute upgrade plays in about a minute. The console and the report show the real-life times.</li>
      </ul>
    </div>`;
  }

  // ---- clients.html -----------------------------------------------------

  function clients() {
    const rows = Store.state.clients.map((c) => {
      const devices = Store.devicesOf(c.id);
      const checked = devices.filter((d) => d.status === "ok");
      return `<tr>
        <td><a href="#/clients/${c.id}">${h(c.name)}</a><div class="muted small">${h(c.notes)}</div></td>
        <td>${devices.filter((d) => d.type === "panorama").length}</td>
        <td>${devices.filter((d) => d.type === "firewall").length}</td>
        <td>${checked.length ? '<span class="badge ok">All checked OK</span>' : '<span class="muted">Not checked</span>'}</td>
      </tr>`;
    }).join("");
    return `
    <div class="page-head">
      <h1>Clients</h1>
    </div>
    <table>
      <thead><tr><th>Client</th><th>Panoramas</th><th>Firewalls</th><th>Last check</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  }

  // ---- client_detail.html -----------------------------------------------

  function clientDetail(client) {
    const devices = Store.devicesOf(client.id);
    const versions = new Map();
    for (const d of devices) for (const g of Store.versionChoices(d)) for (const v of g.versions) versions.set(v.version, v.label);
    const rows = devices.map((d) => {
      const panorama = d.panoramaId ? Store.device(d.panoramaId) : null;
      return `<tr data-device-id="${d.id}">
        <td><a href="#/devices/${d.id}">${h(d.name)}</a><div class="muted small">${h(d.serial)}</div></td>
        <td>${d.type === "panorama" ? "Panorama" : "Firewall"}</td>
        <td>${panorama ? `via ${h(panorama.name)}` : h(d.hostname)}</td>
        <td>${h(d.model)}</td>
        <td>${h(d.sw)}</td>
        <td>${h(d.ha)}</td>
        <td data-field="status">${connectionCell(d)}</td>
        <td>${readinessBadge(d.readiness, d.readinessJobId)}</td>
        <td class="row-actions"><div class="row-buttons">
          <button class="small" data-action="test-device" data-device="${d.id}">Test connection</button>
          <button class="small" data-action="readiness" data-device="${d.id}">Readiness check</button>
          ${d.type === "panorama" ? `<button class="small" data-action="import-firewalls" data-device="${d.id}" title="Add the firewalls this Panorama manages">Import firewalls</button>` : ""}
        </div></td>
      </tr>`;
    }).join("");
    return `
    <div class="page-head">
      <div>
        <h1>${h(client.name)}</h1>
        <p class="muted">${h(client.notes)}</p>
        <p class="muted">Default credentials: ${h(client.defaultUser)} (saved)</p>
      </div>
      <div class="buttons">
        <button class="button" data-action="test-all" data-client="${client.id}">Test all</button>
        <a class="button" href="#/jobs?client=${client.id}">Jobs</a>
      </div>
    </div>
    <form class="toolbar" data-action="client-readiness" data-client="${client.id}">
      <strong>Readiness checks</strong>
      <input name="target_version" placeholder="Target version (optional)" aria-label="Target PAN-OS version" list="client-versions" autocomplete="off">
      <button>Check all devices</button>
      <span class="hint">Read-only. Checks each Panorama and firewall and saves a snapshot of its state.</span>
    </form>
    <form class="toolbar" data-action="client-dry-run" data-client="${client.id}">
      <strong>Dry run</strong>
      <input name="target_version" required placeholder="Target version, e.g. ${h((Demo.VERSIONS.find((v) => v.type === "Preferred") || Demo.VERSIONS[0]).version)}" aria-label="Target PAN-OS version" list="client-versions" autocomplete="off">
      <button>Dry run all firewalls</button>
      <span class="hint">Readiness checks, image download and config backup on every firewall. No install or reboot. Upgrade each firewall from its page once its dry run passes.</span>
    </form>
    <datalist id="client-versions">${[...versions].map(([v, label]) => `<option value="${h(v)}" label="${h(label)}"></option>`).join("")}</datalist>
    <table class="devices">
      <thead><tr><th>Name</th><th>Type</th><th>Reached at</th><th>Model</th><th>PAN-OS</th><th>HA</th><th>Connection</th><th>Readiness</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  }

  // ---- device_detail.html -----------------------------------------------

  function jobRows(jobs, columns) {
    return jobs.map((j) => `<tr>
      <td><a href="#/jobs/${j.id}">${j.id}</a></td>
      ${columns.device ? `<td>${h(j.deviceName)}</td>` : ""}
      ${columns.client ? `<td>${h((Store.client(j.clientId) || {}).name)}</td>` : ""}
      <td>${jobLabel(j)}</td>
      <td>${statusBadge(j.status, j.kind)}</td>
      <td class="small">${h(j.summary)}</td>
      <td class="small">${time(j.createdAt)}</td>
      <td class="small">${h(j.startedBy)}</td>
    </tr>`).join("");
  }

  function deviceDetail(device) {
    const client = Store.client(device.clientId);
    const panorama = device.panoramaId ? Store.device(device.panoramaId) : null;
    const isPanorama = device.type === "panorama";
    const inHa = device.ha !== "disabled";
    const active = Store.activeJob(device.id);
    const unlocked = Store.unlockedVersions(device);
    const jobs = Store.jobsOf({ deviceId: device.id });
    const snapshots = Store.snapshotsOf(device.id);

    let note = "";
    if (device.planted.pendingChanges && device.readiness === "not_ready") {
      note = `<div class="demo-note">
        <strong>Planted for the demo.</strong> Someone left a change uncommitted on ${h(device.name)}, so the readiness
        check stops it with a blocker. On a real firewall an engineer would commit or revert it, then check again.
        <button class="small" data-action="fix-pending" data-device="${device.id}">Commit the change (simulated)</button>
      </div>`;
    }

    let upgradeCard;
    if (active) {
      upgradeCard = `<p class="hint">Job <a href="#/jobs/${active.id}">#${active.id}</a> is running on this device. Start the next one when it finishes.</p>`;
    } else {
      const upgradeForm = unlocked.length ? `
        <p class="hint">Installs the image and <strong>reboots ${h(device.name)}</strong>${inHa ? " and its HA peer, one at a time" : ""}.
          Afterwards the app checks the version, takes a new snapshot, and compares it with the one from before.
          Unlocked by a passed dry run of: ${h(unlocked.join(", "))}.</p>
        <form data-action="upgrade" data-device="${device.id}">
          <div class="row">
            <label>Version
              <select name="target_version">${unlocked.map((v) => `<option>${h(v)}</option>`).join("")}</select>
            </label>
            <label class="grow">Type <strong>${h(device.name)}</strong> to confirm
              <input name="confirm_name" required autocomplete="off">
            </label>
          </div>
          <button class="danger">Upgrade and reboot</button>
        </form>` : '<p class="hint">Unlocks once a dry run of the version passes (valid for 7 days).</p>';
      upgradeCard = `
        <p class="hint">Every run starts with the readiness checks and a snapshot, and stops if a blocker fails.
          A <strong>dry run</strong> then has pan-os-upgrade download the image${isPanorama ? "" : " and run its own checks"},
          and back up the configuration. It does not install or reboot.
          ${inHa ? "This device is in an HA pair, so its peer is included, passive member first." : ""}</p>
        <form data-action="dry-run" data-device="${device.id}">
          <div class="row"><label class="grow">Target PAN-OS version ${versionPicker(device, true)}</label></div>
          <button class="primary">Start dry run</button>
        </form>
        <h3>Upgrade</h3>
        ${upgradeForm}`;
    }

    return `
    <p><a href="#/clients/${client.id}">← ${h(client.name)}</a></p>
    <div class="page-head">
      <div>
        <h1>${h(device.name)}</h1>
        <p class="muted">${isPanorama ? "Panorama" : "Firewall"} · ${panorama ? `reached through ${h(panorama.name)}` : h(device.hostname)}</p>
      </div>
    </div>
    <dl class="facts">
      <div><dt>Model</dt><dd>${h(device.model)}</dd></div>
      <div><dt>PAN-OS</dt><dd>${h(device.sw)}</dd></div>
      <div><dt>Serial</dt><dd>${h(device.serial)}</dd></div>
      <div><dt>HA</dt><dd>${h(device.ha)}</dd></div>
      <div><dt>Connection</dt><dd>${device.status === "ok" ? "OK" : "Not tested"}</dd></div>
      <div><dt>Readiness</dt><dd>${readinessBadge(device.readiness, device.readinessJobId)}</dd></div>
    </dl>
    ${note}
    <form class="card run-form" data-action="readiness" data-device="${device.id}">
      <h2>Run readiness checks</h2>
      <p class="hint">${isPanorama
        ? "Checks pending changes, jobs, licenses, disk space, HA, NTP, resources, and that managed firewalls and log collectors are connected and in sync. Saves a snapshot of managed firewalls and licenses. Read-only: nothing on Panorama changes."
        : "Runs the Upgrade Assurance checks and saves a snapshot of interfaces, routes, ARP, sessions, tunnels and licenses. Read-only: nothing on the firewall changes."}</p>
      <div class="row">
        <label class="grow">Target PAN-OS version (optional${isPanorama ? ", checked against the versions of managed firewalls" : ", used to size the free disk space check"})
          ${versionPicker(device, false)}
        </label>
      </div>
      <button class="primary">Run readiness checks</button>
    </form>
    <div class="card run-form">
      <h2>Upgrade PAN-OS</h2>
      ${upgradeCard}
    </div>
    <h2>History</h2>
    ${jobs.length ? `<table>
      <thead><tr><th>#</th><th>Job</th><th>Status</th><th>Summary</th><th>Started</th><th>By</th></tr></thead>
      <tbody>${jobRows(jobs, {})}</tbody>
    </table>` : '<p class="empty">No checks run yet.</p>'}
    ${snapshots.length ? `<h2>Snapshots</h2>
    <table>
      <thead><tr><th>Taken</th><th>PAN-OS</th><th>Areas</th><th></th></tr></thead>
      <tbody>${snapshots.map((s) => `<tr>
        <td class="small">${time(s.takenAt)}</td>
        <td>${h(s.sw)}</td>
        <td class="small">${Object.keys(s.data).length} captured</td>
        <td>${Store.job(s.jobId) ? `<a href="#/jobs/${s.jobId}">View job</a>` : ""}</td>
      </tr>`).join("")}</tbody>
    </table>` : ""}`;
  }

  // ---- jobs.html --------------------------------------------------------

  function jobs(clientId) {
    const client = clientId ? Store.client(clientId) : null;
    const list = Store.jobsOf({ clientId: client ? client.id : null });
    return `
    ${client ? `<p><a href="#/clients/${client.id}">← ${h(client.name)}</a></p>` : ""}
    <div class="page-head"><h1>${client ? `${h(client.name)} jobs` : "Jobs"}</h1></div>
    ${list.length ? `<table>
      <thead><tr><th>#</th><th>Device</th>${client ? "" : "<th>Client</th>"}<th>Job</th><th>Status</th><th>Summary</th><th>Started</th><th>By</th></tr></thead>
      <tbody>${jobRows(list, { device: true, client: !client })}</tbody>
    </table>` : '<p class="empty">No jobs yet. Run a readiness check or a dry run from a client or device page.</p>'}`;
  }

  // ---- job.html ---------------------------------------------------------

  function checksTable(checks) {
    return `<table>
      <thead><tr><th>Check</th><th>Type</th><th>Result</th><th>Details</th></tr></thead>
      <tbody>${checks.map((c) => `<tr>
        <td>${h(c.label)}</td>
        <td class="muted">${c.severity === "blocker" ? "Blocker" : "Warning"}</td>
        <td>${outcomeBadge(c.outcome)}</td>
        <td class="small">${h(c.reason)}</td>
      </tr>`).join("")}</tbody>
    </table>`;
  }
  function countsRow(counts) {
    return `<div class="stats">
      <div><strong>${counts.pass}</strong><span>passed</span></div>
      <div><strong>${counts.fail}</strong><span>failed</span></div>
      <div><strong>${counts.warn}</strong><span>warnings</span></div>
      <div><strong>${counts.error}</strong><span>errors</span></div>
      <div><strong>${counts.skipped}</strong><span>skipped</span></div>
    </div>`;
  }
  function snapshotList(areas) {
    return `<ul class="snapshot-list">${Object.entries(areas || {}).map(([area, text]) => (
      `<li>${h(Sim.AREA_LABELS[area])}: ${h(text)}</li>`)).join("")}</ul>`;
  }
  function typedConfirm(name) {
    return `<div class="row"><label class="grow">Type <strong>${h(name)}</strong> to confirm
      <input name="confirm_name" required autocomplete="off"></label></div>`;
  }

  function jobResults(job) {
    const r = job.result;
    if (!r) return "";
    if (job.kind === "readiness") {
      return `${countsRow(r.counts)}${checksTable(r.checks)}
        <h2>State snapshot</h2>
        <p class="hint">Saved so it can be compared with the device's state after the upgrade.</p>
        ${snapshotList(r.snapshot_areas)}`;
    }
    let html = "";
    if (r.comparison) {
      html += `<h2>Before and after the upgrade:
          <span class="badge ${r.comparison.verdict === "fail" ? "error" : "ok"}">${r.comparison.verdict === "fail" ? "FAIL" : "PASS"}</span></h2>
        <p class="hint">Snapshots from before the install and after the reboot, compared area by area.
          Missing routes, peers, tunnels or interfaces that went down count as failures.</p>
        <table>
          <thead><tr><th>Area</th><th>Result</th><th>Summary</th><th>Details</th></tr></thead>
          <tbody>${r.comparison.areas.map((a) => `<tr>
            <td>${h(a.label)}</td>
            <td>${compareBadge(a.status)}</td>
            <td class="small">${h(a.summary)}</td>
            <td class="small">${[["missing", "Missing"], ["degraded", "No longer healthy"], ["changed", "Changed"], ["added", "New"]]
              .filter(([key]) => a[key] && a[key].length).map(([key, title]) => `<details><summary>${title} (${a[key].length})</summary>
                <ul class="snapshot-list">${a[key].map((item) => `<li>${h(item)}</li>`).join("")}</ul></details>`).join("")}</td>
          </tr>`).join("")}</tbody>
        </table>`;
    }
    if (r.upgrade) {
      html += `<h2>pan-os-upgrade</h2>
        <ul class="snapshot-list">${Object.entries(r.upgrade.devices || {}).map(([name, o]) => (
          `<li>${h(name)}: <span class="badge ${o.ok ? "ok" : "error"}">${o.ok ? "OK" : "Stopped"}</span> ${h(o.detail)}</li>`)).join("")}</ul>`;
    }
    if (r.files && r.files.length) {
      html += `<h2>Files from pan-os-upgrade</h2>
        <p class="hint">Its own readiness reports, snapshots, configuration backups and log. Configuration backups hold sensitive settings; keep them safe.
          <span class="demo-inline">In the demo these are names only: there are no files behind them.</span></p>
        <ul class="snapshot-list">${r.files.map((f) => `<li>${h(f)}</li>`).join("")}</ul>`;
    }
    if (r.readiness) {
      html += `<h2>Readiness checks before starting: ${readinessBadge(r.readiness.verdict, null)}</h2>
        ${countsRow(r.readiness.counts)}
        <details ${r.readiness.verdict === "not_ready" ? "open" : ""}><summary>All checks</summary>${checksTable(r.readiness.checks)}</details>
        ${r.snapshot_areas ? `<details><summary>Snapshot taken before the upgrade</summary>${snapshotList(r.snapshot_areas)}</details>` : ""}`;
    }
    return html;
  }

  function nextStepCards(job) {
    const device = Store.device(job.deviceId);
    if (!device || job.kind !== "upgrade" || Store.isActive(job)) return "";
    const version = job.options.target_version;
    const dryRun = Boolean(job.options.dry_run);
    const inHa = device.ha !== "disabled";
    if (dryRun && job.status === "passed") {
      if (Store.compareVersions(Store.parseVersion(version), Store.parseVersion(device.sw)) <= 0) return "";
      const [problems, warnings] = Store.checkUpgrade(device, version, false, false);
      if (problems.length) {
        return `<div class="card retry"><h3>Upgrade to ${h(version)}</h3>
          <p class="hint">Can't upgrade from here: ${h(problems.join(" "))}</p></div>`;
      }
      return `<div class="card retry"><h3>Upgrade to ${h(version)}</h3>
        <form data-action="upgrade" data-device="${device.id}">
          <input type="hidden" name="target_version" value="${h(version)}">
          <p class="hint">This dry run unlocked the upgrade. It runs the readiness checks again, installs ${h(version)} and
            <strong>reboots ${h(device.name)}</strong>${inHa ? " and its HA peer, one at a time" : ""}, then compares the device with its state from before.
            ${device.type === "panorama" ? "Its firewalls keep passing traffic, but can't be managed through it while it reboots." : ""}</p>
          ${warnings.map((w) => `<p class="hint">${h(w)}</p>`).join("")}
          ${typedConfirm(device.name)}
          <button class="danger">Upgrade and reboot</button>
        </form></div>`;
    }
    if (job.status !== "failed" && job.status !== "error") return "";
    const skip = Sim.canSkipInstall(job);
    const [problems] = Store.checkUpgrade(device, version, dryRun, skip);
    if (problems.length) {
      return `<div class="card retry"><h3>Try again</h3><p class="hint">Can't retry from here yet: ${h(problems.join(" "))}</p></div>`;
    }
    if (dryRun) {
      return `<div class="card retry"><h3>Try again</h3>
        <form data-action="dry-run" data-device="${device.id}">
          <input type="hidden" name="target_version" value="${h(version)}">
          <p class="hint">Runs the dry run of ${h(version)} on ${h(device.name)} again. Nothing is installed or rebooted.</p>
          <button class="primary">Retry dry run</button>
        </form></div>`;
    }
    const postOnly = skip && device.sw === version;
    const tunnels = job.result.comparison && job.result.comparison.areas.find((a) => a.area === "ip_sec_tunnels" && a.degraded.length);
    const note = postOnly && tunnels ? `<div class="demo-note"><strong>Planted for the demo.</strong> One tunnel was slow to
      come back after the reboot, which is what the comparison is there to catch. It has re-established since:
      run the post-upgrade checks again to confirm it.</div>` : "";
    return `${note}<div class="card retry"><h3>Try again</h3>
      <form data-action="upgrade" data-device="${device.id}" data-retry-of="${job.id}">
        <input type="hidden" name="target_version" value="${h(version)}">
        <p class="hint">${postOnly
          ? `${h(device.name)} already runs ${h(version)}, so this skips the install and reboot. It checks the device and compares it with the snapshot this job took before the upgrade.`
          : `Runs the upgrade to ${h(version)} again: readiness checks, install, and a <strong>reboot</strong>.`}</p>
        ${typedConfirm(device.name)}
        <button class="${postOnly ? "primary" : "danger"}">${postOnly ? "Run post-upgrade checks" : "Retry upgrade and reboot"}</button>
      </form></div>`;
  }

  function overallBar(view) {
    if (!view.overall) return "";
    const o = view.overall;
    return `<div class="overall ${o.state}" data-overall>
      <div class="overall-head"><span data-overall-text>${h(o.text)}</span><strong data-overall-percent>${o.percent}%</strong></div>
      <div class="overall-bar" role="progressbar" aria-label="Overall progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${o.percent}">
        <span data-overall-fill style="width: ${o.percent}%"></span></div>
      <div class="overall-stages small muted" aria-hidden="true">${view.stages.map((st) => (
        `<span style="width: ${st.width.toFixed(1)}%" title="${h(st.label)}">${h(st.width >= 12 ? st.label : st.short)}</span>`)).join("")}</div>
    </div>`;
  }

  function job(jobRecord) {
    const j = jobRecord;
    const client = Store.client(j.clientId);
    const device = Store.device(j.deviceId);
    const active = Store.isActive(j);
    const view = Sim.view(j);
    let log = j.log || "";
    if (active) {
      log = "";
      for (let i = 0; i < view.lineCount; i++) log += Sim.lineText(j, i);
    }
    const r = j.result || (j.script && j.script.outcome.result) || {};
    const versions = j.kind === "upgrade" && !active && r.from_version
      ? ` · from PAN-OS ${h(r.from_version)}${r.to_version ? ` to ${h(r.to_version)}` : ""}` : "";
    const target = j.kind === "readiness" && j.options.target_version ? ` · target version ${h(j.options.target_version)}` : "";
    return `
    <p>${client ? `<a href="#/clients/${client.id}">← ${h(client.name)}</a> · ` : ""}<a href="#/jobs${client ? `?client=${client.id}` : ""}">All jobs</a></p>
    <div class="page-head">
      <div>
        <h1>${jobLabel(j)}: ${device ? `<a href="#/devices/${device.id}">${h(j.deviceName)}</a>` : h(j.deviceName)}</h1>
        <p class="muted">Started ${time(j.createdAt)} by ${h(j.startedBy)}${target}${versions}</p>
      </div>
      <div class="buttons">
        <span data-job-status>${statusBadge(j.status, j.kind)}</span>
        ${active ? `<button class="button demo-control" data-action="skip-job" data-job="${j.id}" title="Demo only: jump to the end of this job">Skip to the end</button>` : `
        <a class="button primary" href="#/jobs/${j.id}/report">View report</a>
        <button class="button" data-action="download-json" data-job="${j.id}" title="Everything the job recorded, including the console log">JSON data</button>`}
      </div>
    </div>
    <p class="summary" data-job-summary>${h(j.summary)}</p>
    ${overallBar(view)}
    ${nextStepCards(j)}
    ${active ? "" : `<div id="results">${jobResults(j)}</div>`}
    <h2>Console</h2>
    <div class="console-wrap">
      <pre class="console" data-job-log data-job-id="${j.id}" data-lines="${active ? view.lineCount : 0}" tabindex="0">${h(log)}</pre>
      <div class="console-live" data-job-live hidden aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span data-live-text></span>
        <span class="live-bar" aria-hidden="true"><span data-live-fill></span></span>
        <span data-live-percent></span>
        <span class="live-elapsed" data-live-elapsed></span>
      </div>
    </div>`;
  }

  // Keeps an open job page in step with its running job, as the real page does by polling
  function updateJob(root, j) {
    const logEl = root.querySelector("[data-job-log]");
    if (!logEl || Number(logEl.dataset.jobId) !== j.id) return;
    const view = Sim.view(j);
    if (!view.active) return;
    let shown = Number(logEl.dataset.lines);
    if (view.lineCount > shown) {
      const atBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
      let text = "";
      for (; shown < view.lineCount; shown++) text += Sim.lineText(j, shown);
      logEl.append(document.createTextNode(text));
      logEl.dataset.lines = String(shown);
      if (atBottom) logEl.scrollTop = logEl.scrollHeight;
    }
    const live = root.querySelector("[data-job-live]");
    const state = view.live;
    live.hidden = !state;
    if (state) {
      const known = Number.isInteger(state.percent);
      const text = live.querySelector("[data-live-text]");
      const percent = live.querySelector("[data-live-percent]");
      const fill = live.querySelector("[data-live-fill]");
      if (state.stage === "reboot") {
        const mins = Math.max(1, Math.round(state.expected / 60));
        const check = state.attempt ? `, checked ${state.attempt} time${state.attempt === 1 ? "" : "s"}` : "";
        text.textContent = state.over_estimate
          ? `${state.label}: rebooting, taking longer than the ~${mins} min estimate${check}`
          : `${state.label}: rebooting, estimate ~${mins} min${check}`;
        percent.textContent = known ? `~${state.percent}%` : "";
      } else {
        text.textContent = `${state.label}: ${state.type} job ${state.job}`;
        percent.textContent = `${state.percent}%`;
      }
      fill.parentElement.classList.toggle("indeterminate", !known);
      fill.style.width = known ? `${state.percent}%` : "";
      live.querySelector("[data-live-elapsed]").textContent = Sim.mmss(state.elapsed);
    }
    const overall = root.querySelector("[data-overall]");
    if (overall && view.overall) {
      overall.querySelector("[data-overall-text]").textContent = view.overall.text;
      overall.querySelector("[data-overall-percent]").textContent = `${view.overall.percent}%`;
      overall.querySelector("[data-overall-fill]").style.width = `${view.overall.percent}%`;
      overall.querySelector("[role=progressbar]").setAttribute("aria-valuenow", view.overall.percent);
    }
  }

  // ---- about: only in the demo ------------------------------------------

  function about() {
    return `
    <div class="page-head"><h1>About this demo</h1></div>
    <div class="card about">
      <p>PAN-OS Upgrade Web is a self-hosted tool for upgrading Palo Alto Networks firewalls and Panorama across many
        clients. It wraps <a href="https://github.com/cdot65/pan-os-upgrade" target="_blank" rel="noopener">pan-os-upgrade</a> and
        <a href="https://pan.dev/panos/docs/panos-upgrade-assurance/" target="_blank" rel="noopener">PAN-OS Upgrade Assurance</a> in a web
        interface: readiness checks, a dry run, the install and reboot, a before-and-after comparison, and a report for the client.</p>
      <h3>What is real here</h3>
      <p>The pages, their wording and the order of every step are the tool's own. The rules are the real ones too: an
        upgrade stays locked until a dry run of that version passes, you type the device's name to confirm a reboot,
        an HA pair goes passive member first, and a firewall can't move to a newer feature release than its Panorama.</p>
      <h3>What is simulated</h3>
      <p>The devices. No request leaves this page: the checks, downloads, installs and reboots are scripted, and the
        console output is written to look like the real thing. Every client, hostname, serial number and address is made up.</p>
      <h3>The PAN-OS releases</h3>
      <p>${releasesNote()} The list comes from a public record of the software list a firewall
        shows${Demo.RELEASES && Demo.RELEASES.source ? ` (${h(Demo.RELEASES.source)})` : ""}. The server that hosts this page
        refreshes it, never your browser. It is a selection: each feature release's base image, its Preferred release and
        its latest maintenance releases. Image sizes and download times are made up.</p>
      <h3>Time</h3>
      <p>A real upgrade takes 10 to 30 minutes. Here it plays in about a minute, and the speed control at the top makes
        it faster still. Console timestamps, durations and the report show how long each step takes in real life.</p>
      <h3>Your copy</h3>
      <p>What you do is kept in this browser's local storage only${Store.memoryOnly ? " (this browser is blocking storage, so it lasts until you close the tab)" : ""}.
        Nobody else sees it. It is wiped ${Store.VISIT_HOURS} hours after you started${Store.expiresAt ? `, which for this visit is ${time(Store.expiresAt)}` : ""},
        and <strong>Reset demo</strong> at the top wipes it sooner.</p>
    </div>`;
  }

  function notFound() {
    return '<p class="empty">That page isn\'t in the demo. <a href="#/">Back to clients</a></p>';
  }

  Demo.Views = { h, time, start, clients, clientDetail, deviceDetail, jobs, job, updateJob, about, notFound, jobLabel, connectionCell };
})(window.Demo = window.Demo || {});
