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

# A browser to hand the address to, or nothing to do: a start of its own would
# run this profile without the extension.
if ! pgrep -f '[c]hromium.*--load-extension' >/dev/null; then
  echo "fgc-open-popup: no browser is running in this container, so there is no popup to open: docker logs <container> has the entrypoint's reason (docker/README.md)" >&2
  exit 1
fi

POPUP_URL="chrome-extension://$(extension_id)/popup.html"
args=("--user-data-dir=$PROFILE_DIR")
# This start only hands an address over, so its own sandbox buys nothing; in a
# default container it would fail before it got that far. The entrypoint's
# CHROMIUM_NO_SANDBOX=0 is honoured anyway.
[ "${CHROMIUM_NO_SANDBOX:-}" = "0" ] || args+=("--no-sandbox")

echo "fgc-open-popup: asking the running browser for $POPUP_URL"
"$CHROMIUM_BIN" "${args[@]}" "$POPUP_URL"
