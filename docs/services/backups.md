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

Nightly app-state backups run as one-shot stacks that a Komodo Procedure redeploys on a schedule; local NAS is armed, and encrypted offsite to Proton runs every night. The offsite stage now **packs one `tar.zst` per host, split into 512 MiB parts** (since 2027-01-02) before uploading, so rclone ships a few dozen objects instead of thousands of small files the Proton API could not keep up with, and a frozen upload costs one part instead of a 7 GB file.

**Related:** [[kdk-dkr-01]] · [[kdk-dkr-dmz-01]] · [[komodo]]

## At a glance

| Field | Value |
|---|---|
| Purpose | pg dumps + `/opt/kdk-lab` rsync (+ a few Docker named volumes and the small appdata app state) to the NAS, then selected sets offsite. Coverage per host and what is left out on purpose: [What the nightly covers](../backups.md#what-the-nightly-covers) |
| Status | 🟢 Local NAS live (nightly 03:20) · 🟢 offsite packs per-host `tar.zst` in 512 MiB parts (+ the CAD library `3d-prints-*.tar.zst.part-*`) then syncs `offsite/` + `pve-templates/` + the `kdk-dkr-01`/`kdk-dkr-dmz-01` `pgdump/` to Proton · 🟡 photo originals (Immich + Insta360) synced file by file to `proton-crypt:photos/` and to Backblaze B2 `b2photoscrypt:photos/` + the Immich DB dumps to `b2photoscrypt:immich-db/` (`backup-photos`, [[photo-offsite]]) |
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
| `<host>: stale backup` and the rest of the host looks fine | one part of that host's stage failed, so the marker was not touched (a named volume, an appdata item, the `/opt/kdk-lab` copy) | the stage log: `docker logs backup-dkr-01-rsync-1` / `backup-dmz-rsync-1` (`stage: ... FAILED`, `missing or empty`, `is not an NFS mount`, `REFUSED`), `backup-collect-collect-1` (`<host> ... FAILED`, `missing or empty`, `REFUSED`). `REFUSED` = the host's `/opt/kdk-lab` looked empty: check the disk/mount before anything else; the mirror was left alone |
| collect: `Host key verification failed` for one host | the host was rebuilt (new SSH host key) or something answers on its IP | compare the host's `/etc/ssh/ssh_host_ed25519_key.pub` with `ssh-keyscan` from dkr-01, then update `stacks/backup-collect/known_hosts` in a PR ([Host keys](../backups.md#host-keys-for-backup-collect)) |
| Offsite pass exits `rc=10` | the pass hit its 10-min cap, usually the Proton freeze after a few `502`s (rclone #10224) | the next pass (a fresh process) resumes with the next part. When the 9000 s budget runs out: WARN `offsite: not fully in sync tonight (rclone exit=10 ...)` while the last clean night is < 3 days old, FAIL after that. `rc=0` in `/mnt/backup/dkr/.offsite-status` means fully in sync |
| WARN `offsite: tonight's set not on Proton yet: <host> (newest D)` / FAIL `... no new archive set on Proton for 3+ nights` | that host's newest complete set on Proton (`.offsite-landed`) is 1-2 / 3+ nights old | [§ Offsite landing](#offsite-landing) |
| FAIL `offsite: 3 fast rclone failures in a row that moved nothing` | every pass failed in < 2 min without moving a byte: a dead Proton session or a broken command | `sudo docker logs backup-offsite-offsite-1 2>&1 \| grep ERROR` on kdk-dkr-04; reseed: [stacks/backup-offsite/README.md](../../stacks/backup-offsite/README.md#reseed-the-proton-session-by-hand-only-if-it-is-fully-dead) |
| FAIL `offsite: rclone fatal error (exit 7, not the delete limit ...)` | rclone exit 7 without `--max-delete threshold reached` in its output (auth, config) | the same log's `ERROR` lines |
| Offsite pass exits `rc=143` | the `timeout` backstop ended a pass that ignored `--max-duration` | retried like exit 10 |
| FAIL `offsite: REFUSED not-nfs:...` / `offsite:pack-...` / `<host>-pgdump:empty` / `pve-templates:empty` | the guard left that source out (or, for `not-nfs`, made no rclone run): its Proton copy is untouched | [§ Offsite guard](#offsite-guard) |
| FAIL `offsite: delete limit hit` | more deletes pending than `--max-delete` (after several failed nights, or a source that lost its files) | [§ Offsite delete limit](#offsite-delete-limit) |
| FAIL `offsite: status stale` | the stage did not finish, or `/mnt/backup` was not mounted on kdk-dkr-04 (the status then went into the bare local directory) | `ssh kdkadmin@10.1.20.22 findmnt /mnt/backup`; `docker logs backup-offsite-offsite-1` |
| FAIL `pack: FAILED <name>[:missing],...` / `pack: REFUSED <why>` / `pack: status from D` / `pack: no status file` | `tar`/`split`/`mv` failed for that archive (`apk add tar zstd` could not reach the Alpine CDN, say), its source dir was missing or empty (`:missing`), the pack guard refused, or pack did not run today | `docker logs` the `backup-offsite-pack-*` container (the `pack:` lines); `sudo cat /mnt/backup/dkr/.pack-status`; `sudo ls -la /mnt/backup/dkr/offsite/` shows today's `<host>-DATE.tar.zst.part-*` |
| FAIL `pack: FAILED 3d-prints:missing` | `/mnt/3d-prints` not mounted on kdk-dkr-04 (pack skips an empty source) | `ssh kdkadmin@10.1.20.22 findmnt /mnt/3d-prints`; [[cad-library]] step 2 |
| FAIL `archive <series>-D incomplete / corrupt / missing` | a part of tonight's set is gone, the joined parts fail `zstd -t`, or the set is missing though pack reported none failed | `sudo ls -l /mnt/backup/dkr/offsite/<series>-D.*`; the previous night's set is the restore point |
| FAIL `pgdump <db> incomplete` / `tonight's dump failed (reason=...)` | the dump has no `-- PostgreSQL database dump complete` line at its end (pg_dump cut short), or `pgdump.sh` refused it (`/mnt/backup/dkr/.pgdump-status/<db>`) | the `pgdump-<db>` container log of that host's stage |
| FAIL `mirror: missing or empty: ...` | an appdata or Docker-volume copy is missing or empty: the copy did not run, or its source moved | the script named in the line (`stacks/backup-dmz/stage.sh`, `stacks/backup-dkr-01/stage.sh`, `stacks/backup-collect/collect.sh`) and its log |
| FAIL `mirror: Proton config copy in the NAS mirror: ...` | an `rclone.conf` or a `<host>/backup/` dir in `/mnt/backup/dkr` | delete it by hand; the stage that copied it must exclude `/opt/kdk-lab/backup` |
| WARN `silo-backup: ... finished Nh ago` / `grafana.db ... last changed Nh ago` | Silo's own nightly backup did not complete for 2 nights ([[silo]]), or collect copies a Grafana volume nobody writes | Silo → Backups; `docker ps` on kdk-mon-01 |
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
| Upload passes | exit per pass per night (10 = the pass cap: 25 min until 2027-01-01, 10 min since), passes per night, upload time | `offsite pass N: rclone exit=N secs=S` |
| Photo originals | Photos on Proton / on B2 (last `photos rclone exit=` per remote), exit per pass per night per remote, files per source, upload time per remote, Immich DB on B2 (last + per night) | `backup-photos` (`photos.sh`): `photos pass N: remote=proton\|b2 rclone exit=N secs=S`, `photos rclone exit=N remote=... `, `photos db: remote=b2 rclone exit=N ...`, `backup-manifest kind=photos` |

The lines `pack.sh` writes after packing (stdout → Alloy on kdk-dkr-04 → Loki `{stack="backup-offsite", service="pack"}`), all logfmt:

```text
backup-manifest date=2027-01-03 kind=archive host=kdk-dkr-01 series=kdk-dkr-01 name=kdk-dkr-01-2027-01-03.tar.zst bytes=4902057153 prev_bytes=4882992101 pct=100.4 parts=10
backup-manifest date=2026-11-16 kind=pgdump host=kdk-dkr-dmz-01 series=immich name=immich-2026-11-16.sql.gz bytes=18299692 prev_bytes=18299692 pct=100.0
backup-change date=2026-11-16 op=changed path="relay-bracket/relay bracket.sc"
backup-change-summary date=2026-11-16 added=1 changed=1 removed=0 truncated=false baseline=false files=157
```

- One `backup-manifest` per archive in `offsite/` and per `<host>/pgdump/` dump dated tonight (UTC date). For an archive, `name` is the logical `<series>-DATE.tar.zst`, `bytes` the sum of its parts and `parts` their count. `prev_bytes` = the same series' previous file (yesterday's part set, the previous dump of that DB), `none` for a first file. An old single-file archive is not compared, so on 2027-01-02 (the first part night, when the DMZ archive drops from 7.2 GB by the new excludes) every archive line has `prev_bytes=none` and `BackupFileShrank` stays quiet; `pct` = bytes × 100 / prev_bytes, computed in pack because LogQL cannot compare two labels. `series` = the host for archives (`3d-prints` for the CAD library), the database for dumps.
- `backup-change`: the newest `3d-prints` archive's file list (path, size, mtime) against the previous archive's, at most 300 lines, paths always quoted (`\` and `"` escaped; GNU tar's own escapes for odd characters stay). The summary carries the real counts and `truncated=true` past 300. With no previous archive it writes one summary line with `baseline=true`.
- Reporting is best-effort (a subshell): it never fails or delays pack.
- `backup-photos` (`stacks/backup-photos/photos.sh`, Loki `{stack="backup-photos", service="photos"}`) writes one `backup-manifest ... kind=photos host=kdk-nas-01 series=immich|insta360-flat name=photos/<series> bytes=N prev_bytes=N|none pct=P|none files=N prev_files=N|none guard=ok|<why>` line per photo source: bytes = the whole source tree, prev = the last night the deletion guard accepted. They show in the Files table (Proton = the final `photos rclone exit=`, `left out (guard)` for a refused source) and feed `BackupFileShrank` like the pack lines. [[photo-offsite]]
- `offsite.sh` adds `secs=S moved=0|1` to each `offsite pass N: rclone exit=N` line (`moved=1`: the pass's last stats line showed bytes transferred) and `passes=N secs=S guard=... max_delete=N stop=done|fatal|fast|budget|passes|none landed=sync|list|carry|list-failed` to the final `offsite rclone exit=N` line (the `rclone exit=N` text is unchanged). rclone's own `--stats 2m` one-liners (bytes, speed) come in between, so a frozen pass shows as a flat line.
- Alert `BackupFileShrank` (`stacks/loki/rules/backups.yml`, warning → Pushover like every Loki warning): a manifest line with `pct < 50`, labels `host` + `name`, fires for 2 h after the run. Check the Files table, then the previous file on kdk-dkr-04 (`sudo ls -l /mnt/backup/dkr/offsite/` or `/mnt/backup/dkr/<host>/pgdump/`) before it rotates out (archives keep 3, dumps keep 15).
- `backup-verify` pushes one line per run straight to Loki (`stacks/backup-verify/verify.sh` `loki_status`, busybox wget to `10.1.20.21:3100`, not via Alloy): `{job="backup-verify", host="kdk-dkr-01"}` `backup-verify status=ok|warn|fail problems=N warnings=N pushover=ok|failed`, sent after the Pushover attempt (3 tries: network errors, HTTP 429 and 5xx are retried, another 4xx is not; `curl -s` alone exits 0 on an HTTP error, so the HTTP code decides). The pushed line carries counts only. The problem text quotes marker and status-file contents, so it is left to Pushover and stdout (stdout reaches Loki as `{job="docker", stack="backup-verify"}`, see One-shot output below); the push does not depend on that shipping. A failed push is logged to stderr and never changes the exit code.
- Alert `BackupVerifyMissing` (`backups.yml`, warning): no ok/warn run for 31 h, held 1 h (32 h: a slow night with offsite and photos at their caps ends ~15:52Z). Neither that status line nor docker-event-watch's `action=die code=0 project=backup-verify` appeared, so the night never reached the verify stage (an earlier stage failed, the procedure is disabled, Komodo Core was down) or verify kept failing. Open Komodo → Procedures → `nightly-backups`, latest run, the stage that failed. [Scheduled job missing](../runbooks/pushover-alerts.md#scheduled-job-missing)
- Alert `BackupVerifyPageLost` (`backups.yml`, **critical**): a `status=fail` line with `pushover=failed`, for 2 h after the run. Critical goes to Alertmanager's `critical-ops` receiver, so it is also **e-mailed** (Proton bridge on kdk-dkr-01), the path that does not need Pushover; its Pushover leg arrives once Pushover is back. The reasons are only in the verify log: `ssh kdkadmin@10.1.20.20 'sudo docker logs backup-verify-verify-1 2>&1 | tail -40'`. With the WAN down nothing leaves the lab: the admin page's Backups tile (verify exit 1) shows it, and `BackupVerifyMissing` follows after 32 h. A failed send on an ok or warn night is only logged (and shows in the Loki line).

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

Three layers: (1) ZFS snapshots on the NAS itself — tankz3 covers appdata (hourly + daily), backup and bulk datasets, vmpool covers the kdk-dkr-dmz-01 and kdk-dkr-04 VM disks (daily, 2 weeks); there is **no** replication of any dataset or zvol, and the PBS datastore zvol has no snapshot task ([What protects VM disks and PBS](../backups.md#what-protects-vm-disks-and-the-pbs-datastore)); (2) VM-level — the nightly vzdump of every kdk-hyp-01 guest (VM 300, VM 320 kdk-log-01 with its Loki data, …) to PBS, whose datastore is on the NAS; (3) app-level — the backup stacks. `backup-dmz` runs `pg_dump` for Authelia, Immich and Tandoor (keeps 15; `pgdump.sh`: partial file, exit code, `gzip -t` and trailer checked before rename + rotation) then `stage.sh` rsyncs state and copies the small appdata app state (Seerr, Wizarr, Libreseerr, Satisfactory `Mods/`, the newest Silo nightly backup set) to `appdata/`; `backup-dkr-01` runs `pg_dump` for Jellystat and wger (same script, keeps 15 each, into `kdk-dkr-01/pgdump`; wger without PowerSync's derived `powersync` schema) then rsyncs `/opt/kdk-lab` (excluding scratch, the live Postgres cluster dirs `komodo/postgres`, `jellystat/postgres` and `wger/postgres`, the regenerable `wger/static`, and `komodo/keys` — Komodo Core's key pair and 2.4 `encryption.key`, kept apart from the Komodo DB dumps it protects; its off-host copies are the VM 300 vzdump (whole dir) and, from upgrade step 4, 1Password for `encryption.key`, see [[komodo-2.4-upgrade]]) and the named volumes `dashboard_mealplan-data` + `network-sre-learning_progress-data`; every staging rsync uses `--delete-excluded`, so excluded paths leave the mirror too; then the separate `backup-offsite` stage first **packs one `tar.zst` per host** (`pack.sh`: GNU tar + zstd, excluding caches/logs/clones/creds, newest 3 kept locally) into `/mnt/backup/dkr/offsite/`, then runs `rclone sync` of only `offsite/` + `pve-templates/` + each host's `pgdump/` to Proton (encrypted, in ≤25-min passes). Packing first turns thousands of small files into a few large objects, which the Proton API handles without the 502/422/empty-upload churn that stopped the old whole-tree sync from finishing. The same `pack` step also archives the owner's CAD library (laptop `~/cad`, synced every 15 min to `tankz3/3d-prints`, mounted read-only on kdk-dkr-04 at `/mnt/3d-prints`) as `offsite/3d-prints-YYYY-MM-DD.tar.zst` with its own small exclude list (`*.log`, `__pycache__`, `.~lock*`, `.~*.lock`), so it ships with the host archives ([[cad-library]]). `backup-verify` checks all five pg dumps for the day (gzip-valid, pg_dump's trailer), the appdata and volume copies in the mirror, that tonight's archive of every host and of `3d-prints` has all its parts and passes `zstd -t`, what really landed on Proton per host ([§ Offsite landing](#offsite-landing)), and warns if the laptop's last sync (`.3d-prints-last-sync`, copied by `pack`) is older than 14 days.

**Photo originals** (Immich `library/` + `upload/` + `profile/` on `tankz3/appdata/immich`, and the Insta360 export `tankz3/insta360-flat`) are not packed: the `photos` stage (`backup-photos`, kdk-dkr-04, after `offsite`) syncs them file by file to `proton-crypt:photos/` behind a deletion guard, and `backup-verify` checks its status ([[photo-offsite]]).

DMZ data on `/mnt/appdata` instead of `/opt/kdk-lab`: since 2027-01 the small, irreplaceable part (Seerr, Wizarr, Libreseerr, Satisfactory `FactoryGame/Mods/`, the newest Silo nightly backup set, ~92 MB raw, ~68 MB packed) is copied by `backup-dmz` into `kdk-dkr-dmz-01/appdata/` and goes offsite in the DMZ archive. The rest (Jellyfin metadata, Audiobookshelf podcasts, Immich thumbs/encoded-video, Silo artwork, the game files) is covered by tankz3 snapshots only, on purpose: it is regenerable (re-scan, re-download from the feeds, steamcmd). Immich originals go offsite in the photos stage.

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/backup-dkr-01/compose.yaml`, `stage.sh` | Jellystat + wger pg dumps (`../backup-dmz/pgdump.sh`) + `stage.sh`: rsync of `/opt/kdk-lab` (`P` rules keep `pgdump/`, `.last-backup`, `_docker-volumes/`) and the two named volumes, one read-only bind each. `pgdump-wger` joins the external `wger_backend` network: if the wger stack is down, the whole dkr-01 stage fails |
| `stacks/backup-dmz/pgdump.sh` | the one pg dump script of all five sidecars: `.partial`, pg_dump exit code, `gzip -t`, trailer, then rename and keep 15 by the date in the name; status in `/mnt/backup/dkr/.pgdump-status/<db>`; always exits 0 |
| `stacks/backup-collect/collect.sh`, `known_hosts` | SSH pull of dkr-02/03, mon-01 (+ Grafana/Alertmanager volumes), dkr-04; never `backup/`; `StrictHostKeyChecking=yes` against the committed host keys |
| `stacks/backup-offsite/compose.yaml` | separate stage: `pack` service builds per-host archives in parts, then `offsite` service `rclone sync`s `offsite/` + `pve-templates/` + the two hosts' `pgdump/` to Proton (crypt), 10-min passes within 9000 s wall clock, writes `.offsite-status` + `.offsite-landed` |
| `stacks/backup-offsite/pack.sh` | builds `/mnt/backup/dkr/offsite/<host>-YYYY-MM-DD.tar.zst.part-NNN-of-MMM` per host (512 MiB parts; excludes caches/logs/clones/creds/pgdump/ML models/game backup copies/Silo rollback copy), plus `3d-prints-YYYY-MM-DD.tar.zst.part-*` from `/src/3d-prints` (ro bind of dkr-04 `/mnt/3d-prints`), keeps the newest 3 nights of each, writes `.pack-status` |
| `stacks/backup-offsite/offsite.sh` | guard, filters, `--max-delete`, the pass loop, `.offsite-status` (`rc= ts= date= passes= guard= last_ok= max_delete= stop= max_delete_hit= landed=`), `.offsite-landed` (per series: the newest complete set on Proton); knobs `OFFSITE_PASS_SECS` (600), `OFFSITE_BUDGET_SECS` (9000, wall clock), `OFFSITE_MAX_PASSES` (15), `OFFSITE_MAX_DELETE` (computed), `OFFSITE_LIST_SECS` (180) |
| `stacks/backup-dmz/compose.yaml`, `stage.sh` | Authelia + Immich + Tandoor pg dumps + `stage.sh`: rsync of `/opt/kdk-lab` to `state/` (excludes live Postgres dirs, certs, clones, Jellyfin metadata/cache/transcodes, `audiobookshelf/podcasts`, Silo's live `silo/config/postgres` + `silo/config/redis`: Silo dumps its own DB nightly to the appdata NFS, [[silo]]), then the appdata app state (read-only `/mnt/appdata` bind, NFS-guarded) to `appdata/` |
| `stacks/backup-photos/compose.yaml`, `photos.sh` | separate stage after offsite: guard, then `rclone sync --size-only --max-delete 100` of the photo originals to `proton-crypt:photos/`, up to 4 × 25-min passes, writes `.photos-status-proton`; then B2 (DB dumps + photos, up to 2 × 60-min passes, `.photos-status-b2`) ([[photo-offsite]]) |
| `/etc/kdk/backup-photos-b2/b2.env` (kdk-dkr-04, root 600) | B2 key, bucket, crypt password + salt for `backup-photos` (from 1Password `kdk-ops/b2-photos-app-key` + `b2-photos-crypt`; never in `rclone.conf`) |
| `/opt/kdk-lab/backup/rclone/rclone.conf` | `proton` + `proton-crypt` remotes (shared by `backup-offsite` and `backup-photos`, which never run at once) |
| Procedure `nightly-backups` | schedule `0 20 3 * * *` (03:20 daily, `Cron` format) |

Restore: rsync/untar back from `/mnt/backup`; the archives: [§ Restore](#restore); pg dumps as in [Restore a pg dump](../backups.md#restore-a-pg-dump) (the Immich dump needs its `SET transaction_timeout` line dropped).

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

## Offsite status (2027-01-02)

Encrypted offsite to Proton runs **every night** as the `backup-offsite` stage of the `nightly-backups` Procedure; there is **no** profile gate. The `pack` service writes each host's archive as 512 MiB parts into `/mnt/backup/dkr/offsite/`, then `offsite.sh` runs `rclone sync` of only the parts + `pve-templates/` + the `kdk-dkr-01` and `kdk-dkr-dmz-01` `pgdump/` in passes of at most 10 min (up to 15, one part in flight), all within 9000 s of wall clock including a frozen last pass and the landing listing, then writes `/mnt/backup/dkr/.offsite-landed` and `/mnt/backup/dkr/.offsite-status` and always exits 0 so the verify stage still runs.

**History.** Until 2026-10-30 the whole tree went up file by file and no pass finished (Proton's API chokes on small-file volume). Packing fixed that. From 2026-12-27 the nights failed again (`rclone exit=10` after 6 × 25-min passes): rclone issue #10224 freezes a process after about three block-upload `502`s, every `502` restarted the 7 GB DMZ file from zero, and that archive had grown from 2.2 to 7.2 GB (Satisfactory's own backup copies, Immich's ML models, a Silo rollback copy). The parts, the short passes and the excludes are the 2027-01 fix; the numbers are in [stacks/backup-offsite/README.md](../../stacks/backup-offsite/README.md#parts-passes-and-the-proton-freeze-2027-01).

```bash
ssh kdkadmin@10.1.20.22 'sudo ls -la /mnt/backup/dkr/offsite/'   # <host>-YYYY-MM-DD.tar.zst.part-NNN-of-MMM, 3 nights
ssh kdkadmin@10.1.20.22 'sudo cat /mnt/backup/dkr/.pack-status'  # date=<today> ... guard=ok sets=7 ... failed=none
ssh kdkadmin@10.1.20.22 'sudo cat /mnt/backup/dkr/.offsite-status'  # rc=0 ... guard=ok last_ok=<epoch> max_delete=N stop=done max_delete_hit=0 landed=sync
ssh kdkadmin@10.1.20.22 'sudo cat /mnt/backup/dkr/.offsite-landed'  # <series> <newest set on Proton> <first seen>, one line each
```

### Offsite guard

`rclone sync` deletes on Proton whatever `/data` no longer has, so a dead `/mnt/backup` mount on kdk-dkr-04 (Docker then binds a bare local directory) must never reach it. Both scripts check `/proc/self/mountinfo` first:

| Refusal (`guard=refused:...`) | What happened | Fix |
|---|---|---|
| `not-nfs:<type>` (pack and offsite) | `/mnt/backup` not mounted on kdk-dkr-04; nothing packed, no rclone run. The status went into the bare local dir, so verify shows **status stale** | `ssh kdkadmin@10.1.20.22 'findmnt /mnt/backup; systemctl status mnt-backup.mount'`; once mounted, the next night runs normally |
| `empty-tree` (pack) | NFS, but no host has a `.last-backup` (wrong dataset, a wiped tree) | check `/mnt/backup/dkr/` and tonight's staging stages |
| `offsite:no-pack-status`, `offsite:pack-stale`, `offsite:pack-refused.<why>`, `offsite:pack-empty` | pack did not finish tonight, refused, or produced no part: `offsite/` left out, the Proton archives kept, dumps + template still synced | `docker logs backup-offsite-pack-1`, `.pack-status` |
| `<host>-pgdump:empty` | `kdk-dkr-01` or `kdk-dkr-dmz-01` `pgdump/` has no `*.sql.gz`: left out, its Proton dumps kept | the host's pgdump stage |
| `pve-templates:empty` | no file in `pve-templates/`: left out | the template job on kdk-hyp-01 |

A source left out keeps its Proton copy because rclone never deletes what its filters exclude (no `--delete-excluded`).

### Offsite landing

`backup-verify` checks per host what really is on Proton, not only the last exit code. `offsite.sh` keeps `/mnt/backup/dkr/.offsite-landed`, one line per archive series: `<series> <newest complete set on Proton: DATE|none> <first seen: DATE>`. A set counts only with all `MMM` parts (an old single file counts as one). The date comes from:

| `landed=` | When | Proton cost |
|---|---|---|
| `sync` | the night ended `rc=0` with `offsite/` accepted: rclone checked every local part, so tonight's sets are there | none |
| `list` | any other end while the session worked (a pass that was not a fast failure; exit 7 only for the delete limit): **one** `rclone lsf proton-crypt:offsite` after the last pass, under `timeout` 180 s, sizes compared with the local parts | one listing process, after the last pass, inside the 9000 s budget |
| `carry` / `list-failed` | no rclone run, 3 fast failures, another fatal exit 7, or the listing failed | none: the previous dates are kept |

verify: nights behind = today − that date (for `none`: since first seen, + 1). 0 = ok, 1-2 = WARN `tonight's set not on Proton yet`, 3+ = FAIL `no new archive set on Proton for 3+ nights`. The dumps are not listed: a clean night (`last_ok`) covers them, and an unfinished night FAILs once the last clean one is 3 days old.

### Offsite delete limit

`--max-delete` = `(files dated tonight + 5) × (missed nights + 2)` (about 56 on a normal night; missed nights = whole days since the last clean night, `rc=0` with `guard=ok`, capped at 4, 3 on the first run). A night with a refused source does not count as clean: its deletes did not run. Deletes only run after a clean pass, so after failed nights they pile up: 3 failed nights leave about 90 pending, under the 140 the formula then allows. When it trips, rclone exits 7 **after** the uploads, having deleted up to the limit, and prints `--max-delete threshold reached` (`max_delete_hit=1` in the status); offsite does not retry and verify FAILs with `offsite: delete limit hit`. An exit 7 without that line is another fatal error (auth, config) and FAILs as `rclone fatal error`. What to do:

1. Check it is a backlog, not a wipe: `ssh kdkadmin@10.1.20.22 'sudo ls /mnt/backup/dkr/offsite/ | wc -l; sudo ls /mnt/backup/dkr/*/pgdump | wc -l'` (about 54 parts and 80 dumps when healthy) and `sudo cat /mnt/backup/dkr/.offsite-status`.
2. A backlog clears itself: each clean night deletes up to the limit. To clear it now, set `OFFSITE_MAX_DELETE=300` in the `backup-offsite` stack's Komodo environment, Deploy the stack by hand outside the nightly window (it repacks tonight's date and re-uploads it, up to 150 min), then remove the variable again. Empty = the computed limit.

## Restore

The archives are on the NAS (`/mnt/backup/dkr/offsite/`, 3 nights) and on Proton (`proton-crypt:offsite/`, the same 3 nights). An archive is its parts concatenated in name order. `part-NNN-of-MMM` says how many there must be: check that all MMM are present before unpacking. Unpack on the laptop (it has `zstd`). A night before 2027-01-02 is a single `<host>-DATE.tar.zst` file: use the same commands with that file instead of the `part-*` glob.

```bash
H=kdk-dkr-dmz-01; D=2027-01-02
ssh kdkadmin@10.1.20.22 "sudo sh -c 'ls -l /mnt/backup/dkr/offsite/$H-$D.tar.zst.part-*'"     # part-001-of-00M .. part-00M-of-00M
mkdir -p ~/restore
ssh kdkadmin@10.1.20.22 "sudo sh -c 'cat /mnt/backup/dkr/offsite/$H-$D.tar.zst.part-*'" | zstd -dc | tar -xf - -C ~/restore
# one path only (archive paths start with the host name):
ssh kdkadmin@10.1.20.22 "sudo sh -c 'cat /mnt/backup/dkr/offsite/$H-$D.tar.zst.part-*'" | zstd -dc | tar -xf - -C ~/restore $H/state/tandoor
```

From Proton (NAS lost), on kdk-dkr-04, **outside the nightly window** (03:20 until the `photos` stage is done): `rclone.conf` holds the one live Proton session, and two rclone runs at once race its single-use refresh token.

```bash
H=kdk-dkr-dmz-01; D=2027-01-02      # on kdk-dkr-04 (ssh kdkadmin@10.1.20.22)
sudo mkdir -p /var/tmp/restore      # root disk, 104 GB free (2027-01-02); /tmp is a 15.7 GB tmpfs (RAM)
df -h /var/tmp                       # room for the set? the DMZ one is ~2-7 GB
sudo docker run --rm -v /opt/kdk-lab/backup/rclone:/config -v /var/tmp/restore:/out rclone/rclone:1.76.1 \
  --config /config/rclone.conf copy proton-crypt:offsite/ /out/ --include "$H-$D.tar.zst.part-*" --transfers 1
# then on the laptop (H and D set there too):
ssh kdkadmin@10.1.20.22 "sudo sh -c 'cat /var/tmp/restore/$H-$D.tar.zst.part-*'" | zstd -dc | tar -xf - -C ~/restore
ssh kdkadmin@10.1.20.22 'sudo rm -r /var/tmp/restore'
```

Or read-only through the laptop's own Proton session: [CAD library § Validate offsite from the laptop](../runbooks/cad-library.md#validate-offsite-from-the-laptop) (`cat ~/mnt/offsite/offsite/$H-$D.tar.zst.part-* | zstd -dc | tar -xf - -C ~/restore`).

### Transition (first night, 2027-01-02)

- pack writes the parts for 2027-01-02 and rotates by date: the 2026-12-30 single files go, the 2026-12-31 and 2027-01-01 single files stay (3 nights).
- offsite leaves the old single files out by name: the ones already on Proton stay there until pack rotates them out (the 2026-12-31 ones on 2027-01-03, the 2027-01-01 ones on 2027-01-04), then the sync deletes them. `kdk-dkr-dmz-01-2027-01-01.tar.zst` never reached Proton and is not retried (it is the 7 GB file that froze every pass). Proton has that night's DMZ state in the 2026-12-31 and 2027-01-02 archives, and the NAS has it locally.
- The first clean pass also deletes the backlog of the failed nights: the 2026-12-29 and 2026-12-30 single files (14) and about 10 rotated-out dumps. The bootstrap limit (no `last_ok` yet, so 3 missed nights) is about 140.
- Every archive line has `prev_bytes=none` that night (no earlier part set), so the DMZ drop from 7.2 GB does not fire `BackupFileShrank`; from 2027-01-03 the comparison works again.
