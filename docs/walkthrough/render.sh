#!/usr/bin/env bash
# Renders the walkthrough and writes the two files the README shows:
#   docs/images/walkthrough.mp4   the full-quality video
#   docs/images/walkthrough.gif   the copy that plays in the README
# Needs Node, ffmpeg and gifsicle. See README.md in this folder.
set -euo pipefail
cd "$(dirname "$0")"
HYPERFRAMES="hyperframes@0.10.44"
IMAGES="../images"

[ -f assets/upgrade.mp4 ] || node ../tools/capture.cjs --clips

mkdir -p renders
npx --yes "$HYPERFRAMES" check
# The clips are screen recordings, so their frames are read as PNG to keep text sharp
npx --yes "$HYPERFRAMES" render --video-frame-format png -o renders/master.mp4

ffmpeg -y -loglevel error -i renders/master.mp4 -an \
  -c:v libx264 -preset veryslow -crf 26 -pix_fmt yuv420p -movflags +faststart "$IMAGES/walkthrough.mp4"

# 900 pixels wide at 10 frames a second keeps the GIF under the 5 MB a release allows per file
ffmpeg -y -loglevel error -i renders/master.mp4 \
  -vf "fps=10,scale=900:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" \
  -loop 0 renders/walkthrough.gif
gifsicle -O3 --lossy=100 renders/walkthrough.gif -o "$IMAGES/walkthrough.gif"

ls -l "$IMAGES/walkthrough.mp4" "$IMAGES/walkthrough.gif"
