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
container. The agent container holds no credential and has no route to the internet or
the lab. A separate gateway container holds the Claude token and relays only the Claude
message calls and Authelia's OIDC back channel.

VLAN 30, tailnet and WireGuard only, through the internal Traefik (`admin-sources@file`),
then Hermes's own sign-in (Authelia, owner only). No DMZ, no Cloudflare tunnel.

**Related:** [[opencode-agent]] · [[identity]] · [[traefik]] · [[kdk-dkr-01]]

## At a glance

| Field | Value |
|---|---|
| URL | https://hermes.kmkdp.com (internal Traefik, `websecure`, wildcard cert, `admin-sources@file`). Off the LAN: Tailscale |
| Auth | Hermes's sign-in gate, provider `self-hosted` OIDC: Authelia client `hermes` (public, PKCE S256), policy `hermes_access` = user `jmack` only, two_factor |
| Host | [[kdk-dkr-01]] |
| Stack | `stacks/hermes`: `hermes` (local build `kdk/hermes`), `gateway` and `hermes-web-proxy` (both Caddy) |
| Image | `nousresearch/hermes-agent:v1.1.2`, `caddy:2.11.9-alpine` |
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
- Authelia's ID token carries only `sub` (plus the standard `iss`/`aud`/`exp`), which is
  all Hermes requires; the web app may show no e-mail or display name. Cosmetic only (an
  Authelia claims policy would add them).
- **Whoever signs in is the owner.** Hermes has one owner per instance: the same chats,
  memory, agent and terminal. It logs a warning at every start because it cannot see
  Authelia's policy; `hermes_access` (user `jmack`) is what keeps it to one account.
- **The web app is a shell.** The agent's terminal tool runs commands as the `hermes`
  user (uid 1000) in this container. The container and its networks are the boundary:
  no credential, no internet, no lab hosts, no host services.
- No `forwardauth@file`: Hermes needs its own provider anyway, and Hermes Desktop/Mobile
  cannot follow a ForwardAuth redirect.

## Networks

| Service | Networks | Holds |
|---|---|---|
| `hermes` | `agent-net`, `web-net` (10.208.201.20) | nothing (Claude Code has a placeholder `CLAUDE_CODE_OAUTH_TOKEN`) |
| `gateway` | `agent-net` (alias `sso.kmkdp.com`), `egress` | the Claude token. `https://gateway:8443`: `/v1/messages` and `/v1/messages/count_tokens` to api.anthropic.com with the real token. `https://sso.kmkdp.com`: GET discovery and `/jwks.json`, POST `/api/oidc/token` and `/api/oidc/revocation` to the DMZ Traefik (192.168.191.20, certificate verified as sso.kmkdp.com), no secret added. 403 for anything else. Logs method, path, status |
| `hermes-web-proxy` | `web-net` (10.208.201.10), `proxy` | nothing. Forwards to 10.208.201.20:9120, carries the Traefik labels |

- `agent-net` and `web-net` are `internal: true` with the bridge gateway mode `isolated`:
  no route out and no host address.
- `web-net` is pinned to `10.208.201.0/24` (next to wger's `.200`) because Hermes trusts
  `X-Forwarded-Proto`/`-For` only from one exact address: `dashboard.trusted_proxies` in
  `config/managed.yaml` = the web proxy's `10.208.201.10`. Keep compose, the web-proxy
  Caddyfile and `managed.yaml` in sync.
- The gateway is never on `proxy` or `web-net`: its sites do not authenticate callers.
- `egress`: DOCKER-USER on kdk-dkr-01 drops RFC1918 destinations except its allow lines.
  api.anthropic.com needs none; `allow_dst 192.168.191.20 tcp 443` (already there for
  forward-auth and OIDC discovery) covers sso.kmkdp.com. No firewall change.
- Every service has `dns_search: "."` (the AdGuard `*.kmkdp.com` wildcard).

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
ssh kdkadmin@10.1.20.20 "sudo docker ps --filter label=com.docker.compose.project=hermes --format '{{.Names}} {{.Status}}'"   # hermes, hermes-gateway, hermes-web-proxy: Up (healthy)
ssh kdkadmin@10.1.20.20 'sudo docker logs hermes 2>&1 | grep -E "kdk-boot|exited [1-9]"'   # seeded, installed plugin ... 1b6b414..., no "exited 1"
# 3. Claude answers through the gateway (the real CPU check too, see "CPU")
ssh kdkadmin@10.1.20.20 'sudo docker exec -u hermes hermes hermes --provider claude-subscription-directsdk-experimental -m sonnet -z "say pong"'
```

Then sign in: a private window → https://hermes.kmkdp.com (it redirects straight to
Authelia) → password + 2FA → back in the web app. Set up the wiki skills there.

## Verify

```bash
curl -s https://hermes.kmkdp.com/api/status | jq -c '[.auth_required, .auth_providers, .overall]'   # [true,["self-hosted"],"ok"]
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' 'https://hermes.kmkdp.com/auth/login?provider=self-hosted'   # 302 https://sso.kmkdp.com/api/oidc/authorization?...redirect_uri=https%3A%2F%2Fhermes.kmkdp.com%2Fauth%2Fcallback...
ssh kdkadmin@10.1.20.30 "curl -s -o /dev/null -w '%{http_code}\n' https://hermes.kmkdp.com/api/status"   # 403 (VLAN 20: not in admin-sources)
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 10m hermes-gateway 2>&1 | grep -o "\"uri\":\"[^\"]*\"\|\"status\":[0-9]*" | paste - - | tail'   # /v1/messages 200, /api/oidc/token 200 after a sign-in
```

Isolation:

```bash
# From the agent: no internet, no lab host, no DMZ, no host address
ssh kdkadmin@10.1.20.20 'sudo docker exec hermes sh -c "for u in https://example.com http://10.1.20.20:8080/ https://192.168.191.20/; do curl -s -o /dev/null -m 5 \$u; echo \"\$u rc=\$?\"; done"'   # 6, 7, 7
ssh kdkadmin@10.1.20.20 'gw=$(sudo docker network inspect proxy --format "{{range .IPAM.Config}}{{.Gateway}}{{end}}"); sudo docker exec hermes curl -s -m 5 http://$gw/; echo rc=$?'   # 7
ssh kdkadmin@10.1.20.20 'for n in hermes_agent-net hermes_web-net; do sudo docker network inspect $n --format "{{.Name}} {{json .Options}}"; done'   # both isolated
# The relay passes only the OIDC paths
ssh kdkadmin@10.1.20.20 'sudo docker exec -u hermes hermes curl -s --cacert /etc/kdk-hermes-ca/ca.pem -o /dev/null -w "%{http_code}\n" https://sso.kmkdp.com/'   # 403
# From another container on proxy (searxng): nothing of the gateway or of hermes answers
# (expect "timed out" or "unreachable", never an HTTP status or "refused")
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes-gateway --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do for p in 8443 443; do echo "gateway $ip:$p: $(sudo docker exec searxng wget -q -T 5 -O /dev/null --no-check-certificate https://$ip:$p/ 2>&1 | tail -1)"; done; done'
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect hermes --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do echo "hermes $ip:9120: $(sudo docker exec searxng wget -q -T 5 -O /dev/null http://$ip:9120/ 2>&1 | tail -1)"; done'
```

## Rotate a secret

```bash
# Claude token: run `claude setup-token`, then
read -rs CLAUDE_TOKEN && env -u OP_SERVICE_ACCOUNT_TOKEN op item edit hermes-claude-oauth --vault kdk-cluster "credential=$CLAUDE_TOKEN"; unset CLAUDE_TOKEN
```

Then Komodo → DeployStack `hermes`: the new `.env` recreates only the gateway. To sign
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

1. Komodo → DestroyStack `hermes` (removes the containers and networks).
2. `git revert` the merge commit (removes the stack, the `[[stack]]` entry, the catalog
   and Renovate entries, and the Authelia client and policy; identity redeploys and
   Authelia recreates once). dns-reconcile drops the `hermes.kmkdp.com` rewrite on its
   next run. Merge the revert right after the DestroyStack: until then the 15-minute
   gitops sync can deploy the stack again.
3. Optional: delete `/opt/kdk-lab/hermes` (data, TLS) and `/opt/kdk-lab/obsidian/kodiak-wiki`
   (`ssh kdkadmin@10.1.20.20 'sudo rm -rf /opt/kdk-lab/hermes'`, the wiki only once it is
   copied somewhere), the `kdk-cluster/hermes-claude-oauth` item, and the image
   (`sudo docker image rm kdk/hermes:latest`).
