# Changelog

All notable changes to PAN-OS Upgrade Web. Versions follow [Semantic Versioning](https://semver.org/):
**major** for changes you must act on when upgrading, **minor** for new features, **patch** for fixes.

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
