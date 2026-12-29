# Hermes Agent image (stacks/hermes, service hermes): Hermes, plus the Claude Code CLI that
# the claude-subscription-directsdk plugin drives, plus that plugin baked in so the
# container never needs the internet. Built by Komodo (run_build) as kdk/hermes:latest.
# Renovate bumps the FROM pin; the Claude Code version is bumped by Renovate's npm regex
# manager (renovate.json). docs/services/hermes.md.
FROM nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312

# Claude Code. --allow-scripts: the package's install script fetches its native binary;
# without it `claude` is a stub, and `claude --version` fails the build. npm's global bin is
# not on the image's PATH, hence the symlink.
RUN npm install -g --allow-scripts=@anthropic-ai/claude-code @anthropic-ai/claude-code@2.1.358 \
 && ln -sf "$(npm prefix -g)/bin/claude" /usr/local/bin/claude \
 && claude --version \
 && npm cache clean --force \
 && rm -rf /root/.npm /root/.claude /root/.claude.json

# The Claude subscription model provider (official, experimental), installed at build time
# into a seed home. config/boot.sh copies it into /opt/data/plugins on a boot where it is
# missing or at another revision, so a bump here reaches the running instance.
# Installed from the official repo URL at our own reviewed commit (0.5.12), not by catalog
# name: the live catalog's pin moves upstream, and an install off that pin is scanned as a
# community source whose caution findings need --force (a dangerous verdict still blocks;
# the kill list still applies). No default plugins (LAZY_INSTALLS off). The check fails the
# build unless the seed holds exactly this plugin, source and commit. Bump: docs/services/hermes.md.
ARG DIRECTSDK_REF=1b6b4148f3c6d11617caa9bca7b5ad634cba7df6
RUN mkdir -p /opt/kdk-seed/home \
 && HERMES_HOME=/opt/kdk-seed/home HERMES_DISABLE_LAZY_INSTALLS=1 /opt/hermes/.venv/bin/hermes plugins install \
      "https://github.com/NousResearch/hermes-official-plugins#claude-subscription-directsdk" \
      --ref "$DIRECTSDK_REF" --force --yes-deps --no-enable \
 && /opt/hermes/.venv/bin/python -I -c 'import json, sys; m = json.load(open("/opt/kdk-seed/home/plugins/.install-metadata.json")); e = m.get("claude-subscription-directsdk-experimental") or {}; want = {"revision": sys.argv[1], "source": "https://github.com/NousResearch/hermes-official-plugins#claude-subscription-directsdk", "pinned": True}; got = {k: e.get(k) for k in want}; sys.exit(0 if got == want and list(m) == ["claude-subscription-directsdk-experimental"] else "seed plugins %s, record %s != %s" % (sorted(m), got, want))' "$DIRECTSDK_REF" \
 && test -f /opt/kdk-seed/home/plugins/claude-subscription-directsdk-experimental/plugin.yaml \
 && chmod -R a+rX /opt/kdk-seed

# The runtime user is uid/gid 1000, like every other /opt/kdk-lab directory, set here rather
# than with HERMES_UID/HERMES_GID: the image's boot-time remap runs usermod, which needs a
# writable /etc and so breaks read_only. /opt/data is the only path the image gives the
# build uid; build-uid tells the stage2 hook there is nothing left to re-own.
RUN usermod -u 1000 hermes && groupmod -g 1000 hermes \
 && chown 1000:1000 /opt/data \
 && echo 1000 > /etc/hermes/build-uid \
 && test "$(id -u hermes):$(id -g hermes)" = "1000:1000"

# Lab boot hooks (s6-overlay cont-init, run as root in name order around the image's own
# 01-hermes-setup / 015-supervise-perms / 02-reconcile-profiles). Both only call the
# read-only mounted config/boot.sh, so the logic lives in the repo next to compose.yaml.
#   005: before 01, seeds config.yaml on the first boot (offline settings in place before
#        01 tries to fetch the catalog's default plugins).
#   016: after 01 has fixed ownership, installs the baked plugin when missing or at another
#        revision, and re-applies the lab's infrastructure keys (web app, trusted proxy,
#        plugin upstream).
RUN printf '#!/command/with-contenv /bin/sh\n[ -f /etc/kdk-hermes/boot.sh ] || exit 0\nexec /bin/sh /etc/kdk-hermes/boot.sh %s\n' seed > /etc/cont-init.d/005-kdk-seed \
 && printf '#!/command/with-contenv /bin/sh\n[ -f /etc/kdk-hermes/boot.sh ] || exit 0\nexec /bin/sh /etc/kdk-hermes/boot.sh %s\n' apply > /etc/cont-init.d/016-kdk-apply \
 && chmod 755 /etc/cont-init.d/005-kdk-seed /etc/cont-init.d/016-kdk-apply
