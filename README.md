# panos-upgrade-web

A self-hosted web UI and API for upgrading Palo Alto Networks firewalls and
Panorama, built on [pan-os-upgrade](https://github.com/cdot65/pan-os-upgrade)
and [PAN-OS Upgrade Assurance](https://pan.dev/panos/docs/panos-upgrade-assurance/).

It is designed for managing many clients: each client has its own Panoramas,
firewalls (standalone or HA) and credentials.

## Status

| Step | What it adds | State |
| --- | --- | --- |
| 1. Foundation | Clients, devices, encrypted credentials, connection tests, Panorama import | Done |
| 2. Readiness checks | Pre-checks and snapshots for firewalls (Upgrade Assurance) and Panorama, with live output and reports | Done |
| 3. Upgrades | pan-os-upgrade jobs (dry run first), post-upgrade checks, PASS/FAIL report | Done |
| 4. Hardening | HTTPS, encrypted backups, login lockout, deployment guide | Done |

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

The tool ships branded for **Harborlight Consulting**, a fictional firm made
up for this project (navy, gold and green, set in Manrope); any resemblance to
a real company is unintended. The brand is in three places:

- **The pages**: the colour and font tokens at the top of
  `app/static/style.css`, the Manrope files in `app/static/fonts` and the logo
  files in `app/static/brand`.
- **The PDF report**: `app/brand/harborlight/`, which holds `brand.json`
  (company name, colours, and the logo as vector paths) and the typeface's
  four weights in `fonts/`.
- **The demo**: `demo/theme.css`, `demo/brand.js`, `demo/fonts` and
  `demo/brand`.

To use your own brand, copy `app/brand/harborlight/` to
`app/brand/<yourbrand>/`, change its `brand.json` and fonts, and set
`REPORT_BRAND=<yourbrand>` in `.env`. Logo paths may use only the `M`, `L`,
`C` and `Z` commands. Then change the tokens and the logo files for the pages.

## Public demo

`demo/` holds a browser-only demo of the interface for showing the tool to
people: fictional clients and devices, scripted checks and upgrades, and
nothing that can reach a real device. Its software lists show real, current
PAN-OS releases, refreshed daily from a public list. It is a folder of static
files that reuses the app's stylesheet, and it can be hosted as plain files or
as its own small stack behind a Cloudflare Tunnel. It takes its colours, fonts
and names from `demo/theme.css` and `demo/brand.js`. See
[demo/README.md](demo/README.md).

Keep the demo and the real tool apart: the demo is the only one of the two
that belongs on the internet.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
APP_SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))") \
ADMIN_PASSWORD=dev-password \
uvicorn app.main:create_app --factory --reload
```
