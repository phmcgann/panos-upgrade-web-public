# The demo as its own small image: a web server and static files.
# It holds no application code, database, credentials or inventory, and is
# built from this folder only, so nothing from the real tool can end up in it.
FROM caddy:2.10-alpine
# The server listens on 8080, so it doesn't need the low-port privilege the image
# gives it. Without it the container runs with every capability dropped.
RUN setcap -r /usr/bin/caddy
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY index.html style.css demo.css theme.css brand.js versions.js /srv/
COPY js/ /srv/js/
COPY fonts/ /srv/fonts/
COPY brand/ /srv/brand/
# live/ is where a newer list of PAN-OS releases appears: Compose mounts the
# refresher's volume over it. Without that, the copy in versions.js is used.
COPY --chown=1000:1000 live/ /srv/live/
EXPOSE 8080
USER 1000:1000
