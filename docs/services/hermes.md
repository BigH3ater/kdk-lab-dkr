---
title: Hermes Agent
host: kdk-dkr-01
stack: hermes
tier: internal
status: new
storage: yes
secrets: [hermes-claude-oauth]
updated: 2026-12-29
tags: [homelab/stack, tier/internal, status/new]
---

# Hermes Agent (hermes.kmkdp.com)

[Hermes Agent](https://github.com/NousResearch/hermes-agent) (Nous Research) as a lab
service: its web app at https://hermes.kmkdp.com, and a wiki vault for its llm-wiki and
obsidian skills (the vault's gold layer is read-only to the agent). The model is Claude
on the owner's plan, through the official `claude-subscription-directsdk` plugin, which
drives the Claude Code CLI inside the container. The agent container holds no credential
and has no direct route to the internet, the lab or the host. A separate gateway container holds the Claude token and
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
| Plugin | `claude-subscription-directsdk-experimental` 0.5.12, commit `1b6b414` of NousResearch/hermes-official-plugins, baked into the image (`DIRECTSDK_REF`), installed by repo URL so the build does not follow the live catalog; bump it by hand ([Plugin pin](#plugin-pin)) |
| Data | `/opt/kdk-lab/hermes/data` (= `/opt/data`: config, `.env`, sessions `state.db`, memory, skills, plugins, logs) and the wiki vault `/opt/kdk-lab/obsidian/kodiak-wiki` (= `/vault/kodiak-wiki`, `WIKI_PATH` and `OBSIDIAN_VAULT_PATH`), and its gold layer `/opt/kdk-lab/obsidian/kodiak-wiki-gold` (beside the vault, mounted read-only on the vault's `wiki/` = `/vault/kodiak-wiki/wiki`; [Wiki vault](#wiki-vault)), uid 1000, mode 750 |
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
- Headers: `Content-Type: application/json`, with no parameter or only
  `charset=utf-8` (any case, quoted or not); a `Content-Length`; `Content-Encoding`
  absent or `identity`; no `Transfer-Encoding`. `Content-Type`, `Content-Encoding`,
  `Content-Length` and `Transfer-Encoding` may each appear only once
  (`repeated-header`). The body is at most 32 MiB (`FILTER_MAX_BODY`; the API takes
  128 MB, but a full 1M-token context is about 4 MB of text and each image at most
  10 MB of base64).
- A byte pre-scan before parsing: nesting at most 64 deep (`too-deep`; Claude Code
  2.1.358 sends 12) and at most 1,000,000 tokens, counting strings, brackets and commas
  (`too-many-tokens`; a 4 MB conversation is about 160,000).
- Strict JSON: UTF-8, an object at the root, no duplicate keys anywhere, no NaN or
  Infinity. A second parser cannot then read a different request than the one checked.
- Top-level fields from a fixed list: the ones Claude Code 2.1.358 sends through the
  plugin (`context_management`, `max_tokens`, `messages`, `metadata`, `model`,
  `output_config`, `stream`, `system`, `thinking`, `tools`) plus documented fields that
  reach nothing (`cache_control`, `diagnostics`, `inference_geo`, `service_tier`,
  `speed`, `stop_sequences`, `temperature`, `tool_choice`, `top_k`, `top_p`).
  Everything else is refused (`field`), see "Known refusals".
- `metadata` holds only `user_id`. `context_management` holds only `edits`, and each edit
  is `clear_thinking_20251015` (keys `type`, `keep`) or `clear_tool_uses_20250919` (keys
  `type`, `trigger`, `keep`, `clear_at_least`, `exclude_tools`, `clear_tool_inputs`):
  they only drop content from what the model sees and return nothing to replay.
- Every tool definition is a client tool: `type` absent or `"custom"` (an explicit
  `null` is refused), a string `name`, an object `input_schema`, and otherwise only
  `description`, `cache_control`, `eager_input_streaming`, `strict`, `input_examples`
  (`tool-field` for anything else, such as `allowed_callers`, which lets code execution
  call the tool, `defer_loading` or `max_uses`). That covers each `tools` entry and each
  definition inside a mid-conversation `tool_addition` block. Every Anthropic-defined
  type is refused: the server tools (`web_search_*`, `web_fetch_*`, `code_execution_*`,
  `advisor_*`, `tool_search_tool_*`, `mcp_toolset`) and also the client-schema ones
  (`bash_*`, `text_editor_*`, `memory_*`, `computer_*`, `browser_toolset_*`), because
  the plugin sends none of them. `tool_addition`/`tool_removal` may otherwise only name a
  declared tool (`tool_reference`, keys `type` and `name`); the MCP references are refused.
- Messages: `role` is `user`, `assistant` or `system`, with only `role` and `content`.
  A `system` message (mid-conversation instructions) may also carry `output_config`
  (only `effort`: Claude Code's per-turn effort) and `clear_at` (`never`,
  `next_user_message` or null: whether it renders on later turns).
- Content is a string or a list of blocks, each with a fixed key list (`block-field`):

  | Block | Keys | Where |
  |---|---|---|
  | `text` | `type`, `text`, `cache_control`, `citations` | everywhere |
  | `image` | `type`, `source`, `cache_control` | user/assistant messages, tool results, document content |
  | `document` | `type`, `source`, `cache_control`, `citations`, `context`, `title` | user/assistant messages, tool results |
  | `search_result` | `type`, `source` (a label string), `title`, `content` (text blocks), `cache_control`, `citations` | user/assistant messages, tool results |
  | `thinking` / `redacted_thinking` | `type`, `thinking`, `signature` / `type`, `data` | user/assistant messages |
  | `tool_use` | `type`, `id`, `name`, `input`, `cache_control`, `caller`, `toolset_name` (null only) | user/assistant messages |
  | `tool_result` | `type`, `tool_use_id`, `content`, `is_error`, `cache_control` | user/assistant messages |
  | `tool_reference` | `type`, `tool_name`, `cache_control` | tool results |
  | `tool_addition` / `tool_removal` | `type`, `tool`, `cache_control` | all messages |

  The `tool_use` keys are the ones the API returns (Claude Code replays its answers),
  checked against the GA and beta response schemas. A `system` message takes `text`,
  `tool_addition` and `tool_removal` only; the top-level `system` array takes `text`
  only. Every other type is refused (`block-type`): server-tool history
  (`server_tool_use`, `web_fetch_tool_result`, ...), `compaction`, `fallback`,
  `container_upload`, `browser_state`, `mcp_*` and any new type. A `type` that is not a
  string is refused. `text`, `thinking`, `signature`, `data`, `media_type`, `id`, `name`,
  `tool_use_id`, `tool_name` and a `search_result`'s `source` must be strings, `title`
  and `context` strings or null (`block-field` / `source-field`).
- `tool_use.caller`, when present, is exactly `{"type": "direct"}` (`caller`): the other
  documented forms (`code_execution_20250825`, `code_execution_20260120`) name a code
  execution tool that called it inside Anthropic's container.
- Sources: an image takes only `base64` (`type`, `media_type`, `data`); a document takes
  `base64` or `text` (same keys) or `content` (`type`, `content`: text and image blocks,
  checked the same way). A `url` source (Anthropic would download it), a `file` source
  (Files API) and any extra key on a source (`source-field`) are refused.
- Allowed keys whose values are not walked, because they only shape the model call and
  name nothing Anthropic would reach: `model`, `max_tokens`, `stream`, `thinking`,
  top-level `output_config`, `tool_choice`, `stop_sequences`, `temperature`, `top_k`,
  `top_p`, `service_tier`, `speed`, `inference_geo`, `diagnostics`, every
  `cache_control`, `metadata.user_id`, the values inside a context-management edit
  (`keep`, `trigger`, ...), a tool's `input_schema` and `input_examples`, a `tool_use`'s
  `input`, `tool_result.is_error`, `citations`. The `anthropic-beta` header is not
  checked either: a beta only enables a body shape, and the body is checked.

The request that passes is the same bytes, rebuilt on a fixed path with a fixed
`Content-Type: application/json`, a recomputed `Content-Length` and only the request
headers Claude Code 2.1.358 sends: `Accept`, `Accept-Encoding`, `anthropic-beta`,
`anthropic-version`, `anthropic-dangerous-direct-browser-access`, `User-Agent`, `X-App`,
`X-Claude-Code-Session-Id` and the `X-Stainless-*` set it uses. Everything else is
dropped, not refused: `Authorization` and `X-Api-Key` (the token site sets the token),
`Cookie`, `Forwarded`, `Via`, `Expect`, the `X-Forwarded-*` set the `:8443` site adds,
and any header a caller invents. The token site's Caddy then adds `Via: 1.1 Caddy` (seen
at a local stub) and the real `Authorization` toward Anthropic. Responses, including
server-sent events, are relayed as they arrive. The filter has no network and no
secret. It logs one line per refusal (`[hermes-filter] refused POST /v1/messages
reason=tool-type detail=web_fetch_20250910 bytes=148`), never the body, headers or
query.

Resource bounds (the agent is the caller, so it can try to crash the filter):

- At most 32 connections at a time (one thread each; `pids_limit` is 128). Past that a
  connection gets `503 gateway filter: busy, retry` at once (log line `busy: connection
  limit 32`).
- At most 4 request bodies are in memory at once (read, checked, sent to the token
  site), and one of them is parsed and checked at a time. A request that waits 60 s for
  a body slot or for its check gets the same 503 (`busy: no body slot in 60s`, `busy: no
  check slot in 60s`). A body must arrive within 30 s, otherwise the connection is
  closed (`body not received: TimeoutError`); sending it on to the token site has the
  same 30 s limit. The answer is not timed: a stream may stay silent for as long as the
  model thinks.
- Thread stacks are 16 MiB. On the image's musl libc the default 128 KiB overflowed
  inside `json.loads` at about 10,000 nested brackets and killed the process
  (SIGSEGV); now even 1,000,000 levels without the pre-scan end in a clean `bad-json`.
- The pre-scan regex uses possessive quantifiers. The plain form kept backtracking
  state for every escape in a string: about 1.3 GiB for one string of 8 million `\n`.
- Memory: checking one body takes up to about 10x its size. Measured peaks, 32 bodies of
  32 MiB sent at once to an upstream that waits 10 s before reading (so 4 bodies stay
  held while one is checked; the rest got 503): 192 MiB for a string of escapes, 400 MiB
  for one string with a non-BMP character (4 bytes per character once decoded), 438 and
  459 MiB at the token cap with dicts and with distinct keys, 417 to 469 MiB at the token
  cap with a non-BMP character in every key, value or list string. 32 copies of a 30 MB
  `{}` bomb are all refused by the token cap at 130 MiB. `mem_limit` is 768m (it was
  512m, which one 30 MB `{}` bomb alone exceeded). Raise it together with
  `FILTER_MAX_BODY` if a real chat ever hits the limit.
- A stalled caller can only hold up Hermes's own Claude calls: a stalled body holds one
  of the 4 body slots for at most 30 s, and a waiting request gives up after 60 s. In a
  local test, 140 stalled uploads held open for 100 s: the filter stayed at 34 tasks, a
  new request got 503 at first and was answered again 40 s in, while the stalls were
  still open.

### Known refusals

Documented Messages features that the filter refuses on purpose. If a Claude Code
bump starts sending one, chats fail with `blocked by gateway filter: <reason>` and the
filter's log names it:

| Feature | Why refused | Log line |
|---|---|---|
| `mcp_servers` (MCP connector) | Anthropic connects to the server | `reason=field detail=mcp_servers` |
| `container` (code execution container, skills) | runs code on Anthropic's side | `reason=field detail=container` |
| `thread` (message threads beta) | server-held conversation: a `continue` request leaves `tools` out, so the filter cannot see the tools it runs with (another client on the same account could have created it) | `reason=field detail=thread` |
| `compaction` field, `compact_20260112` edit, `compaction` blocks | returns a block that must be replayed and can carry tool changes | `reason=field detail=compaction`, `reason=context-edit detail=compact_20260112`, `reason=block-type detail=compaction` |
| `fallbacks` (server-side fallback beta) | a fallback answer comes back with a `fallback` block that later requests would have to replay; not sent by Claude Code 2.1.358 | `reason=field detail=fallbacks`, `reason=block-type detail=fallback` |
| `resumption`, `billing_policy`, `server_timeout_minutes`, `fallback_credit_token` | server-held state or billing, not needed | `reason=field detail=<name>` |
| a non-direct `tool_use.caller` | programmatic tool calling from code execution | `reason=caller detail=code_execution_20260120` |
| `allowed_callers`, `defer_loading` on a tool | code execution may call it; tool search | `reason=tool-field detail=<key>` |
| a non-null `toolset_name`, `tool_result.status`, `image.transformations` | toolsets, the wait tool, beta image handling | `reason=block-field detail=<key>` |

The `inline-tools-2026-09-15` beta needs nothing here: the filter never looked at
`anthropic-beta`, and the beta only lets a `tool_addition` define a tool by value; those
definitions are checked like `tools` entries (a server tool is refused). Allowed after a
check of the Claude API docs: `clear_at` reminders on `system` messages (render scope
only, no tool changes).

### Normal traffic

What a normal chat sends (captured locally from Claude Code 2.1.358 through the plugin,
with a dummy token and a logging stub): the plugin runs Claude Code with `--tools ''`, so
Claude Code's own tools, WebSearch and WebFetch included, are never offered. Hermes's
tools arrive as plain `mcp__hermes__*` client tools (`name`, `description`,
`input_schema`, `eager_input_streaming`), and a turn after a tool call replays
`thinking`, `tool_use` and `tool_result` blocks. A local 6-turn session with 5 tool
round trips (20 messages) passed with no refusal, with the stub answering in the API's
response shapes (`caller: {"type": "direct"}`, `toolset_name: null`, `citations: null`),
and the headers that reached the stub were the same before and after the header
allowlist.

Long silences: streams with a silent gap of 65, 70, 130 and 300 s before the last
events arrived whole, through the gateway and the filter, with a unix and a TCP
upstream. The reviewer's case is different: the upstream sends `message_stop`, then
stays silent 60 s or more before the final empty chunk that ends the HTTP response.
That reproduced locally (65 s and 150 s cut, 58 s fine), also without the filter and
with a minimal Caddyfile in front of a Python `http.server` stub. The cause is Caddy's
server option `write_idle` (default 1m), not a `reverse_proxy` setting: with it
disabled or raised, the same stream ended cleanly. The gateway Caddyfile sets
`write_idle 10m` for all its servers (the `:8443` site and the token site's socket);
since it resets before every write, it never caps a stream's total length. After that
change, 65 s and 150 s end gaps and a 70 s gap before `message_stop` all ended cleanly
through the whole stack. Not tested against the real API. Step 4 of the post-merge
checks covers a real long-thinking answer. If Claude Code ever reports a stream error
after a long answer, look for `stream broke` in the filter log and `aborting with
incomplete response` in the gateway log.

If the plugin ever turned Claude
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

### Plugin pin

The image installs the plugin with `hermes plugins install
https://github.com/NousResearch/hermes-official-plugins#claude-subscription-directsdk
--ref $DIRECTSDK_REF --force --yes-deps --no-enable` into a seed home, with
`HERMES_DISABLE_LAZY_INSTALLS=1`.

- **Why the repo URL and not the catalog name.** The live plugin catalog
  (hermes-assets.nousresearch.com) moves its pin whenever upstream releases. An install by
  name accepts the scan's caution verdict without a prompt only when the commit is the
  catalog's current pin. Off the pin, the verdict needs a confirmation that a
  non-interactive build cannot give, so the build is blocked. That is how the first
  deploy failed on 2026-12-29, when the catalog moved from 0.5.12 to 0.5.13 (`94a700a1`). An install by
  name also refuses when the live entry's `requires_hermes` or platforms change. The URL
  install uses the catalog for the kill list, and to note whether our commit happens to
  be the catalog's pin. Only a kill-list entry fails the build, and that is on purpose.
  The build also passes with the catalog hosts unreachable.
- **What `--force` does here.** The installer's own scan still runs. It reports 59
  findings for 0.5.12 and gives a caution verdict. `--force` accepts that verdict, which
  is what the catalog path does for a tree at its reviewed pin. A dangerous verdict still
  blocks, `--force` or not. A plugin on the catalog kill list still fails the build. The
  only other effect of `--force` is to replace an existing install, and the seed home is
  empty. Enabling, dependencies and the plugin's settings are not affected.
- **No default plugins.** `HERMES_DISABLE_LAZY_INSTALLS=1` stops the installer from also
  fetching the catalog's default plugins (it used to put `google` in the seed, at
  whatever the catalog pinned).
- **The build check.** It fails unless the seed holds exactly one plugin, recorded with
  this source, `pinned: true` and `revision == DIRECTSDK_REF`. The install record has no
  `catalog` block, because the plugin was not installed by catalog name. The container
  has no route out, and `boot.sh` puts the image's revision back at every boot where it
  differs.

**Bumping the plugin** (by hand. A Hermes FROM bump does not need a plugin bump):

1. Choose a commit that the official catalog has pinned (`hermes plugins search
   claude-subscription-directsdk` in a scratch container shows the short SHA). Get the full
   40-character SHA from the hermes-official-plugins repository. `--force` skips the catalog's own sign-off on that tree, so
   reviewing the diff in step 2 replaces it.
2. Read `git diff <old>..<new> -- claude-subscription-directsdk/` in the
   hermes-official-plugins repository. Look for anything that changes the request body
   (new fields, tool types, betas), the network targets, or the `upstream_*` settings.
3. Set `DIRECTSDK_REF`, build locally with `--no-cache`, then run one chat through a
   logging stub with the filter (as in [Normal traffic](#normal-traffic)), with zero
   `refused` lines. A new field means a filter change in the same PR.
4. Update the version in the At a glance table. After the deploy, `boot.sh` logs
   `installed plugin ... at <new sha>` once.

## Wiki vault

The agent sees one vault at `/vault/kodiak-wiki` with three layers: `raw/` (bronze,
source material), `silver/` (drafts the owner reviews) and `wiki/` (gold). Gold is built
only from silver items the owner approved, by the owner's script, which runs outside the
container and writes gold from the host side with rsync.

| Layer | On the host | In the container |
|---|---|---|
| `raw/`, `silver/`, top-level files | `/opt/kdk-lab/obsidian/kodiak-wiki` | `/vault/kodiak-wiki`, read-write |
| `wiki/` (gold) | `/opt/kdk-lab/obsidian/kodiak-wiki-gold`, beside the vault | `/vault/kodiak-wiki/wiki`, read-only |

Gold lives beside the vault, in a directory the agent cannot reach, and compose mounts
it read-only on the vault's own `wiki/` directory. That directory is only the mount
point: from the host it looks empty. **The owner's script syncs gold into
`/opt/kdk-lab/obsidian/kodiak-wiki-gold` and never touches the vault's `wiki/`
directory.** It copies regular files only: it skips symlinks without following them,
and never hard-links or moves files out of the vault, because the agent can write the
vault and a link would let it change what gold shows.

Nothing in the container can write through the read-only mount, root and its
capabilities included. Tested locally with the stack's capability set, as root and as
uid 1000:

- Inside `wiki/`, create, append, truncate, delete, rename, mkdir, chmod, chown, touch,
  setxattr and creating or replacing a symlink all fail with `Read-only file system`.
  Writes through `/proc/self/root` and through a symlink in `silver/` that points into
  `wiki/` fail the same way.
- A hard link or a rename between `wiki/` and the rest of the vault fails with `Invalid
  cross-device link`.
- The mount point cannot be moved, removed, swapped or covered: `mv`, `rmdir`, renaming
  a directory onto it and an exchange rename give `Device or resource busy`, a symlink
  cannot replace it (`Is a directory`), and `rm -rf` stops at the first file with
  nothing removed. `mv` or `rmdir` of `/vault/kodiak-wiki` itself fails with
  `Read-only file system` (its parent is the read-only root filesystem).
  `mount -o remount,rw`, `umount` and `unshare` are refused (no
  `CAP_SYS_ADMIN`).
- `raw/`, `silver/` and the top-level files stay writable for uid 1000.
- Hermes's boot (the s6 cont-init steps and `config/boot.sh`) writes nothing under
  `/vault`: owner, mode and times of every vault path were the same before and after a
  first boot.

Host-side changes in the gold directory show up in the running container at once: a new
file, a file replaced the way rsync does it (temporary file, then rename), a new
subdirectory, a deleted file. If the gold directory itself is replaced (renamed away and
made again), the container keeps showing the old one, still read-only, until it
restarts: it fails closed.

**The mount point.** The agent can write the vault, and the only part of the lock inside
the vault is its `wiki/` entry. While the lock is in place that entry is busy and cannot
be changed from inside (above). If it is not a plain directory when the container
starts, the container either fails to start or comes up with gold in the wrong place
(never another host path). So `vault-guard.sh` (pre_deploy, as root, before the build)
does, on every deploy:

1. If `hermes` is running without the read-only gold mount (its mountinfo, read from the
   host), stop it first, so nothing can change the vault between the checks and the
   start. With the lock in place it keeps running: Komodo redeploys every stack after
   any merge, and a stop would end running chats.
2. Refuse the deploy (`refusing to deploy: ...`) unless the vault's `wiki/` is a plain
   directory owned by uid 1000; create it when missing, otherwise Docker would create it
   as root. A symlink or a file there is refused.
3. Create the vault and the gold directory when missing (uid 1000, mode 750); refuse
   either if it is a symlink. Anything left inside the vault's `wiki/` is hidden under
   the mount and logged as a `note:`. Never move or copy it into gold; rebuild gold from
   approved silver items with the owner's script.

The guard reads the container's mountinfo from the host, which works because Periphery
runs on the host (systemd, [[komodo]]). If it cannot read it, it logs `cannot read the
mountinfo` and stops hermes too. If the guard stops hermes and then refuses, or a later
pre_deploy or build step fails, hermes stays down until the cause is fixed and the stack
is deployed again.

**Never remove or replace the vault's `wiki/` directory on the host.** In a local test,
removing it while the container ran detached the gold mount at once: the `ro` line left
the container's mountinfo, gold was gone from `/vault/kodiak-wiki/wiki`, and uid 1000
could create its own `wiki/` there. The gold directory and every other host path stayed
out of reach. The healthcheck then marked the container unhealthy (within about 4
minutes in the test), which the Docker-events watcher pages; the web app stays up. The
next deploy stops such a container and runs the checks before it starts again (tested:
the lock was back after `up`).

Recovery is stop, check or fix, start. Never check and then restart: Docker's own
restarts (`docker restart`, the restart policy) do not run the guard, and while the lock
is gone the agent can change the mount point.

```bash
ssh kdkadmin@10.1.20.20 'sudo docker stop hermes'
ssh kdkadmin@10.1.20.20 'sudo stat -c "%F %u" /opt/kdk-lab/obsidian/kodiak-wiki/wiki'   # directory 1000
# Anything else (or leftover agent files in it): move it out of the vault on the host. The guard recreates a missing wiki/.
# Then Komodo -> DeployStack hermes (the guard checks again and compose starts the container), and run the lock check under Verify.
```

A change to the `hermes` service's `volumes:` recreates the hermes container on the next
deploy, so running chats end.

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
LLDAP group), and the pre_deploy creates the directories (the vault, the gold directory
beside it and the vault's `wiki/` mount point; see [Wiki vault](#wiki-vault)) and the TLS
files.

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
# 4. A long-thinking answer arrives whole (a stream with long silent gaps; costs one
#    high-effort call). It must print a final answer, not a stream or connection error.
ssh kdkadmin@10.1.20.20 'time sudo docker exec -u hermes hermes hermes --provider claude-subscription-directsdk-experimental -m sonnet --reasoning max -z "Think it through carefully before answering: how many ways can 8 non-attacking queens be placed on a chessboard, and why? End with one line: ANSWER <n>"'   # ... ANSWER 92
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 15m hermes-filter 2>&1 | grep -c -E "refused|stream broke|busy|body not received"'   # 0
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

The wiki gold lock ([Wiki vault](#wiki-vault)). The mountinfo line is the check that
counts; a failed write and matching listings alone are not enough, because gold mounted
in the wrong place is read-only too and lists the same files. In Komodo's deploy log, a
redeploy with the lock in place shows `[vault-guard] hermes is running with the gold lock
in place; leaving it running`.

```bash
# Authoritative: the read-only mount sits exactly at /vault/kodiak-wiki/wiki and its source is the gold directory (read from the host)
ssh kdkadmin@10.1.20.20 'pid=$(sudo docker inspect -f "{{.State.Pid}}" hermes); sudo grep -F " /vault/kodiak-wiki/wiki ro," /proc/$pid/mountinfo | cut -d" " -f4-6'   # .../kodiak-wiki-gold /vault/kodiak-wiki/wiki ro,... (no line = no lock)
ssh kdkadmin@10.1.20.20 'sudo docker inspect -f "{{.State.Health.Status}}" hermes'   # healthy (the healthcheck runs the same mountinfo check)
# Supporting: a write as the hermes user fails (the probe file is removed again if it ever succeeds), and the container shows the gold directory
ssh kdkadmin@10.1.20.20 'sudo docker exec -u hermes hermes sh -c "touch /vault/kodiak-wiki/wiki/.kdk-lock-test && echo WRITABLE && rm /vault/kodiak-wiki/wiki/.kdk-lock-test"'   # touch: cannot touch ...: Read-only file system
ssh kdkadmin@10.1.20.20 'sudo ls -A /opt/kdk-lab/obsidian/kodiak-wiki-gold | sort; echo ---; sudo docker exec -u hermes hermes ls -A /vault/kodiak-wiki/wiki | sort'   # the two listings match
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
# From another container on proxy (searxng): nothing of the gateway or of hermes answers.
# A TCP connect with a 5 s timeout per address and port (searxng has python3). Expect
# "TimeoutError: timed out" (or "No route to host" / "Network is unreachable") on every
# line, never CONNECTED or "Connection refused"
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes-gateway --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do for p in 8443 443; do echo "gateway $ip:$p: $(sudo docker exec searxng python3 -c "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 5); print(sys.argv[3])" $ip $p CONNECTED 2>&1 | tail -1)"; done; done'
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do echo "hermes $ip:9120: $(sudo docker exec searxng python3 -c "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 5); print(sys.argv[3])" $ip 9120 CONNECTED 2>&1 | tail -1)"; done'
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

Not part of this stack yet. `/opt/kdk-lab/hermes/`, `/opt/kdk-lab/obsidian/kodiak-wiki`
and the gold directory `/opt/kdk-lab/obsidian/kodiak-wiki-gold` are not excluded by the
`backup-dkr-01` rsync (it copies all of `/opt/kdk-lab`; checked against its exclude
list), so they reach tankz3 and the Proton archive nightly (`logs/`, `cache/` and
`stacks/` dirs are dropped). The host copy reads the directories themselves, so gold is
backed up from `kodiak-wiki-gold`; the vault's `wiki/` is only the mount point.
`state.db` is live SQLite in WAL mode, copied raw, so a copy can be torn. The gateway key
under `tls/` rides along; it is internal only and is remade if lost.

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
3. Optional: delete `/opt/kdk-lab/hermes` (data, TLS:
   `ssh kdkadmin@10.1.20.20 'sudo rm -rf /opt/kdk-lab/hermes'`),
   `/opt/kdk-lab/obsidian/kodiak-wiki` and `/opt/kdk-lab/obsidian/kodiak-wiki-gold` (only
   once they are copied somewhere), the `kdk-cluster/hermes-claude-oauth` item, and the
   image (`sudo docker image rm kdk/hermes:latest`).
