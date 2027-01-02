# backup-offsite

Nightly one-shot on kdk-dkr-04 (the `offsite` stage of the `nightly-backups`
Procedure; moved off kdk-dkr-01 in migration B1 so the pack+rclone burst runs on
the NAS VM, where `/mnt/backup` is local). Two services run in order: **pack**
writes one zstd tar per host, split into parts of at most 512 MiB, into
`/mnt/backup/dkr/offsite/<host>-YYYY-MM-DD.tar.zst.part-NNN-of-MMM` (`pack.sh`),
then **offsite** `rclone sync`s the offsite set to the Proton crypt remote
(`offsite.sh`). See [docs/backups.md](../../docs/backups.md) for the full pipeline
and the pack exclude list, and
[docs/services/backups.md](../../docs/services/backups.md#restore) for the restore
commands.

## What goes to Proton

Only the archive parts in `offsite/` (the per-host archives and the CAD library
archive `3d-prints-*`, built from the read-only `/mnt/3d-prints` bind,
[docs/runbooks/cad-library.md](../../docs/runbooks/cad-library.md)) + `pve-templates/**` (the Proxmox
template vzdump) + the `pgdump/**` of the two hosts that write dumps (`kdk-dkr-01`,
`kdk-dkr-dmz-01`; not any top-level dir's `pgdump/`). The scope is set by `--filter`
rules in `offsite.sh` (all `--filter`, never mixed `--include`/`--exclude`, so
their order is deterministic). Dot files in `offsite/` (a killed run's partials),
dot files in `pgdump/` (`pgdump.sh`'s in-flight `.<db>-DATE.sql.gz.partial`), any
`*.partial`, `.pgdump-status/` and pack's staging dir `/mnt/backup/dkr/.pack-tmp/`
never match.

## Parts, passes and the Proton freeze (2027-01)

rclone issue [#10224](https://github.com/rclone/rclone/issues/10224) (open, not
fixed in 1.76.1): the Proton backend (Proton-API-Bridge 1.0.5) leaks upload
permits on every failed block upload, and after about three `502`s the whole
rclone process freezes with no traffic until `--max-duration` ends it. Each `502`
also restarts the file in flight from zero. Only a new rclone process gets its
permits back. From 2026-12-27 the DMZ archive reached 7.2 GB and no night finished
(`rclone exit=10` after 6 × 25-min passes). What the logs of 12-27 .. 01-01 show:

- The `502`s come about a minute apart while data flows (12-28 pass 3: 10:16:51,
  10:19:17, 10:19:27), so roughly one per GB uploaded, and the freeze follows the
  3rd one, 3 to 11 minutes into a pass. The rest of the 25-min pass was dead time,
  and the next pass started the 7 GB file again.
- With `502`s at a rate λ of about 1/GB and a freeze after 3, the expected data one
  process finishes before it freezes is `3·p/(1-p)` parts of size `s`, with
  `p = e^(-λs)`: about 1.7 GB for 1 GiB parts, 2.3 GB for 512 MiB, 2.6 GB for
  256 MiB, at most 3 GB. **512 MiB** gets most of that gain at about 18 objects a
  night (9 for kdk-dkr-01, about 4 for the DMZ once the new excludes landed, one each
  for the rest) instead of about 32 for 256 MiB. Every object costs Proton API
  calls, and the small-object count is what broke the raw-tree sync.
- The nightly set is about 7.5 GB after the new excludes (kdk-dkr-01 4.7 GB, DMZ
  about 2 GB instead of 7.2 GB, CAD 0.42 GB, kdk-dkr-02 0.34 GB, pg dumps about
  55 MB). At 2.3 GB per process that is about 4 processes on a bad night.
- **Passes of 10 min** (`OFFSITE_PASS_SECS=600`) with `--transfers 1`: a 512 MiB
  part takes about 25 s at 12-06's ~22 MB/s (the whole ~9 GB set in 400 s), about
  1 min at 12-04's ~8 MB/s (1160 s) and about 2 min at 4 MB/s, so one pass always
  finishes parts and a freeze costs at most 10 min. The
  `--retries 1` means a failed pass ends, and the next pass, a fresh process, is
  the retry.
- **The time budget stays 9000 s** (the old 6 × 25 min), shared by at most
  15 passes, and it is wall clock: each pass runs under `timeout` (cap + 300 s,
  then KILL 60 s later) because on 12-09 a frozen pass ran 2565 s despite its
  1500 s `--max-duration`, so a pass may only start with its cap clipped to
  `9000 − elapsed − 570 s` (300 + 60 for its own worst case, 180 + 30 for the
  landing listing after it). So the stage ends at most 9000 s after the first pass
  (plus the guard's seconds), even when the last pass freezes; until 2027-01-02
  the clip ignored the backstop and the worst case was 9000 + 360 s. The price:
  the last ~9.5 min of the budget are never used for a new pass. backup-photos (the
  same Proton session) starts no later than before, and the `BackupVerifyMissing`
  window (31 h) still holds. A bad night needs about 4 × 10 min instead of failing
  after 150 min.
- **Fast failures.** A pass that exits non-10 in under 2 min **and moved no bytes**
  (its last `--stats` line reads `0 B / ...`, or it printed none) counts; three in a
  row (60 s apart) stop the night (`stop=fast`), so a dead session or a usage error
  cannot turn into a login storm. A short pass that moved data (the last small
  parts and dumps of a set, then an error) resets the count: it made progress, and
  `OFFSITE_MAX_PASSES` and the budget still bound the night. A 512 MiB part takes
  about 25 s at 22 MB/s, so a short pass can move real data.
- **Landing record.** `/mnt/backup/dkr/.offsite-landed` says, per archive series,
  the newest complete set that is on Proton, for backup-verify's per-host age check.
  A clean night needs no Proton call (rclone checked every part); any other night
  with a working session makes **one** `rclone lsf proton-crypt:offsite` after the
  last pass (one process at a time, under `timeout` 180 s, inside the budget); a
  dead session, a fatal exit 7 or no run keeps the previous dates. Details:
  [docs/services/backups.md](../../docs/services/backups.md#offsite-landing).
- **No stall watchdog.** A frozen process has no open connection, so rclone's
  `--timeout` never fires. Detecting the freeze would mean parsing `--stats` and
  killing rclone on a guess, and killing it during a token refresh burns the
  single-use refresh token, which means a dead session and a hand reseed. The
  10-min cap bounds the loss instead. `--stats 2m` lines in the log show the
  throughput and any freeze, as data for tuning.
- **Old single-file archives** (`<host>-DATE.tar.zst`, before 2027-01-02) are
  left out of the upload by exact name while they are still in `offsite/`. The ones
  already on Proton stay until `pack` rotates them out locally (3 nights), and then
  the sync deletes them. The one that never landed
  (`kdk-dkr-dmz-01-2027-01-01.tar.zst`) is not retried: it is the 7 GB file that
  froze every pass. That night's DMZ state is on Proton only in the 2026-12-31 and
  2027-01-02 archives, and it is still on the NAS.

## Guard and delete limit (fail closed)

`rclone sync` deletes on the remote whatever the source no longer has. When
`/mnt/backup` is not mounted on kdk-dkr-04, Docker binds a bare local directory
as `/data`. The stage must then delete nothing offsite:

- **pack** packs and rotates nothing unless `/data` is NFS
  (`/proc/self/mountinfo`) and holds at least one host's `.last-backup`. Every run
  writes `/mnt/backup/dkr/.pack-status`
  (`date= ts= guard=ok|refused:<why> sets= parts= failed=`).
- **offsite** makes no rclone run at all when `/data` is not NFS (status `rc=90
  guard=refused:not-nfs:<type>`). Per source, it leaves `offsite/` out unless the
  pack status is under 6 h old, says `guard=ok` and has parts of its date. It
  leaves a `kdk-dkr-01`/`kdk-dkr-dmz-01` `pgdump/` out when the directory has no
  `*.sql.gz`, and leaves `pve-templates/` out when it is empty. rclone never deletes
  what its filters exclude, so the Proton copy of a source that was left out stays
  as it is. verify FAILs with `offsite: REFUSED <why>`.
- The bind is not switched to `create_host_path: false`. That would stop the
  container from starting, which fails the procedure stage, and then photos and
  verify never run and nothing pages until `BackupVerifyMissing` 32 h later. With
  the mount down, the status lands in the bare local directory, so verify (reading
  the NAS) sees a stale `.offsite-status` and FAILs on it.
- **`--max-delete`** = `(files dated tonight + 5) × (missed nights + 2)`, unless
  `OFFSITE_MAX_DELETE` is set. Files dated tonight (about 18 parts + 5 dumps) are what
  rotates out each night, and the 5 covers the monthly template pair and one-offs.
  Missed nights are the whole days since the last clean night, `rc=0` with
  `guard=ok` (deletes only run on a clean pass, and not for a refused source, so
  they pile up), capped at 4, or 3 when unknown (the first run).
  That gives about 56 on a normal night, out of about 140 objects on the remote, so
  a bad night's damage stays bounded even if the guard misses something. After
  3 failed nights the backlog is about 90 and the limit is 140. If the limit trips,
  rclone exits 7 after the uploads, having deleted up to the limit, and prints
  `--max-delete threshold reached` (status `max_delete_hit=1`). offsite does not
  retry, and verify FAILs with `offsite: delete limit hit`. rclone also exits 7 on
  other fatal errors (auth, config): `max_delete_hit=0`, verify FAILs with
  `rclone fatal error`. The rest is deleted on
  the next clean night, or at once by hand: see
  [docs/services/backups.md](../../docs/services/backups.md#offsite-delete-limit).

Tests: `tests/pack-test.sh` (alpine image), `tests/offsite-test.sh` (rclone
image, a local directory as `proton-crypt:`) and
`../backup-verify/tests/verify-test.sh` (what backup-verify makes of these status
files), run by `.github/workflows/backup-offsite.yml`.

The photo originals (Immich + Insta360) are **not** shipped here: they go file by
file in the separate `backup-photos` stack, the next stage of the procedure, which
uses the same `rclone.conf` under `proton-crypt:photos/`. This stack's `- **` filter
keeps that tree outside its sync, and rclone never deletes excluded files, so the two
never touch each other's objects. They must also never run at the same time (one
Proton session): keep `photos` a later stage, never a parallel execution. See
[docs/runbooks/photo-offsite.md](../../docs/runbooks/photo-offsite.md).

## Design decisions (don't undo these)

- **Writable, persisted `rclone.conf`.** `offsite.sh` runs rclone against
  `/config/rclone.conf` directly (mounted **rw** from
  `/opt/kdk-lab/backup/rclone`). The protondrive backend logs in once from
  `username` + `password` + `otp_secret_key` (it computes the TOTP itself) and
  caches the session (`client_uid`, `client_access_token`,
  `client_refresh_token`, `client_salted_key_pass`) back into the file. Those
  cached tokens must survive between passes and between nights. **Do not** copy
  the config to a throwaway path or log in fresh per pass: Proton rejects a
  repeated login that reuses an already-spent one-time 2FA with
  `422 ... Code=8002`.
- **Low concurrency** (`--transfers 1 --checkers 4`, since 2027-01 one part in
  flight, see above) so rclone's workers don't race on Proton's single-use
  refresh token (`Code=10013`).
- **No `--backup-dir`.** The sync root is the whole remote, so any backup-dir
  prefix overlaps the destination and rclone aborts with exit 7
  (`destination and parameter to --backup-dir mustn't overlap`). Generational
  history already lives on the NAS (`pack` keeps the newest 3 nights per host;
  each pg_dump keeps 15), so the offsite is a plain mirror.

## Reseed the Proton session by hand (only if it is fully dead)

If the cached session has expired (e.g. the stage hasn't run for weeks) rclone
will try to re-login automatically from the stored `otp_secret_key`; that is the
normal path and needs no action. If Proton still refuses (e.g. the account
password or 2FA secret changed), reconnect once on kdk-dkr-04 (the host that now
runs this stage) — this rewrites the `client_*` fields in place and prints no
secret values:

```bash
sudo docker run --rm -it \
  -v /opt/kdk-lab/backup/rclone:/config \
  rclone/rclone:1.75.2 --config /config/rclone.conf config reconnect proton:
```

If `username`/`password`/`otp_secret_key` themselves are stale, re-enter them
from the Proton account entry in 1Password (the crypt password is
`proton-mirror-crypt` in the `kdk-ops` vault; the `[proton-crypt]` remote stays
untouched) with `… config update proton: username <...> password <...>
otp_secret_key <...>`, then run the `reconnect` above. Never commit `rclone.conf`.
