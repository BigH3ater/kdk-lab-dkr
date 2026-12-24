---
title: OpenCode agent
host: kdk-dkr-01
stack: opencode-agent
tier: internal
status: new
storage: yes
secrets: [opencode-agent-claude-oauth, opencode-agent-web]
updated: 2026-12-23
tags: [homelab/stack, tier/internal, status/new]
---

# OpenCode agent (opencode.kmkdp.com)

The [OpenCode](https://opencode.ai) coding agent as a lab service: its web UI and
server at https://opencode.kmkdp.com, for a browser or the OpenCode phone app.
The model is Claude on the owner's plan, through OpenCode's
`claude-agent` provider (Claude Code inside the container). The agent container holds
no credential and has no route to the internet or the lab. A separate gateway
container holds the Claude token and forwards only the Claude message calls.

VLAN 30, tailnet and WireGuard only, through the internal Traefik (`admin-sources@file`). No DMZ, no Cloudflare tunnel.

**Related:** [[traefik]] · [[backups]] · [[kdk-dkr-01]]

## At a glance

| Field | Value |
|---|---|
| URL | https://opencode.kmkdp.com (internal Traefik, `websecure`, wildcard cert, `admin-sources@file`). Off the LAN: Tailscale |
| Auth | OpenCode's own: user `opencode` + the web password, or a one-time pair link. **No Authelia** (see below) |
| Host | [[kdk-dkr-01]] |
| Stack | `stacks/opencode-agent`: `agent-web` (local build `kdk/opencode-agent`), `gateway` and `opencode-web-proxy` (both Caddy) |
| Image | `ghcr.io/anomalyco/opencode:2.6.7`, `caddy:2.11.9-alpine` |
| Claude Code | npm `@anthropic-ai/claude-code`, version pinned in `stacks/opencode-agent/agent/Dockerfile` (the `npm install -g` line), bumped by Renovate (npm regex manager); advisories via the `kdk/opencode-agent` catalog entry |
| Data | `/opt/kdk-lab/opencode-agent/data` (`opencode/opencode.db`: sessions, messages, provider connections) and `.../workspace` (the agent's working copies), uid 1000, mode 750 |
| Secrets | `kdk-cluster/opencode-agent-claude-oauth` (`credential`, gateway only), `kdk-cluster/opencode-agent-web` (`password`, agent-web only) |
| Backup | nightly with the rest of `/opt/kdk-lab` (`backup-dkr-01` rsync → tankz3 → Proton); caveats under "Backup" |
| Deploy | Komodo stack `opencode-agent` (`run_build`, `auto_pull = false`, webhook + poll) |
| Blast radius | the agent only; nothing depends on it |

## Auth and exposure

There is no `forwardauth@file` on this router: an Authelia redirect would break the
phone app, pair links and every client that sends basic auth. Auth is OpenCode's
password (user `opencode`) and one-time pair links, and the route exists only on the
internal Traefik behind the `admin-sources@file` allowlist
(`stacks/proxy/dynamic/middlewares.yml`): VLAN 30 (`10.1.30.0/24`), the tailnet
(`100.64.0.0/10`) and the WireGuard break-glass network (`192.168.2.0/24`). Every other
source gets Traefik's 403 before OpenCode sees the request: other VLANs (VLAN 20 hosts
included) and the two DMZ containers that may call `10.1.20.20:443` (Seerr and
Libreseerr, [network policy](../network.md) row 3). Traefik matches the TCP peer, so a
request relayed by another proxy is refused too.

**The password is a shell.** The web UI can approve the agent's shell commands, the
config auto-allows some (`python3 *`, `cat *`, `git status *`, ...), and the server
reports a persistent terminal. Whoever has the password, or a paired device, can run
code in `agent-web` without a further prompt. The container and its networks are the
real boundary: uid 1000, read-only root, no capabilities, no internet, no lab hosts,
no credential.

- The page shell (`/`) loads without a password; the API (`/api/...`) answers 401.
- A pair link works once and expires after 5 minutes. The token it hands the device
  is tied to the web password, not stored in `opencode.db`: it survives restarts and
  an empty data dir, and the only way to sign devices out is to rotate the web
  password, which signs out all of them (both checked on a test stack).
- The agent runs as the same uid as the server, so it can read the server's password
  file. OpenCode's "ask" rules guard against mistakes, not against a hostile prompt.

## Networks

| Service | Networks | Holds |
|---|---|---|
| `agent-web` | `agent-net` | nothing (Claude Code has a placeholder token, `ANTHROPIC_BASE_URL=http://gateway:8080`) |
| `gateway` | `agent-net`, `mcp-net`, `egress` | the Claude token. Forwards `/v1/messages` and `/v1/messages/count_tokens` to api.anthropic.com, 403 for anything else. Logs method, path, status |
| `opencode-web-proxy` | `agent-net`, `proxy` | nothing. Forwards to `agent-web:4096`, carries the Traefik labels |

- `agent-net` and `mcp-net` are `internal: true` with the bridge gateway mode
  `isolated`: no route out and no host address, so the agent cannot reach host ports
  either. `mcp-net` is reserved for MCP servers (none yet).
- The gateway is never on `proxy`: its `:8080` site does not authenticate callers,
  and every container on `proxy` could otherwise spend the Claude plan.
- `egress` reaches the internet only: DOCKER-USER on kdk-dkr-01 drops RFC1918
  destinations, and public HTTPS needs no allow line.
- Every service has `dns_search: "."`, so a short name never becomes
  `<name>.kmkdp.com` (the AdGuard wildcard points at Traefik).
- `opencode-web-proxy` trusts `X-Forwarded-*` from `10.208.0.0/16` (the host's Docker
  pool), so OpenCode sees Traefik's `https`. It writes no access log (pair codes are
  in the path); Traefik's access log still records the path.

## Hand steps

Before the merge (otherwise the deploy stops at `op inject`), on the laptop:

```bash
claude setup-token                       # sign in with the owner's Claude account; prints the token
read -rs CLAUDE_TOKEN && export CLAUDE_TOKEN    # paste the token, Enter (stays out of shell history)
# The token goes to op on stdin inside a JSON template (jq reads it from the
# environment), never on a command line.
op item template get "API Credential" \
  | jq '.title = "opencode-agent-claude-oauth" | (.fields[] | select(.id == "credential")).value = env.CLAUDE_TOKEN' \
  | env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster -
unset CLAUDE_TOKEN
op read op://kdk-cluster/opencode-agent-claude-oauth/credential | wc -c   # > 1
env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
  --title opencode-agent-web --generate-password=32,letters,digits
op read op://kdk-cluster/opencode-agent-web/password | wc -c      # 33
```

The pre_deploy creates `/opt/kdk-lab/opencode-agent/{data,workspace}` (uid 1000);
no directory step by hand.

After the merge and the deploy (Komodo, within 15 minutes):

```bash
# 1. Both binaries start on the host CPU (Ivy Bridge, no AVX2; see "CPU" below)
ssh kdkadmin@10.1.20.20 'sudo docker exec opencode-agent-web sh -c "opencode --version; claude --version"'
# 2. Connect the Claude provider once (stored in opencode.db, no secret: the token stays in the gateway)
ssh -t kdkadmin@10.1.20.20 'sudo docker exec -it opencode-agent-web opencode auth login claude-agent'
#    ...and prove opencode.db holds no credential (counts only, never values): every count 0
ssh kdkadmin@10.1.20.20 'sudo grep -c -a sk-ant /opt/kdk-lab/opencode-agent/data/opencode/opencode.db*'
# 3. A pair link (prints the https URL and a QR code; works once, 5 minutes)
ssh kdkadmin@10.1.20.20 'sudo docker exec opencode-agent-web opencode pair --url https://opencode.kmkdp.com'
```

Never `opencode pair --remote`: it publishes the server through OpenCode's public
relay. Always pass `--url https://opencode.kmkdp.com`; without it the link names the
container's own address.

Terminal UI (attaches to the running server, same sessions as the web UI):
`ssh -t kdkadmin@10.1.20.20 'sudo docker exec -it opencode-agent-web opencode'`.
Ctrl+X E should open vim for the prompt (not checked yet).
Use `docker exec`, never `compose run`: docker-event-watch pages on exits it does not expect.

## Rotate a secret

```bash
# Web password (signs out every paired device)
env -u OP_SERVICE_ACCOUNT_TOKEN op item edit opencode-agent-web --vault kdk-cluster --generate-password=32,letters,digits
# Claude token: run `claude setup-token`, then
read -rs CLAUDE_TOKEN && env -u OP_SERVICE_ACCOUNT_TOKEN op item edit opencode-agent-claude-oauth --vault kdk-cluster "credential=$CLAUDE_TOKEN"; unset CLAUDE_TOKEN
```

Then Komodo → DeployStack `opencode-agent`: the pre_deploy renders the new `.env` and
the changed value recreates only the service that uses it.

## Default folder

Sessions created from the web UI or the phone app start in `/workspace`. OpenCode
2.6.7 creates a session in "the server's working directory" when the client names none
(`location` in `POST /api/session`, `/openapi.json`), and its background service
changes into its home first (`process.chdir(home)`, home = `OPENCODE_TEST_HOME`, else
`$HOME`). Without `OPENCODE_TEST_HOME=/workspace` in compose that was `/tmp/home` on the
tmpfs, and the files were lost on restart.

The variable moves OpenCode's whole "home", not only the default folder:

- **Unchanged:** `opencode.db`, config, state, logs, `repos/` and auth (they follow the
  `XDG_*` variables in compose). Claude Code, git, npm and vim still use
  `HOME=/tmp/home`.
- **Snapshots:** OpenCode turns snapshots off in its home folder, so undo/revert does not
  work for a session opened at `/workspace` itself. Open each project as its own
  subfolder, `/workspace/<project>`, where undo works.
- **Global config:** `/workspace/.claude` and `/workspace/.agents` are read as global
  config. The agent can write there; that gives it nothing it does not already have
  through project config, but know that those folders steer every session.
- **Tilde:** `~` in OpenCode config, instructions, skills and permission rules means
  `/workspace`. `config/opencode.jsonc` uses absolute paths only.
- **Plans:** Plan agent files persist in `/workspace/.opencode/plan`.
- **Old sessions:** sessions created before this change still point at `/tmp/home`;
  the UI offers its "location missing" recovery for them.

The variable is undocumented (the name says test). After an OpenCode upgrade, create a
session in the web UI: the folder shows `~`, which is `/workspace`. If it shows
`/tmp/home` instead, the variable stopped working: nothing breaks, but pick
`/workspace/<project>` by hand until it is fixed.

## Verify

```bash
curl -sv -o /dev/null https://opencode.kmkdp.com/ 2>&1 | grep -E 'subject:|issuer:|expire'
curl -s -o /dev/null -w '%{http_code}\n' https://opencode.kmkdp.com/api/info            # 401 (from VLAN 30, e.g. the laptop)
ssh kdkadmin@10.1.20.30 "curl -s -o /dev/null -w '%{http_code}\n' https://opencode.kmkdp.com/api/info"   # 403 (VLAN 20: not in admin-sources)
printf 'user = "opencode:%s"\n' "$(op read op://kdk-cluster/opencode-agent-web/password)" \
  | curl -s -o /dev/null -w '%{http_code}\n' -K - https://opencode.kmkdp.com/api/info    # 200
ssh kdkadmin@10.1.20.20 "sudo docker ps --filter label=com.docker.compose.project=opencode-agent --format '{{.Names}} {{.Status}}'"
# opencode-agent-web, opencode-agent-gateway, opencode-web-proxy: Up (healthy)
```

A Claude prompt in the web UI (model `claude-agent/opus`) shows in the gateway log as
`POST /v1/messages` with status 200:
`ssh kdkadmin@10.1.20.20 'sudo docker logs --since 10m opencode-agent-gateway 2>&1 | grep -c "\"status\":200"'`.

Isolation:

```bash
# From another container on proxy (searxng): the gateway has no name and no route
ssh kdkadmin@10.1.20.20 'sudo docker exec searxng wget -q -T 5 -O /dev/null http://opencode-agent-gateway:8080/; echo rc=$?'   # bad address
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect opencode-agent-gateway --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do sudo docker exec searxng wget -q -T 5 -O /dev/null http://$ip:8080/; echo "$ip rc=$?"; done'   # all time out
# From the agent: no internet, no lab host, no host address
ssh kdkadmin@10.1.20.20 'sudo docker network inspect opencode-agent_agent-net --format "{{json .Options}} {{range .IPAM.Config}}{{.Gateway}}{{end}}"'   # isolated, no gateway
ssh kdkadmin@10.1.20.20 'sudo docker exec opencode-agent-web sh -c "curl -s -m 5 https://example.com; echo rc=\$?; curl -s -m 5 http://10.1.20.20:8080/heartbeat; echo rc=\$?"'   # 6, 7
ssh kdkadmin@10.1.20.20 'gw=$(sudo docker network inspect proxy --format "{{range .IPAM.Config}}{{.Gateway}}{{end}}"); sudo docker exec opencode-agent-web curl -s -m 5 http://$gw/; echo rc=$?'   # 7
```

## CPU

kdk-dkr-01 is a Xeon E5-2643 v2 (Ivy Bridge): `avx`, but no `avx2`, `bmi1`/`bmi2`,
`fma` or `movbe`. Both binaries in the image are Bun builds that pick AVX2 code at run
time, so they should run here:

- OpenCode 2.6.7 is built with Bun 1.4.4. Since Bun 1.4.0 there is one x64 binary that
  needs only Nehalem and selects AVX2 paths at run time
  ([Bun install docs](https://bun.com/docs/installation), oven-sh/bun PR 34782). The
  v2.6.7 `linux-x64-musl` and `linux-x64-baseline-musl` release assets have the same
  sha256.
- Claude Code 2.1.357 embeds Bun 1.5.0, which also dispatches at run time; there is no
  baseline variant. Open upstream issues anthropics/claude-code #99378 and #117863
  report crashes on AVX-without-AVX2 CPUs late in long sessions.
- Under qemu-user `-cpu IvyBridge-v2` (which traps AVX2), a full `claude -p` round trip,
  `opencode serve` and 60 s of the TUI all ran (PR review, 2026-12-23).

So the remaining risk is a crash deep into a long session. Soak test after the first
deploy: one long real session, then

```bash
# Bun catches SIGILL/SIGSEGV itself, prints a crash report and exits: look for that text
ssh kdkadmin@10.1.20.20 'sudo docker logs --since 4h opencode-agent-web 2>&1 | grep -c -E "Bun has crashed|panic\(|Illegal instruction|Segmentation fault"'   # 0
ssh kdkadmin@10.1.20.20 'sudo grep -r -c -E "Bun has crashed|panic\(|Illegal instruction|Segmentation fault|SIGILL|SIGSEGV|code 13[29]" /opt/kdk-lab/opencode-agent/data/opencode/log/'   # 0 in every file
# Whole-container exits (OpenCode itself) and anything the kernel did catch
ssh kdkadmin@10.1.20.20 'sudo docker events --since 4h --until 0s --filter container=opencode-agent-web --filter event=die --format "{{.Actor.Attributes.exitCode}}"'   # nothing (no 132/139)
ssh kdkadmin@10.1.20.20 'sudo journalctl -k --since "-4h" | grep -c -E "invalid opcode|segfault"'   # 0 (Bun's own handler usually prevents these lines)
```

A Claude Code crash kills only that child process, not the container, so `docker events`
does not see it. Where the child's stderr (Bun's crash report) ends up, in the container
log or in OpenCode's log dir, has not been verified: grep both, and in the web UI a
crash shows as a failed provider turn. **Fallback host if it crashes:** kdk-dkr-04 (10.1.20.22, VLAN 20, Broadwell
with AVX2, 12 vCPU, 31 GB), the only internal x86 Docker host with AVX2 (dkr-dmz-01
has it too but is the DMZ; kdk-log-01 is the same E5-2643 v2; the Pis are arm64).
Moving there is an owner decision and more than a `server =` change: dkr-04 has no
`op` CLI or `/etc/komodo/op.env` (secrets would be root-only host files) and no
Traefik (the route would be a file route on dkr-01's Traefik plus allow lines).

## Backup

`/opt/kdk-lab/opencode-agent/` is not excluded by the `backup-dkr-01` rsync, so
`data/opencode/opencode.db` reaches tankz3 nightly and the kdk-dkr-01 archive that
`backup-offsite` sends to Proton (crypt). Three caveats:

- `opencode.db` is a live SQLite file in WAL mode, copied raw with its `-wal` and
  `-shm`, so a copy can be torn (the same accepted risk as Actual and the house
  planner). Follow-up: take a `sqlite3 .backup` copy before 03:20 (a small loop next
  to agent-web, or a one-shot in `backup-dkr-01`) and exclude the live files, as for
  the Postgres folders.
- Restore test (after the first nightly): load last night's copy into a scratch
  folder inside agent-web and list its sessions with a private server (rehearsed on a
  test copy: `integrity_check` ok, the session listed).

  ```bash
  # Stops if there is no backup copy: otherwise sqlite3 would create an empty database
  # and integrity_check would print ok on nothing.
  ssh kdkadmin@10.1.20.20 'B=/mnt/backup/dkr/kdk-dkr-01/opencode-agent/data/opencode; sudo test -s $B/opencode.db || { echo "no backup copy"; exit 1; }; for f in opencode.db opencode.db-wal; do sudo test -f $B/$f || continue; sudo cat $B/$f | sudo docker exec -i opencode-agent-web sh -c "mkdir -p /tmp/restore/opencode && cat > /tmp/restore/opencode/$f"; done'
  ssh kdkadmin@10.1.20.20 'sudo docker exec opencode-agent-web sh -c "test -s /tmp/restore/opencode/opencode.db && sqlite3 /tmp/restore/opencode/opencode.db \"PRAGMA integrity_check; SELECT count(*) FROM session_v2;\""'   # ok, then the session count (> 0)
  ssh kdkadmin@10.1.20.20 'sudo docker exec -e XDG_DATA_HOME=/tmp/restore opencode-agent-web opencode session list --standalone'   # the /workspace sessions (exec runs in /workspace)
  ssh kdkadmin@10.1.20.20 'sudo docker exec opencode-agent-web rm -rf /tmp/restore'
  ```
- The rsync excludes `stacks/` and `backup/` at any depth, and the archive drops
  `*/stacks`, `*/cache`, `*/logs` and `*/node_modules`. A kdk-lab-dkr clone in
  `workspace/` loses its `stacks/` tree in the backup. Work that matters belongs in
  GitHub (no git credentials in the agent yet).
- OpenCode can store provider credentials in `opencode.db`. Today it holds none: the
  `claude-agent` connection is a marker only (the Claude token never leaves the
  gateway). Check `opencode auth list` after OpenCode upgrades and before adding a
  provider.

## Not done yet

- GitHub access: no GitHub MCP and no git credentials. The agent's GitHub identity
  (GitHub App or fine-grained token) is an open owner decision; `mcp-net` is ready for it.
- The consistent SQLite copy for the backup (above).
- Local model (Halo): Claude is the stand-in.

## Rollback

1. Komodo → DestroyStack `opencode-agent` (removes the containers and networks; a
   removed `[[stack]]` is not torn down by itself).
2. `git revert` the merge commit (removes the stack files, the `[[stack]]` entry and
   the catalog entries). dns-reconcile drops the `opencode.kmkdp.com` rewrite on its
   next run.
   Merge the revert right after the DestroyStack: until then the 15-minute gitops
   sync can deploy the stack again.
3. Optional: delete `/opt/kdk-lab/opencode-agent` (sessions and working copies) with
   `ssh kdkadmin@10.1.20.20 'sudo rm -rf /opt/kdk-lab/opencode-agent'`, and the two
   `kdk-cluster/opencode-agent-*` items. Paired devices stop working with the stack;
   if the stack comes back, rotate the web password to sign them out.
