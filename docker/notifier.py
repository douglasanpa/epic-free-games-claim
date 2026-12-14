#!/usr/bin/env python3
"""Event notifier for the Free Game Claimer Docker image.

The extension's background sends one JSON object per event to
http://127.0.0.1:8765/event (see wxt-dev-wxt/entrypoints/utils/dockerNotify.ts):

    {"type": "started" | "claimed" | "needs_user" | "run_finished",
     "store": "Epic", "title": "...", "message": "...", "url": "..."}

Every event becomes one line on stdout (so `docker logs` shows it). When
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set, it is also sent to Telegram;
when NOTIFY_WEBHOOK_URL is set, the JSON is POSTed there. Only the types in
NOTIFY_EVENTS (default "claimed,needs_user") are relayed: `started` fires every
time the browser wakes the extension's background, and `run_finished` after
every run, which is too chatty for a phone. Nothing else leaves the container,
and no secret is ever printed.

Standard library only: python3 is all the image installs for this.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = int(os.environ.get("NOTIFY_PORT", "8765"))

# "needs you" repeats: a store that stays signed out must not page its owner on
# every run. Same store and reason are quiet for this long.
NEEDS_USER_REPEAT_SECONDS = 6 * 60 * 60

# Telegram's own limit for one message, less room for the ellipsis.
TELEGRAM_MAX_CHARS = 4000

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
WEBHOOK_URL = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()

EVENT_TYPES = ("started", "claimed", "needs_user", "run_finished")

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
    }.get(kind, kind)
    parts = [one_line(event[key]) for key in ("store", "title", "message") if event.get(key)]
    return f"{label}: {': '.join(parts)}" if parts else label


def needs_user_reason(event):
    return one_line(event.get("message") or "needs you", 120)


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


def notify(event):
    """Logs, then relays in the background so the extension never waits."""
    text = describe(event)
    if is_repeat(event):
        log(f"[{now_iso()}] (skipped, said within the last 6 h) {text}")
        return
    log(f"[{now_iso()}] {text}")
    if event.get("type") not in RELAYED_EVENTS:
        return
    payload = dict(event, text=text, at=now_iso())
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        threading.Thread(target=send_telegram, args=(text,), daemon=True).start()
    if WEBHOOK_URL:
        threading.Thread(target=send_webhook, args=(payload,), daemon=True).start()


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
        event = {key: event[key] for key in ("type", "store", "title", "message", "url") if event.get(key)}
        if event.get("type") not in EVENT_TYPES:
            event["type"] = "event"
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
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
