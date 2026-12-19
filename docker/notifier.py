#!/usr/bin/env python3
"""Event notifier for the Free Game Claimer Docker image.

The extension's background sends one JSON object per event to
http://127.0.0.1:8765/event (see wxt-dev-wxt/entrypoints/utils/dockerNotify.ts):

    {"type": "started" | "claimed" | "needs_user" | "run_finished",
     "store": "Epic", "title": "...", "message": "...", "url": "...",
     "build": "200"}

Every event becomes one line on stdout (so `docker logs` shows it). When
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set, it is also sent to Telegram;
when NOTIFY_WEBHOOK_URL is set, the JSON is POSTed there. Only the types in
NOTIFY_EVENTS (default "claimed,needs_user") are relayed: `started` fires every
time the browser wakes the extension's background, and `run_finished` after
every run, which is too chatty for a phone. Nothing else leaves the container,
and no secret is ever printed.

The `started` event also carries the build number of the image its code came
from. Chromium keeps an unpacked extension's service worker registered in the
profile, so a browser can go on running an older background than the image
ships. This notifier knows the image's own build number (the file the Dockerfile
writes) and, when the two differ, says so in the log at once but lets its owner
know only if the mismatch is still there BUILD_MISMATCH_DELAY_SECONDS later: the
popup's reload of the extension may be about to fix it, and a notice about it
would be noise (docker/README.md).

That reload arrives here as a `reloading` event (dockerBackgroundCheck.ts),
because a reload on its own is only half of it: in this Chromium it unregisters
the older background and leaves the unpacked extension switched off until the
next start, so the browser has to start again for the image's background to be
registered (measured). The notifier waits FGC_RELOAD_RESTART_DELAY seconds for a
`started` carrying this image's build -- one is what a browser that manages the
reload by itself would send, and then nothing more is needed -- and otherwise
asks the container's entrypoint (FGC_ENTRYPOINT_PID, SIGUSR1) to restart the
browser. At most one restart every FGC_RELOAD_RESTART_INTERVAL seconds.
`reloading` is not relayed by default (NOTIFY_EVENTS). The popup reloads the
extension on a 2xx only, so a `reloading` that no restart can follow here (no
FGC_ENTRYPOINT_PID, no SIGUSR1, a popup of another build than this image's, or a
restart less than the interval ago) is answered 409 or 429 instead: the extension
is better left as it is than reloaded into a switched-off state.

Standard library only: python3 is all the image installs for this.
"""

import json
import os
import signal
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = int(os.environ.get("NOTIFY_PORT", "8765"))

# The build number the image was built with (see docker/Dockerfile): written
# beside the extension, and compared with what `started` says (see
# report_build_mismatch). FGC_BUILD_FILE points it somewhere else, for tests.
BUILD_FILE = os.environ.get("FGC_BUILD_FILE", "").strip() or "/opt/fgc/build"

# The store this notifier files its own notice under.
BUILD_ALERT_STORE = "Free Game Claimer"


# "needs you" repeats: a store that stays signed out must not page its owner on
# every run. Same store and reason are quiet for this long.
NEEDS_USER_REPEAT_SECONDS = 6 * 60 * 60

def read_mismatch_delay(raw):
    """Seconds a build mismatch has to last before its owner hears about it
    (see note_build_mismatch). A value that is not a number of seconds keeps the
    default: a typo must not cost the container its notifier."""
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return 300.0
    return seconds if seconds >= 0 else 300.0


# The popup reloads the extension when the background is an older build (see
# dockerBackgroundCheck.ts), and the new background is up seconds later, so a
# mismatch that is gone by then was that reload. FGC_BUILD_MISMATCH_DELAY sets
# the wait in seconds, for tests.
BUILD_MISMATCH_DELAY_SECONDS = read_mismatch_delay(os.environ.get("FGC_BUILD_MISMATCH_DELAY"))


def read_seconds(raw, default):
    """`raw` as a number of seconds, or `default` for anything else: a typo in
    an environment variable must not cost the container its notifier."""
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return float(default)
    return seconds if seconds >= 0 else float(default)


# How long the notifier waits, after the popup's reload, for the background of
# this image to announce itself before it asks for a browser restart (see
# check_reload). FGC_RELOAD_RESTART_DELAY sets it in seconds, for tests.
RESTART_DELAY_SECONDS = read_seconds(os.environ.get("FGC_RELOAD_RESTART_DELAY"), 15)

# At most one browser restart in this long, so a container stuck in a cycle of
# reloads cannot restart the browser over and over. FGC_RELOAD_RESTART_INTERVAL
# sets it in seconds, for tests.
RESTART_INTERVAL_SECONDS = read_seconds(os.environ.get("FGC_RELOAD_RESTART_INTERVAL"), 10 * 60)

# The entrypoint's pid: it exports FGC_ENTRYPOINT_PID and traps SIGUSR1, which
# interrupts its wait and makes it start the browser again (docker/entrypoint.sh).
def read_pid(raw):
    try:
        pid = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return pid if pid > 0 else 0


ENTRYPOINT_PID = read_pid(os.environ.get("FGC_ENTRYPOINT_PID"))

# Windows has no SIGUSR1, and the tests run there too. The container is Linux.
RESTART_SIGNAL = getattr(signal, "SIGUSR1", None)

# Telegram's own limit for one message, less room for the ellipsis.
TELEGRAM_MAX_CHARS = 4000

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
WEBHOOK_URL = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()

EVENT_TYPES = ("started", "claimed", "needs_user", "run_finished", "reloading")

# The types that go to Telegram and the webhook (stdout gets them all).
DEFAULT_NOTIFY_EVENTS = "claimed,needs_user"


def parse_notify_events(raw):
    """'claimed, needs_user' -> {'claimed', 'needs_user'}; 'all' or '*' is every
    type. Blank means the default."""
    names = [name.strip().lower() for name in (raw or "").split(",")]
    names = [name for name in names if name]
    if not names:
        names = DEFAULT_NOTIFY_EVENTS.split(",")
    if "all" in names or "*" in names:
        return set(EVENT_TYPES)
    return set(names)


RELAYED_EVENTS = parse_notify_events(os.environ.get("NOTIFY_EVENTS"))

# (store, reason) -> time.monotonic() of the last one sent. Lost on restart,
# which at worst repeats one notice.
_last_needs_user = {}
_lock = threading.Lock()

# The build mismatch waiting out BUILD_MISMATCH_DELAY_SECONDS, as the alert it
# will relay (None when nothing is waiting). A `started` whose build is this
# image's clears it: that is the popup's reload, the mismatch over.
_pending_mismatch = {"alert": None}

# The popup's reload waiting out RESTART_DELAY_SECONDS, as a unique dict
# {"build": ...} (None when nothing is waiting). Checked by object identity in
# wait_out_reload so a superseded timer for the same build cannot fire a newer
# wait early. A `started` whose build is this image's clears it: the reload put
# the new background in place by itself.
_pending_reload = {"current": None}

# time.monotonic() of the last restart asked for (see ask_for_restart).
_last_restart = {"at": None}


def log(line):
    print(line, flush=True)


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def one_line(text, limit=400):
    """A single line, so one event is one log line."""
    plain = " ".join(str(text).split())
    return plain if len(plain) <= limit else plain[: limit - 1] + "\u2026"


def describe(event):
    """The event as one sentence: 'claimed: Epic: Some Game'. Every part goes
    through one_line: a store or a title is a store's own text, and one with a
    newline in it would forge lines in `docker logs`."""
    kind = event.get("type", "event")
    label = {
        "started": "started",
        "claimed": "claimed",
        "needs_user": "needs you",
        "run_finished": "run finished",
        "reloading": "reloading",
    }.get(kind, kind)
    parts = [one_line(event[key]) for key in ("store", "title", "message") if event.get(key)]
    return f"{label}: {': '.join(parts)}" if parts else label


def needs_user_reason(event):
    return one_line(event.get("message") or "needs you", 120)


def read_build_id(path):
    """The build number in `path`, or "" when there is none: an image built
    without one, or a file this cannot read."""
    try:
        with open(path, encoding="utf-8") as handle:
            return one_line(handle.read(), 32)
    except OSError:
        return ""


# Read once: the image under a running container does not change.
IMAGE_BUILD = read_build_id(BUILD_FILE)


def build_suffix(event):
    """'(code build 200)' for the event that says which build its code is: a
    `started` carries it (see dockerNotify.ts), no other event does."""
    build = event.get("build")
    if event.get("type") != "started" or not build:
        return ""
    return f" (code build {one_line(build, 32)})"


def build_mismatch_event(event):
    """The 'needs you' for a browser running other code than this image
    shipped, or None. Only `started` says which build its code is; with no
    image build number there is nothing to compare (no file, no check)."""
    if event.get("type") != "started" or not IMAGE_BUILD:
        return None
    build = one_line(event.get("build") or "", 32)
    if build == IMAGE_BUILD:
        return None
    if build:
        running = f"the browser runs the background of code build {build}"
        # What to do: the reload and the restart of this image were not enough.
        fix = ("Restart the container; if the two still disagree, the browser is not taking this "
               "image's code and docker/README.md has what to check")
    else:
        # The background of a profile from before this image: it does not know
        # the question, and nothing has asked it either, because a background
        # that old does not open the popup by itself. One popup is all it takes.
        running = ("the browser did not say which build its background is, so the profile's background "
                   "predates this image and its popup was never opened")
        fix = ("open the popup once with `docker exec <container> fgc-open-popup`, or over noVNC, and "
               "this image's background comes in by itself (docker/README.md)")
    return {
        "type": "needs_user",
        "store": BUILD_ALERT_STORE,
        "message": f"{running}, but this image is build {IMAGE_BUILD}: {fix}",
    }


def is_repeat(event):
    """True for a 'needs you' already sent for this store and reason recently."""
    if event.get("type") != "needs_user":
        return False
    key = (str(event.get("store", "")), needs_user_reason(event))
    with _lock:
        last = _last_needs_user.get(key)
        if last is not None and time.monotonic() - last < NEEDS_USER_REPEAT_SECONDS:
            return True
        _last_needs_user[key] = time.monotonic()
    return False


def describe_error(error):
    """No URL, no token: only what went wrong."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        return f"connection failed ({type(error.reason).__name__})"
    return type(error).__name__


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    # Telegram answers 400 to anything longer than 4096 characters; a run's
    # summary with every store in it can reach that.
    if len(text) > TELEGRAM_MAX_CHARS:
        text = text[: TELEGRAM_MAX_CHARS - 1] + "\u2026"
    body = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "disable_web_page_preview": True,
    }).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
    except Exception as error:  # never let a notice break the notifier
        log(f"telegram: not sent ({describe_error(error)})")


def send_webhook(payload):
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(WEBHOOK_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
    except Exception as error:
        log(f"webhook: not sent ({describe_error(error)})")


def relay(event, text):
    """Telegram and the webhook, when the event's type is one of the relayed
    ones. Nothing waits for either."""
    if event.get("type") not in RELAYED_EVENTS:
        return
    payload = dict(event, text=text, at=now_iso())
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        threading.Thread(target=send_telegram, args=(text,), daemon=True).start()
    if WEBHOOK_URL:
        threading.Thread(target=send_webhook, args=(payload,), daemon=True).start()


def delay_label(seconds):
    """'5 min' for a whole number of minutes, '90 s' otherwise: how long the
    mismatch waits, as the log says it."""
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)} min"
    return f"{seconds:g} s"


def wait_out_mismatch(alert):
    """Sleeps the wait, then relays `alert` once if it is still the one waiting:
    a mismatch that a reload of the extension cleared never reaches anyone."""
    time.sleep(BUILD_MISMATCH_DELAY_SECONDS)
    with _lock:
        if _pending_mismatch["alert"] is not alert:
            return
        _pending_mismatch["alert"] = None
    text = describe(alert)
    if is_repeat(alert):
        log(f"[{now_iso()}] (skipped, said within the last 6 h) {text}")
        return
    log(f"[{now_iso()}] BUILD MISMATCH after {delay_label(BUILD_MISMATCH_DELAY_SECONDS)}: "
        f"still the older background, telling its owner: {alert['message']}")
    relay(alert, text)


def note_build_mismatch(alert):
    """One loud line in the log now; the notice an ordinary 'needs you' gets
    (Telegram, the webhook, with the same 6 h limit) only once the mismatch has
    outlived BUILD_MISMATCH_DELAY_SECONDS. Another one while one waits says
    nothing new: the waiting one is the same problem."""
    with _lock:
        if _pending_mismatch["alert"] is not None:
            return
        _pending_mismatch["alert"] = alert
    log(f"[{now_iso()}] BUILD MISMATCH: {alert['message']}")
    log(f"[{now_iso()}] BUILD MISMATCH: telling its owner only if it is still there in "
        f"{delay_label(BUILD_MISMATCH_DELAY_SECONDS)} (docker/README.md)")
    threading.Thread(target=wait_out_mismatch, args=(alert,), daemon=True).start()


def clear_build_mismatch(event):
    """A `started` whose build is this image's: whatever mismatch was waiting is
    over, because the popup reloaded the extension and the new background is up
    (see dockerBackgroundCheck.ts). Nothing is relayed."""
    with _lock:
        alert = _pending_mismatch["alert"]
        if alert is None:
            return
        _pending_mismatch["alert"] = None
    log(f"[{now_iso()}] BUILD MISMATCH cleared: the background was replaced by the one in this "
        f"image (code build {one_line(event.get('build') or '', 32)}); nothing relayed")


def check_build(event):
    """Which build the browser's background is, against this image's own."""
    if event.get("type") != "started":
        return
    alert = build_mismatch_event(event)
    if alert:
        note_build_mismatch(alert)
    else:
        clear_build_mismatch(event)
        clear_pending_reload(event)


def ask_for_restart(build):
    """Asks the entrypoint to start the browser again, which is what registers
    the background on the disk once the popup's reload has unregistered it (see
    check_reload). At most one restart per RESTART_INTERVAL_SECONDS; a refusal is
    a line in the log, and so is a request that could not be sent."""
    with _lock:
        last = _last_restart["at"]
        if last is not None and time.monotonic() - last < RESTART_INTERVAL_SECONDS:
            log(f"[{now_iso()}] restart: refused, the browser was restarted less than "
                f"{delay_label(RESTART_INTERVAL_SECONDS)} ago (docker/README.md)")
            return
        _last_restart["at"] = time.monotonic()
    log(f"[{now_iso()}] restarting Chromium: the extension was reloaded for build {build} and its background "
        f"did not come back in {delay_label(RESTART_DELAY_SECONDS)}; asking the entrypoint to start the "
        "browser again, which registers the one in this image (docker/README.md)")
    if not ENTRYPOINT_PID:
        log(f"[{now_iso()}] restart: FGC_ENTRYPOINT_PID is not set, so nothing was asked; restart the "
            "container by hand (docker/README.md)")
        return
    if RESTART_SIGNAL is None:
        log(f"[{now_iso()}] restart: this system has no SIGUSR1, so nothing was asked; restart the "
            "container by hand (docker/README.md)")
        return
    try:
        os.kill(ENTRYPOINT_PID, RESTART_SIGNAL)
    except OSError as error:
        log(f"[{now_iso()}] restart: the request could not be sent ({describe_error(error)}); restart the "
            "container by hand (docker/README.md)")


def wait_out_reload(pending):
    """Sleeps RESTART_DELAY_SECONDS, then asks for the restart unless the
    background of this image came back meanwhile."""
    time.sleep(RESTART_DELAY_SECONDS)
    with _lock:
        if _pending_reload["current"] is not pending:
            return
        _pending_reload["current"] = None
    ask_for_restart(pending["build"])


def check_reload(event):
    """The popup is about to reload the extension, because the browser runs an
    older background (dockerBackgroundCheck.ts). That reload unregisters the old
    service worker and, in this Chromium, also leaves the unpacked extension
    switched off, so a new browser start is what registers the image's background
    (measured, docker/README.md). The wait is what a browser that manages the
    reload by itself would use: its `started` arrives well inside it. Only a
    `reloading` refuses_reload let through gets here: one that this notifier
    could not answer with a restart never reloads the extension at all."""
    if event.get("type") != "reloading":
        return
    pending = {"build": one_line(event.get("build") or "", 32)}
    with _lock:
        if _pending_reload["current"] is not None:
            return
        _pending_reload["current"] = pending
    log(f"[{now_iso()}] reloading: waiting {delay_label(RESTART_DELAY_SECONDS)} for the background of this "
        "image before the browser is started again (docker/README.md)")
    threading.Thread(target=wait_out_reload, args=(pending,), daemon=True).start()


def clear_pending_reload(event):
    """A `started` whose build is this image's: the reload put the new background
    in place by itself, so no restart is needed."""
    with _lock:
        pending = _pending_reload["current"]
        if pending is None:
            return
        _pending_reload["current"] = None
    log(f"[{now_iso()}] reloading: the background of this image came back by itself (code build "
        f"{one_line(event.get('build') or '', 32)}); no restart asked")


def refuses_reload(event):
    """The answer to a `reloading` that no browser restart can follow, as
    (status, reason), or None for the 2xx that lets the popup reload.

    The popup reloads the extension only on a 2xx, because a reload with no
    restart after it leaves the extension switched off until the next start
    (docker/README.md), so a reload this notifier could not answer for is
    refused instead of logged and forgotten: with no FGC_ENTRYPOINT_PID or no
    SIGUSR1 there is nobody to ask for the restart, and a popup of another build
    than this image's is not a reload a restart here would put in place (both
    409). A restart asked for less than RESTART_INTERVAL_SECONDS ago would be
    refused by ask_for_restart, which is the 429 this always answered; a reload
    already waiting for its restart covers this one too."""
    if event.get("type") != "reloading":
        return None
    build = one_line(event.get("build") or "", 32)
    if IMAGE_BUILD and build != IMAGE_BUILD:
        reason = (f"the popup says code build {build or 'nothing'}, but this image is build {IMAGE_BUILD}: "
                  "the restart this notifier asks for would not put that code in place")
        status = 409
    elif not ENTRYPOINT_PID:
        reason = ("the entrypoint cannot be asked for the browser restart the reload needs "
                  "(FGC_ENTRYPOINT_PID is not set)")
        status = 409
    elif RESTART_SIGNAL is None:
        reason = ("this system has no SIGUSR1, so the entrypoint cannot be asked for the browser restart "
                  "the reload needs")
        status = 409
    else:
        with _lock:
            last = _last_restart["at"]
            if _pending_reload["current"] is not None or last is None:
                return None
            if time.monotonic() - last >= RESTART_INTERVAL_SECONDS:
                return None
        reason = (f"the browser was restarted less than {delay_label(RESTART_INTERVAL_SECONDS)} ago and a "
                  "reload without a restart would leave the extension switched off")
        status = 429
    log(f"[{now_iso()}] reloading: refused ({status}): {reason}; the popup is told not to reload "
        "(docker/README.md)")
    return status, reason


def notify(event):
    """Logs, then relays in the background so the extension never waits."""
    text = describe(event) + build_suffix(event)
    if is_repeat(event):
        log(f"[{now_iso()}] (skipped, said within the last 6 h) {text}")
        return
    log(f"[{now_iso()}] {text}")
    relay(event, text)
    check_build(event)
    check_reload(event)


def is_json_content_type(value):
    """`application/json`, with or without `; charset=...`: anything else is
    refused (415). A page in the browser can post a form or `text/plain` to
    loopback without a preflight, so requiring JSON is what stops a store's own
    page, or an ad in it, from forging a `claimed`. The extension asks for JSON
    (see dockerNotify.ts), which a page cannot send without a preflight this
    server never answers."""
    if not value:
        return False
    kind = value.split(";")[0].strip().lower()
    return kind == "application/json"


# The names this notifier is reached by. The extension always posts to
# 127.0.0.1 (see dockerNotify.ts); a request that names another host is a page
# whose own name an attacker's DNS answered with 127.0.0.1 (DNS rebinding):
# the browser then treats the notifier as that page's own origin, so there is no
# preflight to refuse it and a JSON body is allowed. The Host header is what
# such a page cannot change.
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def is_local_host(value):
    """True for a Host header that names this machine's loopback (any port), and
    for no header at all (an HTTP/1.0 client; a browser always sends one)."""
    if value is None:
        return True
    host = value.strip().lower()
    if host.startswith("["):
        host = host.split("]")[0] + "]"
    else:
        host = host.split(":")[0]
    return host in LOCAL_HOSTS


class Handler(BaseHTTPRequestHandler):
    # One line per request is noise next to the events themselves.
    def log_message(self, fmt, *args):
        pass

    def _reply(self, code, body):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # For a quick check from inside the container.
        self._reply(200, "free game claimer notifier\n")

    def do_POST(self):
        if self.path.split("?")[0] != "/event":
            self._reply(404, "not found\n")
            return
        # Before anything is read: see LOCAL_HOSTS.
        if not is_local_host(self.headers.get("Host")):
            self._reply(403, "host not allowed\n")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
        # Before looking at the body: only the extension's JSON, nothing a page
        # could send without a preflight (see is_json_content_type).
        if not is_json_content_type(self.headers.get("Content-Type")):
            self._reply(415, "content-type must be application/json\n")
            return
        try:
            event = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._reply(400, "bad json\n")
            return
        if not isinstance(event, dict):
            self._reply(400, "bad event\n")
            return
        event = {key: event[key] for key in ("type", "store", "title", "message", "url", "build") if event.get(key)}
        if event.get("type") not in EVENT_TYPES:
            event["type"] = "event"
        # A reload no restart can follow is not welcome: it would leave the
        # extension switched off (see refuses_reload).
        refusal = refuses_reload(event)
        if refusal:
            status, reason = refusal
            self._reply(status, reason + "\n")
            return
        # Answered before the relays: the extension's fetch must never wait on
        # Telegram.
        self._reply(200, "ok\n")
        notify(event)


def main():
    quiet = []
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        quiet.append("Telegram")
    if not WEBHOOK_URL:
        quiet.append("webhook")
    relayed = [kind for kind in EVENT_TYPES if kind in RELAYED_EVENTS]
    unknown = sorted(RELAYED_EVENTS - set(EVENT_TYPES))
    log(f"notifier listening on http://{HOST}:{PORT}/event"
        + (f" (no {' or '.join(quiet)} configured, stdout only)" if quiet else ""))
    log("relayed to Telegram/webhook: " + (", ".join(relayed) or "nothing")
        + " (NOTIFY_EVENTS); every event goes to the log")
    if unknown:
        log(f"NOTIFY_EVENTS: unknown type(s) ignored: {', '.join(unknown)}")
    log(f"build check: image build {IMAGE_BUILD}" if IMAGE_BUILD
        else f"build check: no build number in {BUILD_FILE}, nothing to compare")
    if IMAGE_BUILD:
        log(f"build check: a mismatch waits {delay_label(BUILD_MISMATCH_DELAY_SECONDS)} for the "
            "popup's reload before its owner hears about it")
    log(f"reload: the browser is started again {delay_label(RESTART_DELAY_SECONDS)} after the popup's "
        f"reload, at most once every {delay_label(RESTART_INTERVAL_SECONDS)}"
        + ("" if ENTRYPOINT_PID and RESTART_SIGNAL else
           " (the entrypoint cannot be asked here: FGC_ENTRYPOINT_PID unset or no SIGUSR1)"))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
