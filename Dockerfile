# syntax=docker/dockerfile:1.7

FROM python:3.12-slim-bookworm AS base

ARG PIP_VERSION=26.2.1
# Minimum vendor security floor invalidates stale Bookworm APT build layers.
ARG LIBPQ5_MIN_VERSION=15.20-0+deb12u1
ARG PAM_MIN_VERSION=1.5.2-6+deb12u3
ARG LIBZSTD1_MIN_VERSION=1.5.4+dfsg2-5+deb12u1
ARG ZLIB1G_MIN_VERSION=1:1.2.13.dfsg-1+deb12u1
ARG UTIL_LINUX_MIN_VERSION=2.38.1-5+deb12u4
ARG BSDUTILS_MIN_VERSION=1:2.38.1-5+deb12u4
ARG GLIBC_MIN_VERSION=2.36-9+deb12u15

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Debian package patch levels intentionally follow Bookworm repositories.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade libpcre2-8-0 \
        libpam-modules libpam-modules-bin libpam-runtime libpam0g libzstd1 zlib1g \
        bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra \
        libc-bin libc6 \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libpq5 \
        libcairo2 \
        libgdk-pixbuf-2.0-0 \
        libharfbuzz-subset0 \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        shared-mime-info \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libpq5)" ge "$LIBPQ5_MIN_VERSION" \
    && for pam_package in libpam-modules libpam-modules-bin libpam-runtime libpam0g; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$pam_package")" ge "$PAM_MIN_VERSION" || exit 1; \
    done \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libzstd1)" ge "$LIBZSTD1_MIN_VERSION" \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge "$ZLIB1G_MIN_VERSION" \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' bsdutils)" ge "$BSDUTILS_MIN_VERSION" \
    && for util_package in libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$util_package")" ge "$UTIL_LINUX_MIN_VERSION" || exit 1; \
    done \
    && for glibc_package in libc-bin libc6; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$glibc_package")" ge "$GLIBC_MIN_VERSION" || exit 1; \
    done \
    && rm -rf /var/lib/apt/lists/*

COPY requirements/base.txt /tmp/requirements/base.txt

RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_NO_CACHE_DIR=0 python -m pip install "pip==${PIP_VERSION}" \
    && PIP_NO_CACHE_DIR=0 python -m pip install -r /tmp/requirements/base.txt \
    && rm -f /tmp/requirements/base.txt

COPY docker/entrypoint.sh /usr/local/bin/kaori-entrypoint
RUN chmod 0755 /usr/local/bin/kaori-entrypoint

ENTRYPOINT ["kaori-entrypoint"]


FROM base AS development

# Browser tests use the same non-user-specific Playwright cache as CI.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# Keep Fontconfig/XDG caches inside the container, not in host-mounted source.
ENV XDG_CACHE_HOME=/tmp/.cache

# Development utilities intentionally follow Bookworm repository patch levels.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        curl \
        git \
        openssh-client \
        postgresql-client \
        redis-tools \
        sudo \
    && rm -rf /var/lib/apt/lists/*

COPY requirements/base.txt requirements/dev.txt /tmp/requirements/
RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_NO_CACHE_DIR=0 python -m pip install -r /tmp/requirements/dev.txt

# Pin the browser to the locked Playwright Python version and install its
# shared libraries before switching to the non-root VS Code user.
RUN python -m playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /bin/bash vscode \
    && echo "vscode ALL=(root) NOPASSWD:ALL" > /etc/sudoers.d/vscode \
    && chmod 0440 /etc/sudoers.d/vscode \
    && install -d -o vscode -g vscode -m 0700 /tmp/.cache \
    && mkdir -p /workspace/kaori \
    && chown -R vscode:vscode /workspace

WORKDIR /workspace/kaori
# Named devcontainer user is required by remoteUser/updateRemoteUserUID.
# hadolint ignore=DL3066
USER vscode

CMD ["sleep", "infinity"]


FROM node:22.23.2-alpine AS frontend-build

RUN npm install --global npm@10.9.9

WORKDIR /build

COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci

COPY scripts/vendor_frontend_assets.mjs \
    scripts/verify_frontend_assets.mjs \
    scripts/verify_css_build.mjs \
    scripts/build_css.mjs \
    ./scripts/
COPY frontend ./frontend
COPY app/templates ./app/templates
COPY app/static/js ./app/static/js
COPY app/static/vendor/cytoscape ./app/static/vendor/cytoscape

RUN mkdir -p app/static/css app/static/vendor app/static/fonts \
    && npm run build-frontend \
    && npm run verify-frontend


# Opt-in common image for an admitted local workspace and inventory publisher.
# The publisher has no editor checkout bind; its code is part of the image.
# Build from the exact admitted Git source, not an unreviewed worktree.
FROM development AS development-inventory-publisher

COPY --chown=0:0 app/ /workspace/kaori/app/
COPY --chown=0:0 scripts/ /workspace/kaori/scripts/
COPY --chown=0:0 migrations/ /workspace/kaori/migrations/
COPY --chown=0:0 run.py /workspace/kaori/run.py
COPY --chown=0:0 .vscode/automation-review.py /workspace/kaori/.vscode/automation-review.py
COPY --chown=0:0 --chmod=0444 deploy/server/secret-store/issuer-owner-proxy.hcl deploy/server/secret-store/issuer-checker-proxy.hcl deploy/server/secret-store/issuer-possession-proxy.hcl /workspace/kaori/deploy/server/secret-store/
USER root
RUN chmod 0555 /workspace/kaori/deploy /workspace/kaori/deploy/server /workspace/kaori/deploy/server/secret-store
USER vscode
COPY --from=frontend-build --chown=0:0 /build/app/static/css/output.css /workspace/kaori/app/static/css/output.css

# Retain the named editor user; the publisher overlay runs as a separate UID.
# hadolint ignore=DL3066
USER vscode


# Dedicated, unprivileged Ansible execution image; build only by explicit target.
# The default build target remains production (defined below).
# The native lifecycle creates workspace before VS Code attaches.
# Keep Node out of worker and production images.
FROM node:22.23.2-bookworm-slim AS development-node
RUN npm install --global npm@10.9.9

FROM development AS development-editor
COPY --from=development-node /usr/local/bin/node /usr/local/bin/node
COPY --from=development-node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
USER root
# Pre-create the X11 socket directory before VS Code attaches as its non-root user.
RUN install -d -o root -g root -m 1777 /tmp/.X11-unix \
    && ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
USER vscode

FROM base AS automation-worker-build

ARG SHADOW_MIN_VERSION=1:4.13.1+dfsg1-0+deb12u1
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade login passwd \
    && apt-get install -y --no-install-recommends \
        git \
        openssh-client \
    && for shadow_package in login passwd; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$shadow_package")" ge "$SHADOW_MIN_VERSION" || exit 1; \
    done \
    && rm -rf /var/lib/apt/lists/*

COPY requirements/automation-worker.txt /tmp/requirements/automation-worker.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_NO_CACHE_DIR=0 python -m pip install -r /tmp/requirements/automation-worker.txt \
    && rm -f /tmp/requirements/automation-worker.txt

RUN groupadd --system kaori \
    && useradd --system --gid kaori --create-home --home-dir /app kaori
COPY --chown=kaori:kaori app /app/app
COPY --chown=kaori:kaori celery_worker.py /app/
COPY --chown=kaori:kaori scripts/wait_for_db.py /app/scripts/wait_for_db.py
# Portable checkouts use 0700/0600; local Compose runs as the editor UID.
# Normalize image code only; protected runtime mounts keep their original modes.
RUN chmod -R a+rX /app/app /app/scripts \
    && chmod a+r /app/celery_worker.py \
    && mkdir -p /app/instance \
    && chown -R kaori:kaori /app/instance

FROM automation-worker-build AS automation-worker

# Ansible creates private per-process directories beneath this writable root.
# Keep application code read-only for the unprivileged parser.
ENV ANSIBLE_LOCAL_TEMP=/tmp

LABEL org.opencontainers.image.licenses="Apache-2.0"
COPY --chown=kaori:kaori LICENSE NOTICE /app/

# The bundled review worker carries the same pinned Kubespray toolchain.
COPY requirements/kubespray-apply-worker.txt /tmp/requirements/kubespray-apply-worker.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_NO_CACHE_DIR=0 python -m pip install -r /tmp/requirements/kubespray-apply-worker.txt \
    && python -m pip check \
    && rm -f /tmp/requirements/kubespray-apply-worker.txt

RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip /root/.cache/pip \
    && ! python -c 'import pip' >/dev/null 2>&1 \
    && ! python -c 'import ensurepip' >/dev/null 2>&1

USER kaori
CMD ["celery", "--app", "celery_worker:celery_app", "worker", "--queues=automation", "--loglevel=INFO", "--concurrency=1", "--prefetch-multiplier=1", "--hostname=automation@%h"]



# Opt-in image for qualification only. There is no live Apply entrypoint.
FROM automation-worker-build AS automation-kubespray-worker

COPY requirements/kubespray-apply-worker.txt /tmp/requirements/kubespray-apply-worker.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_NO_CACHE_DIR=0 python -m pip install -r /tmp/requirements/kubespray-apply-worker.txt \
    && rm -f /tmp/requirements/kubespray-apply-worker.txt

RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip /root/.cache/pip \
    && ! python -c 'import pip' >/dev/null 2>&1 \
    && ! python -c 'import ensurepip' >/dev/null 2>&1

USER kaori
ENTRYPOINT ["python", "-c", "import sys; sys.exit(78)"]
CMD []


FROM base AS production

# Keep font and report caches outside the protected application filesystem.
ENV XDG_CACHE_HOME=/tmp/.cache

ARG OCI_SOURCE=""
ARG OCI_REVISION=""
ARG OCI_VERSION=""
ARG OCI_CREATED=""
ARG OCI_TITLE=""
ARG OCI_DESCRIPTION=""
ARG OCI_DOCUMENTATION=""
ARG OCI_LICENSES=""

LABEL org.opencontainers.image.source="${OCI_SOURCE}" \
      org.opencontainers.image.revision="${OCI_REVISION}" \
      org.opencontainers.image.version="${OCI_VERSION}" \
      org.opencontainers.image.created="${OCI_CREATED}" \
      org.opencontainers.image.title="${OCI_TITLE}" \
      org.opencontainers.image.description="${OCI_DESCRIPTION}" \
      org.opencontainers.image.documentation="${OCI_DOCUMENTATION}" \
      org.opencontainers.image.licenses="${OCI_LICENSES}"

RUN groupadd --system kaori \
    && useradd --system --gid kaori --create-home --home-dir /app kaori

COPY --chown=kaori:kaori app /app/app
COPY --chown=kaori:kaori migrations /app/migrations
COPY --chown=kaori:kaori LICENSE NOTICE /app/
COPY --chown=kaori:kaori run.py celery_worker.py gunicorn.conf.py /app/
COPY --chown=kaori:kaori \
    scripts/wait_for_db.py \
    scripts/validate_production_env.py \
    scripts/server_database_boundary.py \
    scripts/server_migrate_db.sh \
    scripts/server_native_migrate.py \
    scripts/inventory_native_enrollment.py \
    scripts/ssh_native_enrollment.py \
    scripts/ssh_enrollment_approval.py \
    scripts/inventory_native_publish.py \
    scripts/report_native_publication.py \
    scripts/report_publication_handoff_writer.py \
    scripts/openbao_native_recovery.py \
    /app/scripts/
COPY --chown=kaori:kaori scripts/devcontainer/provision_native_startup.py /app/scripts/devcontainer/
COPY --from=frontend-build --chown=kaori:kaori \
    /build/app/static/css/output.css \
    /app/app/static/css/output.css
COPY --from=frontend-build --chown=kaori:kaori \
    /build/app/static/vendor \
    /app/app/static/vendor
COPY --from=frontend-build --chown=kaori:kaori \
    /build/app/static/fonts \
    /app/app/static/fonts

RUN mkdir -p \
        /app/instance \
        /app/instance/report-render-staging \
        /app/instance/report-download-cache \
        /app/instance/archive-download-cache \
        /app/instance/archive-staging \
        /app/instance/celery-beat \
    && chown -R kaori:kaori /app/instance

RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip /root/.cache/pip \
    && ! python -c 'import pip' >/dev/null 2>&1 \
    && ! python -c 'import ensurepip' >/dev/null 2>&1

# Named runtime user preserves passwd/group ownership and operator-readable identity.
# hadolint ignore=DL3066
USER kaori

EXPOSE 5000

CMD ["gunicorn", "--config", "gunicorn.conf.py", "run:app"]
