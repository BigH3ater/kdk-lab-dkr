---
title: Silo (trial)
host: kdk-dkr-dmz-01
stack: silo
tier: dmz
status: new
storage: yes
secrets: [silo-secret-key]
updated: 2026-12-12
tags: [homelab/service, tier/dmz, status/new, media]
---

# Silo (trial)

Silo is a self-hosted media server with its own apps and a Jellyfin-compatible API.
It runs on the DMZ host as a **LAN-only trial**: can it replace Jellyfin for the
Apple TV (Neptune, through the Jellyfin-compatible API) and for Silo's own apps?
Jellyfin is not changed and keeps running beside it. Nothing is public. Authelia
OIDC sign-in is a separate follow-up change.

**Related:** [[kdk-dkr-dmz-01]] · [[jellyfin]] · [[dmz-proxy]] · [[identity]] · [[backups]]

## At a glance

| Field | Value |
|---|---|
| URLs (LAN + tailnet) | `https://silo.kmkdp.com` (web + Silo apps), `https://silo-jf.kmkdp.com` (Jellyfin apps) |
| Host | [[kdk-dkr-dmz-01]], DMZ Traefik `websecure` entrypoint only (no `tunnel`) |
| Stack | `stacks/silo` |
| Image | `ghcr.io/silo-server/silo-server:build-3485` (omnibus: Silo + bundled PostgreSQL 18 + Redis, s6-overlay) |
| Ports (container) | `8080` web/native apps, `8096` Jellyfin API. Not used: `13378` (Audiobookshelf API, turned off), `8094/udp` (direct connections, not published) |
| Auth | Silo's own accounts, sign-up off. No Authelia ForwardAuth (it would break the native and Jellyfin apps) |
| GPU | `/dev/dri` (Arc A380, shared with Jellyfin and Immich); the image adds the `silo` user to the render group (gid 991) itself |
| Limits | `mem_limit: 4g`, `cpus: 4`, `pids_limit: 1024` (reasoning in the compose file) |
| Secret | `kdk-cluster/silo-secret-key` (field `password`) → `SECRET_KEY` |
| Blast radius | Silo, its bundled DB, and the shared A380. Jellyfin is a separate stack |

### Data paths

| Host path | In the container | Holds | Backup |
|---|---|---|---|
| `/opt/kdk-lab/silo/config` (local disk, `root:root 0755`) | `/config` | `postgres/` (live cluster, uid 999), `redis/` (uid 998), `silo/` (settings, plugins, compat state, uid 1000) | `silo/` rides the `backup-dmz` rsync; `postgres/` and `redis/` are excluded (torn if copied live) |
| `/mnt/appdata/silo/artwork` (NFS) | `/config/silo/artwork` | Silo's blob store: artwork, trickplay, avatars, and its **own nightly backups** (`backups/<server-id>/`, pg_dump + restore set, 04:00, 7 kept) | appdata snapshots |
| `/mnt/appdata/silo/transcode` (NFS) | `/tmp/silo-transcode` | transcode segments (~900 s of output per stream: 600 s behind the playhead + 300 s ahead) | none (scratch) |
| `/mnt/appdata/silo/download-artifacts` (NFS) | `/tmp/silo-download-artifacts` | prepared downloads | none |
| `/mnt/media/movies`, `/mnt/media/tv` (NFS, read-only) | same paths, `:ro` | the media | tankz3 snapshots |

The Komodo `pre_deploy` refuses to run unless `/mnt/appdata` is mounted, then
creates these directories and renders `.env`.

## Before the first deploy (owner)

1. Create the master key in 1Password (laptop). Silo refuses to start without it,
   and **losing it makes every encrypted setting unrecoverable**:

   ```bash
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
     --title silo-secret-key password="$(openssl rand -base64 48)"
   ```

2. Check the appdata NFS is mounted and there is room on the root disk (the image
   is ~1 GB compressed):

   ```bash
   ssh kdkadmin@192.168.191.20 'findmnt /mnt/appdata && df -h /'
   ```

The merge deploys the stack: the sync creates it and deploys it (`deploy = true`).

## First-run setup

**Do step 1 straight after the deploy.** Until an admin exists, the setup page is
open to any LAN or tailnet client.

1. Open `https://silo.kmkdp.com` and create the admin account (username, email,
   password).
2. **Admin > Server > General**: *Silo public URL* shows `https://silo.kmkdp.com`,
   read-only. It is set by `SILO_PUBLIC_URL` in the compose file; change it there,
   not in the UI. *Trusted proxies* shows `10.211.2.3/32` (`SILO_TRUSTED_PROXIES`).
3. **Admin > Integrations > Compatibility**: *Allow Jellyfin apps to connect* is on,
   and *Address Jellyfin apps should use* is `https://silo-jf.kmkdp.com`. Both are
   read-only and set by `SILO_JELLYFIN_ENABLED` and `SILO_JELLYFIN_PUBLIC_URL`.
   **Do not** use *Install Jellyfin Web* there: the build needs ~4.5 GB free memory
   and would OOM the 4g container, taking the bundled PostgreSQL with it. Neptune and
   the native apps do not need it.
4. **Admin > Playback > Settings**: *Hardware acceleration* = **Auto**. The status
   line should read "Detected VA-API on /dev/dri/renderD128".
5. Add the libraries: Movies → `/mnt/media/movies`, TV → `/mnt/media/tv`.
6. After the first scan, play something that needs a transcode and check
   **Admin > Insights → Activity**: it must show **HW QSV** or **HW VAAPI**, not **SW**.
7. **Settings > History Import** → Jellyfin. Server URL `http://jellyfin:8096` (both
   containers are on `proxy-dmz`), then your Jellyfin username and password, pick the
   Silo profile, **Start Import**. Repeat per person.
8. Neptune (Apple TV): add a server with `https://silo-jf.kmkdp.com` and sign in with
   the Silo account.

## Verify

```bash
ssh kdkadmin@192.168.191.20 'sudo docker ps --filter name=silo --format "{{.Names}} {{.Status}}"'
# silo Up ... (healthy)
curl -kI https://silo.kmkdp.com                              # from a LAN host: 200/30x from Silo
curl -ks https://silo-jf.kmkdp.com/System/Info/Public        # JSON with ServerName, Version
ssh kdkadmin@192.168.191.20 'sudo docker logs silo 2>&1 | grep -E "omnibus|silo uid|postgres:|redis:" | head'
ssh kdkadmin@192.168.191.20 'sudo docker stats --no-stream silo'   # memory well under 4GiB after the first scan
# The capability set is inferred from the init scripts: nothing may be refused.
ssh kdkadmin@192.168.191.20 'sudo docker logs silo 2>&1 | grep -i "not permitted"'   # no output
```

docker-event-watch holds back only exit codes 0, 137 and 143. Check the exit code
of a controlled stop once: Komodo → `silo` → **Stop**, then
`sudo docker inspect -f '{{.State.ExitCode}}' silo` on the host, then **Start**. If it
is not 0, 137 or 143, add it to docker-event-watch's held-back list, or every redeploy
pages Pushover (the satisfactory fix in #657).

Backups: **Admin > Backups → Back up now**, then check that a folder with
`manifest.json` appears:

```bash
ssh kdkadmin@192.168.191.20 'sudo find /mnt/appdata/silo/artwork/backups -name manifest.json'
```

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| Deploy fails at `pre_deploy: /mnt/appdata is not mounted` | appdata NFS down; the guard stops Silo writing artwork and transcodes to the root disk | `findmnt /mnt/appdata`; see [[kdk-dkr-dmz-01]] storage map |
| Deploy fails in `op inject` | 1Password item `silo-secret-key` missing | create it (above), redeploy |
| Container exits at start, log says `/config ...` or `PUID ... already used` | `/opt/kdk-lab/silo/config` not root-owned, or PUID clash | `sudo stat -c '%U %a' /opt/kdk-lab/silo/config` must be `root 755` |
| `health: starting` for many minutes | first start or an image update runs DB migrations (up to 20 min) | `sudo docker logs -f silo` |
| Exit 137 | OOM at the 4g limit (scan + transcode, or the Jellyfin Web installer) | check host memory (`free -g`), then raise `mem_limit` |
| Insights shows **SW** | no render device access | `sudo docker exec silo ls -ln /dev/dri`; log line about `dev991`; check `/dev/dri` is in the compose |
| Jellyfin app cannot find the server | wrong address | use `https://silo-jf.kmkdp.com`, not `silo.kmkdp.com` |
| Large upload fails after 60 s | Traefik v3 default entrypoint `readTimeout` 60 s | only matters for big restore-set uploads; upload from the host instead |

## Rollback

Jellyfin is untouched, so a rollback only removes Silo.

1. Komodo → Stacks → `silo` → **Destroy** (stops and removes the container).
2. Revert the PR (removes the stack from `resources.toml`; the sync does not delete
   resources, so also delete the `silo` stack in Komodo). dns-reconcile drops the
   two DNS rewrites on its next run.
3. Delete the data on dmz-01 (trial data, nothing else uses it):

   ```bash
   ssh kdkadmin@192.168.191.20 'sudo rm -rf /opt/kdk-lab/silo /mnt/appdata/silo'
   ```

4. Keep or archive the `silo-secret-key` item (it only matters with the old data).

## Go public (later, not part of the trial)

Only after a `homelab-security-review` of Silo, and after the OIDC step:

1. Both routers: `entrypoints: "websecure,tunnel"`.
2. Cloudflare tunnel public hostnames `silo.kmkdp.com` and `silo-jf.kmkdp.com` →
   `https://traefik:8443`, Origin Server Name = the public hostname (the
   [[dmz-proxy]] pattern).
3. A Cloudflare WAF custom rule that blocks Silo's admin paths from the internet.
4. Loki alert rules for admin-path hits and login failures on the tunnel
   (`docs/runbooks/add-loki-alert-rule.md`).
5. Re-check *Trusted proxies* (`SILO_TRUSTED_PROXIES=10.211.2.3/32`): the tunnel
   entrypoint does not append to X-Forwarded-For, so Silo sees the visitor's address.
6. Decide on the Jellyfin Web player (memory) and on direct connections (UDP 8094).

## Configuration

| Item | Where |
|---|---|
| Compose, limits, Traefik routers | `stacks/silo/compose.yaml` |
| Server settings pinned by environment (read-only in the UI) | `environment:` in the compose file (`SILO_*`) |
| Secret template | `stacks/silo/.env.tpl` |
| Komodo stack + `pre_deploy` | `komodo/resources.toml` (`name = "silo"`) |
| Image updates | Renovate: each `build-N` is a "major", one PR behind a Dependency Dashboard tick (builds can migrate the DB one way; Silo takes a before-upgrade backup first) |

## Secret Rotation

`SECRET_KEY` is not a routine rotation: Silo encrypts server-owned secrets with a key
derived from it, and a new key cannot read them. Keep the 1Password item as the only
copy; see [Rotate a secret](../runbooks/rotate-a-secret.md) before changing it.
