# Wizarr, upstream plus an Alpine package refresh (docs/services/wizarr.md, "Local image").
# Same digest-pinned upstream ref the compose file used before, so Renovate keeps
# bumping it (dmz patch group). The old LDAP patch (kdk 0001) is gone: upstream
# fixed the same issue in v2026.12.0 (GHSA-6hqr-cjjg-c9v7). The check at the end
# fails the build if a later bump brings the old behaviour back.
FROM ghcr.io/wizarrrr/wizarr:v2026.12.2@sha256:078d754c15b2f0ea64c0930884e7c183da81df7a104d84e2d9029902805dacef

# Alpine security fixes upstream has not shipped yet (Trivy 2026-12-28 on v2026.12.2:
# 17 fixable HIGH in busybox, ssl_client, libssl3/libcrypto3, sqlite-libs). Runs as
# root (upstream has no USER; the entrypoint drops to PUID/PGID at start). Docker
# caches this layer: editing a comment or bumping the compose tag does NOT re-run it.
# To pull new Alpine fixes, bump APK_REFRESH (and the -kdkN tag); a FROM bump or a
# builder prune also re-runs it. Needs dl-cdn.alpinelinux.org at build time
# (docs/network.md, DMZ egress). The app's Python wheels in /app/.venv are not
# upgraded: `uv run --frozen` re-syncs them to upstream's uv.lock at start.
ARG APK_REFRESH=2026-12-28
RUN echo "apk refresh $APK_REFRESH" && apk upgrade --no-cache

# Upstream's own fix for finding F1 must be in the shipped file: create_user()
# searches for an existing entry and refuses it, and the helper that overwrote an
# existing entry's mail + password is gone. A bump that undoes either fails here.
RUN grep -q "def _existing_user_dn" /app/app/services/ldap/client.py \
    && ! grep -q "_update_existing_user" /app/app/services/ldap/client.py

# No USER / ENTRYPOINT / CMD / WORKDIR here: upstream's (root, then the PUID/PGID
# drop in docker-entrypoint.sh, gunicorn via uv, /app) are inherited unchanged.
