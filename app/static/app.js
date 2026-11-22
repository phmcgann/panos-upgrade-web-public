// Confirm before destructive form submits
document.querySelectorAll("form[data-confirm]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (!confirm(form.dataset.confirm)) event.preventDefault();
  });
});

// Show firewall-only fields only for firewalls
const deviceForm = document.querySelector("[data-device-form]");
if (deviceForm) {
  const typeSelect = deviceForm.querySelector("[data-device-type]");
  const sync = () => {
    const isFirewall = typeSelect.value === "firewall";
    deviceForm.querySelectorAll("[data-firewall-only]").forEach((el) => {
      el.hidden = !isFirewall;
    });
  };
  typeSelect.addEventListener("change", sync);
  sync();
}

// Connection tests
function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

async function testDevice(button) {
  const id = button.dataset.testDevice;
  const row = document.querySelector(`tr[data-device-id="${id}"]`);
  const status = row.querySelector('[data-field="status"]');
  button.disabled = true;
  status.innerHTML = '<span class="muted">Testing…</span>';
  try {
    const response = await fetch(`/api/devices/${id}/test`, { method: "POST" });
    if (response.status === 401) {
      window.location = "/login";
      return;
    }
    const data = await response.json();
    for (const field of ["model", "sw_version", "ha_state"]) {
      row.querySelector(`[data-field="${field}"]`).textContent = data.device[field] ?? "";
    }
    status.innerHTML = data.ok
      ? `<span class="badge ok" title="${escapeHtml(data.message)}">OK</span>`
      : `<span class="badge error">Failed</span> <span class="small">${escapeHtml(data.message)}</span>`;
  } catch (err) {
    status.innerHTML = `<span class="badge error">Failed</span> <span class="small">${escapeHtml(String(err))}</span>`;
  } finally {
    button.disabled = false;
  }
}

document.querySelectorAll("[data-test-device]").forEach((button) => {
  button.addEventListener("click", () => testDevice(button));
});

const testAll = document.querySelector("[data-test-all]");
if (testAll) {
  testAll.addEventListener("click", async () => {
    testAll.disabled = true;
    const buttons = [...document.querySelectorAll("[data-test-device]")];
    // A few at a time, so a large client doesn't open dozens of sessions at once
    const queue = [...buttons];
    const workers = Array.from({ length: 4 }, async () => {
      while (queue.length) await testDevice(queue.shift());
    });
    await Promise.all(workers);
    testAll.disabled = false;
  });
}

// Show timestamps in the viewer's local time
document.querySelectorAll("time[datetime]").forEach((el) => {
  const value = el.getAttribute("datetime");
  if (!value) return;
  el.textContent = new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
});

// Live job console: poll for new log lines until the job finishes
const jobLog = document.querySelector("[data-job-log]");
if (jobLog && jobLog.dataset.active === "true") {
  const jobId = jobLog.dataset.jobId;
  let offset = jobLog.textContent.length;
  const statusEl = document.querySelector("[data-job-status]");
  const summaryEl = document.querySelector("[data-job-summary]");
  jobLog.scrollTop = jobLog.scrollHeight;

  // One live line under the log for a running device job (an install):
  // it updates in place rather than adding a log line each time
  const live = document.querySelector("[data-job-live]");
  const liveText = live.querySelector("[data-live-text]");
  const liveFill = live.querySelector("[data-live-fill]");
  const livePercent = live.querySelector("[data-live-percent]");
  const liveElapsed = live.querySelector("[data-live-elapsed]");
  let liveState = null;
  let liveSince = 0;
  const overall = document.querySelector("[data-overall]");

  const formatElapsed = (seconds) => {
    const s = Math.max(0, Math.floor(seconds));
    return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
  };

  const showProgress = (state) => {
    if (!state) {
      liveState = null;
      live.hidden = true;
      return;
    }
    liveSince = Date.now();
    liveState = state;
    live.hidden = false;
    const known = Number.isInteger(state.percent);
    if (state.stage === "reboot") {
      // The device says nothing while it reboots: the bar is time against an estimate
      const minutes = Math.max(1, Math.round((state.expected || 0) / 60));
      const check = state.attempt ? `, checked ${state.attempt} time${state.attempt === 1 ? "" : "s"}` : "";
      liveText.textContent = state.over_estimate
        ? `${state.label}: rebooting, taking longer than the ~${minutes} min estimate${check}`
        : `${state.label}: rebooting, estimate ~${minutes} min${check}`;
      livePercent.textContent = known ? `~${state.percent}%` : "";
    } else {
      liveText.textContent = `${state.label}: ${state.type} job ${state.job}`;
      livePercent.textContent = known ? `${state.percent}%` : (state.status || "");
    }
    liveFill.parentElement.classList.toggle("indeterminate", !known);
    liveFill.style.width = known ? `${state.percent}%` : "";
  };

  const showOverall = (data) => {
    if (!overall || !data) return;
    overall.className = `overall ${data.state}`;
    overall.querySelector("[data-overall-text]").textContent = data.text;
    overall.querySelector("[data-overall-percent]").textContent = `${data.percent}%`;
    overall.querySelector("[data-overall-fill]").style.width = `${data.percent}%`;
    overall.querySelector("[role=progressbar]").setAttribute("aria-valuenow", data.percent);
  };

  setInterval(() => {
    if (!liveState) return;
    liveElapsed.textContent = formatElapsed(liveState.elapsed + (Date.now() - liveSince) / 1000);
  }, 250);

  const poll = async () => {
    try {
      const response = await fetch(`/api/jobs/${jobId}?offset=${offset}`);
      if (response.status === 401) {
        window.location = "/login";
        return;
      }
      const data = await response.json();
      if (data.log) {
        const atBottom = jobLog.scrollTop + jobLog.clientHeight >= jobLog.scrollHeight - 20;
        jobLog.textContent += data.log;
        if (atBottom) jobLog.scrollTop = jobLog.scrollHeight;
      }
      offset = data.offset;
      summaryEl.textContent = data.summary;
      showProgress(data.progress);
      showOverall(data.overall);
      if (data.done) {
        // Reload once to render the results table
        window.location.reload();
        return;
      }
      statusEl.querySelector(".badge").textContent = data.status === "running" ? "Running" : "Queued";
    } catch (err) {
      // Network hiccup: keep polling
    }
    setTimeout(poll, 1000);
  };
  setTimeout(poll, 1000);
}

// Job lists refresh while anything is still running
const refreshing = document.querySelector('[data-refresh-while-active="true"]');
if (refreshing) setTimeout(() => window.location.reload(), 4000);

// Version dropdowns: filled from the device's software list, with a typed fallback
const versionPickers = [...document.querySelectorAll("[data-version-picker]")];

function pickOther(picker, other) {
  const select = picker.querySelector("[data-version-select]");
  const input = picker.querySelector("[data-version-other]");
  // Only one of the two is submitted as target_version
  input.hidden = !other;
  input.name = other ? "target_version" : "";
  input.required = other && select.required;
  select.name = other ? "" : "target_version";
  if (other) {
    select.value = "__other__";
    input.focus();
  }
}

function fillPicker(picker, groups) {
  const select = picker.querySelector("[data-version-select]");
  const chosen = select.value;
  const first = select.options[0];
  const other = select.querySelector('option[value="__other__"]');
  select.replaceChildren(first);
  for (const group of groups) {
    const optgroup = document.createElement("optgroup");
    optgroup.label = `PAN-OS ${group.release}`;
    for (const v of group.versions) optgroup.append(new Option(v.label, v.version));
    select.append(optgroup);
  }
  select.append(other);
  if ([...select.options].some((o) => o.value === chosen)) select.value = chosen;
}

async function refreshVersions(deviceId) {
  const pickers = versionPickers.filter((p) => p.dataset.deviceId === deviceId);
  const say = (text) => pickers.forEach((p) => { p.querySelector("[data-version-status]").textContent = text; });
  say("Reading the device's software list…");
  try {
    const response = await fetch(`/api/devices/${deviceId}/versions`, { method: "POST" });
    const data = await response.json();
    if (!data.ok) throw new Error(data.message || "No answer from the device");
    pickers.forEach((p) => fillPicker(p, data.groups));
    const count = data.groups.reduce((n, g) => n + g.versions.length, 0);
    say(count
      ? `${count} newer version${count === 1 ? "" : "s"}${data.offline ? ", from the images already on the device (it can't reach the update server)" : ""}.`
      : `No newer versions listed${data.offline ? " (the device can't reach the update server)" : ""}. Choose Other to type one.`);
  } catch (err) {
    say(`Couldn't read the software list: ${err.message}. Choose Other to type a version.`);
  }
}

for (const picker of versionPickers) {
  const select = picker.querySelector("[data-version-select]");
  select.addEventListener("change", () => pickOther(picker, select.value === "__other__"));
  picker.querySelector("[data-version-refresh]").addEventListener("click", () => refreshVersions(picker.dataset.deviceId));
}
// Read the list when it's missing or more than 12 hours old (once per device)
new Set(versionPickers.filter((p) => {
  const checked = Date.parse(p.dataset.checked);
  return !checked || Date.now() - checked > 12 * 3600 * 1000;
}).map((p) => p.dataset.deviceId)).forEach(refreshVersions);
