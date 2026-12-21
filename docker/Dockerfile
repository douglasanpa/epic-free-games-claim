# syntax=docker/dockerfile:1
#
# Free Game Claimer in a container: Chromium with a window (Epic blocks headless
# browsers) on a virtual display, the extension loaded from this repository's
# own build, and noVNC so its owner can sign in to the stores and pass a
# captcha. Build from the repository root:
#
#   docker build -f docker/Dockerfile -t free-game-claimer .
#   docker buildx build --platform linux/arm64 -f docker/Dockerfile -t free-game-claimer .
#
# See docker/README.md.

# --- the extension, built the ordinary way -------------------------------
FROM node:22-bookworm-slim AS build
WORKDIR /src
# The whole tree: `npm ci` runs the postinstall (`wxt prepare`), which reads
# wxt.config.ts and the entrypoints.
COPY . .
WORKDIR /src/wxt-dev-wxt
RUN npm ci --no-audit --no-fund
# The Docker image's switch, and only its: the notification hook is compiled in
# and every store's site access is granted at install, so nothing has to be
# approved from the popup over VNC (see wxt.config.ts and
# entrypoints/utils/dockerNotify.ts). Every other build leaves it unset.
ENV WXT_DOCKER=1
# Which build of the image this is, as a fourth number in the manifest's
# version. Chromium keeps the script of an unpacked extension's service worker
# in the profile, which lives in /data and outlives every image, and reads the
# manifest's version as the code's identity: with 4.2.0 in every image the
# browser kept running the background of the first installation
# (docker/README.md). FGC_BUILD pins the number, 0 to 65535, for tests; unset,
# it is the minutes since 2026-01-01T00:00:00Z modulo 65536, so the same source
# gives the same number -- same code, same version.
ARG FGC_BUILD=
RUN set -e; \
    build="${FGC_BUILD:-}"; \
    if [ -z "$build" ]; then \
      build=$(( ( $(date -u +%s) - $(date -u -d '2026-01-01T00:00:00Z' +%s) ) / 60 % 65536 )); \
    fi; \
    case "$build" in \
      ''|*[!0-9]*) echo "FGC_BUILD must be an integer from 0 to 65535, not '$build'" >&2; exit 1 ;; \
    esac; \
    if [ "$build" -gt 65535 ]; then \
      echo "FGC_BUILD must be an integer from 0 to 65535, not '$build'" >&2; exit 1; \
    fi; \
    echo "building with FGC_BUILD=$build"; \
    WXT_DOCKER_BUILD="$build" npm run build; \
    node ../docker/stamp-manifest.mjs dist/chrome-mv3/manifest.json "$build"; \
    node ../docker/stamp-captcha-notice.mjs dist/chrome-mv3/_locales/en/messages.json; \
    printf '%s\n' "$build" > /src/build-id

# --- the browser the extension runs in -----------------------------------
FROM debian:trixie-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    TZ=UTC \
    DISPLAY=:99

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      chromium \
      curl \
      fonts-liberation \
      fonts-noto-color-emoji \
      locales \
      novnc \
      openbox \
      openssl \
      procps \
      python3 \
      python3-websockify \
      tini \
      tzdata \
      x11vnc \
      xvfb \
 && sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen \
 && locale-gen \
 && rm -rf /var/lib/apt/lists/*

# xrdp, from trixie-backports, and nothing else from there: 0.10.7 is what keeps
# an RDP client of another size from freezing after its second resize request
# (the VNC module now confirms the resize to xrdp's state machine even when the
# server refuses it -- docker/README.md, "Remote desktop (RDP)"). A rebuild
# picks up whatever the archive carries by then; the line below puts the version
# this image actually got in the build log.
RUN echo 'deb http://deb.debian.org/debian trixie-backports main' \
      > /etc/apt/sources.list.d/trixie-backports.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends xrdp/trixie-backports \
 && dpkg-query -W xrdp \
 && rm -rf /var/lib/apt/lists/*

# The owner's desktop account, never root.
RUN useradd --uid 1000 --create-home --shell /bin/bash fgc \
 && mkdir -p /tmp/.X11-unix /data/profile /opt/fgc /opt/fgc/xrdp \
 && chmod 1777 /tmp/.X11-unix \
 && cp -a /usr/share/novnc /opt/fgc/novnc \
 && chown -R fgc:fgc /data /opt/fgc

COPY --from=build /src/wxt-dev-wxt/dist/chrome-mv3 /opt/fgc/extension
# The build number the extension's manifest carries, beside it: the entrypoint
# logs it at start-up and the notifier compares it with what the browser says it
# is running (docker/notifier.py reads FGC_BUILD_FILE, this path).
COPY --from=build /src/build-id /opt/fgc/build
COPY docker/entrypoint.sh /usr/local/bin/fgc-entrypoint.sh
COPY docker/notifier.py /opt/fgc/notifier.py
# The xrdp configuration, as a template: the entrypoint fills in the RDP and
# VNC ports and the certificate's directory on every start, writing the result
# to /opt/fgc/xrdp/xrdp.ini, which is what xrdp is given (-c). It cannot read
# /etc/xrdp's own copy: the container runs as fgc, without root.
COPY docker/xrdp.ini /opt/fgc/xrdp.ini.template
# The one step a profile from before this image needs: it opens the popup in the
# browser that is already running, and the popup is what notices the older
# background and asks for the reload this image's code comes in with
# (docker/README.md).
COPY docker/fgc-open-popup.sh /usr/local/bin/fgc-open-popup
RUN chmod 0755 /usr/local/bin/fgc-entrypoint.sh /opt/fgc/notifier.py /usr/local/bin/fgc-open-popup

VOLUME ["/data"]
# noVNC, and the same desktop over RDP (xrdp -> the x11vnc behind 6080).
EXPOSE 6080 3389

USER fgc
WORKDIR /home/fgc

# noVNC answers and the browser is alive: one without the other is a container
# that can't claim anything. The bracket keeps pgrep from matching the shell
# that runs this very command line (whose text contains the pattern), which
# would make the browser half of the check always pass.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD curl -fsS -o /dev/null http://127.0.0.1:6080/vnc.html \
   && pgrep -f '[c]hromium.*--load-extension' > /dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/fgc-entrypoint.sh"]
