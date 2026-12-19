# Free Game Claimer in Docker

A container that runs this repository's own `chrome-mv3` build in Chromium, on a
virtual display, so it keeps claiming on a machine nobody watches (a Raspberry Pi
in a closet, a home server). Chromium runs **with a window**, not headless: Epic
answers headless browsers with 403. A noVNC page shows that desktop, so you can
sign in to the stores, pass a captcha, and switch stores on in the popup.

```
docker/            this document, the image, the entrypoint and the notifier
/data              the browser profile: store sessions, settings, claimed games
http://host:6080   noVNC, the way in
```

## Start it

From the repository root:

```bash
mkdir -p data && sudo chown -R 1000:1000 data && sudo chmod 700 data   # the container's user is uid 1000
docker build -f docker/Dockerfile -t free-game-claimer .
docker run -d --name free-game-claimer \
  -p 6080:6080 \
  -e VNC_PASSWORD='choose-one' \
  -e TZ='America/Sao_Paulo' \
  --shm-size 1g --memory 1500m \
  --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 1024 \
  --stop-timeout 30 \
  --restart unless-stopped \
  -v "$PWD/data:/data" \
  free-game-claimer
```

`--stop-timeout 30` (compose: `stop_grace_period: 30s`) gives the entrypoint time
to close Chromium calmly, so it writes its cookies back; Docker's 10 s default
would kill it mid-write and cost the store session.

The container **does not start without `VNC_PASSWORD`**, and refuses the
example's `change-me`: an open or publicly known password over noVNC is an open
door to the store accounts. `VNC_ALLOW_NO_PASSWORD=1` runs it without a password
anyway, with a warning in the log, for a machine only you can reach.

Or with compose: `cp compose.example.yml docker-compose.yml` next to it, change
`VNC_PASSWORD`, then `docker compose up -d --build`. The image is built from the
repository root, and the profile lands in `./data` beside the compose file
(`docker/data` for `docker compose -f docker/compose.example.yml up -d --build`).
The example value in it (`change-me`) is refused on purpose: nothing starts until
you set one of your own.

On a Raspberry Pi 4 (arm64): `docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .`

## First run

1. Open `http://<host>:6080/` and log in with `VNC_PASSWORD`. Every time the
   browser starts, the extension's popup opens as a tab of its own (see below).
2. In the popup, switch on the stores you use and set the schedule. Every store's
   site access is already granted in this build, so nothing asks for permission
   over VNC. Only the toggles are yours to flip.
3. Sign in to each store (the popup's "Log in" links open their sign-in pages in
   the browser). Sessions stay in `/data`.
4. The first automatic claim runs **30 minutes** after a fresh install, so there
   is time to sign in. "Claim now" in the popup runs one at once; watch it work
   over noVNC the first time.

A captcha, an age gate or a Cloudflare check waits for you. The tab is brought to
the front, the extension's badge turns to "!", and this container's notifier tells
you if you configured it (below). Solve it in that tab and the claim carries on.

## Keep the Free Game Claimer tab open

The browser opens the extension's popup (`chrome-extension://<id>/popup.html`) as
one of its tabs on every start, and that tab is its home: it is the one the
extension never closes. Claim tabs are opened in the window that has the focus and
each one closes itself at the end, so without this tab the last claim of a run
would leave its window empty, Chromium would exit when its last window closes, and
the run would stop right there (`claimed: …` and then a restart, on a Raspberry
Pi).

Leave that tab open. Closing the browser's last tab ends Chromium the same way —
the log then says `Chromium exited after Ns (code 0): most likely its last window
was closed` — and the entrypoint starts it again 5 s later, with the popup tab
back. A claim run that was going does **not** resume: it continues at the next
scheduled time, or at once with **Claim now** in the popup. The next run is not
blocked by the interrupted one.

## Notifications (optional)

The build in this image reports what happened to a small notifier beside it
(`docker/notifier.py`), which prints one line per event to the container's log and
relays it if you ask it to:

| Variable | What it does |
|---|---|
| `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` | Sends each event to that Telegram chat |
| `NOTIFY_WEBHOOK_URL` | POSTs the event's JSON to that address |
| `NOTIFY_EVENTS` | Comma-separated event types sent to Telegram and the webhook. Default `claimed,needs_user`; `all` sends every type |
| `NOTIFY_PORT` | The notifier's port (default 8765, loopback only) |

Events: `started` (with the version and the image's build number, see
[Updating](#updating)), `claimed` (store and game), `needs_user`
(signed out, captcha, a store that changed, a code to redeem by hand) and
`run_finished` (each run's summary). A "needs you" for the same store and reason
is repeated at most every 6 hours. With no variables set everything still lands in
`docker logs free-game-claimer`: the log always gets **every** event, whatever
`NOTIFY_EVENTS` says. Only the types in `NOTIFY_EVENTS` are relayed, and by default
that leaves out `started` (the extension's background fires it every time the
browser wakes it, which is many times a day) and `run_finished` (one per run). Add
them, e.g. `NOTIFY_EVENTS=claimed,needs_user,run_finished`, if you want them on
your phone. The claimed-game events come from the background
page, which confirms Epic's, Steam's and IndieGala's claims; GOG's giveaway and
Prime Gaming's offers are counted in the run's summary instead.

The webhook receives:

```json
{"type": "claimed", "store": "Epic", "title": "Some Game", "url": "https://store.epicgames.com/en-US/p/some-game",
 "text": "claimed: Epic: Some Game", "at": "2026-01-01T10:00:00Z"}
```

The notifier takes only `POST /event` with `Content-Type: application/json`
(with or without `; charset=…`); anything else is answered `415` and dropped. A
`text/plain` or form POST can be sent from any page the browser has open without
a preflight, so requiring JSON is what keeps a store's page, or an ad inside it,
from forging a `claimed`. The extension sends JSON, and a page cannot send that
to this notifier without a preflight, which it never answers.

## When something the browser needs dies

The entrypoint runs the display (Xvfb), the VNC server, noVNC and the notifier
beside Chromium, and watches all of them. If one of them goes, the log names it
and its exit code, Chromium is closed calmly so the profile is saved, and the
container **exits with a non-zero code**. Nothing inside can bring a helper back,
so `restart: unless-stopped` (in every example here) starts the whole stack
again within seconds. Chromium itself is the exception: it keeps its own restart
loop and the container stays up.

```
[..] error: x11vnc (pid 42) exited with code 0: the browser cannot work without it, so the container is restarting
[..] stopping
[..] closing Chromium so the profile is saved
[..] stopped
```

## Updating

```bash
git pull
docker compose up -d --build     # or docker build … && docker rm -f … && docker run …
```

`/data` holds the profile, so the store sessions, the settings and the claimed
games survive. What the browser does with the new image's code depends on the
extension's version, which is why it carries a build number (below).

### Why the version carries a build number

The image writes a build number into the extension's manifest: `version`
`4.2.0.200` instead of `4.2.0`, and `version_name` `4.2.0 (docker build 200)`.
Chromium keeps the script of an unpacked extension's service worker in the
profile, which is `/data` and outlives every image, and reads the manifest's
version as the identity of the code: while every image shipped `4.2.0`, a new
image changed nothing in the browser, which went on running the background of
the first installation — so the claims it made never reached the notifier and
none of the fixes since arrived. The fourth number follows the build, so each
build tells the browser the code changed.

The number is the minutes since 2026-01-01T00:00:00Z modulo 65536, worked out in
the build stage, or the value of `FGC_BUILD` if you pin it for a test
(`docker build --build-arg FGC_BUILD=200 -f docker/Dockerfile -t fgc:test .`).
The same source gives the same number, which is what the layer cache already
does for the rest of the build. The store builds are untouched: their manifests
still say `4.2.0`.

### Check that the code the browser runs is the image's

Two lines in `docker logs free-game-claimer`, both ending in the same N:

```
[..] extension 4.2.0.200 (image build 200)
[..] started: Free Game Claimer 4.2.0.200 (code build 200)
```

The first comes from the entrypoint on every start, the second from the
extension's own background through the notifier (`started` fires every time the
browser wakes the worker). The same N means the browser is running this image's
code. A different N is the case below.

### The build mismatch alert

```
[..] started: Free Game Claimer 4.2.0.200 (code build 100)
[..] BUILD MISMATCH: the browser runs the background of code build 100, but this image is build 200: …
```

It means the profile's copy of the extension is older than the image that just
started: the browser is running a background from an earlier installation, and
what it reports (a claim, a store that needs you) is that older code's. The same
notice reaches Telegram and the webhook as a `needs_user` with store
`Free Game Claimer`, at most once every 6 hours. An image built without a build
number checks nothing, and says so in the notifier's first lines.

### When the two numbers never agree

Measured on Dec 19 (Chromium 156, `--load-extension`, a profile on `/data`): the
version alone does **not** get the background swapped. Chromium takes the
extension as already installed on every start, never registers the service
worker again, and keeps the first installation's script — the number going up
*or* down makes no difference, and the log above is what says so instead of
leaving you with claims nobody hears about.

What does make the browser register again is a new extension **identity**: the
popup URL's id is the hash of the extension's directory, so a directory per
build (`/opt/fgc/extension/200`, loaded with `--load-extension=$EXTENSION_DIR`,
`EXTENSION_DIR=/opt/fgc/extension/200`) is loaded as a new extension, with a
fresh service worker and the new code in it (verified on the same profile). The
price is that the popup's own settings are per extension id: the stores switched
on, the schedule and the claimed lists start over, while the store sessions in
the profile survive. That is why it is not what this image does by default.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `VNC_PASSWORD is empty, so this desktop would have no password` and the container stops | Set `VNC_PASSWORD`, or `VNC_ALLOW_NO_PASSWORD=1` for a machine only you can reach. The same happens for the example's `change-me` |
| `error: x11vnc (pid …) exited` and the container restarts | Expected: a helper can't be restarted from inside, so the container asks to be built again (see above). If it repeats, `docker logs` has the helper's own reason |
| A `415` in the notifier's log | Something that is not the extension posted to it, and it was dropped: only `application/json` is relayed |
| `Chromium could not use its sandbox` in the log | Expected in a default container: it restarts with `--no-sandbox`. Set `CHROMIUM_NO_SANDBOX=1` to skip the attempt, `0` to forbid it |
| The log repeats `Chromium exited after 0s` | Read `/data/chromium.log` (`docker exec … head -50 /data/chromium.log`) |
| `code 0 after …: most likely its last window was closed` and the run stopped halfway | The Free Game Claimer tab was closed. Leave it open: the run in progress ends with the browser and continues at the next scheduled time or with **Claim now** |
| The container is unhealthy | The healthcheck wants noVNC to answer and Chromium to be alive: `docker logs`, then the log above |
| A tab sits on a captcha | Solve it over noVNC; the claim continues by itself |
| Nothing is claimed | The popup shows each store's switch, sign-in state and last error. Check the schedule and that the store is on |

## Limitations

- **Publish port 6080 on your LAN or VPN only.** noVNC speaks plain HTTP here; put
  it behind a reverse proxy with TLS, or reach it through an SSH tunnel, before
  it is anywhere else. Never on the internet.
- **The VNC password is 8 characters at most** (the VNC protocol's limit); the
  rest is ignored.
- Chromium runs with `--no-sandbox` in a default container. What stops its
  sandbox is Docker's default seccomp profile, which refuses the `clone` and
  `unshare` calls that make its user namespace (it is not a missing
  `CAP_SYS_ADMIN`: the examples here drop every capability and the fallback is
  the same). That is the usual bargain for a browser in Docker, and this one only
  visits the stores.
- A seccomp profile of your own, the way Chromium is normally run sandboxed in
  Docker, is **not** included: it is untested here, on a Raspberry Pi. If you want
  it, take the `chrome.json` profile that circulates for exactly this (`unshare`,
  `clone` and `setns` allowed), pass it as
  `--security-opt seccomp=./seccomp-chromium.json` (compose:
  `security_opt: [seccomp=./seccomp-chromium.json]`), and set
  `CHROMIUM_NO_SANDBOX=0` so a profile that does not work says so in the log
  instead of quietly falling back. The kernel also needs unprivileged user
  namespaces (`sysctl user.max_user_namespaces`, above 0 on Raspberry Pi OS by
  default). Do not reach for `--cap-add=SYS_ADMIN` instead: it buys the sandbox
  with a container that is much easier to escape.
- One browser, one profile: run one container per account.
- About 300 MB of RAM with the popup and a welcome page open, more with a store
  page loaded; `mem_limit: 1500m` and `shm_size: 1gb` in `compose.example.yml`
  leave room for that. The image itself is 1.6 GB.
- Built and tested on `linux/amd64`, and built and run on a Raspberry Pi 4 (`linux/arm64`,
  Debian trixie; the build takes about 7 minutes and the image is about 1.65 GB).
  The arm64 image comes from the same base images and packages:
  `docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .`
- There is no published image: build it yourself, on the machine that runs it.
