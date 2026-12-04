# Runs as a non-root user; code is root-owned and read-only to it. Run with a read-only rootfs:
#   docker run --read-only --cap-drop ALL --security-opt no-new-privileges \
#     --tmpfs /tmp --tmpfs /app/.duel:uid=10001,gid=10001,mode=0700 claude-duel ...
ARG PYTHON_IMAGE=python:3.12-slim@sha256:e695ab189fa2d082b1c61c69a6b888a5adeca61ceeccad107b1ed2a125721a9e
FROM ${PYTHON_IMAGE}
# zlib1g CVE-2026-76844 / CVE-2026-85091, libzstd1 CVE-2026-124851, and OpenSSL CVE-2026-107494 / CVE-2026-124709 (fixable); official slim still ships the old builds.
# https + no SRV: the runner egress proxy returns 500 for apt SRV targets (198.18.0.1).
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::EnableSrvRecords=false update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::EnableSrvRecords=false install -y --no-install-recommends --only-upgrade zlib1g libzstd1 libssl3t64 openssl openssl-provider-legacy \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libzstd1)" ge '1.5.7+dfsg-1+deb13u1' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libssl3t64)" ge '3.5.10-1~deb13u1' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' openssl)" ge '3.5.10-1~deb13u1' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' openssl-provider-legacy)" ge '3.5.10-1~deb13u1' \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --no-create-home --shell /usr/sbin/nologin --uid 10001 duel
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY configs ./configs
# pip/setuptools are build-time only; removing them drops their vendored (often vulnerable) deps.
RUN pip install --no-cache-dir . \
    && python -m pip uninstall -y -q setuptools wheel pip \
    && install -d -o 10001 -g 10001 -m 0700 /app/.duel
USER 10001:10001
ENV DUEL_STORE_DIR=/app/.duel DUEL_SANDBOX=subprocess PYTHONDONTWRITEBYTECODE=1
HEALTHCHECK NONE
ENTRYPOINT ["duel"]
CMD ["--help"]
