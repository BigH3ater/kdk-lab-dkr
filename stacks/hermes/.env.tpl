# op-injected by the Komodo pre_deploy (op inject -f -i .env.tpl -o .env), then the
# pre_deploy appends HERMES_CONFIG_SHA, HERMES_GATEWAY_SHA, HERMES_FILTER_SHA,
# HERMES_WEB_PROXY_SHA and HERMES_TLS_SHA. compose.yaml hands the token to ONE service by ${VAR} interpolation
# (no env_file): only the gateway.
#
# The item lives in kdk-cluster (container-read vault) and is separate from the laptop
# test's item and from opencode-agent's. Create it BEFORE the first deploy
# (docs/services/hermes.md, "Hand steps"), or op inject fails and the deploy stops.
#   - hermes-claude-oauth: API Credential item, field credential, holding a
#     `claude setup-token` value for the owner's Claude plan.
# The web app sign-in needs no secret: Hermes is a public PKCE client of Authelia.
CLAUDE_UPSTREAM_TOKEN="{{ op://kdk-cluster/hermes-claude-oauth/credential }}"
