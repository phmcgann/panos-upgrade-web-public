# How the screenshots and the video are made

Nothing in `docs/images` was taken from a real firewall, and none of it was
made by hand. Two commands make all of it from the demo in `demo/`, so it can
be redone whenever the interface changes:

| What | Made by | From |
| --- | --- | --- |
| The screenshots in `docs/images` | `node docs/tools/capture.cjs --app` | The demo, and the app's own pages with an empty database |
| `docs/images/walkthrough.mp4` and `.gif` | `docs/walkthrough/render.sh` | Clips of the demo, put together with [HyperFrames](https://hyperframes.heygen.com) |

Every client, device, serial number and address in the pictures is made up:
they are the demo's own, and `tests/test_demo.py` keeps them that way.

## Once: the tools

```bash
npm install --no-save playwright      # in the repository's root
npx playwright install chromium
```

The video also needs [ffmpeg](https://ffmpeg.org) and
[gifsicle](https://www.lcdf.org/gifsicle/) (`apt install ffmpeg gifsicle`,
or `brew install ffmpeg gifsicle`). HyperFrames itself is fetched by `npx`
when `render.sh` runs. The pages with `--app` need the Python environment
from "Development" in the [README](../../README.md).

## The screenshots

```bash
node docs/tools/capture.cjs          # the demo's pages
node docs/tools/capture.cjs --app    # those, and the app's own (login, users, activity, backups)
```

The script serves `demo/` itself, loads it in a headless browser and drives
the demo's clock, so a quarter-hour upgrade takes seconds and every run gives
the same pictures: same devices, same versions, same times of day. Each
screenshot is written to `docs/images` and then reduced to 256 colours, which
makes it about a third of the size.

To add a screenshot, add a `shot(...)` line to `screenshots()` in
`docs/tools/capture.cjs` at the point in the flow where the page looks the
way you want, and use it in [the guide](../GUIDE.md).

To take them in another brand, change the brand first (see "Branding" in the
README): the script photographs whatever the demo looks like.

## The video

```bash
docs/walkthrough/render.sh
```

This does three things:

1. **Records the clips**, if they aren't there yet
   (`node docs/tools/capture.cjs --clips`). Four short clips of the demo are
   written to `docs/walkthrough/assets`, frame by frame, with a pointer drawn
   in. Each has a set length, given where it ends in `capture.cjs`. The
   brand's fonts and logo are copied there too.
2. **Renders the composition.** `index.html` in this folder is a HyperFrames
   composition: plain HTML and CSS, with a [GSAP](https://gsap.com) timeline
   for the motion. It places the clips in a window, adds the captions, and
   has the title card, the report and the closing card.
3. **Writes the two files** the README shows: an MP4, and a GIF small enough
   to publish (a release refuses any file over 5 MB).

`assets/` and `renders/` aren't kept in the repository: they are rebuilt.

### Changing it

- **The words**: the captions and cards are in `index.html`. Run `render.sh`
  again.
- **The timing**: each scene's start is in `AT` at the top of the script in
  `index.html`, and in the `data-start` of its element. A clip's length is
  the number given to `end(...)` in `capture.cjs` and the clip's
  `data-duration`; change both together.
- **What a clip shows**: edit `clips()` in `capture.cjs`, delete
  `docs/walkthrough/assets`, and run `render.sh`.
- **To look before rendering**: `npx hyperframes preview` in this folder
  opens the composition in a browser, and `npx hyperframes snapshot --at 5,12,30`
  writes single frames.

`npx hyperframes check` lists a few warnings that are meant: the film has no
sound, because it plays in a README, and it is one file, not a set of
sub-compositions.
