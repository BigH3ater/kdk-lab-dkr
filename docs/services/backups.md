---
title: Backups
host: kdk-dkr-01, kdk-dkr-dmz-01, kdk-dkr-04
stack: backup-dkr-01, backup-dmz, backup-collect, backup-offsite, backup-photos
tier: infra
status: live
storage: yes
secrets: [proton-mirror-crypt, authelia-postgres, immich-postgres, jellystat, wger-postgres, authelia-app-secrets]
updated: 2027-01-01
tags: [homelab/stack, tier/infra, status/live]
---

# Backups

Nightly app-state backups run as one-shot stacks that a Komodo Procedure redeploys on a schedule; local NAS is armed, and encrypted offsite to Proton runs every night. The offsite stage now **packs one `tar.zst` per host** before uploading, so rclone ships a handful of large objects instead of thousands of small files the Proton API could not keep up with.

**Related:** [[kdk-dkr-01]] · [[kdk-dkr-dmz-01]] · [[komodo]]

## At a glance

| Field | Value |
|---|---|
| Purpose | pg dumps + `/opt/kdk-lab` rsync (+ a few Docker named volumes and the small appdata app state) to the NAS, then selected sets offsite. Coverage per host and what is left out on purpose: [What the nightly covers](../backups.md#what-the-nightly-covers) |
| Status | 🟢 Local NAS live (nightly 03:20) · 🟢 offsite packs per-host `tar.zst` (+ the CAD library `3d-prints-*.tar.zst`) then syncs `offsite/` + `pve-templates/` + `*/pgdump/` to Proton · 🟡 photo originals (Immich + Insta360) synced file by file to `proton-crypt:photos/` and to Backblaze B2 `b2photoscrypt:photos/` + the Immich DB dumps to `b2photoscrypt:immich-db/` (`backup-photos`, [[photo-offsite]]) |
| Hosts | [[kdk-dkr-01]] (`backup-dkr-01`, `backup-collect`, `backup-verify`), [[kdk-dkr-dmz-01]] (`backup-dmz`), [[kdk-dkr-04]] (`backup-offsite`, `backup-photos`) |
| Images | `postgres:19.0-alpine` (pg_dump client), `instrumentisto/rsync-ssh:alpine3.23-r3`, `busybox:1.38.0`, `alpine:3.25.1`, `rclone/rclone:1.76.1` (digest-pinned in the four `stacks/backup-*` compose files) |
| Deploy | Komodo Procedure `nightly-backups` redeploys both stacks (`deploy = false` otherwise) |
| Destinations | `/mnt/backup/dkr/<host>` (NFS tankz3) → Proton Drive (crypt) |
| Blast radius | No new restore points; existing backups intact |

## Verify

```bash
ssh kdkadmin@10.1.20.20 'ls -t /mnt/backup/dkr/kdk-dkr-01 | head'                    # recent state
ssh kdkadmin@10.1.20.20 'ls -t /mnt/backup/dkr/kdk-dkr-01/pgdump | head'             # jellystat + wger .sql.gz
ssh kdkadmin@10.1.20.20 'ls -t /mnt/backup/dkr/kdk-dkr-dmz-01/pgdump | head'         # dated .sql.gz
ssh kdkadmin@10.1.20.20 'sudo grep -H . /mnt/backup/dkr/.pgdump-status/*'            # result=ok per DB, today's UTC date
ssh kdkadmin@10.1.20.20 'sudo ls /mnt/backup/dkr/kdk-dkr-dmz-01/appdata /mnt/backup/dkr/kdk-dkr-01/_docker-volumes /mnt/backup/dkr/kdk-mon-01/_docker-volumes'
```
```bash
ssh kdkadmin@10.1.20.22 'sudo ls -la /mnt/backup/dkr/offsite/ | grep 3d-prints'   # CAD library archive, newest 3
```
In Komodo, Procedure `nightly-backups` shows a recent successful run.

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| No new dumps | Procedure didn't run / stack failed | Komodo Procedure history; `docker logs <backup-container>` |
| `pgdump <db> missing/empty` but the stage ran | the dump failed its checks and was not renamed (older dumps kept, nothing rotated) | `sudo cat /mnt/backup/dkr/.pgdump-status/<db>` (`reason=pg_dump_exit` / `gzip_exit` / `gzip_test` / `no_trailer`); the sidecar's `pgdump name=<db> result=fail` line and pg_dump's error above it in `docker logs backup-<x>-pgdump-<db>-1` |
| `<host>: stale backup` and the rest of the host looks fine | one part of that host's stage failed, so the marker was not touched (a named volume, an appdata item, the `/opt/kdk-lab` copy) | the stage log: `docker logs backup-dkr-01-rsync-1` / `backup-dmz-rsync-1` (`stage: ... FAILED`, `missing or empty`, `is not an NFS mount`), `backup-collect-collect-1` (`<host> ... FAILED`) |
| collect: `Host key verification failed` for one host | the host was rebuilt (new SSH host key) or something answers on its IP | compare the host's `/etc/ssh/ssh_host_ed25519_key.pub` with `ssh-keyscan` from dkr-01, then update `stacks/backup-collect/known_hosts` in a PR ([Host keys](../backups.md#host-keys-for-backup-collect)) |
| Offsite pass exits `rc=10` | the pass hit `--max-duration 25m` before the (now much smaller) delta synced | the next pass resumes; with per-host archives a clean night should reach `rc=0` in one or two passes. `rc=0` in `/mnt/backup/dkr/.offsite-status` means fully in sync |
| Offsite pack wrote nothing / `tar` failed | `apk add tar zstd` could not reach the Alpine CDN, or a host dir was absent | `docker logs` the `backup-offsite-pack-*` container; `sudo ls -la /mnt/backup/dkr/offsite/` shows today's `<host>-*.tar.zst` |
| `3d-prints archive missing/empty` | `/mnt/3d-prints` not mounted on kdk-dkr-04 (pack skips an empty source) | `ssh kdkadmin@10.1.20.22 findmnt /mnt/3d-prints`; [[cad-library]] step 2 |
| WARN `laptop cad-sync last ran Nd ago` | the laptop has been away/asleep, or its timer is off | on the laptop: `systemctl --user list-timers cad-sync.timer`, `journalctl --user -u cad-sync -n 20` ([[cad-library]]) |
| Offsite accumulates dead objects | crypt password changed without a purge | `rclone purge proton:kdk-lab-backup` before the first sync under a new password |
| WARN `photos/proton: first upload still seeding` | normal for the first nights after the photos stage went live (4 × 25-min passes a night) | [[photo-offsite]] § Proton seeding; FAIL after 14 days |
| FAIL `photos/proton: guard refused:...` | a photo source looked wrong (not NFS, no marker, empty, < 50 % of the last night): it was left out, its Proton copy is untouched | `ssh kdkadmin@10.1.20.22 'findmnt /mnt/immich /mnt/insta360-flat'`; [[photo-offsite]] § Overrides |
| FAIL `photos/proton: rclone exit=7` | more than 100 deletes in one run (`--max-delete`) | check it was deliberate in Immich, then [[photo-offsite]] § Overrides |
| `photos/b2: ...` (any of the above) | same rules, B2 copy | same fixes; B2 seeds separately (2 × 60-min passes) |
| FAIL `photos/b2: not configured` | no `/etc/kdk/backup-photos-b2/b2.env` on kdk-dkr-04, or a line empty (Proton unaffected) | [[photo-offsite]] § B2, steps B4 |
| FAIL/WARN `photos/b2: Immich DB dump ...` | the B2 copy of `immich-*.sql.gz` failed or found no dump | check tonight's `pgdump immich` line above; [[photo-offsite]] § B2 |
| rclone can't read cached tokens | image newer than the login version | pin back to the last `rclone/rclone` tag that read the tokens (see git history of the compose pin) |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | `/mnt/backup` (NFS tankz3) | nowhere to write |
| Needs | [[identity]] + [[immich]] + Tandoor Postgres | pg dumps |
| Needs | Proton Drive (offsite only) | offsite tier |
| Needs | `/mnt/3d-prints` on kdk-dkr-04 (ro NFS of `tankz3/3d-prints`) | CAD library archive; `backup-verify` fails the night |
| Needs | `/mnt/immich` (ro NFS of `tankz3/appdata/immich`) + `/mnt/insta360-flat` on kdk-dkr-04 | photo originals offsite: the guard leaves the source out, `backup-verify` fails the night ([[photo-offsite]]) |

## Observability

Grafana → **Backups → Nightly backups** (`stacks/monitoring/grafana/dashboards/Backups/nightly.json`, uid `backups-nightly`, default range 7 d, Loki datasource `loki-dkr01`). It replaced the stale Containers → Backups dashboard (uid `kdk-backups`, deleted). Komodo's Procedure history and the `backup-verify` Pushover stay the source of truth; the dashboard shows what the night produced.

| Row | Shows | Source |
|---|---|---|
| Tonight at a glance | backup-verify result, steps failed, bytes produced, upload passes + time, On Proton (last `offsite rclone exit=`), latest exit per step, steps per night | docker-event-watch `event name=<container> action=die code=N` (every host, last 26 h) + the offsite lines |
| Files produced tonight | name, host, kind, series, size, prev size, change, % of prev (red < 50), Proton status, B2 status (photo rows) | `backup-manifest` lines (last 23 h) |
| Sizes over time (30 d) | per-host archives, pg dumps per database (log scale) | `backup-manifest` |
| CAD library changes | added/changed/removed per night, the changed paths | `backup-change` / `backup-change-summary` |
| Upload passes | exit per pass per night (10 = 25-min cap), passes per night, upload time | `offsite pass N: rclone exit=N secs=S` |
| Photo originals | Photos on Proton / on B2 (last `photos rclone exit=` per remote), exit per pass per night per remote, files per source, upload time per remote, Immich DB on B2 (last + per night) | `backup-photos` (`photos.sh`): `photos pass N: remote=proton\|b2 rclone exit=N secs=S`, `photos rclone exit=N remote=... `, `photos db: remote=b2 rclone exit=N ...`, `backup-manifest kind=photos` |

The lines `pack.sh` writes after packing (stdout → Alloy on kdk-dkr-04 → Loki `{stack="backup-offsite", service="pack"}`), all logfmt:

```text
backup-manifest date=2026-11-16 kind=archive host=kdk-dkr-01 series=kdk-dkr-01 name=kdk-dkr-01-2026-11-16.tar.zst bytes=4902057153 prev_bytes=4882992101 pct=100.4
backup-manifest date=2026-11-16 kind=pgdump host=kdk-dkr-dmz-01 series=immich name=immich-2026-11-16.sql.gz bytes=18299692 prev_bytes=18299692 pct=100.0
backup-change date=2026-11-16 op=changed path="relay-bracket/relay bracket.sc"
backup-change-summary date=2026-11-16 added=1 changed=1 removed=0 truncated=false baseline=false files=157
```

- One `backup-manifest` per archive in `offsite/` and per `<host>/pgdump/` dump dated tonight (UTC date). `prev_bytes` = the same series' previous file (yesterday's archive, the previous dump of that DB), `none` for a first file; `pct` = bytes × 100 / prev_bytes, computed in pack because LogQL cannot compare two labels. `series` = the host for archives (`3d-prints` for the CAD library), the database for dumps.
- `backup-change`: the newest `3d-prints` archive's file list (path, size, mtime) against the previous archive's, at most 300 lines, paths always quoted (`\` and `"` escaped; GNU tar's own escapes for odd characters stay). The summary carries the real counts and `truncated=true` past 300. With no previous archive it writes one summary line with `baseline=true`.
- Reporting is best-effort (a subshell): it never fails or delays pack.
- `backup-photos` (`stacks/backup-photos/photos.sh`, Loki `{stack="backup-photos", service="photos"}`) writes one `backup-manifest ... kind=photos host=kdk-nas-01 series=immich|insta360-flat name=photos/<series> bytes=N prev_bytes=N|none pct=P|none files=N prev_files=N|none guard=ok|<why>` line per photo source: bytes = the whole source tree, prev = the last night the deletion guard accepted. They show in the Files table (Proton = the final `photos rclone exit=`, `left out (guard)` for a refused source) and feed `BackupFileShrank` like the pack lines. [[photo-offsite]]
- `offsite.sh` adds `secs=` to each `offsite pass N: rclone exit=N` line and `passes=N secs=S` to the final `offsite rclone exit=N` line (the `rclone exit=N` text is unchanged).
- Alert `BackupFileShrank` (`stacks/loki/rules/backups.yml`, warning → Pushover like every Loki warning): a manifest line with `pct < 50`, labels `host` + `name`, fires for 2 h after the run. Check the Files table, then the previous file on kdk-dkr-04 (`sudo ls -l /mnt/backup/dkr/offsite/` or `/mnt/backup/dkr/<host>/pgdump/`) before it rotates out (archives keep 3, dumps keep 15).
- `backup-verify` pushes one line per run straight to Loki (`stacks/backup-verify/verify.sh` `loki_status`, busybox wget to `10.1.20.21:3100`, not via Alloy): `{job="backup-verify", host="kdk-dkr-01"}` `backup-verify status=ok|warn|fail problems=N warnings=N`. The pushed line carries counts only. The problem text quotes marker and status-file contents, so it is left to Pushover and stdout (stdout reaches Loki as `{job="docker", stack="backup-verify"}`, see One-shot output below); the push does not depend on that shipping. A failed push is logged to stderr and never changes the exit code.
- Alert `BackupVerifyMissing` (`backups.yml`, warning): no ok/warn run for 31 h, held 1 h (32 h: a slow night with offsite and photos at their caps ends ~15:52Z). Neither that status line nor docker-event-watch's `action=die code=0 project=backup-verify` appeared, so the night never reached the verify stage (an earlier stage failed, the procedure is disabled, Komodo Core was down) or verify kept failing. Open Komodo → Procedures → `nightly-backups`, latest run, the stage that failed. [Scheduled job missing](../runbooks/pushover-alerts.md#scheduled-job-missing)

**Re-emit the report without a backup run** (`pack.sh --report-only [YYYY-MM-DD]`): reads the files already on disk, writes the same lines, and does not pack, rotate, copy the CAD marker or write anything under `/mnt/backup`. The date defaults to the newest archive date in `offsite/`. It then holds the container `REPORT_HOLD` seconds (90): Alloy's `discovery.docker` refreshes every 60 s and only sees running containers, so a container that exits sooner never reaches Loki. Run it from a repo checkout on kdk-dkr-04, **not** the Komodo clone, outside the nightly window (03:20 until the photos step ends):

```bash
ssh kdkadmin@10.1.20.22
git clone --depth 1 -b main https://github.com/BigH3ater/kdk-lab-dkr.git /tmp/kdk-report && cd /tmp/kdk-report/stacks/backup-offsite
sudo docker compose run --rm --no-deps --entrypoint /bin/sh pack /pack.sh --report-only    # ~95 s; prints the lines
cd / && rm -rf /tmp/kdk-report
```

`name: backup-offsite` in `compose.yaml` makes the run container (`backup-offsite-pack-run-<id>`) carry the same Loki labels as the nightly one (`stack="backup-offsite"`, `service="pack"`, `host="kdk-dkr-04"`): Alloy takes `stack` and `service` from the `com.docker.compose.project` / `.service` container labels (`stacks/observability-agent/alloy/config.alloy`). The dashboard's step panels ignore `*-run-*` containers.

**One-shot output in Loki (since 2026-12-29):** the dkr-01 and DMZ one-shots' own output (pgdump, rsync, collect, verify, gate) reaches Loki within a minute of each step's exit, under `{job="docker", stack="backup-<x>", service="<step>"}`: Alloy lists exited containers too ([Observability → Troubleshooting](observability.md#troubleshooting)). Before that they exited before Alloy's next 60 s discovery and only their exit codes arrived. The step panels still take each result from the docker-event-watch die events; the log lines are extra detail. The gates print nothing; since 2027-01 every pgdump prints one `pgdump name=<db> result=ok|fail reason=...` line and the rsync steps print one `stage: ...` line per part and a final `stage: OK, marker touched` or `stage: INCOMPLETE, ...`.

**Proton leftovers, decision pending.** Besides `offsite/`, `pve-templates/` and `*/pgdump/`, the Proton crypt root still holds the per-host folders of the old whole-tree sync, frozen since before 2026-10-31 (~10.4k files), and 47 `_archive/` days. rclone no longer touches them (outside the `--filter` set). The owner has not decided whether to remove them: **do not delete them, and do not script a delete.** They are visible read-only through the laptop mount ([CAD library → Validate offsite from the laptop](../runbooks/cad-library.md#validate-offsite-from-the-laptop)).

## Architecture

Three layers: (1) ZFS snapshots on the NAS itself — tankz3 covers appdata (hourly + daily), backup and bulk datasets, vmpool covers the kdk-dkr-dmz-01 and kdk-dkr-04 VM disks (daily, 2 weeks); there is **no** replication of any dataset or zvol, and the PBS datastore zvol has no snapshot task ([What protects VM disks and PBS](../backups.md#what-protects-vm-disks-and-the-pbs-datastore)); (2) VM-level — the nightly vzdump of every kdk-hyp-01 guest (VM 300, VM 320 kdk-log-01 with its Loki data, …) to PBS, whose datastore is on the NAS; (3) app-level — the backup stacks. `backup-dmz` runs `pg_dump` for Authelia, Immich and Tandoor (keeps 15; `pgdump.sh`: partial file, exit code, `gzip -t` and trailer checked before rename + rotation) then `stage.sh` rsyncs state and copies the small appdata app state (Seerr, Wizarr, Libreseerr, Satisfactory `Mods/`, the newest Silo nightly backup set) to `appdata/`; `backup-dkr-01` runs `pg_dump` for Jellystat and wger (same script, keeps 15 each, into `kdk-dkr-01/pgdump`; wger without PowerSync's derived `powersync` schema) then rsyncs `/opt/kdk-lab` (excluding scratch, the live Postgres cluster dirs `komodo/postgres`, `jellystat/postgres` and `wger/postgres`, the regenerable `wger/static`, and `komodo/keys` — Komodo Core's key pair and 2.4 `encryption.key`, kept apart from the Komodo DB dumps it protects; its off-host copies are the VM 300 vzdump (whole dir) and, from upgrade step 4, 1Password for `encryption.key`, see [[komodo-2.4-upgrade]]) and the named volumes `dashboard_mealplan-data` + `network-sre-learning_progress-data`; every staging rsync uses `--delete-excluded`, so excluded paths leave the mirror too; then the separate `backup-offsite` stage first **packs one `tar.zst` per host** (`pack.sh`: GNU tar + zstd, excluding caches/logs/clones/creds, newest 3 kept locally) into `/mnt/backup/dkr/offsite/`, then runs `rclone sync` of only `offsite/` + `pve-templates/` + each host's `pgdump/` to Proton (encrypted, in ≤25-min passes). Packing first turns thousands of small files into a few large objects, which the Proton API handles without the 502/422/empty-upload churn that stopped the old whole-tree sync from finishing. The same `pack` step also archives the owner's CAD library (laptop `~/cad`, synced every 15 min to `tankz3/3d-prints`, mounted read-only on kdk-dkr-04 at `/mnt/3d-prints`) as `offsite/3d-prints-YYYY-MM-DD.tar.zst` with its own small exclude list (`*.log`, `__pycache__`, `.~lock*`, `.~*.lock`), so it ships with the host archives ([[cad-library]]). `backup-verify` checks all five pg dumps are present + gzip-valid for the day, that tonight's `3d-prints` archive exists and passes `zstd -t`, and warns if the laptop's last sync (`.3d-prints-last-sync`, copied by `pack`) is older than 14 days.

**Photo originals** (Immich `library/` + `upload/` + `profile/` on `tankz3/appdata/immich`, and the Insta360 export `tankz3/insta360-flat`) are not packed: the `photos` stage (`backup-photos`, kdk-dkr-04, after `offsite`) syncs them file by file to `proton-crypt:photos/` behind a deletion guard, and `backup-verify` checks its status ([[photo-offsite]]).

DMZ data on `/mnt/appdata` instead of `/opt/kdk-lab`: since 2027-01 the small, irreplaceable part (Seerr, Wizarr, Libreseerr, Satisfactory `FactoryGame/Mods/`, the newest Silo nightly backup set, ~92 MB raw, ~68 MB packed) is copied by `backup-dmz` into `kdk-dkr-dmz-01/appdata/` and goes offsite in the DMZ archive. The rest (Jellyfin metadata, Audiobookshelf podcasts, Immich thumbs/encoded-video, Silo artwork, the game files) is covered by tankz3 snapshots only, on purpose: it is regenerable (re-scan, re-download from the feeds, steamcmd). Immich originals go offsite in the photos stage.

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/backup-dkr-01/compose.yaml`, `stage.sh` | Jellystat + wger pg dumps (`../backup-dmz/pgdump.sh`) + `stage.sh`: rsync of `/opt/kdk-lab` (`P` rules keep `pgdump/`, `.last-backup`, `_docker-volumes/`) and the two named volumes, one read-only bind each. `pgdump-wger` joins the external `wger_backend` network: if the wger stack is down, the whole dkr-01 stage fails |
| `stacks/backup-dmz/pgdump.sh` | the one pg dump script of all five sidecars: `.partial`, pg_dump exit code, `gzip -t`, trailer, then rename and keep 15 by the date in the name; status in `/mnt/backup/dkr/.pgdump-status/<db>`; always exits 0 |
| `stacks/backup-collect/collect.sh`, `known_hosts` | SSH pull of dkr-02/03, mon-01 (+ Grafana/Alertmanager volumes), dkr-04; never `backup/`; `StrictHostKeyChecking=yes` against the committed host keys |
| `stacks/backup-offsite/compose.yaml` | separate stage: `pack` service builds per-host `tar.zst`, then `offsite` service `rclone sync`s `offsite/` + `pve-templates/` + `*/pgdump/` to Proton (crypt), `--max-duration 25m` per pass, writes `.offsite-status` |
| `stacks/backup-offsite/pack.sh` | builds `/mnt/backup/dkr/offsite/<host>-YYYY-MM-DD.tar.zst` per host (excludes caches/logs/clones/creds/pgdump), plus `3d-prints-YYYY-MM-DD.tar.zst` from `/src/3d-prints` (ro bind of dkr-04 `/mnt/3d-prints`), keeps newest 3 of each |
| `stacks/backup-dmz/compose.yaml`, `stage.sh` | Authelia + Immich + Tandoor pg dumps + `stage.sh`: rsync of `/opt/kdk-lab` to `state/` (excludes live Postgres dirs, certs, clones, Jellyfin metadata/cache/transcodes, `audiobookshelf/podcasts`, Silo's live `silo/config/postgres` + `silo/config/redis`: Silo dumps its own DB nightly to the appdata NFS, [[silo]]), then the appdata app state (read-only `/mnt/appdata` bind, NFS-guarded) to `appdata/` |
| `stacks/backup-photos/compose.yaml`, `photos.sh` | separate stage after offsite: guard, then `rclone sync --size-only --max-delete 100` of the photo originals to `proton-crypt:photos/`, up to 4 × 25-min passes, writes `.photos-status-proton`; then B2 (DB dumps + photos, up to 2 × 60-min passes, `.photos-status-b2`) ([[photo-offsite]]) |
| `/etc/kdk/backup-photos-b2/b2.env` (kdk-dkr-04, root 600) | B2 key, bucket, crypt password + salt for `backup-photos` (from 1Password `kdk-ops/b2-photos-app-key` + `b2-photos-crypt`; never in `rclone.conf`) |
| `/opt/kdk-lab/backup/rclone/rclone.conf` | `proton` + `proton-crypt` remotes (shared by `backup-offsite` and `backup-photos`, which never run at once) |
| Procedure `nightly-backups` | schedule `0 20 3 * * *` (03:20 daily, `Cron` format) |

Restore: rsync/untar back from `/mnt/backup`; pg dumps as in [Restore a pg dump](../backups.md#restore-a-pg-dump) (the Immich dump needs its `SET transaction_timeout` line dropped).

**PBS job (checked 2027-01-01).** kdk-hyp-01 has one vzdump job to `kdk-pbs-01`:
all guests, mode `snapshot`, daily 00:00, prune keep-last 10 / keep-daily 2 /
keep-monthly 1, so VM 320 (kdk-log-01) is included: Loki's chunks and index are in
that disk image, a restore loses at most the day since the last dump. The VMs that
run on the NAS (kdk-dkr-dmz-01, kdk-dkr-04, kdk-dns-02, PBS itself) are not in any
vzdump job, and the PBS datastore is a zvol on the NAS: [What protects VM disks and PBS](../backups.md#what-protects-vm-disks-and-the-pbs-datastore).
Migration tars remain under `tankz3/backup/migrate` until parity is confirmed.

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `proton-mirror-crypt` (kdk-ops) | rclone crypt password | 🔴 purge-on-change | rotating it orphans every object — `rclone purge` the Proton target first |
| `authelia-postgres`, `immich-postgres` | pg_dump auth | 🟢 self-service | rotate with the DB, then redeploy |
| `jellystat` (postgres_password) | pg_dump auth for Jellystat | 🟢 self-service | rotate with the DB, then redeploy `jellystat` + `backup-dkr-01` |
| `wger-postgres` (password) | pg_dump auth for wger | 🟡 attended | rotate with the DB ([[wger]]), then redeploy `wger` + `backup-dkr-01` |
| `authelia-app-secrets` (`tandoor_postgres_password`) | pg_dump auth for Tandoor | 🟢 self-service | rotate with the DB, then redeploy `tandoor` + `backup-dmz` |

## Offsite status (2026-10-30)

Encrypted offsite to Proton runs **every night** as the `backup-offsite` stage of the `nightly-backups` Procedure — there is **no** profile gate. The stage now packs before it uploads: the `pack` service writes one `tar.zst` per host into `/mnt/backup/dkr/offsite/`, then `offsite.sh` runs `rclone sync` of only `offsite/` + `pve-templates/` + `*/pgdump/` in passes capped at `--max-duration 25m` each (Proton kills long-lived token refreshes, so each pass logs in fresh and runs short), then writes `/mnt/backup/dkr/.offsite-status` with rclone's exit code and always exits 0 so the verify stage still runs.

**Why the change:** the old whole-tree `rclone sync` never finished a night — thousands of churny small files against Proton's flaky API alternated `rc=10` (hit `--max-duration`) and `rc=2` (API errors: `502` block uploads, `422 already exists`, `400 empty`, "no response" on listings, plus `Can't follow symlink` on proton-bridge sockets). Packing cuts the Proton object count by ~3 orders of magnitude, so a clean night should reach `rc=0` in one or two passes. `rc=0` in `.offsite-status` is the signal it is fully in sync.

```bash
ssh kdkadmin@10.1.20.20 'sudo ls -la /mnt/backup/dkr/offsite/'   # today's per-host <host>-YYYY-MM-DD.tar.zst
ssh kdkadmin@10.1.20.20 'cat /mnt/backup/dkr/.offsite-status'    # rc=0 = fully synced; rc=10 = pass hit --max-duration, resumes next night
```
