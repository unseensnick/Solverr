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
    $ARM64_BROWSER_URL/seal.json /browser/opt/invisible/seal.json
ADD --checksum=sha256:605b760b0e5bb85ad872059456b23548bde041b366e70cef3154690e9f405f66 \
    $ARM64_BROWSER_URL/firefox-159.0-stealth-linux-arm64.tar.gz /browser.tar.gz
# The library looks for a directory named after the seal's tag, version and build.
RUN tree=/browser/opt/invisible/engine/firefox-73_159.0_20261209161758 \
    && mkdir -p "$tree" \
    && tar xzf /browser.tar.gz --no-same-owner -C "$tree" \
    && chmod -R a+rX /browser \
    # Fixed for the reason the stealth-browser stage below gives.
    && find /browser -exec touch -h -d 2020-01-01T00:00:00Z {} +

FROM python:3.15-slim-bookworm AS base-amd64

FROM python:3.15-slim-bookworm AS base-arm64
COPY --link --from=arm64-browser /browser/ /
ENV INVISIBLE_SEAL_FILE=/opt/invisible/seal.json \
    INVISIBLE_PLAYWRIGHT_ENGINE_DIR=/opt/invisible/engine

# The stealth browser and the geoip database, in a stage of their own so the image
# gets each as a separate layer. Fixed timestamps make an unchanged browser produce
# the same layer in every build, so an update does not download it again. That goes
# for the directories above them as well, hence a whole tree per layer.
FROM base-${TARGETARCH} AS stealth-browser
# Only the browser's own pins, so another package's bump does not refetch it.
COPY requirements.txt /
RUN grep -E '^(invisible-playwright|playwright)[=<>~]' /requirements.txt > /pins.txt \
    && python -m venv /opt/stealth \
    && /opt/stealth/bin/pip install --no-cache-dir -r /pins.txt
ENV XDG_CACHE_HOME=/cache
# It warns that it could not generate the security state, which needs Firefox's
# libraries: the final stage does that part.
RUN mkdir -p /browser/cache/invisible-playwright \
    && /opt/stealth/bin/python -m invisible_playwright fetch \
    && find /cache/invisible-playwright -maxdepth 1 -name 'firefox-*' -exec mv -t /browser/cache/invisible-playwright {} + \
    # World-writable, because the runtime user is not root.
    && chmod -R o+rwX /browser \
    # The library records when it unpacked the browser, and never reads it back.
    && find /browser -name .invisible-seal.json -exec sed -i 's/\("written_at": "\)[^"]*/\12020-01-01T00:00:00Z/' {} + \
    && find /browser -exec touch -h -d 2020-01-01T00:00:00Z {} +
# Baked in rather than fetching ~120 MB at the first solve. It sits at a fixed path,
# and STEALTHFOX_GEOIP_MMDB below pins it: the library otherwise re-checks for a
# newer build on every call and would re-download over the baked copy.
RUN mkdir -p /geoip/cache \
    && /opt/stealth/bin/python -c "import shutil; from invisible_core._geoip_db import ensure_geoip_mmdb; shutil.move(str(ensure_geoip_mmdb()), '/geoip/cache/geoip.mmdb')" \
    && chmod -R o+rwX /geoip \
    && find /geoip -exec touch -d 2020-01-01T00:00:00Z {} +

FROM base-${TARGETARCH}

WORKDIR /app

# Install dependencies and create flaresolverr user
# You can test Chromium running this command inside the container:
#    xvfb-run -s "-screen 0 1600x1200x24" chromium --no-sandbox
# The error traces is like this: "*** stack smashing detected ***: terminated"
# To check the package versions available you can use this command:
#    apt-cache madison chromium
#
# The mounts exist only while this step runs: apt's package lists, the dummy
# packages, and the browser stage's playwright, which knows Firefox's libraries.
RUN --mount=type=tmpfs,target=/var/lib/apt/lists \
    --mount=type=bind,from=builder,target=/debs \
    --mount=type=bind,from=stealth-browser,source=/opt/stealth,target=/opt/stealth \
    # Install dummy packages
    dpkg -i /debs/libgl1-mesa-dri.deb /debs/adwaita-icon-theme.deb \
    # Install dependencies. The Node that Playwright bundles links against
    # libatomic1, and the slim base lacks it.
    && apt-get update \
    && apt-get install -y --no-install-recommends chromium chromium-common chromium-driver xvfb dumb-init \
        procps curl xauth libatomic1 \
        # The interstitial's verdict scores what the page can see about the GL
        # stack and the fonts, and two package choices lose it (measured
        # 2026-12-31: same browser, same flags, one variable at a time). A
        # container has no GPU, so without Mesa's Vulkan (lavapipe) Chromium
        # falls back to SwiftShader, which loses it; the libgl1-mesa-dri dummy
        # above stays, because the Vulkan ICD does not need the DRI drivers.
        # libegl1 and libgles2 were in the image that measurement used. Chromium
        # starts and picks lavapipe without them, so they are not what enables it.
        mesa-vulkan-drivers libvulkan1 libegl1 libgles2 libxext6 libx11-xcb1 \
        # The fonts stay DejaVu-only on purpose: chromium's recommends pull in
        # Liberation and the rest, and the verdict loses with an Arial-metric
        # family present, so the chromium line above keeps its recommends off.
    && /opt/stealth/bin/playwright install-deps firefox \
    # playwright install-deps pulls the font recommends back in, so they go
    # again. The cost: Chrome draws Chinese, Japanese, Korean, Thai, Hindi and
    # most emoji as empty boxes. The stealth browser brings fonts of its own.
    && apt-get purge -y fonts-liberation fonts-freefont-ttf fonts-ipafont-gothic \
        fonts-noto-color-emoji fonts-tlwg-loma-otf fonts-unifont fonts-wqy-zenhei \
    # Remove hardware decoding libraries. After the last install, which would
    # otherwise bring them back.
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

# --link keeps these layers independent of the ones above, so they stay identical
# when only Chromium or the base image changed.
COPY --link --from=stealth-browser /browser/ /
COPY --link --from=stealth-browser /geoip/ /

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# XDG_CACHE_HOME is how the library finds the browser at run time. The database
# ages with the image and refreshes on each release, which is the right trade: a
# stale IP-to-country mapping shifts a timezone at worst, and the engines treat a
# wrong zone as non-fatal anyway. STEALTHFOX_GEOIP_MMDB belongs to invisible-core,
# held by the exact invisible-playwright pin, so re-check it when that pin moves.
ENV XDG_CACHE_HOME=/cache \
    STEALTHFOX_GEOIP_MMDB=/cache/geoip.mmdb

# The browser is already in place, so this only has Firefox generate the certificate
# revocation data every launch copies into its profile.
RUN python -m invisible_playwright fetch \
    && chmod -R o+rwX /cache/invisible-playwright/security-state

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
# listens on IPv4. A HOST of its own is the only address the server answers on.
HEALTHCHECK --interval=5m --timeout=10s --start-period=90s --retries=3 \
    CMD h=$(echo $HOST); p=$(echo $PORT); \
        case "${h:-0.0.0.0}" in 0.0.0.0) h=127.0.0.1;; *:*) h="[$h]";; esac; \
        curl -fsS "http://$h:${p:-8191}/health" || exit 1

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
