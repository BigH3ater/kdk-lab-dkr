# op-injected by the Komodo pre_deploy (op inject -f -i .env.tpl -o .env), then the
# pre_deploy appends OPENCODE_CONFIG_SHA, OPENCODE_GATEWAY_SHA and OPENCODE_WEB_PROXY_SHA.
# compose.yaml hands each value to ONE service by ${VAR} interpolation (no env_file):
# the Claude token only to the gateway, the web password only to agent-web.
#
# Both items live in kdk-cluster (container-read vault) and are separate from the
# laptop build's items. Create them BEFORE the first deploy (docs/services/opencode-agent.md,
# "Hand steps"), or op inject fails and the deploy stops.
#   - opencode-agent-claude-oauth: API Credential item, field credential, holding a
#     `claude setup-token` value for the owner's Claude plan.
#   - opencode-agent-web: Password item, field password (32 letters + digits). OpenCode
#     web UI password, user name `opencode`.
CLAUDE_UPSTREAM_TOKEN="{{ op://kdk-cluster/opencode-agent-claude-oauth/credential }}"
OPENCODE_PASSWORD="{{ op://kdk-cluster/opencode-agent-web/password }}"
