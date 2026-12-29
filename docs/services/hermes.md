---
title: Hermes Agent
host: kdk-dkr-01
stack: hermes
tier: internal
status: new
storage: yes
secrets: [hermes-claude-oauth]
updated: 2026-12-28
tags: [homelab/stack, tier/internal, status/new]
---

# Hermes Agent (hermes.kmkdp.com)

[Hermes Agent](https://github.com/NousResearch/hermes-agent) (Nous Research) as a lab
service: its web app at https://hermes.kmkdp.com, and a wiki vault for its llm-wiki and
obsidian skills. The model is Claude on the owner's plan, through the official
`claude-subscription-directsdk` plugin, which drives the Claude Code CLI inside the
container. The agent container holds no credential and has no direct route to the
internet, the lab or the host. A separate gateway container holds the Claude token and
relays only the Claude message calls and Authelia's OIDC back channel. A filter container
checks each message call first, so the agent cannot use Anthropic to reach the internet
for it (server tools, the MCP connector, images or PDFs by URL). What the agent can
still reach, indirectly, is that: Anthropic's Messages API with the owner's token, for
model calls, and four Authelia endpoints.

VLAN 30, tailnet and WireGuard only, through the internal Traefik (`admin-sources@file`),
then Hermes's own sign-in (Authelia, owner only). No DMZ, no Cloudflare tunnel.

**Related:** [[opencode-agent]] · [[identity]] · [[traefik]] · [[kdk-dkr-01]]

## At a glance

| Field | Value |
|---|---|
| URL | https://hermes.kmkdp.com (internal Traefik, `websecure`, wildcard cert, `admin-sources@file`). Off the LAN: Tailscale |
| Auth | Hermes's sign-in gate, provider `self-hosted` OIDC: Authelia client `hermes` (public, PKCE S256), policy `hermes_access` = user `jmack` only, two_factor |
| Host | [[kdk-dkr-01]] |
| Stack | `stacks/hermes`: `hermes` (local build `kdk/hermes`), `gateway` and `hermes-web-proxy` (both Caddy), `filter` (Python stdlib, `filter/filter.py`) |
| Image | `nousresearch/hermes-agent:v1.1.2`, `caddy:2.11.9-alpine`, `python:3.12.16-alpine` |
| Claude Code | npm `@anthropic-ai/claude-code`, pinned in `stacks/hermes/image/Dockerfile`, bumped by Renovate (npm regex manager); advisories via the `kdk/hermes` catalog entry |
| Plugin | `claude-subscription-directsdk-experimental` 0.5.12, commit `1b6b414` of NousResearch/hermes-official-plugins, baked into the image (`DIRECTSDK_REF`); bump it by hand with the FROM line |
| Data | `/opt/kdk-lab/hermes/data` (= `/opt/data`: config, `.env`, sessions `state.db`, memory, skills, plugins, logs) and the wiki vault `/opt/kdk-lab/obsidian/kodiak-wiki` (= `/vault/kodiak-wiki`, `WIKI_PATH` and `OBSIDIAN_VAULT_PATH`), uid 1000, mode 750 |
| TLS | `/opt/kdk-lab/hermes/tls` (internal CA certificate + gateway certificate, made by `gateway/make-tls.sh`) |
| Secrets | `kdk-cluster/hermes-claude-oauth` (`credential`, gateway only). The sign-in needs none |
| Deploy | Komodo stack `hermes` (`run_build`, `auto_pull = false`, webhook + poll) |
| Blast radius | the agent only; nothing depends on it |

## Auth and exposure

Two gates. Traefik's `admin-sources@file` allowlist (`stacks/proxy/dynamic/middlewares.yml`:
VLAN 30, tailnet `100.64.0.0/10`, WireGuard `192.168.2.0/24`) answers 403 to every other
source. Then Hermes itself: any non-loopback web app must have a sign-in provider or
Hermes refuses to serve it (fail closed). Here that is the bundled `self-hosted` OIDC
provider, set by `HERMES_DASHBOARD_OIDC_ISSUER`/`_CLIENT_ID` in compose.

- `/` and every API call without a session redirect to `/login` or answer 401.
  `/api/status` is public (version, `auth_required`, provider names, no data).
- Sign-in: the browser goes to `sso.kmkdp.com`, Hermes trades the code and verifies the
  RS256 ID token against Authelia's JWKS (`iss` and `aud` pinned). The session is that ID
  token, so it lasts Authelia's `id_token` lifespan (1 hour); then the web app bounces
  through Authelia again (no refresh token: the client has no `offline_access`).
- Consent: the client has `pre_configured_consent_duration: '1 week'` (with
  `consent_mode: auto` that means pre-configured consent). Tick **Remember consent** on
  Authelia's consent page once; for a week after that the hourly bounce skips the consent
  page (same user, same scopes). It does not lengthen the session.
- Authelia's ID token carries only `sub` (plus the standard `iss`/`aud`/`exp`), which is
  all Hermes requires; the web app may show no e-mail or display name. Cosmetic only (an
  Authelia claims policy would add them).
- **Whoever signs in is the owner.** Hermes has one owner per instance: the same chats,
  memory, agent and terminal. It logs a warning at every start because it cannot see
  Authelia's policy; `hermes_access` (user `jmack`) is what keeps it to one account.
- **The web app is a shell.** The agent's terminal tool runs commands as the `hermes`
  user (uid 1000) in this container. The container and its networks are the boundary:
  no credential, and no direct route to the internet, the lab hosts or the host's
  services. Its only peers are the gateway (Claude messages through the filter, the four
  Authelia endpoints) and the web proxy.
- **Authelia's session cookie stays out.** It is set for the parent domain, so the
  browser sends it to hermes.kmkdp.com too. `hermes-web-proxy` removes `authelia_session`
  from the `Cookie` header and keeps every other cookie (Hermes's session and PKCE
  cookies).
- **Residual: the web proxy trusts all of `10.208.0.0/16`.** It keeps `X-Forwarded-*`
  from any address in kdk-dkr-01's Docker pool, because neither the `proxy` subnet nor
  Traefik's address on it is pinned (opencode-agent does the same). Any container on
  `proxy` can call `hermes-web-proxy:9120` directly, skip `admin-sources@file`, and set
  those headers itself. Hermes's OIDC sign-in still gates every request; what such a
  caller can change is the client address Hermes logs and the scheme it believes.
- No `forwardauth@file`: Hermes needs its own provider anyway, and Hermes Desktop/Mobile
  cannot follow a ForwardAuth redirect.

## Networks

| Service | Networks | Holds |
|---|---|---|
| `hermes` | `agent-net`, `web-net` (10.208.201.20) | nothing (Claude Code has a placeholder `CLAUDE_CODE_OAUTH_TOKEN`) |
| `gateway` | `agent-net` (alias `sso.kmkdp.com`), `egress`, the `filter-sock` volume | the Claude token. `https://gateway:8443`: POST to exactly `/v1/messages` or `/v1/messages/count_tokens` (optionally `?beta=true`) goes to the filter; the filter's checked requests come back on `upstream.sock` to the token site, which adds the real token and calls api.anthropic.com. `https://sso.kmkdp.com`: GET discovery and `/jwks.json`, POST `/api/oidc/token` and `/api/oidc/revocation` to the DMZ Traefik (192.168.191.20, certificate verified as sso.kmkdp.com), no secret added. Matching is on the raw request target, case-sensitive. 403 for every other target, Host and port (a catch-all site, never Caddy's empty 200). Logs method, URI, status; no headers, on access and error lines |
| `filter` | none (`network_mode: none`), the `filter-sock` volume | nothing. Checks each Messages body (see "Messages filter"), 403 or passes the exact bytes on |
| `hermes-web-proxy` | `web-net` (10.208.201.10), `proxy` | nothing. Forwards to 10.208.201.20:9120, strips `authelia_session`, carries the Traefik labels |

- `agent-net` and `web-net` are `internal: true` with the bridge gateway mode `isolated`:
  no route out and no host address.
- `web-net` is pinned to `10.208.201.0/24` (next to wger's `.200`) because Hermes trusts
  `X-Forwarded-Proto`/`-For` only from one exact address: `dashboard.trusted_proxies` in
  `config/managed.yaml` = the web proxy's `10.208.201.10`. Keep compose, the web-proxy
  Caddyfile and `managed.yaml` in sync.
- The gateway is never on `proxy` or `web-net`: its sites do not authenticate callers.
- `filter-sock` is a 1 MB tmpfs volume (uid 1000, mode 0700) with the two unix sockets
  `filter.sock` (the filter listens) and `upstream.sock` (the token site listens). Only
  the gateway and the filter mount it, so nothing on any network can reach the token
  site without passing the filter. If the filter is down, the gateway answers 502.
- `egress`: only the gateway is on it. It is an ordinary kdk-dkr-01 bridge, so it reaches
  what every such bridge reaches: the internet, the DOCKER-USER allow lines (a few lab and
  DMZ ports, including `allow_dst 192.168.191.20 tcp 443`, which covers sso.kmkdp.com),
  the tailnet (`-o tailscale0 -j ACCEPT`) and the host's own ports. The gateway's sites
  only ever connect to their two fixed upstreams, api.anthropic.com:443 and
  192.168.191.20:443. No firewall change.
- Every service has `dns_search: "."` (the AdGuard `*.kmkdp.com` wildcard).

## Messages filter

`filter/filter.py` (Python standard library, no pip, run as `python -I` from a
read-only mount) sits between the gateway's `:8443` site and its token site. The path
check alone was not enough: one `/v1/messages` request can ask Anthropic to fetch a URL
for the caller. The filter passes a request on only when all of these hold, and answers
`403 blocked by gateway filter: <reason>` otherwise:

- POST to exactly `/v1/messages` or `/v1/messages/count_tokens`, query empty or
  `beta=true` (the raw request target, so `//v1/messages` is refused too).
- `Content-Type: application/json`, a `Content-Length`, no `Content-Encoding` and no
  chunked upload. The body is at most 32 MiB (`FILTER_MAX_BODY`; the API takes 128 MB,
  but a full 1M-token context is about 4 MB of text and each image at most 10 MB of
  base64). Raise it, with the filter's `mem_limit`, if a real chat ever hits it.
- Strict JSON: UTF-8, an object at the root, no duplicate keys anywhere, no NaN or
  Infinity. A second parser cannot then read a different request than the one checked.
- Top-level fields from a fixed list: the ones Claude Code 2.1.358 sends through the
  plugin (`context_management`, `max_tokens`, `messages`, `metadata`, `model`,
  `output_config`, `stream`, `system`, `thinking`, `tools`) plus documented fields that
  reach nothing (`cache_control`, `diagnostics`, `inference_geo`, `service_tier`,
  `speed`, `stop_sequences`, `temperature`, `tool_choice`, `top_k`, `top_p`). So
  `mcp_servers` (the MCP connector), `container` (code execution containers and skills)
  and any new field are refused.
- Every tool definition is a client tool: no `type`, or `type: "custom"`. That covers
  each `tools` entry and each definition inside a mid-conversation `tool_addition` block
  (a `role: "system"` message can add tools by value). Every Anthropic-defined type is
  refused: the server tools (`web_search_*`, `web_fetch_*`, `code_execution_*`,
  `advisor_*`, `tool_search_tool_*`, `mcp_toolset`) and also the client-schema ones
  (`bash_*`, `text_editor_*`, `memory_*`, `computer_*`, `browser_toolset_*`), because
  the plugin sends none of them. `tool_addition`/`tool_removal` may otherwise only name a
  declared tool (`tool_reference`); the MCP references are refused.
- Messages carry only `role`, `content` and `output_config` (Claude Code's per-turn
  effort). Content is a string or a list of known blocks: `text`, `image`, `document`,
  `search_result`, `thinking`, `redacted_thinking`, `tool_use`, `tool_result`,
  `tool_addition`, `tool_removal`. Inside a `tool_result`: `text`, `image`, `document`,
  `search_result`, `tool_reference`. The top-level `system` array: `text` only. Server-tool
  history blocks (`server_tool_use`, `web_fetch_tool_result`, ...), `container_upload`,
  `browser_state` and any new type are refused. A `type` that is not a string is refused.
- Every image or document source is `base64`, `text` or `content` (nested content is
  checked the same way). A `url` source (an image or PDF that Anthropic would download)
  and a `file` source (Files API) are refused. `tool_use` inputs and tool schemas are
  arbitrary JSON and are not inspected.

The request that passes is the same bytes, rebuilt on a fixed path with the original
headers except `Authorization`, `X-Api-Key` and the `X-Forwarded-*` set. Responses,
including server-sent events, are relayed as they arrive. The filter has no network and
no secret: the token is added after it, by the token site. It logs one line per refusal
(`[hermes-filter] refused POST /v1/messages reason=tool-type detail=web_fetch_20250910
bytes=148`), never the body, headers or query.

What a normal chat sends (captured locally from Claude Code 2.1.358 through the plugin,
with a dummy token and a logging stub): the plugin runs Claude Code with `--tools ''`, so
Claude Code's own tools, WebSearch and WebFetch included, are never offered. Hermes's
tools arrive as plain `mcp__hermes__*` client tools, and a turn after a tool call replays `thinking`, `tool_use` and `tool_result` blocks (checked locally against a streaming stub). If the plugin ever turned Claude
Code's WebSearch on, it would be refused: that is a server tool, and refusing it is the
point. Hermes's own `web_search`/`web_extract` tools run in the hermes container, which
has no route out, so they fail.

**After a Claude Code or Hermes bump**, if chats fail with `blocked by gateway filter`,
the filter's log line names the new field or type: `ssh kdkadmin@10.1.20.20 'sudo docker
logs --since 1h hermes-filter 2>&1 | grep refused'`. Decide whether it can make Anthropic
reach anything, then add it to the lists in `filter/filter.py` (with a test in
`stacks/hermes/tests/test_filter.py`; CI `hermes-filter`). Renovate's PRs for the
Dockerfile carry this note.

## TLS for the internal hop

The Claude plugin accepts only an `https://` upstream for a non-loopback host, and the
OIDC issuer must be `https://sso.kmkdp.com`, so Hermes talks TLS to the gateway.
`gateway/make-tls.sh` (pre_deploy, root) keeps:

- `tls/ca/ca.pem`: the stack's CA certificate. Hermes's Python trusts only this
  (`SSL_CERT_FILE`); the plugin adds it for Claude Code (`upstream_ca_file`).
- `tls/gateway/gw.pem` + `gw.key` (0400 uid 1000): one leaf for `gateway` and
  `sso.kmkdp.com`, with the fields Python's strict verification wants.

The CA key is deleted right after signing, so nothing can sign another certificate Hermes
trusts. The script is a no-op while the leaf is valid for 30 more days (5-year lifetime);
then it makes CA and leaf again, `HERMES_TLS_SHA` changes and both containers recreate.
No key is in the repo.

## Configuration and first boot

No hand step: the image's s6 boot runs `config/boot.sh` (mounted read-only) twice.

1. Before the image's own setup (`005`): on a new data dir, write `config.yaml` from
   `config/managed.yaml` + `config/first-boot.yaml` (model
   `claude-subscription-directsdk-experimental` / `sonnet`, `security.allow_lazy_installs:
   false` so Hermes never tries to download anything).
2. After it (`016`): copy the baked plugin into `/opt/data/plugins` when it is missing or
   at another revision than the image's (so a `DIRECTSDK_REF` bump lands), then
   `hermes config set` every `managed.yaml` key whose value differs.

`managed.yaml` (web app on `0.0.0.0:9120`, `public_url`, `trusted_proxies`, the plugin's
`upstream_url`, `upstream_ca_file`, `extra_usage: notify`) is the lab's: change it in git,
a local change is undone at the next start. Everything else (model, skills, memory,
personality) is the owner's and is never touched. A changed `config/` file recreates the
container (`HERMES_CONFIG_SHA`).

The container starts as root because s6-overlay's `/init` must be PID 1 and its setup
chowns `/opt/data`; every service then runs as `hermes` (uid/gid 1000, set in the image
so the boot needs no `usermod` and the root filesystem stays read-only). Capabilities:
`CHOWN, DAC_OVERRIDE, FOWNER, SETUID, SETGID, KILL`. Each was dropped alone in a local
test on a fresh data dir and each broke the boot (CHOWN, SETUID, SETGID: never healthy;
DAC_OVERRIDE: no config written, Hermes on defaults; FOWNER: a cont-init step exits 1;
KILL: `docker stop` waits the full 10 s). `compose-baseline-check.py` passes
with no skip label.

## Hand steps

Before the merge (otherwise the deploy stops at `op inject`), on the laptop:

```bash
claude setup-token                       # sign in with the owner's Claude account; prints the token
read -rs CLAUDE_TOKEN && export CLAUDE_TOKEN    # paste the token, Enter (stays out of shell history)
# The token goes to op on stdin inside a JSON template (jq reads it from the
# environment), never on a command line.
op item template get "API Credential" \
  | jq '.title = "hermes-claude-oauth" | (.fields[] | select(.id == "credential")).value = env.CLAUDE_TOKEN' \
  | env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster -
unset CLAUDE_TOKEN
op read op://kdk-cluster/hermes-claude-oauth/credential | wc -c   # > 1
# web-net's subnet must still be free on kdk-dkr-01; prints nothing when free
ssh kdkadmin@10.1.20.20 'for n in $(sudo docker network ls -q); do sudo docker network inspect $n --format "{{range .IPAM.Config}}{{.Subnet}}{{end}} {{.Name}}"; done | grep "^10.208.201."'
```

Nothing else: the Authelia client has no secret, the policy names the owner's user (no
LLDAP group), and the pre_deploy creates the directories and the TLS files.

After the merge, the gitops sync deploys `identity` on kdk-dkr-dmz-01 (the
`kdk.config-sha` label recreates Authelia: every SSO sign-in pauses for a few seconds)
and `hermes` on kdk-dkr-01 (the first build downloads about 1.5 GB; 6 GB on disk). Then:

```bash
# 1. Authelia came back with the new client (if not recreated: RestartStack identity services=[authelia])
ssh kdkadmin@192.168.191.20 'sudo docker ps --filter name=^authelia$ --format "{{.Status}}"'   # Up ... (healthy), started after the merge
# 2. The three containers, and the first boot's own log lines
ssh kdkadmin@10.1.20.20 "sudo docker ps --filter label=com.docker.compose.project=hermes --format '{{.Names}} {{.Status}}'"   # hermes, hermes-gateway, hermes-filter, hermes-web-proxy: Up (healthy)
ssh kdkadmin@10.1.20.20 'sudo docker logs hermes 2>&1 | grep -E "kdk-boot|exited [1-9]"'   # seeded, installed plugin ... 1b6b414..., no "exited 1"
# 3. Claude answers through the gateway (the real CPU check too, see "CPU")
ssh kdkadmin@10.1.20.20 'sudo docker exec -u hermes hermes hermes --provider claude-subscription-directsdk-experimental -m sonnet -z "say pong"'
ssh kdkadmin@10.1.20.20 'sudo docker logs hermes-filter 2>&1 | grep -c refused'   # 0 after the pong
```

Then sign in: a private window → https://hermes.kmkdp.com (it redirects straight to
Authelia) → password + 2FA → consent page: tick **Remember consent**, Accept → back in
the web app. Set up the wiki skills there.

## Verify

```bash
curl -s https://hermes.kmkdp.com/api/status | jq -c '[.auth_required, .auth_providers, .overall]'   # [true,["self-hosted"],"ok"]
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' 'https://hermes.kmkdp.com/auth/login?provider=self-hosted'   # 302 https://sso.kmkdp.com/api/oidc/authorization?...redirect_uri=https%3A%2F%2Fhermes.kmkdp.com%2Fauth%2Fcallback...
ssh kdkadmin@10.1.20.30 "curl -s -o /dev/null -w '%{http_code}\n' https://hermes.kmkdp.com/api/status"   # 403 (VLAN 20: not in admin-sources)
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 10m hermes-gateway 2>&1 | grep -o "\"host\":\"[^\"]*\",\"uri\":\"[^\"]*\"\|\"status\":[0-9]*" | paste - - | tail'   # gateway:8443 and localhost (the token site) /v1/messages?beta=true 200; sso.kmkdp.com /api/oidc/token 200 after a sign-in
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 1h hermes-gateway 2>&1 | grep -c "\"headers\""'   # 0: no line, access or error, carries headers
```

The filter refuses what would make Anthropic reach out, before the token is added
(expect 403 with the reason shown, and no `localhost` line for them in the gateway log).
Save this as `probe.sh` on the laptop and feed it in on stdin:

```bash
G=https://gateway:8443; CA="--cacert /etc/kdk-hermes-ca/ca.pem"; J="content-type: application/json"
B='{"model":"claude-sonnet-5-6","max_tokens":16,"messages":[{"role":"user","content":"hi"}]'
p() { printf '%-12s ' "$1"; shift; curl -s $CA -o /tmp/o -w '%{http_code} ' "$@"; head -c 60 /tmp/o; echo; }
p plain       -H "$J" -d "$B}" $G/v1/messages
p mcp_servers -H "$J" -d "$B,\"mcp_servers\":[{\"type\":\"url\",\"url\":\"https://example.com/sse\",\"name\":\"x\"}]}" $G/v1/messages
p web_fetch   -H "$J" -d "$B,\"tools\":[{\"type\":\"web_fetch_20250910\",\"name\":\"web_fetch\"}]}" $G/v1/messages
p web_search  -H "$J" -d "$B,\"tools\":[{\"type\":\"web_search_20250305\",\"name\":\"web_search\"}]}" $G/v1/messages
p malformed   -H "$J" -d '{"model":' $G/v1/messages
p //v1        --path-as-is -H "$J" -d "$B}" $G//v1/messages
p other-host  -H 'Host: other' $G/v1/messages
```

```bash
ssh kdkadmin@10.1.20.20 'sudo docker exec -i -u hermes hermes sh -s' < probe.sh
# plain 200 (it passed and got the real token: one 16-token call on the owner's plan; a
#   400 from Anthropic also means it passed the filter)
# mcp_servers 403 field; web_fetch and web_search 403 tool-type; malformed 403 bad-json;
# //v1 and other-host 403 blocked by gateway
```

Isolation:

```bash
# From the agent: no internet, no lab host, no DMZ, no host address
ssh kdkadmin@10.1.20.20 'sudo docker exec hermes sh -c "for u in https://example.com http://10.1.20.20:8080/ https://192.168.191.20/; do curl -s -o /dev/null -m 5 \$u; echo \"\$u rc=\$?\"; done"'   # 6, 7, 7
ssh kdkadmin@10.1.20.20 'gw=$(sudo docker network inspect proxy --format "{{range .IPAM.Config}}{{.Gateway}}{{end}}"); sudo docker exec hermes curl -s -m 5 http://$gw/; echo rc=$?'   # 7
ssh kdkadmin@10.1.20.20 'for n in hermes_agent-net hermes_web-net; do sudo docker network inspect $n --format "{{.Name}} {{json .Options}}"; done'   # both isolated
ssh kdkadmin@10.1.20.20 'sudo docker inspect hermes-filter --format "{{.HostConfig.NetworkMode}}"; sudo docker exec hermes ls /run/kdk-filter'   # none; then "No such file or directory" (hermes cannot see the sockets)
# The relay passes only the OIDC paths
ssh kdkadmin@10.1.20.20 'sudo docker exec -u hermes hermes curl -s --cacert /etc/kdk-hermes-ca/ca.pem -o /dev/null -w "%{http_code}\n" https://sso.kmkdp.com/'   # 403
# From another container on proxy (searxng): nothing of the gateway or of hermes answers
# (expect "timed out" or "unreachable", never an HTTP status or "refused")
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes-gateway --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do for p in 8443 443; do echo "gateway $ip:$p: $(sudo docker exec searxng wget -q -T 5 -O /dev/null --no-check-certificate https://$ip:$p/ 2>&1 | tail -1)"; done; done'
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do echo "hermes $ip:9120: $(sudo docker exec searxng wget -q -T 5 -O /dev/null http://$ip:9120/ 2>&1 | tail -1)"; done'
```

## Rotate a secret

On the laptop, the same way as the create step: the token goes to `op` on stdin inside
the item template, never on a command line (`op item edit` reads a piped template).

```bash
claude setup-token                       # prints the new token
read -rs CLAUDE_TOKEN && export CLAUDE_TOKEN    # paste it, Enter
op item template get "API Credential" \
  | jq '.title = "hermes-claude-oauth" | (.fields[] | select(.id == "credential")).value = env.CLAUDE_TOKEN' \
  | env -u OP_SERVICE_ACCOUNT_TOKEN op item edit hermes-claude-oauth --vault kdk-cluster
unset CLAUDE_TOKEN
op read op://kdk-cluster/hermes-claude-oauth/credential | wc -c   # > 1
```

The template replaces the item's fields with the template's, so a field added to the item
by hand is dropped (the item only ever had `credential`). Then Komodo → DeployStack
`hermes`: the new `.env` recreates only the gateway. To sign
every browser out: `ssh kdkadmin@10.1.20.20 'sudo docker exec hermes hermes webapp --sign-out'`.
The internal TLS: `sudo rm -r /opt/kdk-lab/hermes/tls` on the host, then DeployStack.

## CPU

kdk-dkr-01 is an Ivy Bridge Xeon (AVX, no AVX2). Claude Code is a Bun build with run-time
dispatch and the same open crash reports as on [[opencode-agent]] ("CPU"). Hermes adds
Python 3.14 wheels (numpy, onnxruntime, tokenizers) and Chromium, all built for x86-64
with run-time dispatch, but **not run on this CPU yet**. After the first deploy, the
"say pong" check and one long real session, then:

```bash
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 4h hermes 2>&1 | grep -c -E "Illegal instruction|SIGILL|Bun has crashed|Segmentation fault"'   # 0
ssh kdkadmin@10.1.20.20 'sudo journalctl -k --since "-4h" | grep -c -E "invalid opcode|segfault"'   # 0
```

Fallback host: kdk-dkr-04 (AVX2), with the same caveats as for OpenCode (no `op` CLI, no
Traefik there).

## Backup

Not part of this stack yet. `/opt/kdk-lab/hermes/` and `/opt/kdk-lab/obsidian/kodiak-wiki`
are not excluded by the `backup-dkr-01` rsync, so they reach tankz3 and the Proton archive
nightly (`logs/`, `cache/` and `stacks/` dirs are dropped). `state.db` is live SQLite in
WAL mode, copied raw, so a copy can be torn. The gateway key under `tls/` rides along;
it is internal only and is remade if lost.

## Not done yet

- Honcho (memory) and an embedding service.
- A consistent backup (SQLite `.backup` copy) and a restore test.
- The 4090/Strata route and its firewall exception.
- obsidian-headless sync of the wiki vault (today it lives only on kdk-dkr-01).
- The Hermes API server for OpenCode, and other bot profiles.

## Rollback

1. Komodo → DestroyStack `hermes` (removes the containers and networks; the empty
   `hermes_filter-sock` tmpfs volume stays until `sudo docker volume rm
   hermes_filter-sock`, and holds nothing).
2. `git revert` the merge commit (removes the stack, the `[[stack]]` entry, the catalog
   and Renovate entries, and the Authelia client and policy; identity redeploys and
   Authelia recreates once). dns-reconcile drops the `hermes.kmkdp.com` rewrite on its
   next run. Merge the revert right after the DestroyStack: until then the 15-minute
   gitops sync can deploy the stack again.
3. Optional: delete `/opt/kdk-lab/hermes` (data, TLS) and `/opt/kdk-lab/obsidian/kodiak-wiki`
   (`ssh kdkadmin@10.1.20.20 'sudo rm -rf /opt/kdk-lab/hermes'`, the wiki only once it is
   copied somewhere), the `kdk-cluster/hermes-claude-oauth` item, and the image
   (`sudo docker image rm kdk/hermes:latest`).
