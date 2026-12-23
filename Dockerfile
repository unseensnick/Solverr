FROM python:3.15-slim-bookworm AS builder

# Build dummy packages to skip installing them and their dependencies
RUN apt-get update \
    && apt-get install -y --no-install-recommends equivs \
    && equivs-control libgl1-mesa-dri \
    && printf 'Section: misc\nPriority: optional\nStandards-Version: 3.9.2\nPackage: libgl1-mesa-dri\nVersion: 99.0.0\nDescription: Dummy package for libgl1-mesa-dri\n' >> libgl1-mesa-dri \
    && equivs-build libgl1-mesa-dri \
    && mv libgl1-mesa-dri_*.deb /libgl1-mesa-dri.deb \
    && equivs-control adwaita-icon-theme \
    && printf 'Section: misc\nPriority: optional\nStandards-Version: 3.9.2\nPackage: adwaita-icon-theme\nVersion: 99.0.0\nDescription: Dummy package for adwaita-icon-theme\n' >> adwaita-icon-theme \
    && equivs-build adwaita-icon-theme \
    && mv adwaita-icon-theme_*.deb /adwaita-icon-theme.deb

# The browser library no longer publishes a Linux arm64 Firefox, so arm64 takes
# Byparr's build of the same Firefox version. When the invisible-playwright pin
# moves, look for a newer one and update all four values together.
FROM python:3.15-slim-bookworm AS arm64-browser
ARG ARM64_BROWSER_URL=https://github.com/ThePhaseless/firefox_antidetect_patch/releases/download/firefox-73-arm64
ADD --checksum=sha256:4b5ba77749977fe18fb0214fd1e9ea1adcca192f95440bab96cfcc3d4f51ae8c --chmod=644 \
    $ARM64_BROWSER_URL/seal.json /opt/invisible/seal.json
ADD --checksum=sha256:605b760b0e5bb85ad872059456b23548bde041b366e70cef3154690e9f405f66 \
    $ARM64_BROWSER_URL/firefox-159.0-stealth-linux-arm64.tar.gz /browser.tar.gz
# The library looks for a directory named after the seal's tag, version and build.
RUN tree=/opt/invisible/engine/firefox-73_159.0_20261209161758 \
    && mkdir -p "$tree" \
    && tar xzf /browser.tar.gz --no-same-owner -C "$tree" \
    && chmod -R a+rX /opt/invisible

FROM python:3.15-slim-bookworm AS base-amd64

FROM python:3.15-slim-bookworm AS base-arm64
COPY --from=arm64-browser /opt/invisible /opt/invisible
ENV INVISIBLE_SEAL_FILE=/opt/invisible/seal.json \
    INVISIBLE_PLAYWRIGHT_ENGINE_DIR=/opt/invisible/engine

FROM base-${TARGETARCH}

# Copy dummy packages
COPY --from=builder /*.deb /

# Install dependencies and create flaresolverr user
# You can test Chromium running this command inside the container:
#    xvfb-run -s "-screen 0 1600x1200x24" chromium --no-sandbox
# The error traces is like this: "*** stack smashing detected ***: terminated"
# To check the package versions available you can use this command:
#    apt-cache madison chromium
WORKDIR /app
    # Install dummy packages
RUN dpkg -i /libgl1-mesa-dri.deb \
    && dpkg -i /adwaita-icon-theme.deb \
    # Install dependencies
    && apt-get update \
    && apt-get install -y --no-install-recommends chromium chromium-common chromium-driver xvfb dumb-init \
        procps curl vim xauth \
    # Remove temporary files and hardware decoding libraries
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/lib/x86_64-linux-gnu/libmfxhw* \
    && rm -f /usr/lib/x86_64-linux-gnu/mfx/* \
    # Create flaresolverr user
    && useradd --home-dir /app --shell /bin/sh flaresolverr \
    # Debian may ship it as a link, and then the file itself has to move:
    # undetected_chromedriver patches it, so the runtime user must own it.
    && mv "$(readlink -f /usr/bin/chromedriver)" chromedriver \
    && chown -R flaresolverr:flaresolverr . \
    # Create config dir
    && mkdir /config \
    && chown flaresolverr:flaresolverr /config

VOLUME /config

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Stealth engine: install Firefox runtime libraries and fetch the Camoufox
# browser into a shared, world-readable cache the non-root runtime user can use.
# XDG_CACHE_HOME is set globally so both the build-time fetch and the runtime
# resolve the same browser location.
ENV XDG_CACHE_HOME=/cache
RUN apt-get update \
    # The Node that Playwright bundles links against it, and the slim base lacks it.
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install-deps firefox \
    && mkdir -p /cache \
    && python -m invisible_playwright fetch \
    # Bake the geoip database in rather than fetching ~120 MB at the first solve.
    # It is moved to a fixed path and pruned from its tag directory so the image
    # carries one copy, not two. STEALTHFOX_GEOIP_MMDB below then pins it: the
    # library otherwise re-checks for a newer build on every call and would
    # re-download over the baked copy, which would make baking it pointless.
    && python -c "import shutil; from pathlib import Path; from invisible_core._geoip_db import ensure_geoip_mmdb; src = ensure_geoip_mmdb(); shutil.move(str(src), '/cache/geoip.mmdb'); shutil.rmtree(src.parent, ignore_errors=True)" \
    && chmod -R o+rwX /cache \
    && rm -rf /var/lib/apt/lists/*

# Pins the baked database, so resolving a timezone from the exit IP costs no
# network round trip. The data ages with the image and refreshes on each
# release, which is the right trade: a stale IP-to-country mapping shifts a
# timezone at worst, and the engines treat a wrong zone as non-fatal anyway.
# Belongs to invisible-core, held by the exact invisible-playwright pin, so
# re-check this name when that pin moves.
ENV STEALTHFOX_GEOIP_MMDB=/cache/geoip.mmdb

USER flaresolverr

RUN mkdir -p "/app/.config/chromium/Crash Reports/pending"

COPY src .
COPY package.json ../

# Links the ghcr package to the repo (so the package page shows this README)
# and records license/description. release-docker.yml also injects these via
# docker/metadata-action.
LABEL org.opencontainers.image.source="https://github.com/unseensnick/Solverr" \
      org.opencontainers.image.description="Cloudflare/DDoS-GUARD bypass proxy with dual solving engines (Chrome + Camoufox) and automatic fallback" \
      org.opencontainers.image.licenses="GPL-3.0-only"

EXPOSE 8191
EXPOSE 8192
# Optional passthrough proxy (PASSTHROUGH_ENABLED=true); default PASSTHROUGH_PORT.
EXPOSE 8888

# Reports whether the API is still serving, so a wedged container shows as
# unhealthy instead of up. Deliberately cheap: /health does not drive a browser,
# so this says nothing about whether solving works. 127.0.0.1 rather than
# localhost, which resolves to ::1 on an IPv6-enabled network while the server
# listens on IPv4.
HEALTHCHECK --interval=5m --timeout=10s --start-period=90s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-8191}/health" || exit 1

# dumb-init avoids zombie chromium processes
ENTRYPOINT ["/usr/bin/dumb-init", "--"]

CMD ["/usr/local/bin/python", "-u", "/app/flaresolverr.py"]

# Local build
# docker build -t solverr:dev .
# docker run -p 8191:8191 solverr:dev

# Multi-arch build. amd64 and arm64 only: the stealth engine's Firefox has no
# build for linux/386 or linux/arm/v7, so adding them produces a broken image.
# Releases are built by .github/workflows/release-docker.yml; this is for testing.
# docker run --rm --privileged multiarch/qemu-user-static --reset -p yes
# docker buildx create --use
# docker buildx build -t solverr:dev --platform linux/amd64,linux/arm64 .
