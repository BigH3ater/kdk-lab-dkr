#!/bin/sh
# agent-web entrypoint: run OpenCode's *background service* in the foreground, so
# `opencode pair` (one-time sign-in links) works. Plain `opencode serve` does not: pair
# then starts a second service and its links get 401. The settings go to
# $XDG_CONFIG_HOME/opencode/service.json on the tmpfs, never to the repo or /data.
set -eu
: "${OPENCODE_PASSWORD:?OPENCODE_PASSWORD missing (.env is rendered by the Komodo pre_deploy)}"
mkdir -p "$HOME"
opencode service set hostname 0.0.0.0 >/dev/null
opencode service set port 4096 >/dev/null
opencode service set password "$OPENCODE_PASSWORD" >/dev/null
# The server reads the password from service.json; drop it from the environment so
# the agent's shell commands do not inherit it. (Defence in depth only: the agent runs
# as the same uid and can still read service.json.)
exec env -u OPENCODE_PASSWORD opencode serve --service
