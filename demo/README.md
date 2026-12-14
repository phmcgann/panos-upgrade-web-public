# PAN-OS Upgrade Web: the public demo

A copy of the tool's interface that runs entirely in the visitor's browser.
Every client, firewall, Panorama, serial number and address in it is made up,
and the checks, downloads, installs and reboots are scripted. The PAN-OS
releases it offers are the real, current ones. It is a folder of static files:
no server code, no database, no credentials, and no way to reach a device.

A visitor picks the PAN-OS release a fictional estate starts on, then works
through the real flow: readiness check, dry run, upgrade and reboot,
before-and-after comparison, and the report.

## Try it locally

```bash
cd demo
python3 -m http.server 8090     # then open http://localhost:8090
```

Opening `index.html` straight from disk works too.

## What is in the folder

| File | What it is |
| --- | --- |
| `index.html` | The one page. Routes are in the URL after `#`, so no server rewrites are needed. |
| `style.css` | The real tool's stylesheet, copied from `app/static/style.css`. Don't edit it here. |
| `theme.css` | **Brand tokens**: every colour, font and corner the demo uses. |
| `brand.js` | **Brand names**: product name, the company on the report, the report's logo. |
| `brand/`, `fonts/` | The logo files and the Sora typeface, copied from `app/static`. |
| `demo.css` | Layout for the pieces only the demo has (demo strip, start page, guide, report). |
| `versions.js` | The real PAN-OS releases the software lists show. Written by `tools/refresh_versions.py`. |
| `live/versions.js` | Empty as shipped. In the container, a newer list appears here once a day. |
| `tools/` | The refresher that writes those two files. It runs on the host, never in a browser. |
| `js/data.js` | The fictional clients and devices. |
| `js/sim.js` | The scripted checks, dry runs and upgrades, and their console output. |
| `js/store.js` | The visitor's copy of the data (browser local storage) and the upgrade rules. |
| `js/views.js`, `js/report.js`, `js/app.js` | The pages, the report, and the wiring. |
| `Dockerfile`, `docker-compose.yml`, `deploy/`, `update.ps1` | For hosting it yourself (below). |

## Rebranding

The demo carries the **Graerose Consulting** brand, the same as the real tool.
Graerose is the author's own consultancy. The clients and devices in the demo
are made up.

To use another brand, replace the values in `theme.css` and `brand.js`, and
the logo files in `brand/`. Nothing else sets a colour, a font or a name, so
a design system's tokens can be dropped in as one file. `theme.css` covers the
app, the console, the demo strip and the report, in light and dark. The
report always prints on white.

To use other web fonts, add the font files to `fonts/`, declare them with
`@font-face` at the top of `theme.css`, and name them in `--font-body` and
`--font-display`. Fonts loaded from another site would be blocked by the
page's content security policy, which is deliberate.

## Real PAN-OS releases

The software lists show real releases with their release dates and Palo Alto's
Preferred and Base labels: each feature release's base image, its Preferred
release and the latest hotfix of its newest maintenance releases. The start
page offers the three feature releases below the newest one, and says how
fresh the list is.

The list comes from [mrjcap/panos-versions](https://github.com/mrjcap/panos-versions),
a community-maintained public copy of the software list a firewall shows.
Nothing in the demo asks a device, and nothing needs a login.

- **In the container**, the `versions` service reads that list once a day
  (`REFRESH_HOURS` in `.env`) and writes `live/versions.js` for the web
  server. `docker compose logs versions` shows each refresh.
- **As plain files**, or to update the copy in the repository, run
  `python3 demo/tools/refresh_versions.py` and publish the new `versions.js`.

The page loads both files and uses the newer one. If the source can't be
read, or what it returns doesn't look like a release list, the refresher
leaves the existing file alone, so the demo always has a list: at worst, the
one it shipped with. Only version numbers, dates and the two labels are ever
written to the file. To use another source in the same format, set
`VERSIONS_URL`.

## How it stays honest

- **The page can't make requests.** Its content security policy sets
  `connect-src 'none'`, and a test fails if any script it loads gains a
  `fetch` or a socket. The one request the demo makes is the refresher's, from
  the host to a public list.
- **It tracks the real tool.** `tests/test_demo.py` fails if `style.css` falls
  out of step with the real stylesheet, or if the real tool gains a check, a
  snapshot area or a stage the demo doesn't have.
- **Each visitor has their own copy**, in their browser's local storage. It is
  never sent anywhere. It is wiped 24 hours after the visit started, the next
  time the page is opened or its tab is shown, and **Reset demo** wipes it sooner.
- **Time is compressed.** An upgrade plays in about a minute. Console
  timestamps and the report show real-life durations.

After changing the real stylesheet: `cp app/static/style.css demo/style.css`.

## Hosting it yourself

The demo runs as two small containers: a web server with these static files,
and the refresher for the list of PAN-OS releases. It is a separate stack from
the real tool, with its own project name and network, and no volumes or `.env`
in common. Nothing in it knows the real tool exists.

```bash
cd demo
docker compose up -d --build
```

It is now at `http://localhost:8090` on that machine only. To put it on the
internet without opening a port on your router, use a Cloudflare Tunnel: a
small `cloudflared` container dials out to Cloudflare, and visitors come in
through that connection. You need a domain on Cloudflare (the free plan is
enough).

1. In the Cloudflare dashboard, open **Networking**, then **Tunnels**, and
   select **Create a tunnel**. (Cloudflare has moved this page before. It has
   also lived under **Zero Trust**, **Networks**, **Tunnels**, as a tunnel of
   type **Cloudflared**.)
2. Choose **Docker** as the environment and copy the token from the command it
   shows (the long string after `--token`). Don't run that command: the
   `tunnel` container in this folder takes its place.
3. On the tunnel's **Routes** tab, add a **Published application** (older
   screens call it a **public hostname**), for example
   `upgrade-demo.example.com`, with the service URL `http://demo:8080`.
   Cloudflare creates the DNS record itself.
4. Put the token in `demo/.env`:

   ```bash
   cp .env.example .env      # then set TUNNEL_TOKEN=
   ```

5. Start both containers:

   ```bash
   docker compose --profile tunnel up -d --build
   ```

The demo is now at the hostname from step 3, over HTTPS, and your website can
link to it. To show it inside a page (an `<iframe>`) instead of linking, set
`FRAME_SITES=https://www.example.com` in `.env` and run the command again.

To update it, pull and run the same `docker compose` command. On Windows,
`.\demo\update.ps1` does both, and includes the tunnel once `.env` has a token.
To take it offline, `docker compose --profile tunnel down`.

Keep the copy that serves the demo in its own folder (a second clone of the
repository), not the folder the real tool runs from. Updating the demo then
never changes the real tool's code, and the real tool's `.env` and data are
nowhere near it.

### Keep the real tool off the internet

- The tunnel's public hostname must point at `demo:8080` and nothing else.
  Never add a hostname for the real tool's port (8080 or 8081), and don't
  reuse this tunnel for anything on your network.
- Leave the real tool's `docker-compose.yml` alone: the demo doesn't need it,
  and the two stacks shouldn't share a network.
- Treat the tunnel token like a password. `.env` is git-ignored.

## Hosting it as plain files instead

Because it is only files, any static host works, and then nothing at your
home or office is involved at all:

- **Cloudflare Pages**: connect the repository, leave the build command empty,
  and set the output directory to `demo`.
- **GitHub Pages**: publish the `demo` folder (a private repository needs a
  paid plan for Pages).
- **An existing site**: copy the files under **What is in the folder**, minus
  the Docker ones, to any path, such as `example.com/upgrade-demo/`. All links
  are relative.
