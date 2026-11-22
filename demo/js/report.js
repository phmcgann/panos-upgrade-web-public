// The job report. The real tool makes a branded PDF (app/report_pdf.py); the
// demo lays the same report out as a page that prints to PDF from the browser.
// Its colours come from the --report-* tokens in theme.css and its names from
// brand.js, so it takes on a brand without changes here.
(function (Demo) {
  "use strict";

  const Store = Demo.Store, Sim = Demo.Sim, h = (v) => Demo.Views.h(v);

  const STAGE_NAMES = {
    checks: "Pre-upgrade checks", install: "Software install", reboot: "Reboot",
    post: "Post-upgrade checks", prepare: "Download and backup",
  };
  const PILLS = { pass: "Pass", fail: "Fail", warn: "Warning", error: "Error", skipped: "Skipped", info: "Changed" };
  const PILL_KIND = { pass: "good", fail: "bad", warn: "warn", error: "bad", skipped: "neutral", info: "neutral" };

  const date = (ms) => new Date(ms).toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" });
  const clock = (ms, zone) => new Date(ms).toLocaleTimeString("en-US", Object.assign(
    { hour: "numeric", minute: "2-digit" }, zone ? { timeZoneName: "short" } : {}));
  function duration(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
    return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
  }
  function readinessSentence(counts) {
    const parts = [`${counts.pass} passed`];
    for (const [key, word] of [["warn", "warning"], ["fail", "failed"], ["error", "error"], ["skipped", "skipped"]]) {
      const n = counts[key];
      if (n) parts.push(`${n} ${word}${(key === "warn" || key === "error") && n !== 1 ? "s" : ""}`);
    }
    return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
  }
  const pill = (kind, text) => `<span class="pill ${PILL_KIND[kind]}">${h(text || PILLS[kind])}</span>`;
  const mark = (kind) => `<span class="mark ${kind}" aria-hidden="true">${kind === "good" ? "✓" : kind === "warn" ? "!" : "✕"}</span>`;

  function verdict(job, device) {
    const r = job.result, status = job.status;
    const name = `<b>${h(job.deviceName)}</b>`;
    const target = job.options.target_version;
    const when = date(job.finishedAt);
    if (job.kind === "readiness") {
      const sentence = `${readinessSentence(r.counts)}.`;
      if (status === "passed") return ["good", "Ready to upgrade", `${name} passed every readiness check on ${when}. ${sentence}`];
      if (status === "warnings") return ["warn", "Ready, with warnings to review", `${name} has no blocking issues. ${sentence}`];
      return ["bad", "Not ready to upgrade", `${name} has issues to fix before an upgrade. ${sentence}`];
    }
    if (job.options.dry_run) {
      if (status === "passed") {
        return ["good", `Ready to upgrade to PAN-OS ${h(target)}`, `The dry run on ${when} found no blocking issues. `
          + `The PAN-OS ${h(target)} image is on ${name} and a configuration backup was taken. Nothing was installed or rebooted.`];
      }
      return ["bad", "Dry run did not pass", h(job.summary)];
    }
    const from = r.from_version, to = r.to_version || target;
    const areas = (r.comparison && r.comparison.areas) || [];
    const matched = areas.filter((a) => a.status === "pass").length;
    const reboot = r.final && r.final.stage_seconds.reboot;
    if ((status === "passed" || status === "warnings") && from !== to && !r.post_checks_only) {
      let sentence = `${name} was upgraded from PAN-OS ${h(from)} to ${h(to)} on ${when}.`;
      if (reboot) {
        sentence += r.ha_pair ? ` Both HA members were back in service ${duration(reboot + (r.final.stage_seconds.install || 0))} after the install began`
          : ` It was back in service after a ${duration(reboot)} reboot`;
        sentence += areas.length && matched === areas.length ? `, and all ${matched} before-and-after checks matched.` : ".";
      }
      if (status === "passed") return ["good", "Upgrade successful", sentence];
      return ["warn", "Upgrade complete, with items to review", `${sentence} ${h(job.summary)}`];
    }
    if (status === "passed" || status === "warnings") {
      return [status === "passed" ? "good" : "warn", "Post-upgrade checks complete", `${name} runs PAN-OS ${h(to)}. ${h(job.summary)}`];
    }
    let sentence = h(job.summary);
    if (r.final && r.final.stage) sentence += ` It stopped during ${h(r.final.stage.toLowerCase())}.`;
    if (device) sentence += ` At the time of this report ${name} runs PAN-OS ${h(device.sw)}.`;
    return ["bad", "Upgrade did not complete", sentence];
  }

  function tiles(job, device) {
    const r = job.result, target = job.options.target_version;
    const took = (job.finishedAt - job.createdAt) / 1000;
    const span = `${clock(job.createdAt)} to ${clock(job.finishedAt, true)}`;
    const items = [];
    if (job.kind === "readiness") {
      const c = r.counts;
      items.push(["PAN-OS", r.sw_version, "running now"]);
      if (target) items.push(["Target", target, "version checked against"]);
      items.push(["Checks", `${c.pass} passed`, readinessSentence(c)]);
      items.push(["Blocking issues", String(c.fail + c.error), c.fail || c.error ? "must be fixed first" : "none found"]);
      return items;
    }
    if (job.options.dry_run) {
      items.push(["PAN-OS", r.from_version, "running now"]);
      items.push(["Target", target, job.status === "passed" ? "image downloaded" : "not downloaded"]);
    } else {
      const upgraded = r.to_version && r.from_version !== r.to_version;
      items.push(["PAN-OS", r.to_version || r.from_version, upgraded ? `upgraded from ${r.from_version}` : "running now"]);
      items.push(["Total time", duration(took), span]);
    }
    if (r.readiness) {
      const c = r.readiness.counts, blocking = c.fail + c.error;
      const short = [`${c.pass} passed`];
      if (c.warn) short.push(Sim.plural(c.warn, "warning"));
      if (c.fail) short.push(Sim.plural(c.fail, "failure"));
      items.push(["Readiness", blocking ? Sim.plural(blocking, "blocker") : "No blockers", short.join(" · ")]);
    }
    if (r.comparison && !job.options.dry_run) {
      const areas = r.comparison.areas;
      items.push(["Before and after", `${areas.filter((a) => a.status === "pass").length} of ${areas.length}`, "areas matched"]);
    } else if (job.options.dry_run) {
      items.push(["Total time", duration(took), span]);
    }
    return items;
  }

  function timeline(job, device) {
    const r = job.result;
    if (job.kind !== "upgrade" || !r.final) return "";
    const seconds = r.final.stage_seconds, started = r.stage_started || {};
    const names = Object.keys(seconds);
    const total = names.reduce((sum, n) => sum + seconds[n], 0) || 1;
    const isPanorama = device && device.type === "panorama";
    const notes = {
      install: r.ha_pair ? `PAN-OS ${job.options.target_version} installed, passive member first` : `PAN-OS ${job.options.target_version} installed`,
      reboot: r.ha_pair ? "HA members restart one at a time; the pair keeps passing traffic"
        : `${isPanorama ? "Panorama" : "Firewall"} offline while it restarts`,
    };
    const label = (n) => (job.options.dry_run && n === "checks" ? "Readiness checks" : STAGE_NAMES[n]);
    return `<section>
      <h2 class="r-h2">Timeline</h2>
      <div class="r-bar">${names.map((n, i) => `<span class="stage-${i + 1}" style="flex: ${Math.max(seconds[n] / total, 0.03)}"></span>`).join("")}</div>
      <table class="r-timeline"><tbody>${names.map((n, i) => `<tr>
        <td><span class="dot stage-${i + 1}"></span>${h(label(n))}</td>
        <td class="r-muted">${h(job.status === "failed" && i === names.length - 1 && !r.comparison ? "Stopped here" : notes[n] || "")}</td>
        <td class="r-muted r-num">${started[n] ? clock(started[n]) : ""}</td>
        <td class="r-num">${duration(seconds[n])}</td>
      </tr>`).join("")}</tbody></table>
    </section>`;
  }

  function comparison(job, device) {
    const c = job.result.comparison;
    if (!c) return "";
    const what = device && device.type === "panorama" ? "Panorama's" : "The firewall's";
    return `<section>
      <div class="r-section-head"><h2 class="r-h2">Before and after the upgrade</h2>${pill(c.verdict === "fail" ? "fail" : "pass")}</div>
      <p class="r-body">${what} state was captured before the install and again after the reboot, then compared area by area.
        A missing route, peer or tunnel, or an interface that went down, counts as a failure.</p>
      <table class="r-table">
        <thead><tr><th>Area</th><th>Before and after</th><th>Result</th></tr></thead>
        <tbody>${c.areas.map((a) => {
          const details = [["missing", "Missing"], ["degraded", "No longer healthy"], ["changed", "Changed"], ["added", "New"]]
            .filter(([key]) => a[key] && a[key].length).map(([key, title]) => `<div class="r-detail">${title}: ${h(a[key].join(", "))}</div>`).join("");
          return `<tr><td>${h(a.label)}</td><td class="r-muted">${h(a.summary)}${details}</td><td>${pill(a.status)}</td></tr>`;
        }).join("")}</tbody>
      </table>
    </section>`;
  }

  function readiness(job) {
    const r = job.kind === "readiness" ? job.result : job.result.readiness;
    if (!r || !r.checks) return "";
    const c = r.counts, blocking = c.fail + c.error;
    const head = blocking ? pill("fail", Sim.plural(blocking, "blocker")) : c.warn ? pill("warn", Sim.plural(c.warn, "warning")) : pill("pass", "Passed");
    let lead = `${readinessSentence(c)}. `;
    if (job.kind === "readiness") lead += blocking ? `${Sim.plural(blocking, "blocking issue")} must be fixed before upgrading.` : "Nothing blocks an upgrade.";
    else lead += blocking ? `${Sim.plural(blocking, "blocking issue")} ${blocking === 1 ? "was" : "were"} found.` : "Nothing blocked the upgrade.";
    const passed = r.checks.filter((x) => x.outcome === "pass"), others = r.checks.filter((x) => x.outcome !== "pass");
    return `<section>
      <div class="r-section-head"><h2 class="r-h2">${job.kind === "readiness" ? "Readiness checks" : "Readiness checks before the upgrade"}</h2>${head}</div>
      <p class="r-body">${h(lead)}</p>
      <ul class="r-passed">${passed.map((x) => `<li>${mark("good")}${h(x.label)}</li>`).join("")}</ul>
      ${others.length ? `<table class="r-table">
        <thead><tr><th>Needs a look</th><th>Notes</th><th>Result</th></tr></thead>
        <tbody>${others.map((x) => `<tr><td>${h(x.label)}</td><td class="r-muted">${h(x.reason)}</td><td>${pill(x.outcome)}</td></tr>`).join("")}</tbody>
      </table>` : ""}
    </section>`;
  }

  function notes(job) {
    const brand = Demo.BRAND;
    const lines = [];
    if (job.kind === "upgrade" && job.result.files && job.result.files.some((f) => f.startsWith("assurance/configurations/"))) {
      lines.push(`A configuration backup was saved ${job.options.dry_run ? "during the dry run" : "before the upgrade"} and is kept by `
        + `${brand.company}, available if needed for any recovery or rollback. It holds sensitive settings, so it is not part of this report.`);
    }
    if (job.kind === "upgrade" && !job.options.dry_run) {
      lines.push("The comparison covers the areas listed above. Application-level testing, such as confirming traffic to key services, is outside its scope.");
    }
    lines.push("This is a demonstration report. The client, the device and every value in it are fictional.");
    return `<section><h2 class="r-h2">Notes</h2>${lines.map((line) => `<p class="r-small">${h(line)}</p>`).join("")}</section>`;
  }

  function logo() {
    const brand = Demo.BRAND;
    if (brand.logo) return `<span class="r-logo">${brand.logo}</span>`; // trusted markup from brand.js
    return `<span class="r-logo r-wordmark"><span class="r-glyph" aria-hidden="true"></span>${h(brand.company)}</span>`;
  }

  Demo.Report = function (job) {
    const brand = Demo.BRAND;
    const device = Store.device(job.deviceId);
    const client = Store.client(job.clientId);
    const panorama = device && device.panoramaId ? Store.device(device.panoramaId) : null;
    const generated = Store.now();
    const title = job.kind === "readiness" ? "Upgrade readiness check" : job.options.dry_run ? "PAN-OS upgrade dry run" : "PAN-OS upgrade report";
    const stamp = `Job ${job.id} · generated ${date(generated)}, ${clock(generated, true)}`;
    const [kind, headline, sentence] = verdict(job, device);
    const meta = [];
    if (device) {
      meta.push(h(device.model), `S/N ${h(device.serial)}`);
      if (panorama) meta.push(`Managed by Panorama ${h(panorama.name)}`);
      if (device.ha !== "disabled") meta.push(`HA ${h(device.ha)}`);
    }
    const second = comparison(job, device) + readiness(job) + notes(job);
    return `
    <div class="report-tools no-print">
      <a href="#/jobs/${job.id}">← Back to the job</a>
      <span class="muted small">The real tool downloads this as a PDF. Here, print it or save it as a PDF from your browser.</span>
      <button class="primary" data-action="print">Print or save as PDF</button>
    </div>
    <article class="report" aria-label="${h(title)}">
      <div class="r-page">
        <header class="r-cover-head">${logo()}<div class="r-muted r-right">${date(job.finishedAt)}<br>${h(brand.confidentiality)}</div></header>
        <div class="r-rule"></div>
        <p class="r-eyebrow">${h(title)}</p>
        <h1 class="r-title">${h(job.deviceName)}</h1>
        <p class="r-for">Prepared for ${h(client ? client.name : "")} by ${h(job.startedBy)}</p>
        <p class="r-meta">${meta.join(" · ")}</p>
        <div class="r-verdict">${mark(kind)}<div><p class="r-headline">${headline}</p><p class="r-lede">${sentence}</p></div></div>
        <div class="r-tiles">${tiles(job, device).map(([label, value, sub]) => (
          `<div class="r-tile"><span class="r-tile-label">${h(label)}</span><strong>${h(value)}</strong><span class="r-tile-sub">${h(sub)}</span></div>`)).join("")}</div>
        ${timeline(job, device)}
        <footer class="r-foot"><div><b>Prepared by ${h(brand.company)}</b><br>${h(brand.website)}</div><div>${h(stamp)}</div><div>Page 1 of 2</div></footer>
        <div class="r-band"></div>
      </div>
      <div class="r-page">
        <header class="r-run-head"><b>${h(brand.company)}</b><span>${h(title)} · ${h(job.deviceName)}</span></header>
        ${second}
        <footer class="r-foot"><div>${h(brand.website)}</div><div>${h(stamp)}</div><div>Page 2 of 2</div></footer>
      </div>
    </article>`;
  };
})(window.Demo = window.Demo || {});
