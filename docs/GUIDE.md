# The illustrated guide

One upgrade from start to finish, with a picture of each step, then the
cases that differ: an HA pair, a firewall behind Panorama, and a comparison
that catches a problem.

The pictures come from the tool's own [demo](../demo/README.md), which plays
the real interface against made-up clients and devices. Every client name,
hostname, serial number and address you see is fictional, and the bar across
the top of each picture says so. The pages the demo doesn't have (signing in,
users, the activity log, backups) are from the app itself with an empty
database. To see it move, watch the
[45-second walkthrough](images/walkthrough.mp4).

**Contents**

1. [Sign in](#1-sign-in)
2. [Add a client and its devices](#2-add-a-client-and-its-devices)
3. [Check readiness](#3-check-readiness)
4. [Dry run](#4-dry-run)
5. [Upgrade and reboot](#5-upgrade-and-reboot)
6. [Before and after](#6-before-and-after)
7. [The report](#7-the-report)
8. [An HA pair](#8-an-ha-pair)
9. [Firewalls behind Panorama](#9-firewalls-behind-panorama)
10. [Jobs](#10-jobs)
11. [Your team](#11-your-team)
12. [Backups](#12-backups)

## 1. Sign in

Everyone has their own login. The first admin account comes from
`ADMIN_USERNAME` and `ADMIN_PASSWORD` in `.env`. That admin adds everyone
else under **Users**.

![The login page](images/login.png)

After 5 failed logins from one address, that address waits 15 minutes.

## 2. Add a client and its devices

A client is a customer, a site, or however you group devices. Its default
credentials are used by every device of that client that has none of its
own, and the password is stored encrypted.

![The form for a new client: name, notes and default credentials](images/client-form.png)

Then add its devices:

- **A Panorama**: enter its management address, then use **Import
  firewalls** to add every firewall it manages. Imported firewalls are
  reached through Panorama by serial number, so their own management
  addresses don't need to be reachable.
- **A standalone firewall or an HA pair**: add each firewall with its
  management address. If an HA peer's management address isn't reachable (for
  example, behind NAT), enter the one to use in **HA peer address**.

![The form for a new firewall: how to reach it, its address, and optional credentials of its own](images/device-form.png)

The home page lists every client, with how many Panoramas and firewalls each
has and how their last checks went:

![The clients list: three clients, with their Panoramas, firewalls and last check](images/clients.png)

Open a client to see its devices. **Test connection**, or **Test all**,
confirms the app can log in, and fills in each device's model, PAN-OS
version, serial number and HA state.

![A client's page: a Panorama and the six firewalls it manages, each with its connection and readiness](images/client-devices.png)

From this page you can check or dry-run everything a client has at once:
**Check all devices** runs the readiness checks on each, and **Dry run all
firewalls** rehearses one version on every firewall.

## 3. Check readiness

Open a device to work on it. Its page has the two things you can run:
readiness checks, and an upgrade.

![A firewall's page: its details, the readiness check form and the upgrade form](images/device.png)

A readiness check is read-only: nothing on the device changes. It runs the
PAN-OS Upgrade Assurance checks and saves a snapshot of the device's state
(interfaces, routes, ARP, sessions, tunnels, licenses). Give it a target
version and it sizes the free disk space check for that image. The version
list is the device's own software list: versions newer than the running one,
with their release dates and Palo Alto's Base and Preferred labels.

![A readiness check that passed: 14 checks passed, 2 skipped, and each check listed](images/readiness-ready.png)

Each check is either a **blocker**, which stops an upgrade when it fails, or
a **warning**, which is yours to judge. Here a firewall has a change that was
never committed, so it isn't ready:

![A readiness check that failed: "No uncommitted changes" is a blocker and has failed](images/readiness-not-ready.png)

Fix what failed on the device and run the check again.

## 4. Dry run

Every upgrade starts with a dry run. Pick the target version and **Start dry
run**. The app runs the readiness checks again and takes a snapshot, and
stops there if a blocker fails. pan-os-upgrade then downloads the image (and
its base image, if the device needs one), runs its own checks and backs up
the configuration. **Nothing is installed and nothing reboots.**

![A dry run in progress: the image is downloading, with pan-os-upgrade's output in the console](images/dry-run.png)

The console is pan-os-upgrade's own output, live. The line along its bottom
follows the long steps: a download's or an install's percentage, or how far a
reboot has got against its expected time.

When the dry run passes, the upgrade to that version unlocks for 7 days. The
finished job offers it straight away:

![A passed dry run, offering the upgrade to the same version](images/dry-run-passed.png)

## 5. Upgrade and reboot

**Upgrade and reboot** asks you to type the device's name. This is the step
that takes the device out of service, so it can't be started by a stray
click.

![The upgrade form with the device's name typed in to confirm](images/upgrade-confirm.png)

pan-os-upgrade installs the image and reboots the device. The bar across the
top covers the whole upgrade: checks, install, reboot and post-checks. Each
stage's share is sized by how long it is expected to take, starting from
typical values for the model and then learning from your own last few
upgrades of that model.

![An upgrade in progress at the install stage](images/upgrade-install.png)

While the device restarts, the app keeps checking for it and says how the
wait compares with the estimate. It waits up to 30 minutes for an install and
60 minutes for a reboot.

![The same upgrade during the reboot: "Not back yet" lines in the console and the estimated time left](images/upgrade-reboot.png)

Don't restart the app while an install or reboot is in progress: restarting
it stops any running upgrade.

## 6. Before and after

Once the device is back, the app confirms the new version, takes another
snapshot and compares it with the one from before the install, area by area.

![A finished upgrade: the before-and-after comparison passed in every area](images/upgrade-passed.png)

A missing route, BGP peer or IPsec tunnel, or an interface that went down,
is a failure. Here one tunnel hadn't come back when the comparison ran, so
the job failed even though the install itself went through:

![A failed comparison: one IPsec tunnel is no longer healthy, with a "Try again" card above the table](images/comparison-failed.png)

**Try again** knows the device already runs the new version. It skips the
install and reboot and only repeats the checks, against the snapshot the
original job took before the upgrade. (The yellow note in this picture is the
demo explaining that it planted the problem. The real tool doesn't show one.)

## 7. The report

Every finished job has a report to hand to the client: the outcome, the
timeline, the before-and-after comparison and the readiness checks. The real
tool downloads it as a PDF from the job's page.

| | |
| --- | --- |
| ![The report's first page: the outcome, four headline figures and the timeline](images/report.png) | ![The report's second page: the comparison area by area, and the readiness checks](images/report-details.png) |

It leaves out what doesn't belong in a client's hands: configuration
backups, license details and the console log. Those stay in the job's **JSON
data** download and in `./data/runs`. Set `REPORT_TIMEZONE` in `.env` so its
dates and times are local.

The report carries a brand: Graerose Consulting's, until you add your own.
See [Branding](../README.md#branding) before you hand one to a client.

## 8. An HA pair

Start the dry run or the upgrade from either member. pan-os-upgrade upgrades
the passive member first, then the active one, so one of the pair carries the
traffic throughout. One job covers both.

![An HA pair being upgraded: the console shows the active member handing over to its peer](images/ha-pair.png)

## 9. Firewalls behind Panorama

A firewall can't run a newer feature release (11.2, 12.1) than the Panorama
that manages it. The version list marks such versions "needs *Panorama*
upgraded first". A dry run to one is allowed, with a warning, so you can
stage the image early. The upgrade itself is refused until Panorama is on
that release:

![An upgrade refused: the Panorama that manages this firewall runs an older feature release](images/panorama-first.png)

Upgrade Panorama from its own page first. It has its own readiness checks,
which also confirm that its managed firewalls and log collectors are
connected and in sync.

## 10. Jobs

**Jobs** lists everything that has run, newest first: who started it, on
which device, and how it ended. Each row opens the job with its console,
results and report.

![The jobs list: readiness checks, dry runs and upgrades across three clients](images/jobs.png)

Only one job runs on a device at a time.

## 11. Your team

Engineers can do everything with clients, devices, checks, upgrades and
backups. Admins can also add users, reset passwords and deactivate accounts.
A new account has a temporary password, and its owner chooses their own at
first login.

![The users page: one admin and two engineers who haven't set a password yet](images/users.png)

The **Activity** log, for admins, records logins (and failed ones), user
changes, client and device changes, jobs started, and backups made or
downloaded.

![The activity log: who did what, and from which address](images/activity.png)

## 12. Backups

The database (clients, devices, encrypted passwords, job history) and every
job's reports and configuration backups are backed up daily, encrypted with
`APP_SECRET_KEY`. **Back up now** makes one on the spot, before an update for
example.

![The backups page with one backup ready to download](images/backups.png)

Keep a copy of your `.env` somewhere safe and separate: without
`APP_SECRET_KEY`, a backup can't be restored.
[DEPLOY.md](DEPLOY.md) covers restoring.
