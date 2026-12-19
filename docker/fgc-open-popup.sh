#!/usr/bin/env bash
# Opens the extension's popup in the browser this container already runs, for a
# profile whose background is older than this image. A background that old does
# not open the popup by itself (this image's does), and the popup is what
# notices the older background and asks for the reload that puts this image's
# code in place, so this command is the one step such a profile needs:
#
#     docker exec <container> fgc-open-popup
#
# It is a second start of the same browser binary, with the same profile and the
# same display: Chromium hands the address to the instance already running and
# exits, which is what was measured (docker/README.md). No arguments: the popup's
# address carries the extension id, which follows the directory the entrypoint
# loads, and it is worked out here the same way.
set -uo pipefail

DATA_DIR="${DATA_DIR:-/data}"
PROFILE_DIR="$DATA_DIR/profile"
EXTENSION_DIR="${EXTENSION_DIR:-/opt/fgc/extension}"
CHROMIUM_BIN="${CHROMIUM_BIN:-chromium}"
export DISPLAY="${DISPLAY:-:99}"

# The id Chromium gives an unpacked extension: the first 32 hex digits of the
# absolute path's SHA-256, with each digit shifted into a-p (docker/entrypoint.sh
# has the same one, and the address in the holder page is this one).
extension_id() {
  python3 - "$EXTENSION_DIR" <<'PY'
import hashlib
import sys

digest = hashlib.sha256(sys.argv[1].encode()).hexdigest()[:32]
print(''.join(chr(ord('a') + int(digit, 16)) for digit in digest))
PY
}

# A browser to hand the address to, or nothing to do. A second start of the binary
# only hands an address over when the first one holds the profile; when nothing
# does (the browser is closing for a restart, or between two of its starts) it
# becomes the browser itself: a window on this display, on this profile, loaded
# without the extension (the entrypoint's flags are not here), which the
# entrypoint knows nothing about. So the profile has to be held now, by a live
# process that is the entrypoint's browser. Chromium marks it with SingletonLock,
# a symlink whose target is "<hostname>-<pid>".
browser_holds_the_profile() {
  local target host pid command
  target=$(readlink "$PROFILE_DIR/SingletonLock" 2>/dev/null) || return 1
  host="${target%-*}"
  pid="${target##*-}"
  [ "$host" = "$(uname -n)" ] || return 1
  case "$pid" in
    ''|*[!0-9]*) return 1 ;;
  esac
  # The handoff socket must also exist (a browser closing for a restart removes
  # it, and a freshly started one creates it before SingletonLock).
  [ -S "$PROFILE_DIR/SingletonSocket" ] || return 1
  command=$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null) || return 1
  case "$command" in
    *"--user-data-dir=$PROFILE_DIR"*"--load-extension="*|*"--load-extension="*"--user-data-dir=$PROFILE_DIR"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Worked out before the check, so nothing slow sits between it and the start.
POPUP_URL="chrome-extension://$(extension_id)/popup.html"
args=("--user-data-dir=$PROFILE_DIR")
# This start only hands an address over, so its own sandbox buys nothing; in a
# default container it would fail before it got that far. The entrypoint's
# CHROMIUM_NO_SANDBOX=0 is honoured anyway.
[ "${CHROMIUM_NO_SANDBOX:-}" = "0" ] || args+=("--no-sandbox")

if ! browser_holds_the_profile; then
  echo "fgc-open-popup: the browser is not holding the profile (it is not running, or it is restarting), so there is nobody to hand the popup to; a start of its own would run the profile without the extension. Try again in a few seconds; docker logs <container> has the entrypoint's side (docker/README.md)" >&2
  exit 1
fi

echo "fgc-open-popup: asking the running browser for $POPUP_URL"
exec "$CHROMIUM_BIN" "${args[@]}" "$POPUP_URL"
