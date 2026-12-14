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
mkdir -p data && sudo chown -R 1000:1000 data   # the container's user is uid 1000
docker build -f docker/Dockerfile -t free-game-claimer .
docker run -d --name free-game-claimer \
  -p 6080:6080 \
  -e VNC_PASSWORD='choose-one' \
  -e TZ='America/Sao_Paulo' \
  --shm-size 1g --memory 1500m \
  --restart unless-stopped \
  -v "$PWD/data:/data" \
  free-game-claimer
```

Or with compose: `cp compose.example.yml docker-compose.yml` next to it, change
`VNC_PASSWORD`, then `docker compose up -d --build`. The image is built from the
repository root, and the profile lands in `./data` beside the compose file
(`docker/data` for `docker compose -f docker/compose.example.yml up -d --build`).

On a Raspberry Pi 4 (arm64): `docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .`

## First run

1. Open `http://<host>:6080/` and log in with `VNC_PASSWORD`. The browser opens
   the extension's popup for you; if it isn't there, click the puzzle icon in the
   toolbar and pin Free Game Claimer.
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

Events: `started` (with the version), `claimed` (store and game), `needs_user`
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

## Updating

```bash
git pull
docker compose up -d --build     # or docker build … && docker rm -f … && docker run …
```

`/data` holds the profile, so the store sessions, the settings and the claimed
games survive. A new image version shows up as an `update` in the extension, the
same as a store update.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `Chromium could not use its sandbox` in the log | Expected in a default container: it restarts with `--no-sandbox`. Set `CHROMIUM_NO_SANDBOX=1` to skip the attempt, `0` to forbid it |
| The log repeats `Chromium exited after 0s` | Read `/data/chromium.log` (`docker exec … head -50 /data/chromium.log`) |
| The container is unhealthy | The healthcheck wants noVNC to answer and Chromium to be alive: `docker logs`, then the log above |
| A tab sits on a captcha | Solve it over noVNC; the claim continues by itself |
| Nothing is claimed | The popup shows each store's switch, sign-in state and last error. Check the schedule and that the store is on |

## Limitations

- **Publish port 6080 on your LAN or VPN only.** noVNC speaks plain HTTP here; put
  it behind a reverse proxy with TLS, or reach it through an SSH tunnel, before
  it is anywhere else. Never on the internet.
- **The VNC password is 8 characters at most** (the VNC protocol's limit); the
  rest is ignored.
- Chromium runs with `--no-sandbox` in a default container, because its sandbox
  needs `CAP_SYS_ADMIN` to make its namespaces. That is the usual bargain for a
  browser in Docker, and this one only visits the stores.
- One browser, one profile: run one container per account.
- About 300 MB of RAM with the popup and a welcome page open, more with a store
  page loaded; `mem_limit: 1500m` and `shm_size: 1gb` in `compose.example.yml`
  leave room for that. The image itself is 1.6 GB.
- Built and tested on `linux/amd64`, and built and run on a Raspberry Pi 4 (`linux/arm64`,
  Debian trixie; the build takes about 7 minutes and the image is about 1.65 GB).
  The arm64 image comes from the same base images and packages:
  `docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .`
- There is no published image: build it yourself, on the machine that runs it.
