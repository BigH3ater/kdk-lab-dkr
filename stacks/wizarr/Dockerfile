# Wizarr with the kdk LDAP patches (docs/services/wizarr.md, "Local image (patched)").
# Same digest-pinned upstream ref the compose file used before, so Renovate keeps
# bumping it (dmz patch group). The image has no `patch`/`git`, so patches/apply.py
# applies each patch with zero fuzz: if a bump changes the patched code, the build
# FAILS here and the old container keeps running until the patch is re-based.
FROM ghcr.io/wizarrrr/wizarr:v2026.10.1@sha256:08f2c6de534ec7d36d39a4f55b7c5c379021ca881dc519c702aad0ddafbdc67a

# Alpine security fixes upstream has not shipped yet (Trivy 2026-11-30: brotli-libs
# CVE-2026-111497, curl, musl, zlib). Runs as root (upstream has no USER; the
# entrypoint drops to PUID/PGID at start). Docker caches this layer: editing a
# comment or bumping the compose tag does NOT re-run it. To pull new Alpine fixes,
# bump APK_REFRESH (and the -kdkN tag); a FROM bump or a builder prune also re-runs it.
# Needs dl-cdn.alpinelinux.org at build time (docs/network.md, DMZ egress).
# The app's Python wheels in /app/.venv are not upgraded: `uv run --frozen` re-syncs
# them to upstream's uv.lock at start, and the owner accepted the remaining Python
# findings until upstream ships a release (no lockfile overrides here).
ARG APK_REFRESH=2026-11-30
RUN echo "apk refresh $APK_REFRESH" && apk upgrade --no-cache

COPY patches/ /tmp/kdk-patches/
# grep = belt and braces: the refusal string must be in the shipped file. The
# __pycache__ wipe stops a stale upstream .pyc from ever shadowing the patch.
RUN python3 -I /tmp/kdk-patches/apply.py /tmp/kdk-patches/0001-refuse-existing-ldap-user.patch /app \
    && grep -q "That username is already taken" /app/app/services/ldap/client.py \
    && rm -rf /tmp/kdk-patches /app/app/services/ldap/__pycache__

# No USER / ENTRYPOINT / CMD / WORKDIR here: upstream's (root, then the PUID/PGID
# drop in docker-entrypoint.sh, gunicorn via uv, /app) are inherited unchanged.
