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
RUN npm run build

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

# The owner's desktop account, never root.
RUN useradd --uid 1000 --create-home --shell /bin/bash fgc \
 && mkdir -p /tmp/.X11-unix /data/profile /opt/fgc \
 && chmod 1777 /tmp/.X11-unix \
 && cp -a /usr/share/novnc /opt/fgc/novnc \
 && chown -R fgc:fgc /data /opt/fgc

COPY --from=build /src/wxt-dev-wxt/dist/chrome-mv3 /opt/fgc/extension
COPY docker/entrypoint.sh /usr/local/bin/fgc-entrypoint.sh
COPY docker/notifier.py /opt/fgc/notifier.py
RUN chmod 0755 /usr/local/bin/fgc-entrypoint.sh /opt/fgc/notifier.py

VOLUME ["/data"]
EXPOSE 6080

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
