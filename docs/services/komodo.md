---
title: Komodo
host: kdk-dkr-01
stack: komodo
tier: infra
status: live
storage: yes
secrets: [komodo-db, komodo-jwt-secret, komodo-webhook-secret, komodo-admin, komodo-github-pat, komodo-encryption-key, komodo-core-key]
updated: 2026-12-29
tags: [homelab/stack, tier/infra, status/live]
---

# Komodo

Deployment control plane and the lab's single pane of glass; every other stack is deployed from git through it.

**Related:** [[kdk-dkr-01]] · [[traefik]] · [[op-connect]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Deploys and monitors every stack on all seven hosts from this repo |
| Status | 🟢 Live — UI behind Authelia SSO, all servers green |
| Host | [[kdk-dkr-01]] (10.1.20.20) |
| Endpoint | `https://komodo.kmkdp.com` — Authelia SSO (`internal-users`, 2FA), then local login `kdkadmin` (1P `komodo-admin`); self-registration closed |
| Images | `ghcr.io/moghtech/komodo-core:2.4.0`, `ghcr.io/ferretdb/ferretdb:2.7.0`, `ghcr.io/ferretdb/postgres-documentdb:17-0.107.0-ferretdb-2.7.0` (pinned 2026-10-28; `deploy = false`, so a bump applies on the next manual Deploy) |
| Deploy | Komodo stack `komodo` (git-linked); Resource Sync reads `komodo/resources.toml` from main |
| Storage | `/opt/kdk-lab/komodo/{postgres,ferretdb,syncs,backups,keys}` on the VM disk; `keys` (root 0700) is not in the NAS/offsite backup |
| Blast radius | No new deploys, redeploys, or drift-repair; running containers keep running |

## Verify

**Laptop**

```bash
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' https://komodo.kmkdp.com/   # 302 https://sso.kmkdp.com/...
```

**On kdk-dkr-01 as kdkadmin** (`ssh kdkadmin@10.1.20.20`)

```bash
# version, from kdk-dkr-01 (bypasses Traefik):
sudo docker run --rm --network container:komodo-core-1 curlimages/curl:8.10.1 -s http://127.0.0.1:9120/version   # 2.4.0
sudo docker exec komodo-core-1 env | grep -E '^KOMODO_(DISABLE_USER_REGISTRATION|ENABLE_NEW_USERS)='   # true / false
sudo docker ps --filter label=komodo.skip --format '{{.Names}} {{.Status}}'   # core, ferretdb, postgres Up
sudo ls -la /opt/kdk-lab/komodo/keys   # core.key, core.pub, encryption.key; 0600 root
sudo docker logs komodo-core-1 2>&1 | grep 'Public Key:' | tail -1   # MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=.<fingerprint>
sudo docker exec komodo-core-1 env | grep -c '^KOMODO_PASSKEY='   # 0 (dropped in 2.4 upgrade step 7.2)
```
In the UI, Servers shows all seven hosts (`kdk-dkr-01/-02/-03/-04`, `kdk-dkr-dmz-01`, `kdk-mon-01`, `kdk-log-01`) green.

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| A job failed and nobody was told | before 2026-12-29: no alerter. Now: `KomodoAlertDeliveryFailing` should have fired | `sudo docker logs --since 1h komodo-core-1 2>&1 \| grep 'Failed to send alert'` on kdk-dkr-01; see [Komodo alert delivery](../runbooks/pushover-alerts.md#komodo-alert-delivery) |
| Core pulled 1.19.5 with a v1 UI | `latest` tag lags; must pin | `sudo docker inspect komodo-core-1 --format '{{.Config.Image}}'` (the image is pulled by tag@digest, so there is no local tag to inspect) |
| A stack won't pick up a config change (e.g. new `pre_deploy`) | Sync not applied | Run `RunSync` before `DeployStack` in the UI |
| Server shows offline | Periphery down on that host | `ssh kdkadmin@<host> systemctl is-active periphery` → `active` |
| UI returns 403 after SSO login | No Authelia `access_control` rule for `komodo.kmkdp.com`, or Authelia still on old config | rule exists in `stacks/identity/authelia/configuration.yml`; `RestartStack identity services=[authelia]` |
| UI calls fail after idle | Authelia session expired (5 min inactivity) | reload the page; tick *Remember me* at SSO |
| Every deploy fails at "Compose Config" with `kdk-compose-config-redact: not found` | the redaction wrapper is not installed on that host | install `hosts/_common/sbin/kdk-compose-config-redact` to `/usr/local/sbin/` (0755 root) on the host (see docs/komodo-gitops.md) |
| A secret value shows in a stack's "Compose Config" log or Info tab | the stack lacks the redaction wrapper, or the value is outside `environment:` (a command arg or label) | add the two `compose_cmd_wrapper` lines; move the value into `environment:` or a file |
| API-key script gets a 302 to sso | Request lacks `X-Api-Key` or hits a path other than `/read`, `/write`, `/execute` | send the key header; or call `http://127.0.0.1:9120` via `--network container:komodo-core-1` |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[traefik]] | `komodo.kmkdp.com` ingress + TLS |
| Needs | [[identity]] | UI login (ForwardAuth); API-key calls and the in-Core actions do not depend on it |
| Needs | [[op-connect]] | `pre_deploy` `op inject` fails, so secret-rendering stacks won't deploy |
| Needed by | every stack | nothing new deploys; existing containers keep running |

## Observability

No service dashboard. Host reachability via `blackbox-http-app` on [[kdk-mon-01]].

**Komodo's own alerts** (since 2026-12-29; before that Komodo had no alerter and every `failure_alert` went nowhere) go through the lab's one route. The alerter `loki-komodo-alerts` (`[[alerter]]` in `komodo/resources.toml`, Custom endpoint) POSTs each alert to the receiver on [[kdk-log-01]] `:3500`. From there they go to Loki, then the ruler (`stacks/loki/rules/komodo.yml`, group `komodo-alerts`), then Alertmanager, then Pushover:

- `KomodoRunFailed`: a failed Procedure or Action, debounced by cadence. gitops-sync pages on the second failed tick in a row; a daily or weekly job pages on its first failure.
- `KomodoDeployFailed`: a stack's newest deploy failed and no Procedure or sync run reported it (deploy-changed, hand deploy, git webhook, Auto Redeploy, or a RunSync deploy that the next green sync did not retry). Reported by the `deploy-failures` action, because Komodo has no alert type for it.
- `KomodoServerUnreachable`, `KomodoServerDockerUnavailable`, `KomodoStackUnhealthy`, and `KomodoPeripheryVersionMismatch` (info).
- `KomodoAlertDeliveryFailing`: Core could not deliver an alert.

Not sent, by design: StackStateChange (the one-shots), ResourceSyncPendingUpdates, ScheduleRun, CPU/memory/disk. Thresholds, what "resolved" means for one-off failures, and the trade-offs: [Komodo alerts](../runbooks/pushover-alerts.md#komodo-alerts). End-to-end test (Test Alerter, then the `alert-selftest` Procedure): [Komodo alert self-test](../runbooks/pushover-alerts.md#komodo-alert-self-test).

## Architecture

`core` listens on `9120` (Traefik-routed) and joins the `proxy` network. Three Traefik routers share the `komodo` service:

| Router | Match | Auth in front |
|---|---|---|
| `komodo` | everything on `komodo.kmkdp.com` (UI, `/auth`, `/user`, `/ws`, `/terminal`) | `forwardauth@file` (Authelia), then Komodo local login |
| `komodo-api` | `/read`, `/write`, `/execute` **and** an `X-Api-Key` header | none at Traefik; Komodo checks key + secret |
| `komodo-listener` | `/listener/...` (git webhooks) | none at Traefik; Komodo checks the HMAC (`komodo-webhook-secret`) |

Komodo Actions (`gitops-reconcile`, `deploy-changed`) call `http://localhost:9120` inside Core and never touch Traefik.

`ferretdb` (Mongo wire on 27017) and `postgres` (5432) stay on the stack-internal network. Periphery agents on each host listen on `8120` and Komodo connects out to them.

## Configuration

| Path / setting | What it is |
|---|---|
| `komodo/resources.toml` | Servers, stacks, Procedures, Actions and the alerter `loki-komodo-alerts` (Resource Sync source of truth) |
| `stacks/komodo/compose.yaml` | Core + FerretDB + Postgres definition |
| `KOMODO_HOST` | `https://komodo.kmkdp.com` (must match the ingress host) |
| `KOMODO_DISABLE_USER_REGISTRATION` / `KOMODO_ENABLE_NEW_USERS` | `true` / `false`: no self-signup; any new user starts disabled |
| `/opt/kdk-lab/komodo/keys` → `/config/keys` | Core's key pair (`core.key`, `core.pub`) and `encryption.key`. Bind mount without `create_host_path`, so a missing dir fails the deploy rather than minting a new key. Never delete or recreate: peripheries pin `core.pub`, and 2.4 cannot read its DB without `encryption.key` |
| Periphery (each host) | systemd `periphery`, `/usr/local/bin/periphery`, `/etc/komodo/periphery.config.toml` (`core_public_keys = "file:/etc/komodo/keys/core.pub"`; no `passkeys`), `/etc/komodo/keys/periphery.{key,pub}`, `core.pub` (Core's key), `core.pq` (Core's post-quantum pin: written by periphery at Core's first 2.4 login on the upgraded hosts, seeded by cloud-init on dkr-04/log-01); installed with upstream `setup-periphery.py` (pinned commit + sha256: [upgrade runbook](../runbooks/komodo-2.4-upgrade.md) "Installer pins") |

Core and periphery must track the same release line; pin both to `2.4`
(Core `2.4.0`, periphery `v2.4.0` on all seven hosts since 2026-12-29). The
2.3.4 → 2.4 upgrade (passkeys removed, DB encryption) is in
[Komodo 2.4 upgrade](../runbooks/komodo-2.4-upgrade.md). The cloud-init of
kdk-dkr-04 and kdk-log-01 pins the installer and the version too: bump them
with the next periphery upgrade. Upgrade with `--version` only: on a host that
has the explicit `core_public_keys` line, running installer v2.4.0 with
`--core-public-keys=<one key>` comments that line out (periphery then falls back
to the 2.4 default pin, which trusts the first caller if `core.pub` is ever
missing).

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `komodo-db` | Postgres/FerretDB auth | 🟢 self-service | yes — rotate DB + this item together, then redeploy |
| `komodo-jwt-secret` | Session JWTs | 🟢 self-service | yes — invalidates all sessions |
| `komodo-encryption-key` (Password item, field `password`; host file `/opt/kdk-lab/komodo/keys/encryption.key`) | Encrypts the secrets Core stores on the DB (2.4) | 🔴 never on live alone | only through Komodo's `RotateEncryptionKey`, which writes a new file: re-save it to the item in the same step ([upgrade runbook](../runbooks/komodo-2.4-upgrade.md) § Later key changes). Losing it loses the stored secrets |
| `komodo-core-key` (Document, a copy of host file `/opt/kdk-lab/komodo/keys/core.key`) | Core↔periphery key auth (the only auth since 2.4) | 🔴 never on live alone | a new pair needs `core.pub` re-pinned on all 7 peripheries **and** `core.pub`/`core.pq` in both cloud-init files (`write_files`); re-save to 1P in the same step |
| Periphery key pair (per host, `/etc/komodo/keys/periphery.{key,pub}`; no 1Password item) | Periphery's identity to Core; Core 2.4 pins each Server's key at its first login | 🟢 self-service | not rotated on purpose. A rebuild (or a deleted `periphery.key`) makes a new pair: the Server shows **Invalid Pubkey**; compare the dialog's `<key>.<fingerprint>` in full with the host's `PeripheryStartup: Public Key:` journal line ([[kdk-dkr-04]] § Provisioning), then accept it in the UI |
| `komodo-webhook-secret` | GitHub webhook HMAC | 🟢 self-service | yes — update the GitHub webhook too |
| `komodo-admin` | Local admin login | 🟢 self-service | yes |
| `komodo-github-pat` | Komodo git account `BigH3ater` (clones the private `network-sre-learning`, `obsidian-study-quest` and `stock-research` repos; each must be in the fine-grained PAT's repo list) | 🟡 external party | yes — new fine-grained PAT in GitHub → 1Password + Komodo git account, PullStack, then revoke the old one (rotated 2026-10-28; target: Contents **read-only** on the named repos, with an expiry) |

Rotate in 1P (`op item edit <item> --vault kdk-cluster ...`), then redeploy the stack so `op inject` re-renders `.env`.

## User Guide

Open `komodo.kmkdp.com`, sign in at Authelia (`sso.kmkdp.com`, 2FA), then log in to Komodo with `kdkadmin`. There is no sign-up; new Komodo users are created by an admin and start disabled. Stacks lists every deployment with logs and a Deploy/Redeploy button; Servers is the health dashboard for all seven hosts.
