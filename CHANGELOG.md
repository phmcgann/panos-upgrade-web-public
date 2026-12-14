# Changelog

All notable changes to PAN-OS Upgrade Web. Versions follow [Semantic Versioning](https://semver.org/):
**major** for changes you must act on when upgrading, **minor** for new features, **patch** for fixes.

## [1.2.0] - 2026-12-14

### Branding
- The tool, its PDF reports and the demo now carry the brand of **Graerose Consulting**, the author's consultancy, in place of the made-up Harborlight Consulting of the first releases: wine, graphite and rose, set in Sora. Nothing else about the demo changed: its clients and devices are still fictional.
- The report still says who prepared it, so set your own brand before handing one to a client. "Branding" in the [README](README.md) has the steps.
- `REPORT_BRAND=harborlight` no longer names a brand pack. If your `.env` has it, the app notes that in its log and uses the built-in brand; remove the line, or point it at your own pack.

### Documentation
- A 45-second walkthrough at the top of the [README](README.md): clients, a readiness check, a dry run, an upgrade and reboot, the comparison and the report.
- [docs/GUIDE.md](docs/GUIDE.md), an illustrated guide: every step with a picture, plus HA pairs, firewalls behind Panorama, a comparison that catches a problem, users, the activity log and backups.
- The README now opens with what the tool does and how to try the demo, and lists every guide.
- All the pictures and the video come from the demo, so they show no real device, and [docs/walkthrough/README.md](docs/walkthrough/README.md) explains how to make them again after a change.

### The tool
- Buttons and the device list's headings, models and versions no longer wrap onto two lines.

## [1.1.0] - 2026-11-22

### The demo
- A visitor's copy of the demo is now wiped 24 hours after their visit started, the next time they open the page or come back to its tab. The start page and **About this demo** say so, and **Reset demo** still wipes it sooner.
- The links on **About this demo** open in a new tab, so they work when the demo is shown inside a frame on another site.

## [1.0.0] - 2026-11-22

The first public release.

### The tool
- Clients, each with their own Panoramas, firewalls (standalone or HA pair) and credentials. Passwords are stored encrypted, or entered for one run only.
- Connection tests, and importing every firewall a Panorama manages.
- Readiness checks and snapshots before an upgrade, for firewalls (PAN-OS Upgrade Assurance) and for Panorama, with live output.
- Upgrades with pan-os-upgrade. A real upgrade needs a passed dry run of the same version first, and the device's name typed to confirm.
- A before-and-after comparison once the upgrade finishes, including Panorama plugin changes, and a PASS/FAIL report as a PDF.
- Individual logins with admin and engineer roles, an activity log, login lockout, HTTPS and encrypted daily backups. [docs/DEPLOY.md](docs/DEPLOY.md) covers choosing a host, backups, restoring and updating.

### The demo
- A copy of the interface that runs entirely in the browser with made-up clients and devices, in [`demo/`](demo/). It never contacts a device or a server, and each visitor's changes stay in their own browser.
- Its software lists show real PAN-OS releases, refreshed daily when it runs in its container.

### Branding
- Pages and PDF reports carry the fictional **Harborlight Consulting** brand. To use your own, see "Branding" in the [README](README.md).
