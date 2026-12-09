# HomeLan Docker Image — Multi-Stage Build
# Stage 1: Build GravityUI (Vue 3 + shadcn-vue)
FROM node:22-alpine AS frontend-vue-build
WORKDIR /build/frontend-vue
COPY frontend-vue/package*.json ./
RUN npm ci --no-audit
COPY frontend-vue/ ./
RUN npm run build

# Stage 2: Python Build Environment (Builder)
FROM python:3.12-slim AS python-build

# Install compiler tools for compiling raw extensions if wheels are missing
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    gcc \
    python3-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# Create virtual environment to isolate dependencies cleanly
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# Every package pinned, transitive ones included (exported from backend/uv.lock)
COPY backend/requirements.lock.txt ./
RUN /opt/venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.lock.txt && \
    /opt/venv/bin/pip uninstall -y pip setuptools wheel

# Stage 3: Clean Python Runtime
FROM python:3.12-slim AS runtime

# tzdata must not ask for a zone during the build; ARG only lives while building
ARG DEBIAN_FRONTEND=noninteractive

# Upgrade base system packages to patch OS-level CVEs, install runtime-only dependencies,
# and remove pip/ensurepip from runtime to eliminate package-manager attack surface and vendored CVEs
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    nmap \
    libcap2-bin \
    iputils-ping     iputils-arping \
    avahi-utils \
    iproute2 \
    dnsutils \
    tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.12/ensurepip

# Grant nmap capabilities so we don't need to run as root
RUN setcap cap_net_raw,cap_net_admin,cap_net_bind_service+eip /usr/bin/nmap
# arping hears every box that answers at one address (two devices on one IP), not just the first
RUN setcap cap_net_raw+ep "$(command -v arping)"

# Copy virtual environment from python-build stage
COPY --from=python-build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Copy version file, agent script and backend code
COPY VERSION .
COPY agent ./agent
COPY backend/ .

# Copy the GravityUI build
COPY --from=frontend-vue-build /build/frontend-vue/dist ./static-vue

# Create data directory and user
RUN mkdir -p /app/data && \
    useradd -m -s /bin/bash gravitylan && \
    chown -R gravitylan:gravitylan /app

# Define Volume
VOLUME ["/app/data"]

# Environment
ENV GRAVITYLAN_DATA_DIR=/app/data
ENV GRAVITYLAN_DEBUG=false
# Which build this is, shown next to the version: "dev+<commit>" for the :dev image, empty for releases
# (a release is the tested release candidate image, re-tagged, so its version says it all)
ARG GRAVITYLAN_BUILD=""
ENV GRAVITYLAN_BUILD=${GRAVITYLAN_BUILD}

# Expose port
EXPOSE 8000

# The entrypoint starts as root, applies PUID/PGID (default 1000:1000) to the
# gravitylan user, makes /app/data writable for it and then drops to that user,
# so the server itself never runs as root. CRs are stripped for Windows checkouts.
COPY scripts/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && \
    chmod 755 /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

# Healthcheck (utilizes Python natively to completely avoid curl dependency and CVEs)
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
  CMD python3 -c "import urllib.request, os, sys; port = os.environ.get('GRAVITYLAN_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=5)"

# Start server
# Exactly 1 worker per instance; this is the only supported mode. Sessions, step-up
# grants, SSH tickets, the scan state and the background scheduler live in this
# process. Do not raise --workers and do not run a second instance on the same
# database or data directory. A restart ends all browser sessions.
# Behind a reverse proxy, GRAVITYLAN_TRUSTED_PROXIES (or FORWARDED_ALLOW_IPS, else localhost)
# is evaluated by TrustedProxyMiddleware inside app.main:app; --no-proxy-headers prevents
# uvicorn's outer ProxyHeadersMiddleware from overwriting scope["client"] before the app sees
# the original transport peer.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${GRAVITYLAN_PORT:-8000} --workers 1 --no-proxy-headers"]
