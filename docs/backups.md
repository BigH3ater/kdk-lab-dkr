---
title: Backups
tags: [homelab/process, backups, komodo, proton]
updated: 2027-01-01
---

# Backups

Two independent layers protect kdk-lab:

1. **VM-level DR** — Proxmox `vzdump` → PBS (`kdk-pbs-01`). Full VM restore points.
   Nightly job, all live guests. Separate from everything below.
2. **Application backups** — Komodo `nightly-backups` Procedure. App state from
   **every host** → the NFS backup tree (`tankz3/backup`), then **offsite to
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
   `offsite/`, `pve-templates/**` and each host's `*/pgdump/**` to the crypt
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
(`b2photoscrypt:immich-db/`; Proton has them through the host `*/pgdump/` sync). See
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

## The nightly pipeline

`nightly-backups` Procedure (03:20 America/Chicago — `:20` avoids the `gitops-sync` `:00/:15/:30/:45` slots), six sequential stages:

| Stage | Stack | Host | Does |
|---|---|---|---|
| stage-dkr-01 | `backup-dkr-01` | dkr-01 | rsync `/opt/kdk-lab` → `tankz3/backup/dkr/kdk-dkr-01/` |
| stage-dmz | `backup-dmz` | dmz-01 | `pg_dump` authelia + immich + tandoor, rsync app state |
| stage-collect | `backup-collect` | dkr-01 | SSH-pull `/opt/kdk-lab` from dkr-02, dkr-03, mon-01 (not on the storage net) and dkr-04 (pulled the same way since 2026-10-30; packed offsite and marker-checked by `backup-verify`) |
| offsite | `backup-offsite` | **dkr-04** | `pack` one `tar.zst` per host in 512 MiB parts, then `rclone sync` `offsite/` + `pve-templates/` + `*/pgdump/` → Proton (encrypted), ≤ 15 × 10-min passes within 9000 s, guard + `--max-delete`. Reads/writes the shared `/mnt/backup`, so it runs on the NAS VM (migration B1, 2026-10-30) where that storage is local |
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

