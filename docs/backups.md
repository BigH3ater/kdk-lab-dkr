---
title: Backups
tags: [homelab/process, backups, komodo, proton]
updated: 2027-01-01
---

# Backups

Two independent layers protect kdk-lab:

1. **VM-level DR** — Proxmox `vzdump` → PBS (`kdk-pbs-01`). Full VM restore points
   for the guests of **kdk-hyp-01 only**. The VMs that run on the NAS itself
   (kdk-dkr-dmz-01, kdk-dkr-04, kdk-dns-02, PBS) are not in it, and the PBS
   datastore is a zvol on the same NAS. See
   [What protects VM disks and the PBS datastore](#what-protects-vm-disks-and-the-pbs-datastore).
2. **Application backups** — Komodo `nightly-backups` Procedure. App state from
   **every Docker host** (except kdk-log-01, see [below](#what-the-nightly-covers)) →
   the NFS backup tree (`tankz3/backup`), then **offsite to
   Proton Drive** (encrypted), then **validated with a Pushover alert on any
   failure**. This page documents layer 2.

**Related:** [[komodo-gitops]] · `stacks/backup-*`

## What goes offsite (and what must not)

Proton holds **only application state + the Proxmox cloud-init template**. The
offsite stage runs in two steps (`stacks/backup-offsite/`):

1. **pack** (`pack.sh`) — writes **one `tar.zst` per host per night**, split
   into parts of at most **512 MiB**:
   `/mnt/backup/dkr/offsite/<host>-YYYY-MM-DD.tar.zst.part-NNN-of-MMM`
   (since 2027-01-02; before that one `<host>-YYYY-MM-DD.tar.zst` file), built from
   `/mnt/backup/dkr/<host>/` with the regenerable + must-never-leave paths
   dropped (see below). GNU tar + zstd (`-T0`, level 3) are `apk`-added at
   runtime (same pattern as `backup-verify`'s `curl`), busybox `split` cuts the
   parts. Parts are staged in `/mnt/backup/dkr/.pack-tmp/` and renamed into
   `offsite/` only after tar and split both succeeded. The newest **3 nights**
   per host are kept locally (by the date in the name, both formats); older ones
   are deleted. pack refuses to pack or rotate anything when `/data` is not the
   NFS tree or holds no host's `.last-backup`, and writes `.pack-status` for
   offsite. Why parts: [stacks/backup-offsite/README.md](../stacks/backup-offsite/README.md#parts-passes-and-the-proton-freeze-2027-01).
   Restore: [Backups service page § Restore](services/backups.md#restore).
   The same step packs the owner's **CAD library** (laptop `~/cad` → SMB
   `tankz3/3d-prints` → read-only NFS `/mnt/3d-prints` on kdk-dkr-04, bound into
   `pack` at `/src/3d-prints`) as `offsite/3d-prints-YYYY-MM-DD.tar.zst.part-*`, newest 3
   kept, with its **own** exclude list (`*.log`, `__pycache__`, `.~lock*`, `.~*.lock`): the host
   list below would drop CAD folders that happen to be named `backup`, `cache` or
   `logs`. An empty source (mount down) is skipped so it never rotates good archives
   out. See [CAD library](runbooks/cad-library.md).
2. **offsite** (`offsite.sh`) — `rclone sync` ships **only** the archive parts in
   `offsite/`, `pve-templates/**` and the `kdk-dkr-01` + `kdk-dkr-dmz-01` `pgdump/**` to the crypt
   remote, in passes of at most 10 min within a 9000 s budget, one part in flight.
   A guard leaves out whatever does not look real (no run at all when `/data` is not
   NFS; `offsite/` without a fresh pack; an empty `pgdump/`), and `--max-delete`
   bounds the deletes ([Backups service page § Offsite guard](services/backups.md#offsite-guard)).

**Photo originals are the exception to packing.** The Immich originals
(`library/`, `upload/`, `profile/` of `tankz3/appdata/immich`) and the Insta360
export (`tankz3/insta360-flat`) go to `proton-crypt:photos/` and then to a Backblaze
B2 bucket (`b2photoscrypt:photos/`, own crypt key, 90 days of versions) **file by file**, in
their own stage (`photos`, stack `stacks/backup-photos/`, kdk-dkr-04) right after
`offsite`. They are large, immutable and only ever added, so a pack would re-upload
the whole library every night while a sync sends each photo once. A deletion guard
(source must be NFS, carry its marker, be non-empty and hold >= 50 % of last night's
files) plus `--max-delete 100` keeps a dead mount from wiping the offsite copy. The
host offsite sync never touches `photos/` (outside its `--filter` set, and rclone
does not delete excluded files). The B2 copy also carries the Immich DB dumps
(`b2photoscrypt:immich-db/`; Proton has them through the host `pgdump/` sync). See
[Photo originals offsite](runbooks/photo-offsite.md).

**Why pack first:** the old offsite pushed the raw tree — thousands of churny
small files (prowlarr `Definitions/*.yml`, bazarr logs, caches) — and no pass
ever finished: Proton's API chokes on small-file **volume**, not bytes (`502` on
block uploads, `422 already exists`, `400 empty`, "no response" on listings),
so passes alternated exit 10 (hit `--max-duration`) / exit 2 (API errors).
Shipping a handful of large archives cuts the Proton object count by ~3 orders
of magnitude. GNU tar stores symlinks as symlinks and skips sockets (so the
proton-bridge `.gnupg` sockets no longer error).

The `pack` archives drop (one exclude list, applied to every host):

| Dropped from the archive | Why |
|---|---|
| `*/backup` | `rclone.conf` — the Proton creds themselves; never ship to Proton |
| `*/stacks` | Komodo repo clones — already on GitHub |
| `*/pgdump` | ships separately as its own single `.sql.gz` files |
| `*/cache`, `*/Cache`, `*/.cache`, `*/__pycache__` | dirs literally named cache (kept narrow so homebridge `cachedAccessories`, HA `unifiprotect_cache` and arr `cache.db` survive) |
| `*/jellyfin/config/data/metadata`, `*/jellyfin/config/data/transcodes` | 6.5 GB of re-fetchable Jellyfin artwork (the real DB `config/data/data` is kept; ABS's own `metadata/` is kept) |
| `*/immich/model-cache` | 2.1 GB of Immich ML models, re-downloaded on start (2027-01; still in the NAS mirror) |
| `*/satisfactory/backups` | 3.6 GB: the game image's own rotating copies of `saved/`; `saved/` (the live saves) stays in the archive (2027-01; still in the NAS mirror) |
| `*/silo/config.pre-*` | the by-hand rollback copy taken before a Silo upgrade (0.7 GB incl. a stopped postgres dir); the live `silo/config` stays (2027-01; still in the NAS mirror) |
| `*/MediaCover`, `*/Definitions` | radarr/sonarr poster cache; prowlarr indexer defs — refetched on start |
| `*/logs`, `*.log`, `*/Tdarr/DB2/JobReports`, `*/node_modules`, `*/lost+found` | logs / scratch / regenerable |
| `*/tandoor/staticfiles`, `*/audiobookshelf/podcasts`, `*/proton-bridge/*/updates` | regenerable |

Immich, Authelia, Tandoor, Jellystat and wger Postgres are **not** in the archives;
they are dumped with `pg_dump` (`stacks/backup-dmz`, `stacks/backup-dkr-01`) and
the dated `.sql.gz` dumps go offsite as-is (few, single files).

**Versioning is local, not remote.** The offsite is a plain `rclone sync` mirror
with **no `--backup-dir`** (a backup-dir prefix would overlap the sync root and
abort with exit 7). Generational history lives on the NAS instead: `pack` keeps
the newest 3 nights per host and each `pg_dump` keeps 15. The sync scope is set
by `--filter` rules (all `--filter`, never mixed `--include`/`--exclude`, so the
order is deterministic). Transfer flags are conservative for Proton's flaky API
and for rclone issue #10224 (a process freezes after about three block-upload
`502`s): `--transfers 1 --checkers 4 --retries 1 --low-level-retries 10
--protondrive-replace-existing-draft=true`, 10-min passes, each a fresh process.

**Proton session:** rclone runs against the writable host config
`/opt/kdk-lab/backup/rclone/rclone.conf` **on kdk-dkr-04** so the logged-in
session (`client_access_token`/`client_refresh_token`, …) persists between
passes and nights; it logs in from the stored `otp_secret_key` only when the
session is dead. This file is host-local (never in git); it was copied once from
kdk-dkr-01 when the stage moved (migration B1). Reseeding by hand: see
`stacks/backup-offsite/README.md`.

The refresh token is single-use and every run rotates it, so the old copy left on
kdk-dkr-01 has been dead since the first kdk-dkr-04 run (2026-10-31). To move the
stage back, copy dkr-04's **current** file first:
`ssh kdkadmin@10.1.20.22 'sudo cat /opt/kdk-lab/backup/rclone/rclone.conf' | ssh kdkadmin@10.1.20.20 'sudo install -m 600 -o root -g root /dev/stdin /opt/kdk-lab/backup/rclone/rclone.conf'`,
then change the stage's server, and never let both hosts run the offsite stage.

## What the nightly covers

Measured read-only on 2027-01-01 (`docker volume ls`, the mounts of every running
container, `du` on the hosts and the NAS). Everything in the mirror
(`/mnt/backup/dkr/<host>/`) is packed into that host's offsite archive (`pack.sh`
host list) unless the pack exclude list above drops it.

| Host | Into the mirror | Left out on purpose |
|---|---|---|
| kdk-dkr-01 | `/opt/kdk-lab` (`stacks/backup-dkr-01/stage.sh`); pg dumps Jellystat + wger (`pgdump/`); named volumes `dashboard_mealplan-data` (Thaw ticks, 200 B) and `network-sre-learning_progress-data` (`progress.db`, 164 KB) → `_docker-volumes/<volume>/` | the rsync excludes (live Postgres dirs, `komodo/keys`, `proxy/letsencrypt`, clones, scratch, `backup/`); `op-connect_data` (78 MB, 1Password Connect's encrypted cache, re-synced from 1Password); `docs_site` (built from git); trivy caches, Alloy data, socket volumes; obsidian-headless's anonymous volume at `/home/obsidian/.config` (27 MB Obsidian Sync state: the vault itself is in Obsidian Sync and in the rsync as `obsidian/vault`, the token is in 1Password, and restoring old sync state into a bidirectional sync is riskier than letting it re-index; `obsidian/config` is empty); orphaned volumes no container uses (`monitoring_*` from before the move to mon-01, three anonymous ones, the largest 202 MB) |
| kdk-dkr-dmz-01 | `/opt/kdk-lab` → `state/` (`stacks/backup-dmz/stage.sh`); pg dumps Authelia + Immich + Tandoor; from `/mnt/appdata` → `appdata/`: `jellyseerr` (Seerr DB + settings, without `logs/` and `cache/`), `wizarr`, `libreseerr`, `satisfactory-mods` (`FactoryGame/Mods/`), `silo-backup` (the newest complete Silo nightly set only) | `identity_redis-data` (Authelia sessions: users log in again); Jellyfin metadata, ABS podcasts, Silo tmdb/tvdb artwork, Satisfactory game files (re-fetchable); Immich originals (the photos stage ships them); `silo-scratch` |
| kdk-dkr-02 | `/opt/kdk-lab` (`backup-collect`) | Mosquitto's anonymous log volume |
| kdk-dkr-03 | `/opt/kdk-lab` | `deadman_deadman-state` (4 KB failing-since / paged flags: a rebuild re-pages a still-failing check once) |
| kdk-mon-01 | `/opt/kdk-lab`; Grafana `grafana.db` (users, prefs, annotations, API keys; dashboards and datasources come from git) and Alertmanager (silences, notification log) → `_docker-volumes/` | Prometheus TSDB (7.8 GB, 30-day retention: metrics history only; packed nightly it would rival the largest host archives, and the Pi stays lean); Grafana `plugins/` (576 MB: the plugins Grafana 13 preinstalls itself on start, needs internet on restore) and `unified-search/` (an index) |
| kdk-dkr-04 | `/opt/kdk-lab` minus `backup/` (so only the marker: its archive is ~120 bytes) | `backup/rclone/rclone.conf` (see [Secrets in the backup tree](#secrets-in-the-backup-tree)); trivy caches, Alloy data |
| kdk-log-01 | not pulled | outside Loki it holds about 11 KB (`advisory-watch/state.json`, `cloudflare-watch/state.json`: dedupe state, a loss means one repeat notification); `loki/data` (6.1 GB, 30-day retention) is in the daily PBS vzdump of VM 320. Pulling it would need SSH from kdk-dkr-01's containers to 10.1.20.21 opened in two hand-installed firewalls (dkr-01 DOCKER-USER, log-01 nft `admin_v4`) |

**Markers.** A host's `.last-backup` is touched only when every part of that
host's stage succeeded (the `/opt/kdk-lab` copy, each named volume, each appdata
item), so a missing volume or appdata item shows up in `backup-verify` as a stale
marker for that host. The stage's log (Loki `{stack="backup-<x>"}`) names the part:
`stage: volume <v> missing or empty`, `stage: appdata <item> FAILED rc=N`,
`<host> volume <v> FAILED`. rsync exit 24 ("file vanished") counts as success.

**Guards.** The DMZ appdata copies run only while `/appdata` is an NFS mount in
`/proc/self/mountinfo` (a down share would bind the bare local mountpoint and
`rsync --delete` would empty the mirror copies), and each source must be a
non-empty directory; otherwise that copy is kept as it was. A dkr-01 named volume
that is gone (Docker binds an empty dir) keeps its old copy the same way, and so
does a mon-01 volume that is missing or empty on the host (`collect.sh` checks it
over SSH first). The `/opt/kdk-lab` copies of every host have an empty-source
guard: if the source has no file outside `stacks/` and `backup/` (unmounted disk,
wiped dir, a fresh host where Komodo has only cloned the repo) while the mirror
still holds files, the `--delete` rsync is not run: `stage: /opt/kdk-lab REFUSED`
(dkr-01), `stage: state REFUSED` (DMZ), `<host> /opt/kdk-lab REFUSED` (collect).
The mirror stays as it was and the marker goes stale. kdk-dkr-04 is not refused:
its `/opt/kdk-lab` holds only `stacks/` and `backup/`, and its mirror only the
marker. The guard does not catch a partial loss (some app dirs still there);
the 2-week `tankz3/backup` snapshots cover that.

**The mirror drops excluded paths.** Every staging rsync runs with `--delete
--delete-excluded`, so a path that an exclude drops from the copy also leaves the
mirror on the next run. Paths other steps write into an rsync destination are kept
with rsync `P` (protect) rules, listed first: in `kdk-dkr-01/` the `pgdump/` dir,
`.last-backup` and `_docker-volumes/`; in each collected host dir `.last-backup`
and `_docker-volumes/` (the DMZ rsync writes into `state/`, which holds nothing
else). The first run after this change removes, per a dry run on the hosts
(`rsync -n -i`, the delete list only): DMZ `state/jellyfin/config/data/metadata`
(6.32 GB), `state/audiobookshelf/podcasts` (7.92 GB), `state/jellyfin/config/cache`
(487 MB), `state/tandoor/postgres` (75 MB, a torn copy that `pack.sh` still shipped
offsite), `state/jellyfin/config/data/transcodes`; dkr-01 `stacks/` (2.7 MB clone),
`backup/rclone/` (the old Proton config), `media/bazarr/backup/` (3 zips from
2026-09); `kdk-dkr-04/backup/`. The ZFS snapshots of `tankz3/backup` (daily 02:00,
kept 2 weeks) keep them until they expire. When you add an exclude for
source content, nothing else is needed; when a new step writes into an rsync
destination, add a `P` rule for it.

## Secrets in the backup tree

A host's `/opt/kdk-lab/backup/` (on kdk-dkr-04: the Proton `rclone.conf`) is
host-local and is never copied into the mirror: `backup-collect` and
`backup-dkr-01` exclude `backup/`, and `--delete-excluded` removes any older copy
from the mirror. `pack.sh` never ships it offsite (`*/backup`). Older copies age
out with the `tankz3/backup` snapshot retention.

Restore sources for `rclone.conf`: the live file on kdk-dkr-04, or rebuild it
from 1Password and `config reconnect` as in `stacks/backup-offsite/README.md`.

## Host keys for backup-collect

`collect.sh` runs ssh with `StrictHostKeyChecking=yes` against the committed
`stacks/backup-collect/known_hosts` (one ed25519 line per pulled host, read from
each host's `/etc/ssh/ssh_host_ed25519_key.pub` and matched against `ssh-keyscan`
from kdk-dkr-01 on 2027-01-01). A rebuilt host presents a new key: its pull fails
with `Host key verification failed`, its marker goes stale and `backup-verify`
pages. Then, from the host itself and from dkr-01:

```bash
ssh kdkadmin@<ip> 'cat /etc/ssh/ssh_host_ed25519_key.pub'
ssh kdkadmin@10.1.20.20 'ssh-keyscan -t ed25519 <ip>'
```

If both show the same key, replace that host's line in `known_hosts` in a PR.

Host config outside `/opt/kdk-lab` (`/etc/kdk`, `/etc/komodo`, `/etc/kdk-lab`, the
systemd units, nftables, DOCKER-USER rules) is not in the nightly: it is in git
(`hosts/<host>/`, `cloud-init/`) and the secrets in it are rendered from 1Password
on deploy, so a rebuild restores it from there.

## Restore a pg dump

The dumps are plain SQL (`<db>-YYYY-MM-DD.sql.gz`, UTC date; only dumps that
passed pg_dump's exit code, `gzip -t` and the trailer check are ever renamed into
place). Into an empty database owned by the app's role:

```bash
gunzip -c <db>-YYYY-MM-DD.sql.gz | psql -X -v ON_ERROR_STOP=1 -U <owner> -d <db>
```

**Immich** runs PostgreSQL 14 and the dump client is pg_dump 19, which writes
`SET transaction_timeout = 0;` (a PostgreSQL 17+ setting) into the preamble. With
`ON_ERROR_STOP=1` a 14 server stops there. Drop that one line; restore into the
Immich image itself (`ghcr.io/immich-app/postgres:14-vectorchord…`, it has the
`vchord`/`vector` extensions):

```bash
gunzip -c immich-YYYY-MM-DD.sql.gz | sed '/^SET transaction_timeout = /d' | psql -X -v ON_ERROR_STOP=1 -U postgres -d immich
```

Tested 2027-01-01 with a pg_dump 19 dump of a PostgreSQL 14.25 server: rc 3
without the `sed`, rc 0 with it. The 2027-01-01 end-to-end restore of the real
Immich dump had that line as its only error. The other four servers (Authelia,
Tandoor, Jellystat, wger) run 19, the same major as the client.

Each dump's last outcome is in `/mnt/backup/dkr/.pgdump-status/<db>`
(`result=ok|fail rc= reason= ts= date= bytes= file=`) and in the sidecar's log line
`pgdump name=<db> result=ok|fail reason=...`. Silo's own backup set: see below.

## Restore the appdata copies and named volumes

**SQLite is copied live.** Seerr (`jellyseerr/db/db.sqlite3`), Wizarr
(`wizarr/database.db`), Grafana (`grafana.db`), the dkr-01 `progress.db` and
the SQLite apps under `/opt/kdk-lab` are copied while the app runs, the same as
the rest of the mirror has always been. In WAL mode the newest writes can still
be in the `-wal` file next to the database. When you restore, copy the db
together with its `-wal` and `-shm` files from the same night, with the app
stopped. Never copy the db alone over a live one. A copy taken mid-write can be
inconsistent: if the app refuses it, use the night before (ZFS snapshots of
`tankz3/backup`, or an older offsite night).

**The Silo backup set is flattened.** `kdk-dkr-dmz-01/appdata/silo-backup/` holds
one set's files (`manifest.json`, `db.dump`, `restore-set.tar`, `blobs.tar`), not
Silo's own path `silo/artwork/backups/<server_id>/<set id>/`. Rebuild that path
from the manifest before `silo backup restore` (upstream
`docs/architecture/backups.md`), on kdk-dkr-dmz-01:

```bash
S=/mnt/backup/dkr/kdk-dkr-dmz-01/appdata/silo-backup
sid=$(sudo grep -o '"server_id": *"[^"]*"' $S/manifest.json | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/')
id=$(sudo grep -o '"id": *"[^"]*"' $S/manifest.json | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/')
echo "$sid / $id"                  # e.g. <uuid> / 20270101T100000.024Z-nightly
sudo stat -c '%U:%G %a' /mnt/appdata/silo/artwork/backups      # copy this owner and mode
sudo install -d /mnt/appdata/silo/artwork/backups/$sid/$id
sudo rsync -a $S/ /mnt/appdata/silo/artwork/backups/$sid/$id/
```

From an offsite archive the same files are under `kdk-dkr-dmz-01/appdata/silo-backup/`.
The stage logs each night's set as `stage: appdata silo-backup: set <id>
completed_at=<time>`. **This restore has never been rehearsed** ([[silo]]: the
upgrade rollback relies on a cold copy for the same reason).

## What protects VM disks and the PBS datastore

Checked read-only on 2027-01-01: on kdk-nas-01 `midclt call replication.query`,
`cloudsync.query` and `rsynctask.query` are all empty, `pool.snapshottask.query`,
`zfs list`, `vm.query`; on kdk-hyp-01 `pvesm status`, `/etc/pve/jobs.cfg`,
`pvesr list` (empty). **There is no ZFS replication, no cloud sync and no Proxmox
replication anywhere.** tankz3 is one raidz3 pool and vmpool two mirrors, both in
the one NAS.

| What | Lives on | Protected by | Lost with the NAS? |
|---|---|---|---|
| kdk-hyp-01 guests: 210 kdk-dns-01, 220/221 kdk-dee-01/02, 300 kdk-dkr-01, 310 kdk-gns3-01, 320 kdk-log-01, 9000 template | `local-zfs` on kdk-hyp-01 | PBS: one vzdump job, all guests, snapshot mode, daily 00:00, prune keep-last 10 / keep-daily 2 / keep-monthly 1 (13 restore points each on 2027-01-01). VM 9000 also goes to Proton monthly (below); dkr-01's app state is in the nightly mirror and offsite | the PBS copies, yes (the datastore is on the NAS); the guests themselves, no |
| PBS datastore `main` | zvol `tankz3/vm-kdkpbs01-datastore` (5 TB, 1.26 TB used), disk of the TrueNAS VM `kdkpbs01` | the raidz3 pool only: no snapshot task (one manual snapshot from 2026-08-24), no replication, no offsite | yes |
| PBS OS disk | `vmpool/vm-kdkpbs01-os` | one snapshot (`@migrate`), no task | yes (rebuild PBS, re-attach the datastore zvol) |
| kdk-dkr-dmz-01 disk | `vmpool/vm-kdk-dkr-dmz-01-os` | daily ZFS snapshot 02:00, kept 2 weeks (same pool); app state + pg dumps in the nightly mirror and on Proton | the VM, yes: rebuild with `scripts/create-vm-kdk-dkr-dmz-01.sh` + `cloud-init/kdk-dkr-dmz-01-user-data.yaml` and restore app state from Proton |
| kdk-dkr-04 disk | `vmpool/vm-kdk-dkr-04-os` | daily snapshot 02:00, kept 2 weeks | the VM, yes: rebuild with `scripts/create-vm-kdk-dkr-04.sh` + `cloud-init/kdk-dkr-04-user-data.yaml`; `rclone.conf` from 1Password |
| kdk-dns-02 disk | `vmpool/vm-kdk-dns-02-os` | one snapshot (`@migrate`), no task | yes: no create script or cloud-init in the repo; rebuild by hand (its zones come from kdk-dns-01) |
| `/mnt/appdata` | `tankz3/appdata` | hourly snapshots kept 2 days + daily 03:00 kept 2 weeks (`silo-scratch` excluded); the small app state above in the nightly mirror and offsite; Immich originals on Proton + B2 | Immich thumbnails/encoded video, Jellyfin metadata, ABS podcasts, Silo artwork, the Satisfactory game files: yes, all regenerable |
| the backup tree | `tankz3/backup` | daily snapshot 02:00 kept 2 weeks; `offsite/`, `pve-templates/`, the two `<host>/pgdump/` on Proton | the mirror yes, the offsite set no |
| kdk-mon-01, kdk-dkr-02, kdk-dkr-03 | their own disks | app state in the nightly mirror and offsite; no image backup | no. After a disk loss: reinstall the OS by hand (only `hosts/<host>/` config files are in the repo, no create script), then restore `/opt/kdk-lab` |

Not faults, clean-up candidates for the owner: the dataset `tankz3/PBS` (4.77 TB,
a PBS datastore directory last garbage-collected 2025-09; it looks unused by the
current PBS, verify before deleting), and groups of guests that no longer exist in the PBS datastore
(newest 2026-08/09: vm/103, 150, 200-203, 211, 230, 240, 305, 1001, 1002, 1901,
1902, ct/107, 901, 902).

## The nightly pipeline

`nightly-backups` Procedure (03:20 America/Chicago — `:20` avoids the `gitops-sync` `:00/:15/:30/:45` slots), six sequential stages:

| Stage | Stack | Host | Does |
|---|---|---|---|
| stage-dkr-01 | `backup-dkr-01` | dkr-01 | `pg_dump` jellystat + wger, rsync `/opt/kdk-lab` + two named volumes → `tankz3/backup/dkr/kdk-dkr-01/` |
| stage-dmz | `backup-dmz` | dmz-01 | `pg_dump` authelia + immich + tandoor, rsync app state to `state/` and the appdata app state to `appdata/` |
| stage-collect | `backup-collect` | dkr-01 | SSH-pull `/opt/kdk-lab` from dkr-02, dkr-03, mon-01 (not on the storage net) and dkr-04 (pulled the same way since 2026-10-30), plus mon-01's Grafana + Alertmanager volumes; host keys pinned in `known_hosts` |
| offsite | `backup-offsite` | **dkr-04** | `pack` one `tar.zst` per host in 512 MiB parts, then `rclone sync` `offsite/` + `pve-templates/` + `kdk-dkr-01`/`kdk-dkr-dmz-01` `pgdump/` → Proton (encrypted), ≤ 15 × 10-min passes within 9000 s wall clock, guard + `--max-delete`. Reads/writes the shared `/mnt/backup`, so it runs on the NAS VM (migration B1, 2026-10-30) where that storage is local |
| photos | `backup-photos` | **dkr-04** | guard, then `rclone sync` the photo originals (Immich + Insta360) file by file → `proton-crypt:photos/`, ≤ 4 × 25-min passes, writes `.photos-status-proton`; then the same sources + the Immich DB dumps → B2 (`b2photoscrypt:`, ≤ 2 × 60-min passes, `.photos-status-b2`). After offsite, never with it: both use the one Proton session |
| verify | `backup-verify` | dkr-01 | validate everything, alert Pushover on failure |

The staging + offsite stages are **best-effort** (their containers exit 0 even on
error, so one failure never blocks the rest). `backup-verify` is the **single
source of truth** and the only thing that pages.

Every staging stage drops a `.last-backup` marker on success — `rsync -a`
preserves source mtimes, so a freshly-touched marker is the only reliable
"this ran tonight" signal.

## Validation → Pushover

`backup-verify` (`stacks/backup-verify/verify.sh`) checks, and pages Pushover on
any failure:

- every host's `.last-backup` marker is < 12 h old (host silently skipped?)
- all five `pg_dump`s for today exist, pass `gzip`, and end with pg_dump's
  `-- PostgreSQL database dump complete` line; the reason of a failed dump comes from
  `/mnt/backup/dkr/.pgdump-status/<db>`
- the mirror holds the appdata and Docker-volume copies (present and non-empty, not
  by mtime), no Proton `rclone.conf` or `<host>/backup/`; WARN when Silo's newest set
  is > 48 h old or `grafana.db` > 30 h
- `pack` ran today (`.pack-status`: guard=ok, `failed=none`), and tonight's archive
  of every host + `3d-prints` has all its parts and passes `zstd -t` (~30 s)
- `backup-offsite`: no guard refusal, status < 6 h old, the delete limit or another
  fatal `exit 7`, a dead session (3 fast failures); an unfinished night (exit 10) is
  a WARN while the last clean night is < 3 days old
- per host, the newest archive set that really is on Proton
  (`.offsite-landed`): 1-2 nights behind = WARN, 3+ = FAIL
- the Proxmox template vzdump is present (< 40 d) — **warning only**
- the photo originals are in sync on Proton and on B2 (`.photos-status-proton`,
  `.photos-status-b2`, same rules each): FAIL on a guard refusal, `--max-delete`, a stale
  status, no full sync for 3 days, or B2 not configured; WARN while the first upload seeds
  (< 14 days) or after a single short night; B2 also checks the Immich DB dump sync

Priority 1 (retries) on failure, priority 0 on warning, quiet (-1) when clean.
Creds from `/etc/kdk/pushover.env` (already on every host). The send is retried
(3 tries); a send that still fails shows as `pushover=failed` in verify's Loki line,
and on a failed night the Loki rule `BackupVerifyPageLost` e-mails it
([services/backups](services/backups.md#observability)).

What each night produced (files, sizes against the previous night, CAD changes,
upload passes) is on the Grafana **Backups → Nightly backups** dashboard, fed by
`pack.sh`'s `backup-manifest` / `backup-change` lines; a file under half its
previous size pages `BackupFileShrank`. See
[Backups → Observability](services/backups.md#observability).

## Proxmox cloud-init template → offsite

The base VM template is **VM 9000** (`debian13-cloudinit`; VMs are built with
`qm clone 9000` + `--cicustom`). Because it isn't reconstructable from Git, it
belongs offsite. PBS (`kdk-pbs-01`) also backs it up nightly, but PBS is on-site.

**Automated, from the PVE host.** A monthly cron on kdk-hyp-01 dumps VM 9000
straight into the shared backup tree (`tankz3/backup`, == dkr-01's
`/mnt/backup`) and the `offsite` stage ships it:

- `hosts/kdk-hyp-01/kdk-template-backup.sh` → `/usr/local/sbin/kdk-template-backup.sh`:
  mounts `172.16.30.2:/mnt/tankz3/backup` on `/mnt/pve/backups` **on demand over
  the storage network** (NFSv4.1, `soft`, 60 s mount timeout), refuses to run if
  `dkr/pve-templates/` is not there (so it can never fill the local disk), then
  `vzdump 9000 --mode stop --compress zstd --dumpdir /mnt/pve/backups/dkr/pve-templates`
  under a 30 min `timeout`, keeps the newest 2 dumps, and unmounts. `flock` keeps
  runs from overlapping.
- `hosts/kdk-hyp-01/kdk-template-backup.cron` → `/etc/cron.d/kdk-template-backup`,
  `0 4 1 * *` (1st of the month, 04:00), log `/var/log/kdk-template-backup.log`.

This is the one backup component that lives on the PVE host, not in Komodo (PVE
host config isn't a Komodo periphery), so it is applied by hand from `hosts/`
(see `hosts/README.md`). A dump is ~283 MB (template disk is 95% sparse).
`backup-verify` warns if no dump is < 40 days old.

Why on demand: hyp-01 used to carry a permanent hard NFS mount of the NAS's old
address (`10.1.1.110`). After the storage network was renumbered to
`172.16.30.0/24` that mount went stale, the 2026-10-01 run hung on it for 25 days
(until the 10-26 reboot) and no offsite dump existed after 2026-09-14. A soft,
on-demand mount fails loudly instead.

Run it by hand (after an install, or to check): `sudo /usr/local/sbin/kdk-template-backup.sh`,
then `sudo ls -la /mnt/backup/dkr/pve-templates/` on dkr-01 shows today's
`vzdump-qemu-9000-*.vma.zst`.

