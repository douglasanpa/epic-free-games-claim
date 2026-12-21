#!/usr/bin/env bash
# Free Game Claimer in a container: a virtual X display, a VNC/noVNC view of it
# (to sign in to the stores and pass a captcha), the notifier, and Chromium
# loading the built extension. Headed on purpose: Epic answers headless
# browsers with 403. See docker/README.md.
#
# Everything stays in this container: the profile (cookies, settings) lives in
# $DATA_DIR, so a restart keeps the sessions.
set -uo pipefail

# Nothing this container writes is meant for anyone else: the profile holds the
# store sessions. 077 keeps the files it creates for its owner alone (a /data
# bind mount made before this needs `chmod 700 data`, see docker/README.md).
umask 077

WIDTH="${WIDTH:-1366}"
HEIGHT="${HEIGHT:-768}"
DEPTH="${DEPTH:-24}"
export DISPLAY="${DISPLAY:-:99}"
DATA_DIR="${DATA_DIR:-/data}"
PROFILE_DIR="$DATA_DIR/profile"
CHROMIUM_LOG="$DATA_DIR/chromium.log"
EXTENSION_DIR="${EXTENSION_DIR:-/opt/fgc/extension}"
# The tab that holds the browser's window (see the loop below): a page this
# script writes on every start. /opt/fgc is the image's own directory, owned by
# fgc and writable by the account the browser runs as; /data is the profile and
# nothing here writes to it. HOLDER_DIR points it somewhere else.
HOLDER_DIR="${HOLDER_DIR:-/opt/fgc/home}"
HOLDER_FILE="$HOLDER_DIR/index.html"
# The build number the image was built with (docker/Dockerfile writes it beside
# the extension). FGC_BUILD_FILE points it somewhere else, as the notifier's own
# FGC_BUILD_FILE does.
BUILD_FILE="${FGC_BUILD_FILE:-/opt/fgc/build}"
NOVNC_DIR="${NOVNC_DIR:-/opt/fgc/novnc}"
NOVNC_PORT="${NOVNC_PORT:-6080}"
VNC_PORT="${VNC_PORT:-5900}"
# The second way in to the same desktop (docker/README.md): xrdp speaking RDP
# to a native client -- the Windows App on a phone, which zooms and pans the
# desktop on the phone itself -- and libvnc.so speaking VNC to the x11vnc above.
# RDP_ENABLED=0 leaves only noVNC.
RDP_ENABLED="${RDP_ENABLED:-1}"
RDP_PORT="${RDP_PORT:-3389}"
# The certificate and its key live in the profile's volume, so the client is
# asked to accept one certificate and sees the same one after every restart.
RDP_CERT_DIR="${RDP_CERT_DIR:-$DATA_DIR/xrdp}"
# The daemon's own files, on the image's side: the template of docker/xrdp.ini
# filled in on every start, and the config xrdp reads from there (--config).
# /opt/fgc belongs to fgc; /etc does not, and the container never has root.
RDP_DIR="${RDP_DIR:-/opt/fgc/xrdp}"
RDP_TEMPLATE="${RDP_TEMPLATE:-/opt/fgc/xrdp.ini.template}"
RDP_LOG="${RDP_LOG:-/tmp/xrdp.log}"
NOTIFY_PORT="${NOTIFY_PORT:-8765}"
CHROMIUM_BIN="${CHROMIUM_BIN:-chromium}"
# A browser that dies sooner than this is reported as a failure (a sandbox or
# display problem), not as a normal restart. A browser that lived longer and
# exited with code 0 most likely lost its last window (see the loop below).
SHORT_LIFE_SECONDS=10
# The browser's own log, rotated to $CHROMIUM_LOG.1 on each start once it is
# this big: a restart loop on a Raspberry Pi's SD card fills the disk fast.
CHROMIUM_LOG_MAX_BYTES=$((10 * 1024 * 1024))

STOPPING=0
# Set when the notifier asked for a browser restart (SIGUSR1, see
# request_restart): the extension was reloaded for a new build and the background
# on the disk is only registered by a new start (docker/README.md).
RESTART_REQUESTED=0
RESTART_BUILD=""
# Set when Chromium refused to start with its sandbox (a container without
# CAP_SYS_ADMIN, which is the default): the next attempts use --no-sandbox.
# CHROMIUM_NO_SANDBOX skips the attempt entirely (1) or forbids the fallback
# (0); unset tries the sandbox first.
SANDBOX_FALLBACK=0
CHROMIUM_PID=""
XVFB_PID=""
OPENBOX_PID=""
X11VNC_PID=""
WEBSOCKIFY_PID=""
NOTIFIER_PID=""
RDP_PID=""
# 1 once start_vnc has a password in /tmp/x11vnc.pass: RDP uses the same one,
# and start_rdp refuses to run without it.
VNC_HAS_PASSWORD=0
# The pid wait_for_exit saw go; WATCHED_PIDS is the helpers it watches.
WENT_PID=""
WATCHED_PIDS=()

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }
die() { log "error: $*"; exit 1; }

# The build number in $BUILD_FILE, or nothing: the image's own, which the
# notifier compares with what the browser's background says it is.
image_build() {
  [ -f "$BUILD_FILE" ] || return 0
  tr -d '[:space:]' <"$BUILD_FILE" 2>/dev/null
}

# The tab that holds the browser's window (see the loop below), written on every
# start because the popup's address carries the extension id, which follows
# EXTENSION_DIR. A page of the browser's own, not of the extension: neither a
# claim tab closing itself nor a reload of the extension (which closes every page
# of the extension) can take the window with it.
write_holder_page() {
  local popup_url="$1"
  mkdir -p "$HOLDER_DIR" || die "cannot write the holder page in $HOLDER_DIR"
  cat >"$HOLDER_FILE" <<HTML
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>Free Game Claimer</title>
    <style>
      html { font-family: system-ui, sans-serif; background: #1b1b1f; color: #e8e8ea; }
      body { margin: 0; padding: 3rem 2rem; line-height: 1.5; }
      h1 { font-size: 1.5rem; margin: 0 0 1rem; }
      a { color: #7db6ff; }
      p { max-width: 34rem; }
      code { background: #2a2a31; padding: 0 .25rem; border-radius: 3px; }
    </style>
  </head>
  <body>
    <h1>Free Game Claimer</h1>
    <p>
      Leave this tab open. It holds the browser's window: a claim run in progress
      ends with the window, and nothing resumes it by itself.
    </p>
    <p><a href="$popup_url" id="popup">Open the extension's popup</a></p>
    <p>
      The popup is this browser's second tab on every start, and its icon is in the
      toolbar. If the link above does nothing, paste <code>$popup_url</code> in the
      address bar.
    </p>
    <script>
      // A plain link from a file:// page is refused (Chromium lands on
      // chrome-extension://invalid/); window.open from the click is not.
      document.getElementById("popup").addEventListener("click", (event) => {
        event.preventDefault();
        window.open("$popup_url", "_blank");
      });
    </script>
  </body>
</html>
HTML
  log "holder page written to $HOLDER_FILE"
}

# The id Chromium gives an unpacked extension: the first 32 hex digits of the
# absolute path's SHA-256, with each digit shifted into a-p.
extension_id() {
  python3 - "$EXTENSION_DIR" <<'PY'
import hashlib
import sys

digest = hashlib.sha256(sys.argv[1].encode()).hexdigest()[:32]
print(''.join(chr(ord('a') + int(digit, 16)) for digit in digest))
PY
}

# What the image shipped, and which build of it. Chromium keeps the script of an
# unpacked extension's service worker in the profile, so the browser can go on
# running the first installation's background; the popup reloads the extension
# when its own build and the background's differ (dockerBackgroundCheck.ts), and
# the notifier's "started ... (code build N)" is the other half: same N as this
# line, the browser runs this image (docker/README.md).
log_extension_version() {
  local version build
  version=$(python3 - "$EXTENSION_DIR/manifest.json" <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        print(json.load(handle).get("version", "?"))
except Exception:
    print("?")
PY
)
  build=""
  if [ -f "$BUILD_FILE" ]; then
    build=$(image_build)
  fi
  if [ -n "$build" ]; then
    log "extension $version (image build $build)"
  else
    log "extension $version (no image build number)"
  fi
}

# Calm on purpose: the browser writes its cookies back before it goes, so the
# owner's sessions survive the restart.
close_chromium() {
  [ -n "$CHROMIUM_PID" ] && kill -0 "$CHROMIUM_PID" 2>/dev/null || return 0
  log "closing Chromium so the profile is saved"
  kill -TERM "$CHROMIUM_PID" 2>/dev/null
  for _ in $(seq 1 40); do
    kill -0 "$CHROMIUM_PID" 2>/dev/null || return 0
    sleep 0.5
  done
  if kill -0 "$CHROMIUM_PID" 2>/dev/null; then
    log "Chromium did not close in 20 s; killing it"
    kill -KILL "$CHROMIUM_PID" 2>/dev/null
  fi
}

# The exit code is the container's: 0 for the stop signals, non-zero when
# something it needs died, so `restart: unless-stopped` builds the stack again.
shutdown() {
  local code="${1:-0}"
  [ "$STOPPING" = "1" ] && return
  STOPPING=1
  log "stopping"
  close_chromium
  for pid in "$RDP_PID" "$NOTIFIER_PID" "$WEBSOCKIFY_PID" "$X11VNC_PID" "$OPENBOX_PID" "$XVFB_PID"; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null
  done
  log "stopped"
  exit "$code"
}
trap 'shutdown 0' SIGTERM SIGINT

# The notifier's request for a browser restart (docker/notifier.py sends SIGUSR1
# once the popup's reload of the extension did not bring the image's background
# back by itself). A signal handler can only raise the flag: SIGUSR1 interrupts
# `wait` (see wait_for_exit), so the loop below reads it at once.
request_restart() {
  RESTART_REQUESTED=1
  RESTART_BUILD=$(image_build)
}
trap 'request_restart' SIGUSR1

start_display() {
  local number="${DISPLAY#:}"
  # This container owns the display. A lock and a socket left in its writable
  # layer by the previous run (a restart after a kill, or Xvfb cut off before
  # it cleaned up) make Xvfb refuse to start ("Server is already active") when
  # the old pid is taken by another process, and the socket would pass the
  # wait below as if the new server were up.
  rm -f "/tmp/.X${number}-lock" "/tmp/.X11-unix/X${number}"
  log "Xvfb on $DISPLAY, ${WIDTH}x${HEIGHT}x${DEPTH}"
  Xvfb "$DISPLAY" -screen 0 "${WIDTH}x${HEIGHT}x${DEPTH}" -nolisten tcp +extension RANDR &
  XVFB_PID=$!
  for _ in $(seq 1 50); do
    kill -0 "$XVFB_PID" 2>/dev/null || die "Xvfb exited (see the log above)"
    [ -e "/tmp/.X11-unix/X$number" ] && return 0
    sleep 0.2
  done
  die "Xvfb did not come up on $DISPLAY"
}

start_window_manager() {
  # Without one, Chromium's window has no decorations and dialogs can land
  # behind it; openbox is the smallest one that behaves.
  openbox --sm-disable &
  OPENBOX_PID=$!
  log "openbox started"
}

start_vnc() {
  local auth=()
  local password="${VNC_PASSWORD:-}"
  # The example's password is in the README for everyone to read: refusing it
  # is the only way it can't end up guarding someone's signed-in stores.
  if [ "$password" = "change-me" ]; then
    die "VNC_PASSWORD is the example's 'change-me', which anyone can read: set a password of your own (docker/README.md)"
  fi
  if [ -z "$password" ]; then
    if [ "${VNC_ALLOW_NO_PASSWORD:-}" != "1" ]; then
      die "VNC_PASSWORD is empty, so this desktop would have no password: anyone who reaches port $NOVNC_PORT would get the store accounts. Set VNC_PASSWORD, or VNC_ALLOW_NO_PASSWORD=1 to run an open desktop on a network you trust (docker/README.md)"
    fi
    log "================================================================"
    log " WARNING: VNC_PASSWORD is empty, so this desktop has NO password."
    log " Anyone who can reach port $NOVNC_PORT gets your store accounts."
    log " Set VNC_PASSWORD and drop VNC_ALLOW_NO_PASSWORD, and publish the"
    log " port on your LAN or VPN only."
    log "================================================================"
  else
    if [ "${#password}" -gt 8 ]; then
      log "note: VNC uses only the first 8 characters of VNC_PASSWORD"
    fi
    # The VNC protocol's own obfuscated form, in the container's /tmp.
    if ! x11vnc -storepasswd "$password" /tmp/x11vnc.pass >/dev/null 2>&1; then
      die "could not store VNC_PASSWORD"
    fi
    auth=(-rfbauth /tmp/x11vnc.pass)
    VNC_HAS_PASSWORD=1
    # Nothing started from here on has any use for the secret in its
    # environment (and the browser is started without it besides).
    unset VNC_PASSWORD
  fi
  # -localhost: the VNC port itself stays closed; noVNC/websockify is the way in.
  x11vnc -display "$DISPLAY" -localhost -forever -shared -rfbport "$VNC_PORT" \
    -noxdamage -repeat "${auth[@]}" >/tmp/x11vnc.log 2>&1 &
  X11VNC_PID=$!
  log "x11vnc on 127.0.0.1:$VNC_PORT"
}

# True when $1 (a certificate) and $2 (its key) are a pair xrdp can use: both
# parse, and the key is the one the certificate was made for. Non-empty is not
# enough: openssl exits 0 on a full disk and leaves a cut-off file, a power cut
# does the same to a file just written, and xrdp only reads the pair when the
# first client connects -- long after "RDP on" was logged -- and then every
# handshake fails with nothing in this log to say why.
rdp_cert_ok() {
  local cert_pub key_pub
  [ -s "$1" ] && [ -s "$2" ] || return 1
  cert_pub=$(openssl x509 -in "$1" -noout -pubkey 2>/dev/null) || return 1
  key_pub=$(openssl pkey -in "$2" -pubout 2>/dev/null) || return 1
  [ -n "$cert_pub" ] && [ "$cert_pub" = "$key_pub" ]
}

# The template is filled in with sed s|a|b|: in the replacement, | ends it, & is
# the match, \ starts an escape and a line break adds a line of its own, so a
# path with one of them either breaks the file (a certificate path that reads
# /data/a__CERT_DIR__b) or writes configuration of its own.
rdp_template_value() {
  case "$2" in
    *'|'*|*'&'*|*'\'*|*$'\n'*|*$'\r'*)
      die "$1 has a character the xrdp.ini template cannot hold (| & \\ or a line break): $2"
      ;;
  esac
}

# A port is digits from 1 to 65535: anything else would still reach xrdp, which
# starts, listens on nothing and logs nothing about it.
rdp_port() {
  case "$2" in
    ''|*[!0-9]*) die "$1 must be a port number, not '$2'" ;;
  esac
  { [ "$2" -ge 1 ] && [ "$2" -le 65535 ]; } 2>/dev/null || die "$1 must be a port from 1 to 65535, not '$2'"
}

# Whether something in this container listens on TCP port $1, read from the
# kernel's own socket table (state 0A is LISTEN) rather than from the wording
# of xrdp's log, which a new xrdp may change.
listening_on() {
  local hex
  hex=$(printf ':%04X' "$1")
  cat /proc/net/tcp /proc/net/tcp6 2>/dev/null |
    awk -v port="$hex" '$4 == "0A" && substr($2, length($2) - 4) == port { found = 1 } END { exit !found }'
}

# An RDP entry that cannot come up is left out, and noVNC and the claims go on
# without it. Exiting instead would restart the container, which would fail
# the same way at every start and take the claims down for good -- with nobody
# told, since the notifier goes down with it. A wrong RDP_* value is different:
# it is the owner's own setting, and the checks above stop the start for it, as
# a wrong VNC_PASSWORD does.
rdp_off() {
  log "RDP off: $* -- noVNC and the claims go on without it (docker/README.md)"
  if [ -n "$RDP_PID" ]; then
    kill "$RDP_PID" 2>/dev/null
    wait "$RDP_PID" 2>/dev/null
  fi
  RDP_PID=""
}

# The RDP way in to the same desktop (docker/README.md): xrdp with its VNC
# module pointed at the x11vnc above. It translates RDP to that VNC connection
# and starts nothing of its own, so the client reaches the same Xvfb, the same
# Chromium and the same signed-in profile as noVNC does. What it buys is a
# native client: on a phone, a pinch zooms and drags the desktop on the phone,
# where noVNC's turns into the remote Chromium's own zoom and stays there.
start_rdp() {
  local fingerprint cert key listening=0
  if [ "$RDP_ENABLED" != "1" ]; then
    log "RDP_ENABLED=$RDP_ENABLED: no RDP entry to this desktop, noVNC only (docker/README.md)"
    return 0
  fi
  # RDP has no password of its own: it hands the client's password to x11vnc.
  # Without one it would be an unlocked door to the store accounts, which is
  # worse than having no second way in.
  if [ "$VNC_HAS_PASSWORD" != "1" ]; then
    log "RDP off: it uses the VNC password, and this desktop has none (VNC_ALLOW_NO_PASSWORD=1 is set). RDP without a password would give the store accounts to anyone who reaches port $RDP_PORT, so only noVNC is offered (docker/README.md)"
    return 0
  fi
  rdp_port RDP_PORT "$RDP_PORT"
  rdp_port VNC_PORT "$VNC_PORT"
  rdp_template_value RDP_CERT_DIR "$RDP_CERT_DIR"
  rdp_template_value RDP_LOG "$RDP_LOG"
  mkdir -p "$RDP_DIR" "$RDP_CERT_DIR" || { rdp_off "cannot write the RDP files in $RDP_DIR and $RDP_CERT_DIR"; return 0; }
  chmod 700 "$RDP_CERT_DIR" 2>/dev/null
  cert="$RDP_CERT_DIR/cert.pem"
  key="$RDP_CERT_DIR/key.pem"
  if ! rdp_cert_ok "$cert" "$key"; then
    # Once, and kept in /data: the client asks its owner to accept this
    # certificate on the first connection only, not at every restart.
    if [ -e "$cert" ] || [ -e "$key" ]; then
      log "the RDP certificate in $RDP_CERT_DIR is empty, cut short or does not match its key; making a new one, which the client asks to accept again"
    else
      log "generating the RDP certificate in $RDP_CERT_DIR (TLS, kept across restarts)"
    fi
    # Into files of their own, and renamed only once the pair checks out: a
    # failure half way (a full disk) must not leave a cut-off file that the
    # next start would take for a certificate.
    rm -f "$cert.new" "$key.new"
    if ! openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
      -keyout "$key.new" -out "$cert.new" \
      -subj "/CN=free-game-claimer" >/tmp/xrdp-cert.log 2>&1 \
      || ! rdp_cert_ok "$cert.new" "$key.new"; then
      rm -f "$cert.new" "$key.new"
      rdp_off "could not generate the RDP certificate in $RDP_CERT_DIR (see /tmp/xrdp-cert.log; is the disk full?)"
      return 0
    fi
    chmod 600 "$key.new" "$cert.new"
    if ! { mv -f "$key.new" "$key" && mv -f "$cert.new" "$cert"; }; then
      rdp_off "cannot write the RDP certificate in $RDP_CERT_DIR"
      return 0
    fi
  fi
  # Every start, so the owner can hold it against the warning the client shows
  # the first time.
  fingerprint=$(openssl x509 -in "$cert" -noout -fingerprint -sha256 2>/dev/null | sed 's/^[^=]*=//')
  sed -e "s|__RDP_PORT__|$RDP_PORT|g" \
    -e "s|__VNC_PORT__|$VNC_PORT|g" \
    -e "s|__CERT_DIR__|$RDP_CERT_DIR|g" \
    -e "s|__RDP_LOG__|$RDP_LOG|g" \
    "$RDP_TEMPLATE" >"$RDP_DIR/xrdp.ini" || { rdp_off "cannot write $RDP_DIR/xrdp.ini from $RDP_TEMPLATE"; return 0; }
  : >"$RDP_LOG"
  # -n/--nodaemon: this pid is the daemon itself, which is what wait_for_exit
  # watches and what shutdown kills. Each connection forks from it. -c is the
  # config the image's template was just written to; xrdp would otherwise read
  # /etc/xrdp/xrdp.ini, which fgc cannot write.
  xrdp --nodaemon -c "$RDP_DIR/xrdp.ini" >/dev/null 2>&1 &
  RDP_PID=$!
  for _ in $(seq 1 50); do
    if ! kill -0 "$RDP_PID" 2>/dev/null; then
      rdp_off "xrdp exited at start (see $RDP_LOG)"
      return 0
    fi
    if listening_on "$RDP_PORT"; then
      listening=1
      break
    fi
    sleep 0.2
  done
  # Alive is not listening: say so instead of announcing a port nobody can reach.
  if [ "$listening" != "1" ]; then
    rdp_off "xrdp is running but did not start listening on port $RDP_PORT within 10 s (see $RDP_LOG)"
    return 0
  fi
  log "RDP on 0.0.0.0:$RDP_PORT (xrdp -> VNC 127.0.0.1:$VNC_PORT), certificate SHA-256 $fingerprint"
}

start_novnc() {
  mkdir -p "$NOVNC_DIR"
  cat >"$NOVNC_DIR/index.html" <<'HTML'
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=1&amp;resize=scale">
    <title>Free Game Claimer</title>
  </head>
  <body>
    <p><a href="vnc.html?autoconnect=1&amp;resize=scale">Open the desktop</a></p>
  </body>
</html>
HTML
  websockify --web "$NOVNC_DIR" "$NOVNC_PORT" "127.0.0.1:$VNC_PORT" >/tmp/websockify.log 2>&1 &
  WEBSOCKIFY_PID=$!
  log "noVNC on http://0.0.0.0:$NOVNC_PORT/ (vnc.html)"
}

start_notifier() {
  # Started before the browser, so its first event has somewhere to go. This
  # script's own pid goes with it: SIGUSR1 asks for a browser restart (see
  # request_restart), and the notifier is the one that decides when.
  FGC_ENTRYPOINT_PID=$$ NOTIFY_PORT="$NOTIFY_PORT" python3 /opt/fgc/notifier.py &
  NOTIFIER_PID=$!
  log "notifier on http://127.0.0.1:$NOTIFY_PORT/event (restarts the browser on request, pid $$)"
}

# A previous run left these when the container stopped without closing
# Chromium; the container's hostname changes between runs, so Chromium would
# refuse to use the profile with them in it.
clear_stale_locks() {
  local lock
  for lock in SingletonLock SingletonSocket SingletonCookie; do
    [ -e "$PROFILE_DIR/$lock" ] || [ -L "$PROFILE_DIR/$lock" ] || continue
    log "removing stale $lock"
    rm -f "$PROFILE_DIR/$lock"
  done
}

# One previous log is enough: a browser that fails in a loop keeps the last
# 10 MB of reasons to read, and no more.
rotate_chromium_log() {
  [ -f "$CHROMIUM_LOG" ] || return 0
  local size
  size=$(wc -c <"$CHROMIUM_LOG" 2>/dev/null || echo 0)
  [ "$size" -gt "$CHROMIUM_LOG_MAX_BYTES" ] || return 0
  log "rotating $CHROMIUM_LOG ($((size / 1024 / 1024)) MB) to $CHROMIUM_LOG.1"
  mv -f "$CHROMIUM_LOG" "$CHROMIUM_LOG.1"
}

start_chromium() {
  local url
  rotate_chromium_log
  local args=(
    "--user-data-dir=$PROFILE_DIR"
    "--load-extension=$EXTENSION_DIR"
    # Chromium 137+ ignores --load-extension unless this feature is off.
    "--disable-features=DisableLoadExtensionCommandLineSwitch"
    "--no-first-run"
    "--no-default-browser-check"
    "--password-store=basic"
    "--lang=en-US"
    "--window-position=0,0"
    "--window-size=${WIDTH},${HEIGHT}"
    # Xvfb has no GL: software rendering keeps the log free of GPU errors.
    "--disable-gpu"
  )
  if [ "${CHROMIUM_NO_SANDBOX:-}" = "1" ] || [ "$SANDBOX_FALLBACK" = "1" ]; then
    args+=("--no-sandbox")
  fi
  if [ -n "${CHROMIUM_DEBUG_PORT:-}" ]; then
    # Troubleshooting only (docker/README.md): bound to the container's own
    # loopback, never published.
    args+=("--remote-debugging-port=$CHROMIUM_DEBUG_PORT")
  fi
  # One tab per address, in this order: the tab that holds the window first, the
  # extension's popup second.
  for url in "$@"; do
    [ -n "$url" ] && args+=("$url")
  done

  if [ "${CHROMIUM_NO_SANDBOX:-}" = "1" ] || [ "$SANDBOX_FALLBACK" = "1" ]; then
    log "starting Chromium (sandbox: off)"
  else
    log "starting Chromium (sandbox: on)"
  fi
  # The notifier's secrets are its own: nothing the browser runs needs them in
  # its environment, so they are stripped here (the VNC password is unset
  # already, see start_vnc).
  env -u TELEGRAM_BOT_TOKEN -u TELEGRAM_CHAT_ID -u NOTIFY_WEBHOOK_URL -u VNC_PASSWORD \
    "$CHROMIUM_BIN" "${args[@]}" >>"$CHROMIUM_LOG" 2>&1 &
  CHROMIUM_PID=$!
}

# Which of the helpers the browser can't do without went: the display, the way
# in to it, or the notifier that tells the owner what happened.
helper_name() {
  case "${1:-}" in
    "$XVFB_PID") printf 'Xvfb' ;;
    "$X11VNC_PID") printf 'x11vnc' ;;
    "$WEBSOCKIFY_PID") printf 'websockify' ;;
    "$NOTIFIER_PID") printf 'the notifier' ;;
    "$RDP_PID") printf 'xrdp' ;;
    *) printf 'a helper' ;;
  esac
}

# Waits until the browser or one of the helpers goes, and names it in
# WENT_PID. The helpers are watched beside the browser: a container without its
# display, its VNC view or its notifier can't do its job, and nothing in here
# can bring one back, so the loop closes the browser and exits instead (see
# below). A SIGTERM interrupts this wait, as it interrupts `wait`; so does the
# notifier's SIGUSR1, which is why the flag is looked at again after every
# wake-up: one that arrives while the browser is starting would otherwise wait
# for the browser to exit before anyone noticed it.
wait_for_exit() {
  local gone status
  while :; do
    [ "$RESTART_REQUESTED" = "1" ] && { WENT_PID="$CHROMIUM_PID"; return 129; }
    [ "$STOPPING" = "1" ] && { WENT_PID="$CHROMIUM_PID"; return 129; }
    gone=""
    wait -n -p gone "$CHROMIUM_PID" "${WATCHED_PIDS[@]}"
    status=$?
    WENT_PID="${gone:-$CHROMIUM_PID}"
    # Nothing is named with status > 128: the wait was interrupted by a signal,
    # not by a process, and `gone` is not even set (set -u, hence the :-).
    # Requiring status > 128 avoids a busy-loop if wait -n ever returns 127.
    [ -z "${gone:-}" ] && [ "$status" -gt 128 ] && continue
    return "$status"
  done
}

log_extension_version
start_display
start_window_manager
start_vnc
start_rdp
start_novnc
start_notifier

# Everything the browser needs beside it, watched from here on (wait_for_exit).
WATCHED_PIDS=("$XVFB_PID" "$X11VNC_PID" "$WEBSOCKIFY_PID" "$NOTIFIER_PID")
# xrdp is watched only when it started: with RDP_ENABLED=0, or with no VNC
# password to give it, there is no pid and an empty one would break `wait -n`.
[ -n "$RDP_PID" ] && WATCHED_PIDS+=("$RDP_PID")

mkdir -p "$PROFILE_DIR" || die "cannot use $DATA_DIR"
clear_stale_locks

# One tab on every start, the one that holds the window: the holder page (a local
# file, written above). Claim tabs are opened in the last focused window and the
# content script closes each at its end, and a reload of the extension closes
# every page of it (see dockerBackgroundCheck.ts): without a page of the browser's
# own, the last tab of the window would go with either, Chromium exits when its
# last window closes (code 0 on Linux) and a reload in the middle of that can
# leave the extension switched off.
#
# The extension's popup as a second tab is opened by the extension itself
# (background.ts's openPopupTab): Chromium refuses a chrome-extension:// address
# on its own command line at this point, because the extension is not loaded yet
# ("This page has been blocked by Chromium"), while it loads it within a second
# or two and the tab it opens from inside works.
POPUP_URL="chrome-extension://$(extension_id)/popup.html"
HOLDER_URL="file://$HOLDER_FILE"

while [ "$STOPPING" = "0" ]; do
  clear_stale_locks
  write_holder_page "$POPUP_URL"
  log "opening $HOLDER_URL (the tab that holds the window); the extension opens its popup as the second tab"
  # A request for a restart that arrived while no browser was up (the 5 s before
  # this start, a failed start's retry, the close below) is about a browser that
  # is gone: the one started now reads the profile as the reload left it. One
  # that arrives from here on is for this browser, and wait_for_exit sees it.
  RESTART_REQUESTED=0
  start_chromium "$HOLDER_URL"
  started=$SECONDS

  wait_for_exit
  code=$?
  [ "$STOPPING" = "1" ] && break
  if [ "$RESTART_REQUESTED" = "1" ] && [ "$WENT_PID" = "$CHROMIUM_PID" ]; then
    # The notifier's request, not a crash: the popup reloaded the extension for
    # a new build and this Chromium only registers the background on the disk at
    # a start (docker/README.md). The browser closes calmly, as it does for a
    # stop signal, and the loop's next pass starts it the ordinary way. The
    # container stays up and no helper failed, so neither is reported. A helper
    # that went in the same moment (WENT_PID is not the browser) is not this: it
    # takes the branch below, which ends the container.
    RESTART_REQUESTED=0
    log "restarting Chromium: the extension was reloaded for build ${RESTART_BUILD:-an unknown one} and this Chromium registers the new background only at a start (docker/README.md)"
    close_chromium
    continue
  fi
  if [ "$WENT_PID" != "$CHROMIUM_PID" ]; then
    # What the browser needs beside it is gone, and nothing here restarts it.
    # The browser closes calmly, the same way a stop signal closes it, and the
    # container exits non-zero so `restart: unless-stopped` builds the stack
    # again (docker/README.md).
    log "error: $(helper_name "$WENT_PID") (pid $WENT_PID) exited with code $code: the browser cannot work without it, so the container is restarting"
    shutdown 1
  fi
  lived=$((SECONDS - started))
  log "Chromium exited after ${lived}s (code $code); see $CHROMIUM_LOG"
  if [ "$code" = "0" ] && [ "$lived" -ge "$SHORT_LIFE_SECONDS" ]; then
    # Nothing here closed it and it had been up for a while: its last window
    # was closed. A claim run in progress ended there and does not come back
    # (the extension's isClaiming record does not stop the next run, and nothing
    # resumes one), so this says so instead of leaving it unexplained.
    log "code 0 after ${lived}s: most likely its last window was closed. Keep the tab that holds the window open (docker/README.md): the browser is back in 5 s, but a claim run that was going ends here and continues only at the next scheduled time or with Claim now"
  fi

  if [ "$lived" -lt "$SHORT_LIFE_SECONDS" ] && [ "$code" != "0" ] && [ "$SANDBOX_FALLBACK" = "0" ]; then
    case "${CHROMIUM_NO_SANDBOX:-}" in
      0)
        log "CHROMIUM_NO_SANDBOX=0: refusing to start without the sandbox; see $CHROMIUM_LOG"
        ;;
      *)
        # A default Docker container has no CAP_SYS_ADMIN, so Chromium's
        # sandbox can't create its namespaces: "No usable sandbox!". Tried
        # once with it (above), so it goes on without, loudly.
        SANDBOX_FALLBACK=1
        log "================================================================"
        log " Chromium could not use its sandbox in this container."
        log " Restarting it with --no-sandbox: the pages it opens are trusted"
        log " stores only, and its profile is this container's own."
        log " Set CHROMIUM_NO_SANDBOX=1 to skip the attempt, or 0 to refuse"
        log " this fallback (docker/README.md)."
        log "================================================================"
        continue
        ;;
    esac
  fi

  log "restarting Chromium in 5 s"
  sleep 5
done
