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
host:3389          the same desktop over RDP, for a native client (see below)
```

## Start it

From the repository root:

```bash
mkdir -p data && sudo chown -R 1000:1000 data && sudo chmod 700 data   # the container's user is uid 1000
docker build -f docker/Dockerfile -t free-game-claimer .
docker run -d --name free-game-claimer \
  -p 6080:6080 \
  -p 3389:3389 \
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
   browser starts it opens two tabs: a local page that holds its window, and the
   extension's popup (see below).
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
In this image one tap or click on the notice the extension puts at the top of that
page hides it, so it never sits over the captcha's own instruction on a phone
(the store build's notice stays put).

## The tab that holds the window

Every start opens two tabs. The first is `file:///opt/fgc/home/index.html`, which
the entrypoint writes on each start (the extension id is part of the popup's
address): a plain page titled "Free Game Claimer", with a sentence asking for the
tab to be left open and a link to the popup. It belongs to the browser, not to the
extension, so nothing the extension does can close it. The second tab is the
extension's popup (`chrome-extension://<id>/popup.html`), which is where the stores
and the schedule are switched on, and its icon is in the toolbar. The extension
opens that second tab itself, on every start: Chromium refuses a
`chrome-extension://` address on its own command line while the extension is not
loaded yet, and by the time the extension runs, it is.

Leave the first tab open. Claim tabs are opened in the window that has the focus
and each one closes itself at the end, and the popup tab closes with every page of
the extension when the extension reloads itself after an update (see
[Updating](#updating)): with no page of the browser's own, either of those would
take the window with them. Chromium exits when its last window closes, and one that
closes in the middle of a reload can leave the extension switched off.

Closing that tab ends Chromium the same way — the log then says `Chromium exited
after Ns (code 0): most likely its last window was closed` — and the entrypoint
starts it again 5 s later, with both tabs back. A claim run that was going does
**not** resume: it continues at the next scheduled time, or at once with **Claim
now** in the popup. The next run is not blocked by the interrupted one.

## Remote desktop (RDP)

noVNC is a page in a browser, and a phone's browser zooms the *page*, not the
desktop: a pinch there reaches the remote Chromium as Ctrl+wheel, which zooms the
store's page and keeps that zoom per site (that is what pushed a captcha below
the extension's notice). A native remote desktop client zooms and pans on the
phone itself instead.

So the container has a second way in to the **same** desktop: the `xrdp` daemon,
with its VNC module pointing at the `x11vnc` that noVNC already uses. It
translates RDP to that VNC connection and starts nothing of its own: the same
Xvfb, the same Chromium, the same profile, the same signed-in stores.

| Where | With | Address |
|---|---|---|
| Windows | `mstsc` (Remote Desktop Connection) | `host:3389` |
| Android | Windows App (Microsoft Remote Desktop), "Add PC" | `host`, port `3389` |
| iOS / iPadOS | Windows App, "Add PC" | `host`, port `3389` |

The user name is not checked: any of them. The password is `VNC_PASSWORD`, the
same one noVNC takes (and the VNC protocol's limit applies, so only the first 8
characters count). A wrong one leaves the client on xrdp's own login window,
which asks for it again.

The first connection shows the client's certificate warning, because the
certificate is one the container makes for itself on its first start and keeps
in `/data/xrdp` (mode 600, owned by the container's user). Hold its SHA-256
against the line the container prints on every start, which is the way to check
it:

```
[..] RDP on 0.0.0.0:3389 (xrdp -> VNC 127.0.0.1:5900), certificate SHA-256 4A:1F:…
```

```bash
docker logs free-game-claimer | grep 'RDP on'
```

Accept it once: it is the same certificate after every restart, and only a
replaced `/data` makes a new one, with a different fingerprint.

**The desktop does not change size.** It stays `WIDTH`x`HEIGHT` (1366x768 by
default) whatever window the client opens: it is the Xvfb that noVNC and the
claim runs share. xrdp hands the client that size and the RDP session follows
it, so the client shows the whole desktop; a phone client zooms and drags that
view on the phone, and a pinch never reaches the store's page. x11vnc is what
keeps the display itself fixed: its log answers any resize request with
`Sending rfbEncodingExtDesktopSize for size (WxH) resize prohibited`. Over
noVNC, by contrast, a pinch (or Ctrl+wheel on a computer) *is* the remote
Chromium's zoom: it is remembered for that site, and Ctrl+0 in a tab of that
site puts it back to 100%.

**A client of another size shows the desktop scaled, with borders.** Ask for
1980x952 against a 1366x768 desktop and you get the desktop: xrdp moves the
session to the desktop's size, refuses to change the Xvfb under it, and the
client draws those 1366x768 in the middle of its window (or at its top left, in
the FreeRDP used to measure this), with the rest of the window black. Nothing is
cropped, and taps land where they look like they land. The log says it in three
lines:

```
[INFO ] Layout from ClientLayout (geom=1980x952 #screens=1) : 0:(1980x952+0+0)
[WARN ] VNC server resize failed - error code 1 [Resize is administratively prohibited]
[WARN ] Resizing client to server
```

A client that asks again -- the Windows App on Android does, a moment after
connecting -- gets a second `VNC server resize failed` and a second `Resizing
client to server`, and then, with the xrdp this image has:

```
[INFO ] server_monitor_resize_done: Advancing server monitor resized.
[INFO ] dynamic_monitor_process_queue: Clearing completed resize (w: 1980 x h: 952). It took 2106 milliseconds.
```

The picture keeps coming (measured: 0.10.1 stopped right before that second
line, black with GFX and frozen without it, while taps still worked). So
**setting the desktop to the size your client asks for is optional now**: it
puts the desktop's own pixels on the phone's pixels, which is sharper, and it
saves the scaling xrdp does otherwise. With xrdp 0.10.1 it was the only way to
get a picture at all:

1. Connect once and read the size the client asked for:
   `docker exec free-game-claimer grep 'Layout from ClientLayout' /tmp/xrdp.log`
   gives `(geom=1980x952 …)` for a phone that wants 1980x952.
2. Set `WIDTH` and `HEIGHT` to it in the compose file and recreate the
   container. Or, the other way round, set the client's resolution to the
   desktop's (the Windows App has a custom resolution in its display settings).

Turning the phone upright works the same way, and was measured: the client asks
for the swapped size, x11vnc refuses, and the session stays in one piece --
`Clearing completed resize (w: 952 x h: 1980)`, right after the refusal. With
0.10.1 that turn is what stopped the picture.

**Colour is 32-bit, with GFX.** `docker/xrdp.ini` sets `max_bpp=32`, which is
what turns on xrdp's GFX pipeline: RemoteFX, and H.264 for a client that asks
for it, send less band for the same mostly-still desktop than compressed
bitmaps do. The image stayed at 24 bits (GFX off) while it carried xrdp 0.10.1,
whose EGFX code had a long list of advisories; 0.10.7 closes them, and both
depths were measured with a client of another size before the switch: the
picture arrives and keeps arriving at 32. A client that cannot do GFX gets the
same bitmaps as before, and xrdp says so in the log (`Client requested gfx
protocol but the server configuration is limited to 24 bpp` is what 24 bits
logged instead).

`RDP_ENABLED=0` turns the second way in off: no xrdp, nothing listening on 3389,
noVNC as before. Without a VNC password (`VNC_ALLOW_NO_PASSWORD=1`) it does not
start either, and the log says why: RDP without a password would hand the store
accounts to anyone who reaches the port.

`RDP_PORT` (3389) is the port inside the container; publish the same one
outside. What crosses is TLS 1.2 or newer (a client that asks for RDP's old
security without TLS is turned away), and of the RDP channels only the
clipboard and the dynamic channel xrdp uses for the display itself (resizing,
and GFX): `docker/xrdp.ini`
refuses disks, printers, sound, smart cards and the rest. The daemon's own log is
`/tmp/xrdp.log` in the container (`docker exec free-game-claimer cat
/tmp/xrdp.log`), never `/data`. Like 6080, **publish 3389 on your LAN or VPN
only, never on the internet**.

If xrdp cannot come up -- it exits at start, it does not listen within 10 s, or
its certificate cannot be written -- the log says `RDP off: …` and the container
goes on with noVNC and the claims: a second way in is not worth a container that
restarts over and over, with the notifier down too. A wrong `RDP_PORT`,
`VNC_PORT`, `RDP_CERT_DIR` or `RDP_LOG` is your own setting, so it stops the
start with the reason, as a wrong `VNC_PASSWORD` does.

**xrdp's version.** The image takes xrdp from Debian **trixie-backports** and
the rest of its packages from trixie: 0.10.7 (`0.10.7-1~bpo13+1`, December
2026), installed with `apt-get install xrdp/trixie-backports` and printed at
build time by `dpkg-query -W xrdp`. 0.10.7 is what makes a client of another
size work: its VNC module confirms a refused resize to xrdp's state machine
instead of leaving it waiting (see above). It also closes the advisories the
Debian changelog names for `0.10.7-1` -- 41 CVEs, among them CVE-2026-54667,
CVE-2026-79922 and CVE-2026-81169 -- which trixie's 0.10.1 does not carry. In
this configuration -- the VNC module pointed at the container's own x11vnc, no
sesman, no chansrv, no `vnc-any`, no NeutrinoRDP proxy, a process per
connection -- several of them were out of reach anyway, but the ones in the
VNC module and the channel handling were not. A rebuild takes whatever
trixie-backports carries by then (the Dockerfile's `apt-get`), so
`docker build` again after a security update; keep the port on your LAN or VPN.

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
| `FGC_BUILD_MISMATCH_DELAY` | Seconds a build mismatch waits before it is relayed (default 300, see [Updating](#updating)) |
| `FGC_RELOAD_RESTART_DELAY` | Seconds the notifier waits, after the popup's reload, for the new background to announce itself before it restarts the browser (default 15, see [Updating](#updating)) |
| `FGC_RELOAD_RESTART_INTERVAL` | Seconds between two browser restarts at the least (default 600) |

Events: `started` (with the version and the image's build number, see
[Updating](#updating)), `claimed` (store and game), `needs_user`
(signed out, captcha, a store that changed, a code to redeem by hand),
`run_finished` (each run's summary) and `reloading` (the popup is about to reload
the extension, which is how the browser comes to run this image's background; see
[Updating](#updating)). A "needs you" for the same store and reason
is repeated at most every 6 hours. A build mismatch (see [Updating](#updating)) is
logged at once and reaches Telegram and the webhook only if it is still there five
minutes later. With no variables set everything still lands in
`docker logs free-game-claimer`: the log always gets **every** event, whatever
`NOTIFY_EVENTS` says. Only the types in `NOTIFY_EVENTS` are relayed, and by default
that leaves out `started` (the extension's background fires it every time the
browser wakes it, which is many times a day), `run_finished` (one per run) and
`reloading` (an update, twice at most). Add them, e.g.
`NOTIFY_EVENTS=claimed,needs_user,run_finished`, if you want them on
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

The notifier also reads the `Host` header and answers `403` to any name but
`127.0.0.1`, `localhost` or `[::1]`. A page whose own name the attacker's DNS
answers with `127.0.0.1` (DNS rebinding) is the same origin as the notifier for the
browser, so it needs no preflight and may send JSON; its `Host` is still its own
name. That matters most for `reloading`, which restarts the browser.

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
games survive.

The browser keeps an unpacked extension's service worker in the profile and does
not register it again on its own, whatever the manifest says (that is what was
measured, below). So the extension puts itself right, in two steps, and the
container takes the second:

1. **The popup reloads the extension.** The popup is a page of the extension and
   its scripts always come from the disk, the image that just started. As it opens
   it asks the background which build it is, and when the answer is another build
   — or no answer at all, which is an older background that does not know the
   question — it writes both builds in the extension's activity log and reloads
   the extension: the same path as the Reload button of the browser's own
   developer mode.
2. **The container starts the browser again.** In this Chromium that reload
   unregisters the older background and leaves the unpacked extension switched
   off (`unsupportedDeveloperExtension`), so the reload on its own would only cost
   you a dead extension until the next start. Before reloading, the popup tells the
   notifier and waits for its answer; the notifier waits 15 seconds for the new
   build's background to announce itself — a Chromium that managed the reload by
   itself would send that, and then nothing more would be needed — and otherwise
   asks the entrypoint to restart the browser (`SIGUSR1`). Chromium is closed
   calmly, so its cookies are written back, and the start that follows registers
   the background on the disk. `chrome.storage.local` survives all of it, so the
   stores switched on, the schedule, the counter and the claimed lists stay:
   nothing to sign in to again.

The price is a few seconds with the browser closed. The tabs come back by
themselves, and a claim run that was going ends there: it continues at the next
scheduled time or with **Claim now**. Two things limit it. A reload closes every
page of the extension, so the popup tab goes with it and the tab that holds the
window is what keeps the browser up (see above), and the popup then has to be
opened again for a second attempt. And a claim run in progress is waited for, up
to 10 minutes, so a reload never cuts one in half. After two reloads of the same
build the extension stops trying and the notifier's alert (below) is what tells
you, since reloading in a loop would only close pages. A restart is asked for at
most once every 10 minutes: a container stuck in a cycle of reloads gets that line
in its log instead of a browser restarted over and over. The popup's reload gets
the same limit as its restart: a second `reloading` inside the 10 minutes is
answered `429`, and the popup, which reloads on a 2xx only, leaves the extension
alone (a reload with no restart after it would switch it off). A `reloading` that
no restart can follow at all — a notifier with no `FGC_ENTRYPOINT_PID`, a system
without `SIGUSR1`, or a popup whose build is not this image's — is answered `409`,
with the reason in the response and in the log. Either way the extension stays as
it is, and the `BUILD MISMATCH` below is then what tells you.

If the notifier does not answer before the reload — it is down, or it refused the
event — nothing is reloaded at all, and the log says so: without the restart the
notifier asks for, a reload would leave the extension switched off, which is worse
than an older background that still claims. The `BUILD MISMATCH` below is then
what tells you.

### A profile from before this image

Everything above starts with the popup, and the popup is opened by the extension's
own background on every start. A background old enough not to do that — one from
before this mechanism, such as an image built before December 2026 on a profile
that has never run a newer one — opens no popup, so nothing compares anything and
the browser goes on with that background. The container's log says so: the
`started` line has no `(code build N)` at all, and `BUILD MISMATCH` explains it.

One command is all that profile needs, from the host:

```bash
docker exec free-game-claimer fgc-open-popup
```

It hands the popup's address to the browser already running (a second start of the
same binary, same profile, same display: Chromium gives the address to the
instance that is up and exits), the popup compares the two builds, and the reload
and the restart follow on their own. Over noVNC it is the same thing by hand: the
puzzle-piece icon in the toolbar, then **Free Game Claimer**. Once.

The command refuses, and says so, unless the browser holds the profile right then
(Chromium's `SingletonLock` names a live process that was started with
`--load-extension`): during a restart there is nobody to hand the address to, and a
start of the binary on its own would become a second browser on the same profile,
without the extension. Try again a few seconds later.

### Why the version carries a build number

The image writes a build number into the extension's manifest: `version`
`4.2.0.200` instead of `4.2.0`, and `version_name` `4.2.0 (docker build 200)`.
The number is the minutes since 2026-01-01T00:00:00Z modulo 65536, worked out in
the build stage, or the value of `FGC_BUILD` if you pin it for a test
(`docker build --build-arg FGC_BUILD=200 -f docker/Dockerfile -t fgc:test .`).
The same source gives the same number, which is what the layer cache already does
for the rest of the build. The store builds are untouched: their manifests still
say `4.2.0`.

The number is what the two sides compare: the entrypoint reads it from the
image's manifest, and the extension's code carries it too (`WXT_DOCKER_BUILD` at
build time), which is how the popup's build and the background's can be told
apart.

### What the log says

The entrypoint's line and the extension's, both ending in the same N:

```
[..] extension 4.2.0.200 (image build 200)
[..] started: Free Game Claimer 4.2.0.200 (code build 200)
```

The first comes once, at the container's start (the entrypoint prints it before
its loop, so a restart of the browser inside the container does not repeat it),
the second from the extension's own background through the notifier (`started`
fires every time the browser wakes the worker). The same N means the browser is
running this image's code. The first start after an update is the other case, and
looks like this:

```
[..] extension 4.2.0.150 (image build 150)                     <- once, at the container's start
[..] started: Free Game Claimer 4.2.0.150 (code build 100)     <- the profile's older background
[..] BUILD MISMATCH: the browser runs the background of code build 100, but this image is build 150: …
[..] BUILD MISMATCH: telling its owner only if it is still there in 5 min (docker/README.md)
[..] reloading: docker: the background runs code build 100, the popup is build 150: reloading the extension (attempt 1 of 2)
[..] reloading: waiting 15 s for the background of this image before the browser is started again (docker/README.md)
[..] restarting Chromium: the extension was reloaded for build 150 and its background did not come back in 15 s; asking the entrypoint to start the browser again, which registers the one in this image (docker/README.md)
[..] restarting Chromium: the extension was reloaded for build 150 and this Chromium registers the new background only at a start (docker/README.md)
[..] closing Chromium so the profile is saved
[..] opening file:///opt/fgc/home/index.html (the tab that holds the window); the extension opens its popup as the second tab
[..] started: Free Game Claimer 4.2.0.150 (code build 150)     <- the restart's background
[..] BUILD MISMATCH cleared: the background was replaced by the one in this image (code build 150); nothing relayed
```

The two `BUILD MISMATCH` lines are the log's, not your phone's: a mismatch that
the reload and the restart fix within five minutes is never relayed. To follow one
update through the log, read it top to bottom: `image build N` (the image that just
started, the only line of its kind), `code build N` (what the browser was running
before), the two `BUILD MISMATCH` lines, the `reloading:` pair, the two
`restarting Chromium:` lines with the `closing Chromium so the profile is saved`
between them, and then `started … (code build N)` with the image's own number,
closed by `BUILD MISMATCH cleared`. The restart shows no `extension …` line of its
own: that one belongs to the container's start. A reload that the browser managed
by itself would show `reloading: the background of this image came back by itself …;
no restart asked` instead, and no restart. The extension's activity log (in a
problem report) has the reload itself:

```
docker: the background runs code build 100, the popup is build 150: reloading the extension (attempt 1 of 2)
```

A profile from before this image has a `started` line with no build at all, and
`BUILD MISMATCH` says the popup was never opened: `docker exec free-game-claimer
fgc-open-popup` is the one step (above).

### If the alert reaches you

A `needs_user` whose store is `Free Game Claimer` means the mismatch outlived the
wait: the browser is still running an older background five minutes after it
started, so the popup never ran the reload, the reload was not taken by the
notifier, or the restart did not put the new background in place. Then:

1. Read the log for the lines above. `started … (code build N)` twice with the
   old N and no `cleared` line means the reload or the restart never ran the new
   background; `reloading: refused (429)` (or `restart: refused`) means a restart
   had already been asked for in the last 10 minutes, and the popup did not
   reload; `reloading: refused (409)` with `FGC_ENTRYPOINT_PID` in it means the
   entrypoint was started in a way this mechanism does not know, and one naming
   the two builds means the popup came from another image.
2. Restart the container (`docker restart free-game-claimer`). Every start opens
   the popup again, which is what asks the background and can reload it.
3. If the two numbers never agree, the extension's activity log over noVNC (the
   popup's report dialog) has the attempts, with the two build numbers, and that
   is what to send with a problem report. An image built without a build number
   checks nothing and says so in the notifier's first lines.

What solves it another way is a new extension **identity**: the popup's address
carries the id, which is the hash of the extension's directory, so a directory per
build (`/opt/fgc/extension/200`, loaded with `--load-extension=$EXTENSION_DIR`)
is loaded as a new extension, with a fresh service worker and the new code in it
(verified on the same profile). The price is that the popup's settings are per
extension id: the stores switched on, the schedule and the claimed lists start
over at every update, while the store sessions in the profile survive. That is why
this image does not do it.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `VNC_PASSWORD is empty, so this desktop would have no password` and the container stops | Set `VNC_PASSWORD`, or `VNC_ALLOW_NO_PASSWORD=1` for a machine only you can reach. The same happens for the example's `change-me` |
| `error: x11vnc (pid …) exited` and the container restarts | Expected: a helper can't be restarted from inside, so the container asks to be built again (see above). If it repeats, `docker logs` has the helper's own reason |
| A `415` in the notifier's log | Something that is not the extension posted to it, and it was dropped: only `application/json` is relayed |
| `Chromium could not use its sandbox` in the log | Expected in a default container: it restarts with `--no-sandbox`. Set `CHROMIUM_NO_SANDBOX=1` to skip the attempt, `0` to forbid it |
| The log repeats `Chromium exited after 0s` | Read `/data/chromium.log` (`docker exec … head -50 /data/chromium.log`) |
| `code 0 after …: most likely its last window was closed` and the run stopped halfway | The tab that holds the window was closed. Leave it open: the run in progress ends with the browser and continues at the next scheduled time or with **Claim now** |
| The container is unhealthy | The healthcheck wants noVNC to answer and Chromium to be alive: `docker logs`, then the log above |
| A tab sits on a captcha | Solve it over noVNC; the claim continues by itself. In this image a tap on the extension's notice at the top of the page hides it |
| The RDP client warns about the certificate | Expected on the first connection: hold its SHA-256 against the `RDP on …` line (`docker logs free-game-claimer \| grep 'RDP on'`). The same one every restart |
| The RDP picture is black, or stops after the first frame while taps still work | Only with xrdp 0.10.1, which this image no longer carries: the client asked for a size other than the desktop's and xrdp never finished that second resize. On 0.10.7 the picture carries on and the desktop is drawn scaled, with borders. If it does not, the client is not this image's problem: `docker exec free-game-claimer grep -E 'Layout from|resize|Clearing' /tmp/xrdp.log` shows each request and whether xrdp answered it |
| Nothing is on 3389 | `RDP_ENABLED=0`, or no `VNC_PASSWORD` to give it, or xrdp could not come up (`RDP off: …`), or the port is not published: the log says which (see [Remote desktop](#remote-desktop-rdp)) |
| `started` has no `(code build N)` and `BUILD MISMATCH` says the popup was never opened | A profile whose background predates this image: `docker exec free-game-claimer fgc-open-popup`, once (see [Updating](#updating)) |
| Nothing is claimed | The popup shows each store's switch, sign-in state and last error. Check the schedule and that the store is on |

## Limitations

- **Publish ports 6080 and 3389 on your LAN or VPN only.** noVNC speaks plain
  HTTP here; put it behind a reverse proxy with TLS, or reach it through an SSH
  tunnel, before it is anywhere else. RDP carries its own TLS, but it is the same
  desktop and the same password: never on the internet.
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
  leave room for that. The image itself is 1.6 GB (xrdp and its VNC module add
  about 6.5 MB of it), and RDP costs about 9 MB of memory while nobody is
  connected, and about 40 MB in all with a client connected (measured with xrdp
  0.10.7: the daemon at 9.1 MB, the process serving the connection at 31.1 MB,
  and the whole container at 402 MiB).
- Built and tested on `linux/amd64`, and built and run on a Raspberry Pi 4 (`linux/arm64`,
  Debian trixie; the build takes about 7 minutes and the image is about 1.65 GB).
  The arm64 image comes from the same base images and packages:
  `docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .`
- There is no published image: build it yourself, on the machine that runs it.
