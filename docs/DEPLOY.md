# Deploying panos-upgrade-web

This guide sets the app up for regular use: a permanent host, HTTPS,
backups, and updates. The README's quick start is enough for trying it out.

## 1. Choose a host

The app should run somewhere that stays on and that your devices trust.

- **Recommended: a small Linux VM** (for example Ubuntu 24.04 LTS with
  2 vCPUs, 4 GB RAM and 20 GB of disk) on a network whose outbound traffic
  leaves from an IP address that your firewalls and Panoramas allow on
  their management interface.
- **A Windows PC with Docker Desktop** works for one person, with limits:
  - Upgrades stop if the PC sleeps, restarts or loses its network
    connection in the middle of a job, so turn off sleep while upgrades run.
  - Don't keep the app's folder in OneDrive, Dropbox or another synced
    folder. The `data` and `backups` folders hold client configuration
    backups, and syncing a live SQLite database can corrupt it. Use a
    plain local folder such as `C:\panos-upgrade-web`.

Restarting the app stops any running upgrade. Pick a host that isn't
rebooted on its own schedule, or check the app is idle before it is.

## 2. Network

| Direction | What | Why |
| --- | --- | --- |
| Outbound | HTTPS (443) to every firewall and Panorama you manage | The app logs in to them. Firewalls managed by Panorama are reached through Panorama, so only Panorama's address is needed for those. |
| Inbound | HTTPS (443, or `HTTPS_PORT`) from the networks where people use the app | The web UI. |

The devices download PAN-OS images from Palo Alto Networks themselves, so
the host doesn't need to reach the update servers. Never publish the app
to the internet: it holds credentials for every device you manage.

## 3. Install

Linux (as a user in the `docker` group):

```bash
git clone https://github.com/phmcgann/panos-upgrade-web-public.git
cd panos-upgrade-web-public
mkdir -p data backups certs
sudo chown 1000:1000 data backups   # the app runs as user 1000 in its container
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # APP_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(18))"   # ADMIN_PASSWORD
nano .env
```

Windows (PowerShell, with Docker Desktop running):

```powershell
cd C:\
git clone https://github.com/phmcgann/panos-upgrade-web-public.git panos-upgrade-web
cd C:\panos-upgrade-web
mkdir data, backups, certs
Copy-Item .env.example .env
docker run --rm python:3.11-slim python -c "import secrets; print(secrets.token_urlsafe(48))"
notepad .env
```

In `.env`, set at least `APP_SECRET_KEY`, `ADMIN_USERNAME`,
`ADMIN_PASSWORD` and `REPORT_TIMEZONE`.

**Save a copy of `.env` in your password manager now.** `APP_SECRET_KEY`
encrypts the saved device passwords and the backups. Without it, neither
can be recovered, and it is deliberately not part of any backup.
`APP_SECRET_KEY` can't be changed later without entering every saved
device and client password again.

## 4. HTTPS

Without HTTPS, the web UI only listens on the host itself
(`http://localhost:8080`), so passwords never cross the network in clear
text. To use it from other machines, turn on the HTTPS proxy, a
[Caddy](https://caddyserver.com) container in front of the app.

1. Pick the name people will type, such as `upgrades.example.lan`, and
   add a DNS record pointing to the host. You can also list the host's IP
   address, separated by a comma.
2. Choose a certificate:
   - **Private CA (simplest).** Leave `TLS_CERT=internal`. Caddy creates its
     own certificate authority and certificate. Browsers warn until you
     trust Caddy's root certificate, which you can copy out with:

     ```bash
     docker compose cp https:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
     ```

     Import it into "Trusted Root Certification Authorities" on each PC
     (or push it with Group Policy). It's valid for 10 years.
   - **Your own certificate**, for example from your company's CA. Put the
     certificate (with its intermediate certificates) and its key in
     `./certs` as PEM files and set
     `TLS_CERT=/certs/upgrades.pem /certs/upgrades-key.pem`.
3. In `.env`, set:

   ```
   TLS_HOSTNAME=upgrades.example.lan, 192.0.2.10
   SECURE_COOKIES=true
   COMPOSE_PROFILES=https
   ```

   `COMPOSE_PROFILES=https` makes every `docker compose` command include
   the proxy, so you don't have to add `--profile https` each time.
4. Start it: `docker compose up -d --build`, then open
   `https://upgrades.example.lan`.

If something else on the host already uses port 443, set `HTTPS_PORT`
(for example `8443`) and open `https://<name>:8443`. Allow that port in
the host's firewall only from the networks that need it.

## 5. Backups

The app backs itself up every `BACKUP_INTERVAL_HOURS` hours (24 by
default) and keeps the newest `BACKUP_KEEP` (14). A backup holds the
database (clients, devices, encrypted passwords, job history) and every
job's reports and configuration backups, encrypted with `APP_SECRET_KEY`.
The **Backups** page lists them, makes one on demand, and downloads them.

Backups are written to `./backups` on the host, or to `BACKUP_PATH`. Get
them off the host, since a backup on the same disk doesn't survive that
disk:

- Point `BACKUP_PATH` at a network share mounted on the host, or
- copy the folder elsewhere on a schedule, for example with `rsync` (Linux)
  or `robocopy C:\panos-upgrade-web\backups \\nas\backups\panos-upgrade-web /MIR`
  in a Windows scheduled task.

To make a backup from the command line:

```bash
docker compose exec app python -m app.backup create
```

### Restore

On the same host, or a new one set up as in step 3 with the same `.env`:

```bash
docker compose stop app
docker compose run --rm app python -m app.backup list
docker compose run --rm app python -m app.backup restore panos-upgrade-web-20261030-020000.backup
docker compose up -d
```

The restore moves the current database and runs folder aside to
`data/pre-restore-<time>` rather than deleting them. Delete that folder
once you're happy with the restore. Try a restore once on a spare machine,
so you know it works before you need it.

## 6. Updating

Updating restarts the app, which stops any running job. First check that
nothing is queued or running: `active_jobs` must be 0.

```bash
curl -s http://localhost:8080/healthz          # {"status":"ok","active_jobs":0}
docker compose exec app python -m app.backup create
git pull
docker compose up -d --build
```

In PowerShell, use `Invoke-RestMethod http://localhost:8080/healthz` for
the first line. Use the port in `APP_PORT` if you changed it.

## 7. Security notes

- Everyone gets their own account (see "Users" in the README). Jobs, PDF
  reports and the activity log show who did what. `ADMIN_USERNAME` and
  `ADMIN_PASSWORD` only create the first admin account; after that,
  change passwords in the app.
- If every admin is locked out, reset one from the command line:
  `docker compose exec app python -m app.users reset-password <username>`
  prints a temporary password.
- After `LOGIN_MAX_FAILURES` failed logins (5) from one address, that
  address must wait `LOGIN_LOCKOUT_MINUTES` (15). Failed logins are logged
  (`docker compose logs app`).
- Give the app its own admin account on each device, so its changes are
  easy to find in the device's logs.
- Device certificates aren't verified, because most firewalls use
  self-signed ones. Reach devices over networks you trust.
- The JSON data download of a job contains license details and the full
  console log; the PDF report is the version meant for clients.
