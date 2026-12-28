# OpenCode agent image (stacks/opencode-agent, service agent-web): OpenCode, plus
# Claude Code for the "claude-agent" provider (runs on the owner's Claude plan through
# the credential gateway), plus git, vim, ripgrep, python3 and sqlite3.
# Built by Komodo (run_build) as kdk/opencode-agent:latest. Renovate bumps the FROM
# pin; the Claude Code version below is bumped by Renovate's npm regex manager (renovate.json).
FROM ghcr.io/anomalyco/opencode:2.6.7@sha256:4904d08514cf5013bff093dbeafdd683bfb0ab32ac491aa68346b27516db2da0

# Alpine: Claude Code needs libgcc/libstdc++ and the system ripgrep (USE_BUILTIN_RIPGREP=0).
# --allow-scripts: the package's install script fetches its native binary; without it
# `claude` is a stub. The two --version calls fail the build if either binary is broken.
RUN apk add --no-cache git vim ripgrep nodejs npm libgcc libstdc++ bash sqlite curl ca-certificates python3 \
 && npm install -g @anthropic-ai/claude-code@2.1.357 --allow-scripts=@anthropic-ai/claude-code \
 && npm cache clean --force \
 && rm -rf /root/.npm \
 && claude --version \
 && opencode --version \
 && rm -rf /root/.claude /root/.claude.json

ENV USE_BUILTIN_RIPGREP=0 \
    EDITOR=vim \
    VISUAL=vim
