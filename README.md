# PAN-OS Upgrade Web

**Upgrade Palo Alto Networks firewalls and Panorama from one page, with checks
before and after.** A self-hosted web UI and API built on
[pan-os-upgrade](https://github.com/cdot65/pan-os-upgrade) and
[PAN-OS Upgrade Assurance](https://pan.dev/panos/docs/panos-upgrade-assurance/),
by [Graerose Consulting](https://graerose.net).

[![A 45-second walkthrough: clients, a readiness check, a dry run, an upgrade and reboot, the before-and-after comparison, and the report](docs/images/walkthrough.gif)](docs/images/walkthrough.mp4)

[Watch it as a video](docs/images/walkthrough.mp4) ·
[Illustrated guide](docs/GUIDE.md) ·
[Deployment guide](docs/DEPLOY.md) ·
[Try the demo](#try-it-without-a-firewall) ·
[Changelog](CHANGELOG.md)

It is designed for managing many clients: each client has its own Panoramas,
firewalls (standalone or HA pairs) and credentials, and each engineer has
their own login.

## What it does

- **Keeps every client's devices in one place.** Add a Panorama and import
  the firewalls it manages, or add standalone firewalls and HA pairs.
  Passwords are stored encrypted, or entered for one run only.
- **Checks a device is ready.** Read-only readiness checks (pending changes,
  licenses, disk space, HA, NTP, content version and more) and a snapshot of
  the device's state.
- **Makes you rehearse first.** A real upgrade unlocks only after a dry run of
  the same version has passed, and needs the device's name typed to confirm.
- **Runs the upgrade and shows it live.** pan-os-upgrade installs the image
  and reboots, an HA pair one member at a time. Its console and an overall
  progress bar update as it goes.
- **Compares before and after.** Interfaces, routes, BGP peers, IPsec
  tunnels, sessions and licenses are compared once the device is back. A
  missing route, peer or tunnel fails the job.
- **Hands you a report.** A branded PDF for the client, with the outcome, the
  timeline and every check.
- **Is built for a team.** Individual logins, admin and engineer roles, an
  activity log, login lockout, HTTPS and encrypted daily backups.

## A look at it

| | |
| --- | --- |
| [![A client's Panorama and firewalls, each with its readiness result](docs/images/client-devices.png)](docs/images/client-devices.png) | [![An upgrade in progress: the overall progress bar and the live console](docs/images/upgrade-install.png)](docs/images/upgrade-install.png) |
| **Every device of a client**, with its model, version, HA state and readiness. | **An upgrade in progress**, with pan-os-upgrade's own output live. |
| [![The before-and-after comparison of a finished upgrade](docs/images/upgrade-passed.png)](docs/images/upgrade-passed.png) | [![The first page of the report](docs/images/report.png)](docs/images/report.png) |
| **Before and after**, compared area by area. | **The report**, ready to hand to the client. |

The [illustrated guide](docs/GUIDE.md) walks through every step with a
picture of each. The pictures and the video come from the tool's own demo, so
every client, device, serial number and address in them is made up.

## Try it without a firewall

`demo/` holds a copy of the interface that runs entirely in your browser,
with made-up clients and devices and real, current PAN-OS release numbers.
It needs no install and can't reach a device:

```bash
git clone https://github.com/phmcgann/panos-upgrade-web-public.git
cd panos-upgrade-web-public/demo
python3 -m http.server 8090     # then open http://localhost:8090
```

Pick the release the made-up estate starts on, then take a firewall through a
readiness check, a dry run, an upgrade and its report. An upgrade that really
takes a quarter of an hour plays in about a minute.
[demo/README.md](demo/README.md) covers hosting it for other people to try.

## Requirements

- A host with Docker and Docker Compose, ideally a small Linux VM that stays on.
- The host's outbound traffic must leave from an IP address that your
  firewalls and Panoramas allow on their management interface (HTTPS, 443).

## Quick start

```bash
git clone https://github.com/phmcgann/panos-upgrade-web-public.git
cd panos-upgrade-web-public
mkdir -p data backups && sudo chown 1000:1000 data backups
cp .env.example .env
# Set APP_SECRET_KEY and ADMIN_PASSWORD in .env. To generate a key:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
docker compose up -d --build
```

On the Docker host, open `http://localhost:8080` and log in with
`ADMIN_USERNAME` and `ADMIN_PASSWORD`, which create the first admin
account. Set your name under your account (top right), then add everyone
else under **Users**. The interactive API documentation is
at `/api/docs`. Without HTTPS the app only listens on the host itself; to
use it from other machines, turn on HTTPS as described in
[docs/DEPLOY.md](docs/DEPLOY.md), which also covers choosing a host,
backups, restoring and updating.

The SQLite database is stored in `./data` on the host, and encrypted
backups of it are made daily in `./backups`. Keep a copy of your `.env`
somewhere safe and separate, such as a password manager: without
`APP_SECRET_KEY`, neither the saved passwords nor the backups can be
decrypted.

## Using it

Each step below is pictured in the [illustrated guide](docs/GUIDE.md).

1. **Add a client.** Optionally save default credentials, which every device
   of that client uses unless it has its own.
2. **Add devices.**
   - *Panorama*: enter its management address. Then use **Import firewalls**
     to add every firewall it manages. Imported firewalls are reached through
     Panorama by serial number, so their own management IPs don't need to be
     reachable.
   - *Standalone firewall or HA pair*: add each firewall with its management
     address. If an HA peer's management IP isn't reachable (for example,
     behind NAT), enter the address to use in **HA peer address**.
3. **Test connection** (or **Test all**) to confirm the app can log in. The
   test fills in the model, PAN-OS version, serial and HA state.

4. **Readiness check** a device (or **Check all devices** for a client). It
   is read-only: it runs the checks, saves a snapshot of the device's state,
   and shows the live output.

## Upgrading

Upgrades are done one device at a time from the device's page, and always
start with a dry run.

1. **Start dry run** with the target version, picked from the device's own
   software list: versions newer than the running one, with their release
   dates and the Base and Preferred labels. **Other version** lets you type
   one, such as an image uploaded by hand. The app runs the readiness
   checks and takes a snapshot, and stops if a blocker fails. pan-os-upgrade
   then downloads the image (and its base image, if needed), runs its own
   checks and backs up the configuration. Nothing is installed or rebooted.
   **Dry run all firewalls** on a client page does this for every firewall.
2. **Upgrade and reboot** unlocks once a dry run of that version has passed
   in the last 7 days. Type the device name to confirm. pan-os-upgrade
   installs the image and reboots; for an HA pair it upgrades the passive
   member first, then the active one.
3. After the reboot the app checks the new version, takes another snapshot
   and compares it with the one from before. The job shows **PASS** or
   **FAIL** per area: missing routes, BGP peers or IPsec tunnels, and
   interfaces that went down, are failures.

pan-os-upgrade's own console output appears live in the job's console.
A live line at the bottom of the console shows an install's percentage, or
how far a reboot has got against its expected time; a progress line is
logged every 5 minutes. The app waits up to 30 minutes for an install and
60 minutes for a reboot.

An overall progress bar at the top of the job page covers the whole upgrade:
pre-checks, install, reboot and post-checks. Each stage's share is sized by
how long it is expected to take, so the bar moves at a steady pace. Expected
times start from typical values for the model and are then learned from the
last few upgrades of that model. Its reports, snapshots and configuration backups can be downloaded from the
job page. They are kept in `./data/runs`.

A passed dry run's job page offers the upgrade straight away, with the same
typed confirmation as the device page.

If an upgrade or dry run fails, its job page offers **Try again** with the
same version. A real upgrade still needs the device name typed in. If the
device already runs the target version (the install and reboot went through
and something failed afterwards), the retry skips them and only runs the
post-upgrade checks against the original job's "before" snapshot.

Every finished job has a **Download PDF report** button: a branded report
to hand to the client. It covers the outcome, the timeline, the
before-and-after comparison and the readiness checks. It leaves out the
configuration backups, license details and the console log, which stay in
the **JSON data** download. Set `REPORT_TIMEZONE` in `.env` (for example
`America/New_York`) so its dates and times are local rather than UTC.

Some rules the app enforces:

- Only one job runs on a device at a time.
- A firewall can't be upgraded to a newer feature release (for example 11.2)
  than the Panorama that manages it. Upgrade Panorama first.
- Downgrades aren't supported.
- If a device can't reach the update server, upload the image to the device
  by hand first. The app then uses the images already on the device. An
  active support license is still required: both the readiness checks and
  pan-os-upgrade stop when support has expired.

Restarting the app stops any running upgrade. Don't restart it while an
install or reboot is in progress.

## Users

Each person has their own login. **Engineers** can do everything with
clients, devices, checks, upgrades and backups. **Admins** can also add
users, reset passwords, deactivate accounts and read the **Activity** log:
logins (and failed ones), user changes, client and device changes
(including credential changes), jobs started, and backups made or
downloaded.

- A new account, or one an admin reset, has a temporary password: its
  owner chooses their own at first login (at least 12 characters).
- Changing a password, or deactivating an account, ends that account's
  other sessions.
- Each job shows who started it. The PDF report reads "Prepared for
  *client* by *name*" when that person has set their full name.
- Accounts are deactivated rather than deleted, so the history stays
  readable.
- Locked out of every admin account? On the host:
  `docker compose exec app python -m app.users reset-password <username>`.

## Credentials

Device passwords are encrypted at rest with a key derived from
`APP_SECRET_KEY`. The app logs in with username and password and lets
pan-os-python obtain an API key for each session. Use a dedicated admin
account on each device where you can, so its activity is easy to audit.

Device TLS certificates are not verified, as most firewalls use self-signed
certificates.

After 5 failed logins from one address, that address has to wait 15
minutes (`LOGIN_MAX_FAILURES`, `LOGIN_LOCKOUT_MINUTES`).

## Branding

The tool carries the brand of **[Graerose Consulting](https://graerose.net)**,
its author's consultancy: wine, graphite and rose on a warm neutral, set in
Sora. The brand is in three places:

- **The pages**: the colour and font tokens at the top of
  `app/static/style.css`, the Sora files in `app/static/fonts` and the logo
  files in `app/static/brand`.
- **The PDF report**: `app/brand/graerose/`, which holds `brand.json`
  (company name, colours, and the logo as vector paths) and the typeface's
  four weights in `fonts/`.
- **The demo**: `demo/theme.css`, `demo/brand.js`, `demo/fonts` and
  `demo/brand`.

**Use your own brand before you hand a report to a client.** Out of the box
the report says "Prepared by Graerose Consulting", which is only true of
reports Graerose prepared. Copy `app/brand/graerose/` to
`app/brand/<yourbrand>/`, change its `brand.json` and fonts, and set
`REPORT_BRAND=<yourbrand>` in `.env`. Logo paths may use only the `M`, `L`,
`C` and `Z` commands. To brand the pages too, give the pack a `web/` folder
with `lockup.svg`, `lockup-on-dark.svg`, `icon.svg` and a `theme.css` that
overrides the tokens in `app/static/style.css` (plus any fonts it loads); the
pages then use those instead of `app/static/brand`. If `REPORT_BRAND` names a
pack that isn't there, the app says so in its log and uses the built-in one.

The code is under the [Apache License 2.0](LICENSE). As that licence says
(section 6), it doesn't cover the author's name and logo: Graerose Consulting
is a real business, so please put your own brand on your own work.

## Public demo

The demo in `demo/` (see [Try it without a firewall](#try-it-without-a-firewall))
is a folder of static files that reuses the app's stylesheet: fictional
clients and devices, scripted checks and upgrades, and nothing that can reach
a real device. Its software lists show real, current PAN-OS releases,
refreshed daily from a public list. It can be hosted as plain files or as its
own small stack behind a Cloudflare Tunnel, and it takes its colours, fonts
and names from `demo/theme.css` and `demo/brand.js`. See
[demo/README.md](demo/README.md).

Keep the demo and the real tool apart: the demo is the only one of the two
that belongs on the internet.

## Documentation

| | |
| --- | --- |
| [docs/GUIDE.md](docs/GUIDE.md) | The illustrated guide: every step, with a picture of each. |
| [docs/DEPLOY.md](docs/DEPLOY.md) | A permanent host, HTTPS, backups, restoring and updating. |
| [demo/README.md](demo/README.md) | The browser-only demo, and hosting it yourself. |
| [docs/walkthrough/README.md](docs/walkthrough/README.md) | How the screenshots and the video are made, so they can be redone after a change. |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version. |
| `/api/docs` in the running app | The interactive API reference. |

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
APP_SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))") \
ADMIN_PASSWORD=dev-password \
uvicorn app.main:create_app --factory --reload
```

To retake the screenshots or render the video again after changing the
interface, see [docs/walkthrough/README.md](docs/walkthrough/README.md).
