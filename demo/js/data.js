// The demo's world: fictional clients and devices, on real PAN-OS releases.
// Nothing here describes a real organisation, device, serial number or address.
// Hostnames use the reserved .example domain and the documentation IP ranges.
(function (Demo) {
  "use strict";

  // ---- PAN-OS releases ----------------------------------------------------
  // The software lists are real releases. They arrive as "feeds": versions.js
  // (shipped with the demo) and live/versions.js (rewritten by the refresher
  // when the demo runs as a container). Both are plain script files written by
  // tools/refresh_versions.py, so the page never has to make a request.
  const VERSION = /^(\d{1,2})\.(\d{1,2})\.(\d{1,3})(?:-h(\d{1,3}))?$/;
  const DAY = /^\d{4}-\d{2}-\d{2}$/;
  const parse = (version) => {
    const m = VERSION.exec(String(version || ""));
    return m ? [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4] || 0)] : null;
  };
  const order = (a, b) => {
    const x = parse(a), y = parse(b);
    for (let i = 0; i < 4; i++) if (x[i] !== y[i]) return x[i] - y[i];
    return 0;
  };
  const featureOf = (version) => parse(version).slice(0, 2).join(".");

  // A feed is only data, but it comes from outside the page: keep what is
  // plainly a release, and ignore a feed that doesn't hold a usable list.
  function checkFeed(feed) {
    if (!feed || !Array.isArray(feed.versions) || !Array.isArray(feed.starts)) return null;
    const seen = new Set();
    const versions = feed.versions.filter((v) => v && parse(v.version) && DAY.test(v.released)
      && !seen.has(v.version) && seen.add(v.version))
      .map((v) => ({ version: v.version, released: v.released, type: ["Preferred", "Base"].includes(v.type) ? v.type : "" }))
      .sort((a, b) => order(b.version, a.version));
    const starts = feed.starts.filter((s) => s && seen.has(s.current) && seen.has(s.lagging)
      && featureOf(s.current) === s.release && order(s.lagging, s.current) <= 0)
      .sort((a, b) => order(a.current, b.current));
    const generated = Date.parse(feed.generated);
    if (versions.length < 4 || !starts.length || Number.isNaN(generated)) return null;
    return {
      versions, starts, generated,
      newest: DAY.test(feed.newest) ? feed.newest : versions.map((v) => v.released).sort().pop(),
      source: typeof feed.source === "string" ? feed.source.slice(0, 80) : "",
    };
  }

  // The newest usable feed wins
  const feed = (Demo.RELEASE_FEEDS || []).map(checkFeed).filter(Boolean)
    .sort((a, b) => b.generated - a.generated)[0] || null;

  // Image sizes aren't published, so the demo makes up believable ones
  Demo.imageSizeMb = function (version) {
    const [major, minor, maintenance, hotfix] = parse(version) || [11, 1, 0, 0];
    return 420 + major * 28 + minor * 36 + maintenance * 3 + hotfix;
  };

  // The software list every demo device "sees", newest first
  Demo.VERSIONS = feed ? feed.versions : [];
  Demo.RELEASES = feed ? { generated: feed.generated, newest: feed.newest, source: feed.source } : null;

  // The base image of a feature release: the one marked Base, or else its
  // lowest release without a hotfix (12.1 starts at 12.1.2, not 12.1.0)
  Demo.baseImage = function (release) {
    const inRelease = Demo.VERSIONS.filter((v) => featureOf(v.version) === release);
    return inRelease.find((v) => v.type === "Base")
      || inRelease.filter((v) => parse(v.version)[3] === 0).pop() || null;
  };

  // What the visitor picks on the start page: the release the estate runs today
  Demo.BASES = {};
  if (feed) {
    const top = featureOf(Demo.VERSIONS[0].version);
    feed.starts.forEach((start, i, all) => {
      const next = all[i + 1] ? all[i + 1].release : top;
      let blurb = `Maintenance upgrades within ${start.release}, or a feature-release jump to ${next} or later.`;
      if (all.length > 1 && i === 0) {
        blurb = `An older estate. Plenty of room to move: maintenance releases, or a jump to ${next} or later.`;
      } else if (all.length > 1 && i === all.length - 1) {
        blurb = `A recent estate. A short hop to the newest ${start.release} release, or on to ${top}.`;
      } else if (all.length > 2) {
        blurb = `A common starting point. Maintenance upgrades within ${start.release}, or a feature-release jump.`;
      }
      Demo.BASES[start.release] = { current: start.current, lagging: start.lagging, blurb };
    });
  }
  Demo.LATEST_CONTENT = "9043-9725";
  const STALE_CONTENT = "9041-9712";

  // Rough reboot estimates by model, as the real tool starts with before it has
  // timed a model itself, and how long this demo's devices "really" take.
  Demo.MODELS = {
    "PA-440": { rebootEstimate: 360, reboot: 286, install: 276 },
    "PA-450": { rebootEstimate: 360, reboot: 301, install: 284 },
    "PA-460": { rebootEstimate: 360, reboot: 312, install: 291 },
    "PA-3410": { rebootEstimate: 720, reboot: 548, install: 342 },
    "PA-5410": { rebootEstimate: 1200, reboot: 846, install: 398 },
    "M-200": { rebootEstimate: 720, reboot: 490, install: 431 },
  };

  Demo.buildInventory = function (baseKey) {
    const base = Demo.BASES[baseKey];
    const cur = base.current;
    const old = base.lagging;

    const clients = [
      { id: 1, name: "Bramblewick Logistics", notes: "Panorama-managed: an HQ pair and four branch sites.", defaultUser: "svc-upgrade" },
      { id: 2, name: "Quillfeather Dental Group", notes: "One standalone firewall, reached directly.", defaultUser: "svc-upgrade" },
      { id: 3, name: "Larkmoor Schools", notes: "A standalone HA pair at the district office.", defaultUser: "upgrade-api" },
    ];

    const fw = (id, clientId, name, model, serial, sw, extra) => Object.assign({
      id, clientId, name, type: "firewall", model, serial, sw,
      mode: "direct", panoramaId: null, hostname: "", mgmtIp: "",
      ha: "disabled", haPeerId: null,
      status: "ok", statusMessage: `${model} running PAN-OS ${sw}`,
      readiness: null, readinessJobId: null,
      softwareCheckedAt: null, downloaded: [], planted: {},
      profile: {},
    }, extra);

    const devices = [
      {
        id: 1, clientId: 1, name: "brw-hq-pma-001", type: "panorama", model: "M-200", serial: "099917000041",
        sw: cur, mode: "direct", panoramaId: null, hostname: "panorama.bramblewick.example", mgmtIp: "198.51.100.10",
        ha: "disabled", haPeerId: null, status: "ok", statusMessage: `M-200 running PAN-OS ${cur}`,
        readiness: null, readinessJobId: null, softwareCheckedAt: null, downloaded: [], planted: {},
        profile: { licenses: 4, plugins: { vm_series: "5.1.2", cloudconnector: "2.1.0", dlp: "5.0.3" } },
      },
      fw(2, 1, "brw-hq-pan-001", "PA-5410", "099954100117", cur, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.40.0.11", ha: "active", haPeerId: 3,
        profile: { nics: 22, routes: 418, fib: 431, arp: 264, bgp: 4, tunnels: 9, sessions: 48211, licenses: 9, mtu: 22, content: Demo.LATEST_CONTENT },
      }),
      fw(3, 1, "brw-hq-pan-002", "PA-5410", "099954100118", cur, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.40.0.12", ha: "passive", haPeerId: 2,
        profile: { nics: 22, routes: 418, fib: 431, arp: 12, bgp: 4, tunnels: 9, sessions: 0, licenses: 9, mtu: 22, content: Demo.LATEST_CONTENT },
      }),
      fw(4, 1, "brw-atl-pan-001", "PA-440", "099904400231", cur, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.41.0.1",
        profile: { nics: 9, routes: 37, fib: 41, arp: 58, bgp: 0, tunnels: 2, sessions: 1842, licenses: 8, mtu: 9, content: Demo.LATEST_CONTENT },
      }),
      fw(5, 1, "brw-dal-pan-001", "PA-460", "099904600102", cur, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.42.0.1",
        // One tunnel is slow to come back after the reboot: the first comparison fails, a retry passes
        planted: { slowTunnel: "dal-to-hq-backup" },
        profile: { nics: 10, routes: 44, fib: 49, arp: 73, bgp: 2, tunnels: 3, sessions: 2417, licenses: 8, mtu: 10, content: Demo.LATEST_CONTENT },
      }),
      fw(6, 1, "brw-den-pan-001", "PA-440", "099904400232", old, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.43.0.1",
        planted: { staleContent: true, arpChurn: 2 },
        profile: { nics: 9, routes: 35, fib: 39, arp: 46, bgp: 0, tunnels: 2, sessions: 1196, licenses: 8, mtu: 9, content: STALE_CONTENT },
      }),
      fw(7, 1, "brw-sea-pan-001", "PA-450", "099904500077", cur, {
        mode: "via_panorama", panoramaId: 1, mgmtIp: "10.44.0.1",
        // Someone left a change uncommitted: the readiness check blocks until it is dealt with
        planted: { pendingChanges: true },
        profile: { nics: 10, routes: 39, fib: 43, arp: 61, bgp: 0, tunnels: 2, sessions: 1533, licenses: 8, mtu: 10, content: Demo.LATEST_CONTENT },
      }),
      fw(8, 2, "qfd-main-pan-001", "PA-440", "099904400419", cur, {
        hostname: "fw.quillfeather.example", mgmtIp: "203.0.113.24",
        profile: { nics: 7, routes: 12, fib: 14, arp: 34, bgp: 0, tunnels: 1, sessions: 612, licenses: 8, mtu: 7, content: Demo.LATEST_CONTENT, advancedRouting: true },
      }),
      fw(9, 3, "lms-do-pan-001", "PA-3410", "099934100052", cur, {
        hostname: "fw1.larkmoor.example", mgmtIp: "192.0.2.21", ha: "active", haPeerId: 10,
        planted: { staleContent: true },
        profile: { nics: 16, routes: 96, fib: 104, arp: 1312, bgp: 2, tunnels: 4, sessions: 21877, licenses: 9, mtu: 16, content: STALE_CONTENT },
      }),
      fw(10, 3, "lms-do-pan-002", "PA-3410", "099934100053", cur, {
        hostname: "fw2.larkmoor.example", mgmtIp: "192.0.2.22", ha: "passive", haPeerId: 9,
        planted: { staleContent: true },
        profile: { nics: 16, routes: 96, fib: 104, arp: 9, bgp: 2, tunnels: 4, sessions: 0, licenses: 9, mtu: 16, content: STALE_CONTENT },
      }),
    ];
    return { clients, devices };
  };
})(window.Demo = window.Demo || {});
