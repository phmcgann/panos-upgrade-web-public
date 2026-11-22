# Keeps the demo's list of real PAN-OS releases fresh: reads a public list once
# a day and writes it to the volume the web server shares. It holds one script
# and nothing else, and it is the only part of the demo that makes a request.
FROM python:3.13-alpine
# The shared volume takes this folder's owner the first time it is mounted
RUN mkdir /out && chown 1000:1000 /out
COPY refresh_versions.py /app/refresh_versions.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 REFRESH_HOURS=24
USER 1000:1000
CMD ["python", "/app/refresh_versions.py", "--out", "/out/versions.js"]
