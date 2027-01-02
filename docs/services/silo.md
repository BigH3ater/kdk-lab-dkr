---
title: Silo (trial)
host: kdk-dkr-dmz-01
stack: silo
tier: dmz
status: new
storage: yes
secrets: [silo-secret-key, proton-bridge-smtp]
updated: 2027-01-01
tags: [homelab/service, tier/dmz, status/new, media]
---

# Silo (trial)

Silo is a self-hosted media server with its own apps and a Jellyfin-compatible API.
It runs on the DMZ host as a **LAN-only trial**: can it replace Jellyfin for the
Apple TV (Neptune, through the Jellyfin-compatible API) and for Silo's own apps?
Jellyfin is not changed and keeps running beside it. Nothing is public. Authelia
OIDC sign-in is a separate follow-up change.

**Related:** [[kdk-dkr-dmz-01]] · [[jellyfin]] · [[dmz-proxy]] · [[identity]] · [[apps]] · [[backups]]

## At a glance

| Field | Value |
|---|---|
| URLs (LAN + tailnet) | `https://silo.kmkdp.com` (web + Silo apps), `https://silo-jf.kmkdp.com` (Jellyfin apps) |
| Host | [[kdk-dkr-dmz-01]], DMZ Traefik `websecure` entrypoint only (no `tunnel`) |
| Stack | `stacks/silo` |
| Image | `ghcr.io/silo-server/silo-server:0.24.3` (omnibus: Silo + bundled PostgreSQL 18 + Redis, s6-overlay; release tags since 0.24.0, see [Upgrades](#upgrades)) |
| Ports (container) | `8080` web/native apps, `8096` Jellyfin API. Not used: `13378` (Audiobookshelf API, turned off), `8094/udp` (direct connections, not published; on by default since 0.24.0 unless a row is saved, kept off by a saved row, see [Upgrades](#upgrades)) |
| Auth | Silo's own accounts; public sign-up and invite codes off (users by admin create or personal invitation). No Authelia ForwardAuth (it would break the native and Jellyfin apps) |
| GPU | `/dev/dri` (Arc A380, shared with Jellyfin and Immich); the image adds the `silo` user to the render group (gid 991) itself |
| Limits | `mem_limit: 4g`, `cpus: 2`, `cpu_shares: 512` (half weight), `pids_limit: 1024`, 2 scanner + 2 matcher workers (reasoning in the compose file) |
| Secrets | `kdk-cluster/silo-secret-key` (field `password`) → `SECRET_KEY`; `kdk-cluster/proton-bridge-smtp` (field `password`) → `SILO_SMTP_PASSWORD` |
| Email | via the Proton Mail Bridge on [[kdk-dkr-01]], through the `silo-smtp-relay` sidecar (see [Email](#email)) |
| Blast radius | Silo and its bundled DB. Shared with the rest of dmz-01: CPU (capped at 2, low weight), the A380 (Jellyfin and Immich transcode on it too) and NFS read load on the media share during scans. Jellyfin is a separate stack |

### Data paths

| Host path | In the container | Holds | Backup |
|---|---|---|---|
| `/opt/kdk-lab/silo/smtp-ca` (local disk, `root:root 0755`) | `/etc/kdk/smtp-ca` (`:ro`) | `proton-bridge.pem`, the bridge's self-signed cert, rewritten on every deploy | none (fetched again on deploy) |
| `/opt/kdk-lab/silo/config` (local disk, `root:root 0755`, reset by the image's init on every start) | `/config` | `postgres/` (live cluster, uid 999), `redis/` (uid 998), `silo/` (settings, plugins, compat state, uid 1000) | `silo/` rides the `backup-dmz` rsync; `postgres/` and `redis/` are excluded (torn if copied live) |
| `/mnt/appdata/silo/artwork` (NFS) | `/config/silo/artwork` | Silo's blob store: artwork, trickplay, avatars, and its **own nightly backups** (`backups/<server-id>/`, pg_dump + restore set, 04:00, 7 kept) | appdata snapshots; the newest complete nightly set (~57 MB) is also copied by `backup-dmz` to the NAS mirror (`kdk-dkr-dmz-01/appdata/silo-backup/`) and goes offsite in the DMZ archive. It is written at 04:00, after the 03:20 backup stage, so the offsite copy is about 23.5 h old. The copy is flat (no `<server_id>/<set id>/` path; rebuild it from `manifest.json` before `silo backup restore`, [Backups → Restore the appdata copies](../backups.md#restore-the-appdata-copies-and-named-volumes); never rehearsed). Artwork (tmdb/tvdb) is re-fetchable: snapshots only |
| `/mnt/appdata/silo-scratch/transcode` (own dataset `tankz3/appdata/silo-scratch`, own NFS share, no snapshots) | `/tmp/silo-transcode` | transcode segments (~900 s of output per stream: 600 s behind the playhead + 300 s ahead; ~9 GB for one 4K remux) | none (scratch) |
| `/mnt/appdata/silo-scratch/download-artifacts` (same dataset) | `/tmp/silo-download-artifacts` | prepared downloads | none |
| `/mnt/media/movies`, `/mnt/media/tv` (NFS, read-only) | same paths, `:ro` | the media | tankz3 snapshots |

On a **Komodo deploy**, the `pre_deploy` refuses to run unless `/mnt/appdata` and
`/mnt/appdata/silo-scratch` are mounted, then creates these directories, renders
`.env` and refreshes the bridge cert (see [Email](#email)). That guard does not run on a host reboot: there, every NFS bind in the
compose file has `create_host_path: false`, so a start before NFS is up fails
instead of writing to the root disk (see [After a host reboot](#after-a-host-reboot)).

The scratch dataset exists because `tankz3/appdata` is snapshotted hourly (kept 2
days) and daily (kept 2 weeks), recursively: segments written under the plain
appdata tree would be pinned by every snapshot (up to ~9 GB per 4K stream).

## Before the first deploy (owner)

1. Create the master key in 1Password (laptop). Silo refuses to start without it,
   and **losing it makes every encrypted setting unrecoverable**:

   ```bash
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
     --title silo-secret-key password="$(openssl rand -base64 48)"
   ```

2. Create the scratch dataset on the NAS with no snapshots and its own NFS share for
   dmz-01 (`ssh kdkadmin@10.1.3.5`). Check the snapshot task ids first: on
   2026-12-12 ids 9 (hourly, 2 days) and 10 (daily, 2 weeks) were the two recursive
   `tankz3/appdata` tasks, both with an empty `exclude`.

   ```bash
   sudo midclt call pool.snapshottask.query '[["dataset","=","tankz3/appdata"]]' | jq -c '.[] | {id,recursive,exclude,lifetime_value,lifetime_unit}'
   sudo midclt call pool.dataset.create '{"name":"tankz3/appdata/silo-scratch","quota":53687091200,"comments":"Silo transcode + prepared-download scratch, no snapshots, 50G quota (docs/services/silo.md)"}'
   sudo midclt call pool.snapshottask.update 9 '{"exclude":["tankz3/appdata/silo-scratch"]}'
   sudo midclt call pool.snapshottask.update 10 '{"exclude":["tankz3/appdata/silo-scratch"]}'
   sudo midclt call sharing.nfs.create '{"path":"/mnt/tankz3/appdata/silo-scratch","hosts":["172.16.30.51"],"ro":false,"maproot_user":"root","maproot_group":"root","comment":"Silo scratch, dmz-01 only (docs/services/silo.md)"}'
   sudo zfs get -H -o value quota tankz3/appdata/silo-scratch   # 50G
   sudo midclt call pool.snapshottask.query '[["dataset","=","tankz3/appdata"]]' | jq -c '.[] | {id,exclude}'   # both list silo-scratch
   ```

   The 50 GiB quota fits about five concurrent 4K remux sessions (~9 GB each); prepared
   downloads share it. A full quota fails new transcodes instead of filling the pool.

   The appdata export has no `crossmnt`, so the child dataset needs its own share. Over
   NFSv4 dmz-01 then crosses into it below its existing `/mnt/appdata` mount (a
   submount; no fstab change). Check from dmz-01:

   ```bash
   ssh kdkadmin@192.168.191.20 'ls /mnt/appdata/silo-scratch/ >/dev/null; findmnt -M /mnt/appdata/silo-scratch && df -h /'
   # SOURCE must be 172.16.30.2:/mnt/tankz3/appdata/silo-scratch
   ```

   If `findmnt` shows nothing, the deploy will refuse to run: stop and mount it
   explicitly on dmz-01 (a host-file change, separate PR) rather than writing the
   scratch into the snapshotted parent.

The merge deploys the stack: the sync creates it and deploys it (`deploy = true`).

## First-run setup

**Do step 1 straight after the deploy.** First-run setup has no setup token: until an
admin exists, whoever reaches the setup page first (any LAN or tailnet client)
becomes the server **Owner**. If someone else got there first, or the Owner is
locked out, make your account the Owner from the host (derived from upstream
`cmd/silo/owner_command.go`; the bundled DB authenticates the `silo` OS user by peer,
and needs no SECRET_KEY):

```bash
ssh kdkadmin@192.168.191.20 "sudo docker exec -u silo \
  -e 'DATABASE_URL=postgres://silo@/silo?host=/run/postgresql&sslmode=disable' \
  silo silo owner set <username>"
```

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
5. Add the libraries: Movies → `/mnt/media/movies`, TV → `/mnt/media/tv`. Do this
   when nobody is on the Satisfactory server and nobody is watching Jellyfin: the
   first scan runs for hours on its 2 CPUs and reads the whole media share over NFS.
6. After the first scan, play something that needs a transcode and check
   **Admin > Insights → Activity**: it must show **HW QSV** or **HW VAAPI**, not **SW**.
7. **Settings > History Import** → Jellyfin. Server URL `http://jellyfin:8096` (both
   containers are on `proxy-dmz`), then your Jellyfin username and password, pick the
   Silo profile, **Start Import**. Repeat per person.
8. Household users: sign-up and invite codes are off (`SILO_SIGNUP_ENABLED=false`; an
   invite-code sign-up needs it on). Either create the account as admin, or send a
   personal invitation (link or email), which does not need sign-up. LDAP or OIDC
   sign-in comes with the follow-up SSO change.
9. Neptune (Apple TV): add a server with `https://silo-jf.kmkdp.com` and sign in with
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

docker-event-watch treats exit 0 as clean and holds back 130, 137 and 143 for a
grace window (a recreate). Check the exit code of a controlled stop once: Komodo →
`silo` → **Stop**, then `sudo docker inspect -f '{{.State.ExitCode}}' silo` on the
host, then **Start**. Any other code pages Pushover on every redeploy (see the
satisfactory fix in #657).

Backups: **Admin > Backups → Back up now**, then check that a folder with
`manifest.json` appears:

```bash
ssh kdkadmin@192.168.191.20 'sudo find /mnt/appdata/silo/artwork/backups -name manifest.json'
```

## Email

Silo sends invitations, password resets and notifications through the in-lab Proton
Mail Bridge ([[apps]], `10.1.20.20:25`), the relay Authelia uses.

```text
Silo --STARTTLS--> 127.0.0.1:2525 = silo-smtp-relay (busybox tcpsvd + nc, raw TCP)
     --> 10.1.20.20:25 proton-bridge on kdk-dkr-01
```

- **Why a sidecar.** Silo checks the server cert and has no skip-verify or custom-CA
  setting. The bridge cert is self-signed, and its only name is `IP:127.0.0.1`. So
  Silo must dial `127.0.0.1` exactly (`localhost` fails the name check). The
  `silo-smtp-relay` container shares silo's network namespace, listens on
  `127.0.0.1:2525` and passes bytes on to the bridge. TLS runs end to end between
  Silo and the bridge; the relay never sees plaintext. `nc -w 35`: busybox `-w` is
  also an idle timeout, and the bridge can take 20-30 s to answer the end of DATA;
  35 s is longer than Silo's own 30 s send timeout.
- **Settings** are in `environment:` (`SILO_SMTP_*`, locked in **Admin > Email**).
  User `kdk.lab@pm.me`, sender `no-reply@kmkdp.com` / `Silo`, password from
  `kdk-cluster/proton-bridge-smtp` via `.env`.
- **Trusting the cert.** `SSL_CERT_DIR=/etc/ssl/certs:/etc/kdk/smtp-ca`. Go still
  loads the system bundle `/etc/ssl/certs/ca-certificates.crt`, then every file in
  both directories, so public CAs (TMDB and the other metadata providers) still work.
  Do not use `SSL_CERT_FILE`: it replaces the bundle.
- **Pinned cert.** `stacks/silo/smtp-ca-refresh.sh` (pre_deploy, after `op inject`)
  reads the cert the bridge presents (`openssl s_client -starttls smtp` from the
  host). It installs it as `/opt/kdk-lab/silo/smtp-ca/proton-bridge.pem` only if its
  SHA-256 matches the pin in `stacks/silo/smtp-ca.sha256`, it is self-signed with
  `CN=127.0.0.1`, and its SAN is exactly `IP Address:127.0.0.1`.
  - Log `smtp-ca: bridge cert unchanged (sha256 ...)` or `... CHANGED <old> -> <new>`.
  - Fetch fails or the fingerprint differs, but the installed cert is the pinned one:
    it keeps that one and logs `smtp-ca: WARNING: ...` (with both fingerprints), and
    the deploy goes on.
  - Same, but no pinned cert is installed: `smtp-ca: ERROR: ...`, the deploy fails.
  - It writes `SMTP_CA_SHA` into `.env`, so a new pin recreates silo: Go reads its CA
    pool once per process.
- **Bridge re-login.** A re-login regenerates the SMTP password and **may** change the
  cert. Update `kdk-cluster/proton-bridge-smtp`, then **Deploy** `identity` and `silo`.
  If the silo deploy log shows `smtp-ca: WARNING: the bridge presents sha256 <new>`,
  check the new cert from dmz-01 (the command is in `smtp-ca.sha256`), put `<new>` in
  `stacks/silo/smtp-ca.sha256` by PR, and Deploy `silo` after the merge.
- **Firewall.** `allow_ctr silo 10.1.20.20 tcp 25` in
  `hosts/kdk-dkr-dmz-01/kdk-docker-user.conf` (the relay leaves with silo's IPs) and
  UniFi rule 3b in [[network]]. The silo `post_deploy` starts
  `kdk-docker-user.service`, so the rule follows silo's new IPs right after a deploy
  (a failure there fails the deploy). After a restart or recreate outside Komodo,
  silo may get new IPs and the 5-minute `kdk-docker-user.timer` catches up: a send
  in those minutes can time out.
- **Relay lifecycle.** A compose recreate of silo recreates the relay. A plain
  restart of silo (crash, OOM, `docker restart silo`) leaves the relay in the old,
  empty namespace. The relay notices within 30 s and exits 143, and Docker starts it
  again in silo's new namespace (docker-event-watch drops the page when the start
  follows). If silo is not running at that moment (stopped, crash-looping), Docker
  cannot start the relay and does not retry: it stays `Exited (143)` and pages after
  the 90 s grace. Start it by hand once silo runs.
- **Security notes.** The bridge cert is `CA:TRUE` with no name constraints, so in
  Silo's trust store it is a root for **all** of Silo's Go TLS (metadata providers,
  plugins, a later OIDC), not only mail. Whoever holds the bridge's private key
  (in its data dir, `/opt/kdk-lab/apps/proton-bridge` on [[kdk-dkr-01]]) could impersonate any HTTPS
  site to Silo. Accepted for a lab; the pin keeps it to that one key and makes a
  changed key a reviewed PR. This is stronger than Authelia's `skip_verify`, which
  accepts any cert. The relay shares silo's namespace, where the bundled Redis listens
  on `127.0.0.1:6379` without a password; the relay only copies bytes between
  `127.0.0.1:2525` and the bridge, so it adds nothing there.

Test: **Admin > Email → Send test email** to your own address, then:

```bash
ssh kdkadmin@192.168.191.20 'sudo docker logs silo 2>&1 | grep -iE "x509|tls|smtp|mail" | tail'
ssh kdkadmin@192.168.191.20 'sudo docker logs silo-smtp-relay 2>&1 | tail -5'   # tcpsvd: start/end per connection
ssh kdkadmin@192.168.191.20 'sudo openssl x509 -in /opt/kdk-lab/silo/smtp-ca/proton-bridge.pem -outform DER | sha256sum'   # = stacks/silo/smtp-ca.sha256
```

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| Deploy fails at `pre_deploy: /mnt/appdata is not mounted` | appdata NFS down; the guard stops Silo writing artwork and transcodes to the root disk | `findmnt /mnt/appdata`; see [[kdk-dkr-dmz-01]] storage map |
| Deploy fails at `pre_deploy: /mnt/appdata/silo-scratch is not mounted` | scratch dataset or its NFS share missing | step 2 of "Before the first deploy" |
| After a reboot `silo` is `Exited`/`Created`, log: `bind source path does not exist` | Docker started it before NFS was mounted; `create_host_path: false` refused it | see [After a host reboot](#after-a-host-reboot) |
| Deploy fails in `op inject` | 1Password item `silo-secret-key` missing | create it (above), redeploy |
| Container exits at start, log says `PUID ... already used` | PUID clashes with an account in the image | keep `PUID` 1000 (the image uses 911, 997-999) |
| `health: starting` for many minutes | first start or an image update runs DB migrations (up to 20 min) | `sudo docker logs -f silo` |
| Exit 137 | OOM at the 4g limit (scan + transcode, or the Jellyfin Web installer) | check host memory (`free -g`), then raise `mem_limit` |
| Insights shows **SW** | no render device access | `sudo docker exec silo ls -ln /dev/dri`; log line about `dev991`; check `/dev/dri` is in the compose |
| Jellyfin app cannot find the server | wrong address | use `https://silo-jf.kmkdp.com`, not `silo.kmkdp.com` |
| Mail: `x509: certificate signed by unknown authority` | the bridge cert changed (re-login); the deploy log has `smtp-ca: WARNING: the bridge presents sha256 <new>` | check the new cert, update `stacks/silo/smtp-ca.sha256` by PR, Deploy `silo` |
| Mail: `x509: certificate is not valid for any names` / `... wanted to match localhost` | `SILO_SMTP_HOST` is not exactly `127.0.0.1` | fix it in the compose file |
| Mail: `connection refused` on `127.0.0.1:2525` | `silo-smtp-relay` is not running | `sudo docker ps -a --filter name=silo-smtp-relay`; start it after silo (see [After a host reboot](#after-a-host-reboot)) |
| Mail: timeout, `tcpsvd: start` in the relay log, no reply | DOCKER-USER has no rule for silo's current IPs (recreate outside a deploy, timer not yet run), or the bridge is down | `sudo systemctl start kdk-docker-user.service`; `sudo iptables -S DOCKER-USER \| grep 'dport 25'`; check proton-bridge ([[apps]]) |
| Deploy fails in `post_deploy: kdk-docker-user.service failed` | the host firewall unit failed; silo itself is up | `sudo journalctl -u kdk-docker-user.service -n 30`; see [[host-firewall]] |
| Mail: `535` / authentication failed | bridge password changed (re-login) | update `kdk-cluster/proton-bridge-smtp`, Deploy `silo` and `identity` |
| Mail: `unknown authority`, `/opt/kdk-lab/silo/smtp-ca/` empty, no `smtp-ca:` line in the deploy log | the deploy ran with a `pre_deploy` from before `smtp-ca-refresh.sh` (the sync had not stored the new command yet) | check the stored `pre_deploy` ends in `sh smtp-ca-refresh.sh` (run the sync), then Deploy `silo` again |
| Deploy fails at `smtp-ca: ERROR: could not read the cert ...; no pinned cert is installed` | proton-bridge down at the first deploy | fix the bridge ([[apps]]), Deploy again |
| Deploy fails at `smtp-ca: ERROR: the bridge presents sha256 ... no pinned cert is installed` | the pin does not match the bridge and no pinned cert is on the host | check the bridge cert, fix `smtp-ca.sha256` by PR |
| `silo-smtp-relay` `Exited`/`Created`, `cannot join network ... of a non running container` | silo was not running when Docker started the relay (host reboot, or silo stopped or crash-looping when the relay left its old namespace) | once silo runs: `sudo docker start silo-smtp-relay` |
| Large upload fails after 60 s | Traefik v3 default entrypoint `readTimeout` 60 s | only matters for big restore-set uploads; upload from the host instead |

## After a host reboot

`docker.service` on dmz-01 is not ordered after the NFS mounts. If Docker starts
before `/mnt/appdata` or `/mnt/media` is mounted, the Silo start fails (the NFS binds
use `create_host_path: false`) and Docker does not retry it. Nothing is written to the
root disk. Once NFS is up:

```bash
ssh kdkadmin@192.168.191.20 'findmnt -M /mnt/appdata >/dev/null && findmnt -M /mnt/media >/dev/null && ls /mnt/appdata/silo-scratch/ >/dev/null && findmnt -M /mnt/appdata/silo-scratch >/dev/null && sudo docker start silo && sudo docker start silo-smtp-relay'
```

`silo-smtp-relay` joins silo's network namespace, so it can only start after silo; if
silo failed at boot, the relay failed too.

or **Deploy** the stack in Komodo (the `pre_deploy` checks the mounts first). A
`docker.service` drop-in with `RequiresMountsFor=` for every NFS user on the host is a
separate follow-up.

A start that fails at boot raises **no alert**: there is no container `die` event for
docker-event-watch. The blackbox probes of `silo.kmkdp.com/api/v1/health` and
`silo-jf.kmkdp.com/System/Info/Public` (kdk-mon-01) page `EndpointDown` after 5m
if Silo never comes up. After any dmz-01 reboot, also check
`sudo docker ps -a --filter name=silo` by hand (lists `silo` and `silo-smtp-relay`).

## Upgrades

Since 0.24.0 (2026-12-29) Silo has release tags: `X.Y.Z` (pinned here), `0.Y` and
`latest` (newest release), `dev` and `build-N` / `<sha>` (every main commit, the
pre-0.24 behaviour). Until 1.0 the minor goes up every Sunday, with patch releases
in between. Renovate opens a PR only for `X.Y.Z`, and only after the box on the
Dependency Dashboard is ticked. Read the release notes first
(`gh release view vX.Y.Z -R Silo-Server/silo-server`).

**Data.** A release can run one-way migrations on the bundled PostgreSQL. Before
migrating, Silo writes a DB-only `<time>-before-upgrade` dump next to its nightly
backups (`/mnt/appdata/silo/artwork/backups/<server-id>/`) and refuses to start if
that dump fails; it skips the dump if nightly backups are turned off (they are on).
Migrations run before the listener starts, so the container shows `health: starting`
until they finish (`start_period` 20m).

**Direct connections (from 0.24.0).** 0.24.0 changed the default of
`direct_connections.enabled` from off to on (`port_mapping` was already on) for
servers with **no saved row**. A saved value stands over the default. With the
engine on, Silo sends STUN probes to public STUN servers (the DMZ DOCKER-USER policy
only drops RFC 1918 destinations), which reveals the WAN address and NAT mapping. It
also opens a UDP socket whose mapping it announces to enrolled devices, so an
authenticated, enrolled device could hole-punch a direct path that bypasses Traefik,
even though `8094/udp` is not published. Port mapping does nothing here (no UPnP or
NAT-PMP on the path). Until the "Go public" decision both stay off: save the rows
**before** the first start of a version with the new default (on the old version,
before the merge):

```bash
ssh kdkadmin@192.168.191.20 "sudo docker exec -u silo silo psql -h /run/postgresql -d silo -v ON_ERROR_STOP=1 -c \"insert into server_settings (key, value) values ('direct_connections.enabled','false'), ('direct_connections.port_mapping','false') on conflict (key) do update set value = excluded.value\""
ssh kdkadmin@192.168.191.20 "sudo docker exec -u silo silo psql -h /run/postgresql -d silo -Atc \"select key, value from server_settings where key in ('direct_connections.enabled','direct_connections.port_mapping')\""
# direct_connections.enabled|false
# direct_connections.port_mapping|false
```

The running Silo reads the rows on its next settings reread (about a minute) or at
the restart of the cold copy below. Run the SELECT again after the deploy; the
admin shows both switches off, and the log has one line
`feature=direct ... state=off reason=disabled` and no `nat_mapping` or
`port_mapping` probe line (rehearsed on 3485 -> 0.24.3):

```bash
ssh kdkadmin@192.168.191.20 'sudo docker logs silo 2>&1 | grep -E "feature=(direct|engine|nat_mapping|port_mapping) "'
```

**GPU pre-check** (owner, **required** before merging). 0.24.x replaced the whole
Intel stack: intel-media-driver 25.2.3 to 26.3.5, libva 2.22.0 to 2.24.1, compute
runtime (NEO) 26.18 to 26.44, libmfx-gen 25.1.4 to 26.3.3, and Silo FFmpeg silo6 to
silo9. After the merge, the only remedy for a broken A380 path is the full DB
rollback below. Pull the new image on dmz-01 (about 4.2 GB on the root disk; it also
shortens the deploy) and run the new FFmpeg on the A380 in a throw-away container
with `/dev/dri` and no `/config` (it never starts Silo or the bundled DB):

```bash
ssh kdkadmin@192.168.191.20 'sudo docker pull ghcr.io/silo-server/silo-server:<version>@<digest>'
ssh kdkadmin@192.168.191.20 'sudo docker run --rm --network none --device /dev/dri --entrypoint sh ghcr.io/silo-server/silo-server:<version>@<digest> -c "
  F=/opt/silo-ffmpeg/bin/ffmpeg; cd /tmp
  C=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv
  \$F -hide_banner -loglevel error -f lavfi -i testsrc2=s=3840x1604:r=24 -frames:v 24 -vf format=yuv420p10le,setparams=\$C -c:v libx265 -preset ultrafast -x265-params log-level=error hdr.mkv &&
  \$F -hide_banner -loglevel error -init_hw_device vaapi=va:/dev/dri/renderD128 -hwaccel vaapi -hwaccel_device va -hwaccel_output_format vaapi -i hdr.mkv -vf scale_vaapi=w=1920:h=-2:format=nv12 -c:v h264_vaapi -f null - && echo VAAPI-OK
  \$F -hide_banner -loglevel error -init_hw_device qsv=hw:/dev/dri/renderD128 -f lavfi -i testsrc2=s=1920x1080:r=24 -frames:v 48 -vf format=nv12,hwupload=extra_hw_frames=16 -c:v h264_qsv -f null - && echo QSV-OK
  \$F -hide_banner -loglevel error -init_hw_device vaapi=va:/dev/dri/renderD128 -filter_hw_device va -hwaccel vaapi -hwaccel_device va -hwaccel_output_format vaapi -i hdr.mkv -vf setparams=\$C,scale_vaapi=format=p010,hwmap=derive_device=opencl:mode=read,silo_tonemap_opencl=tonemap=bt2390:p=bt709:t=bt709:m=bt709:r=tv:apply_dovi=0:format=nv12:w=-2:h=1080,hwdownload,format=nv12 -f null - && echo OPENCL-TONEMAP-OK"'
# expected: VAAPI-OK, QSV-OK, OPENCL-TONEMAP-OK; any ffmpeg error = the new Intel stack does not work on the A380: do not merge
```

**Komodo restarts a stopped Silo.** `silo` is `deploy = true`, and every
gitops-sync run (`:00/:15/:30/:45`) deploys a `deploy = true` stack that is not
Running. A container stopped by hand therefore comes back (with the image `main`
pins) at the next quarter hour. Every step below that stops Silo must start just
after a gitops-sync run has **finished** (Komodo, Procedures, `gitops-sync`: the
run of this quarter is done; usually about :03 to :10 past) and be over before the
next `:00/:15/:30/:45`. For a longer job, turn the `gitops-sync` schedule off in
Komodo first and back on afterwards.

**Cold copy** (owner, required before merging, after the Direct rows are saved;
about a minute of downtime; inside one quarter-hour window as above). A Pushover
page for the stop is possible if the relay is not back within docker-event-watch's
grace window. silo may come back with new IPs, so the last command re-applies the
DOCKER-USER rule for its mail (otherwise the 5-minute `kdk-docker-user.timer` closes
that gap).

```bash
ssh kdkadmin@192.168.191.20 'sudo docker stop silo-smtp-relay && sudo docker stop -t 120 silo \
  && sudo cp -a /opt/kdk-lab/silo/config /opt/kdk-lab/silo/config.pre-<version> \
  && sudo docker start silo && sudo docker start silo-smtp-relay \
  && sudo systemctl start kdk-docker-user.service'
# The copy must hold a cleanly stopped cluster: this must print "shut down".
ssh kdkadmin@192.168.191.20 'sudo docker run --rm --network none -v /opt/kdk-lab/silo/config.pre-<version>/postgres/data:/d:ro --entrypoint sh ghcr.io/silo-server/silo-server:build-3485@sha256:543633d138f4fb67f21aca176b507ab9cc62ac1548b2bd6abf402dc10968a6a9 -c "pg_controldata /d | grep \"cluster state\""'
# Database cluster state:               shut down
```

Anything other than `shut down` (for example `in production`: a gitops-sync run
started Silo during the copy) means the copy is torn: delete it and take it again
in the next window.

The copy (about 0.7 GB) sits under `/opt/kdk-lab`, so the nightly `backup-dmz` rsync
carries it to the NAS too (only `silo/config/postgres` and `silo/config/redis` are
excluded) until it is deleted. Delete it once the new version has run for a week:
`ssh kdkadmin@192.168.191.20 'sudo rm -r /opt/kdk-lab/silo/config.pre-<version>'`.

**Just before merging**, record the newest appdata snapshot (the artwork fallback
of rollback step 5):

```bash
ssh kdkadmin@10.1.3.5 'sudo zfs list -H -t snapshot -o name -s creation tankz3/appdata | tail -1'
# tankz3/appdata@auto-YYYY-MM-DD_HH-00
```

**After the deploy:** the [Verify](#verify) checks, the Direct SELECT above, and the
new before-upgrade folder:

```bash
ssh kdkadmin@192.168.191.20 'sudo docker logs silo 2>&1 | grep -E "backed up the database before migrations|applying database migrations"'
ssh kdkadmin@192.168.191.20 'sudo find /mnt/appdata/silo/artwork/backups -maxdepth 2 -name "*-before-upgrade"'
```

**Rollback of an upgrade.** Silo cannot downgrade its DB in place: do not just pin
the old tag on the migrated data. The new version must never start on the restored
`config` (it would migrate it again), and the old one must never start on the
migrated `config`. Because gitops-sync restarts a stopped stack (above), the
revert is merged **first** and the swap is done inside one quarter-hour window:

1. Open the revert PR of the upgrade and wait until its CI is green.
2. Just after a gitops-sync run has finished, merge the revert. (Safer: turn the
   `gitops-sync` schedule off in Komodo before the merge, and back on after step 3.)
3. Immediately, before the next `:00/:15/:30/:45`:
   `ssh kdkadmin@192.168.191.20 'sudo docker stop silo-smtp-relay && sudo docker stop -t 120 silo && sudo mv /opt/kdk-lab/silo/config /opt/kdk-lab/silo/config.failed-<version> && sudo cp -a /opt/kdk-lab/silo/config.pre-<version> /opt/kdk-lab/silo/config'`.
4. The next gitops-sync run (or Komodo, `silo`, **Deploy**) deploys the old tag on
   the restored data; its `post_deploy` re-applies the DOCKER-USER rule.
5. Artwork written by the new version stays on the NFS share. Only if the old
   version complains about it, restore `silo/artwork` from the snapshot recorded
   before the merge. It cannot be done from dmz-01: over NFS the
   `/mnt/appdata/.zfs/snapshot/auto-*` directories are empty. Copy out of the
   snapshot **on the NAS**, with Silo stopped (same quarter-hour rule, or the
   schedule off). **Never `zfs rollback tankz3/appdata`**: it rolls back every DMZ
   service on that dataset and destroys the newer snapshots. First copy the
   `*-before-upgrade` dump aside (it is newer than the snapshot), then restore
   without touching `backups/`:

   ```bash
   ssh kdkadmin@192.168.191.20 'sudo mkdir -p /opt/kdk-lab/silo/before-upgrade-keep && sudo cp -a /mnt/appdata/silo/artwork/backups/*/*-before-upgrade /opt/kdk-lab/silo/before-upgrade-keep/'
   ssh kdkadmin@10.1.3.5 'sudo rsync -a --numeric-ids --delete --exclude /backups/ /mnt/tankz3/appdata/.zfs/snapshot/<snapshot>/silo/artwork/ /mnt/tankz3/appdata/silo/artwork/'
   ```

Without a cold copy, the only path is restoring the `<time>-before-upgrade` dump (or the
last nightly) with `silo backup restore` on the old version (upstream
`docs/architecture/backups.md`). That path has never been rehearsed here, so the cold
copy is required.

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

4. Unmount the scratch submount on dmz-01 first:
   `ssh kdkadmin@192.168.191.20 'sudo umount /mnt/appdata/silo-scratch'`.
   Then on the NAS (`ssh kdkadmin@10.1.3.5`): delete the `silo-scratch` NFS share
   (`sudo midclt call sharing.nfs.query '[["path","=","/mnt/tankz3/appdata/silo-scratch"]]'`
   for its id, then `sudo midclt call sharing.nfs.delete <id>`), set `exclude` back to
   `[]` on snapshot tasks 9 and 10, then `sudo midclt call pool.dataset.delete
   tankz3/appdata/silo-scratch`.
5. Keep or archive the `silo-secret-key` item (it only matters with the old data).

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
| Mail relay sidecar, bridge cert pin + install | `silo-smtp-relay` in the compose file; `stacks/silo/smtp-ca.sha256`, `stacks/silo/smtp-ca-refresh.sh` |
| DOCKER-USER rule (silo → bridge :25) | `hosts/kdk-dkr-dmz-01/kdk-docker-user.conf` |
| Komodo stack + `pre_deploy` | `komodo/resources.toml` (`name = "silo"`) |
| Image updates | Renovate tracks only `X.Y.Z` release tags (not `build-N`, `<sha>`, `0.Y`, `latest`, `dev`); every release is one `silo`-group PR behind a Dependency Dashboard tick (releases can migrate the DB one way). Procedure: [Upgrades](#upgrades) |

## Secret Rotation

`SILO_SMTP_PASSWORD` is the bridge-generated `proton-bridge-smtp` password, shared with
Authelia ([[identity]] has the rotation row). After a bridge re-login: update the
item, then Deploy `identity` and `silo`.

`SECRET_KEY` is not a routine rotation: Silo encrypts server-owned secrets with a key
derived from it, and a new key cannot read them. Keep the 1Password item as the only
copy; see [Rotate a secret](../runbooks/rotate-a-secret.md) before changing it.
