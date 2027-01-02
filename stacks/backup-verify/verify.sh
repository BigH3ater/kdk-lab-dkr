#!/bin/sh
# Validate the whole nightly backup pass and page Pushover on ANY failure. Runs
# as the final stage so every staging + offsite step has completed. This is the
# single source of truth for backup health (the data/offsite stages are
# best-effort and exit 0). Every FAIL/WARN line names the cause and where to fix
# it. Checks, in order (dates are UTC, like every stage's file names):
#   1. each host staged this run            .last-backup marker < 12h old
#   2. the 5 pg dumps of today               present, gzip-valid, pg_dump's trailer
#      `-- PostgreSQL database dump complete` in the last 20 lines; the reason from
#      /dest/.pgdump-status/<db> (stacks/backup-dmz/pgdump.sh)
#   3. the mirror (what backup-dmz, backup-dkr-01 and backup-collect add): the
#      appdata and Docker-volume copies present and non-empty; Silo's newest
#      complete set < 48h [WARN], grafana.db < 30h [WARN]; no Proton rclone.conf
#      or <host>/backup/ anywhere in it
#   4. pack (/dest/.pack-status)             ran today, guard=ok, failed=none
#   5. tonight's archives in /dest/offsite   every host + 3d-prints: all MMM parts
#      of <series>-<today>.tar.zst.part-NNN-of-MMM, and the joined stream passes
#      zstd -t (~30 s for the ~7.5 GB set); the old single file is still accepted
#      CAD laptop sync marker (.3d-prints-last-sync, copied by pack) < 14d  [WARN]
#   6. offsite (/dest/.offsite-status)       fresh, no guard refusal, rclone result
#      per archive series (/dest/.offsite-landed): the newest complete set ON
#      PROTON; 1-2 nights behind = WARN, 3+ = FAIL
#   7. Proxmox cloud-init template (VM 9000) vzdump present < 40d  [WARN]
#   8. photo originals synced to Proton and to B2, the Immich DB dumps to B2
#      (.photos-status-proton, .photos-status-b2)
# FAIL -> Pushover priority 1. WARN -> priority 0. All-clear -> quiet (-1).
# Pushover is retried (3 tries); a send that still fails is logged and shows in
# the Loki line as pushover=failed (Loki rule BackupVerifyPageLost e-mails it).
# Every run pushes `backup-verify status=ok|warn|fail problems=N warnings=N
# pushover=ok|failed` to Loki (loki_status below), so a night that never reaches
# this stage pages (BackupVerifyMissing).
# Test: tests/verify-test.sh (hooks VERIFY_DEST, VERIFY_PUSHOVER_ENV,
# VERIFY_PUSH_SLEEP, PUSHOVER_URL).
apk add --no-cache curl zstd >/dev/null 2>&1 || true
DEST=${VERIFY_DEST:-/dest}
# shellcheck disable=SC1090  # host file, PUSHOVER_TOKEN + PUSHOVER_USER
. "${VERIFY_PUSHOVER_ENV:-/pushover.env}"
PROB=""; WARN=""; now=$(date +%s); today=$(date +%F)
add_prob() { PROB="$PROB\n- $1"; }
add_warn() { WARN="$WARN\n- $1"; }
# epoch YYYY-MM-DD[ hh:mm:ss] (UTC), empty when unparseable
epoch() { date -u -d "$1" +%s 2>/dev/null; }
HOSTS="kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04"

# 1. every host staged in this run (marker touched < 12h ago). Not tighter:
#    verify runs after offsite, which can take hours on a big upload.
for h in $HOSTS; do
  m="$DEST/$h/.last-backup"
  if [ ! -f "$m" ]; then add_prob "$h: never staged (no marker)"; continue; fi
  age=$(( now - $(date -r "$m" +%s) ))
  [ "$age" -gt 43200 ] && add_prob "$h: stale backup (marker ${age}s old)"
done

# 2. pg dumps for today: present, gzip-valid, pg_dump's trailer (pg_dump 17.6+/18+
#    print `\unrestrict <key>` after it, so it is looked for in the last 20 lines,
#    as pgdump.sh does). One decompression per dump: gzip's exit code is appended
#    after the stream. The status file (pgdump.sh, one per db) gives the reason
#    when tonight's dump is bad; when the dump itself is good, a missing or failed
#    status is only a WARN (an earlier run today wrote the good file, or the
#    status writer is missing).
TRAILER='-- PostgreSQL database dump complete'
for spec in authelia:kdk-dkr-dmz-01:backup-dmz immich:kdk-dkr-dmz-01:backup-dmz tandoor:kdk-dkr-dmz-01:backup-dmz \
            jellystat:kdk-dkr-01:backup-dkr-01 wger:kdk-dkr-01:backup-dkr-01; do
  db=${spec%%:*}; r=${spec#*:}; h=${r%%:*}; stk=${r#*:}
  f="$DEST/$h/pgdump/$db-$today.sql.gz"; sf="$DEST/.pgdump-status/$db"
  s_res=""; s_date=""; s_reason=""; s_rc=""
  # shellcheck disable=SC1090  # pgdump.sh status file
  [ -f "$sf" ] && eval "$( . "$sf" 2>/dev/null; echo "s_res=${result:-} s_date=${date:-} s_reason=${reason:-} s_rc=${rc:-}")"
  where="stack $stk, service pgdump-$db; stacks/backup-dmz/pgdump.sh"
  why=""
  if [ ! -s "$f" ]; then why="missing/empty"
  else
    t=$( { gzip -dc "$f" 2>/dev/null; echo "gzip_rc=$?"; } | tail -n 21 )
    case "$t" in
      *gzip_rc=0) printf '%s\n' "$t" | grep -qxF -- "$TRAILER" || why="incomplete (no '$TRAILER' line at the end: pg_dump was cut short)" ;;
      *) why="corrupt (gzip -dc failed)" ;;
    esac
  fi
  if [ -n "$why" ]; then
    if [ "$s_res" = fail ] && [ "$s_date" = "$today" ]; then
      add_prob "pgdump $db: tonight's dump failed (reason=$s_reason rc=$s_rc), the older dumps are kept ($where)"
    else
      add_prob "pgdump $db $why ($today; $where)"
    fi
  elif [ ! -f "$sf" ]; then
    add_warn "pgdump $db: no status file $sf, though today's dump is valid ($where)"
  elif [ "$s_res" != ok ] || [ "$s_date" != "$today" ]; then
    add_warn "pgdump $db: status says result=${s_res:-?} date=${s_date:-?} (reason=${s_reason:-?}), though today's dump is valid: an earlier run today wrote it ($where)"
  fi
done

# 3. The mirror. Copies added in 2027-01 (backup-dmz appdata, backup-dkr-01 and
#    backup-collect Docker volumes): present and non-empty. NOT by mtime: rsync
#    keeps the source mtimes, and several of these files change rarely (thaw.json,
#    progress.db, wizarr's database.db between WAL checkpoints). A failed copy also
#    leaves the host marker stale (section 1); this catches a copy that "succeeds"
#    with nothing, or a source path that moved. One line per script to fix.
# path|kind (f = non-empty file, d = non-empty dir)|fix location
missing=""
for spec in \
  "kdk-dkr-dmz-01/appdata/jellyseerr/db|d|stacks/backup-dmz/stage.sh" \
  "kdk-dkr-dmz-01/appdata/wizarr/database.db|f|stacks/backup-dmz/stage.sh" \
  "kdk-dkr-dmz-01/appdata/libreseerr|d|stacks/backup-dmz/stage.sh" \
  "kdk-dkr-dmz-01/appdata/satisfactory-mods/SML|d|stacks/backup-dmz/stage.sh" \
  "kdk-dkr-dmz-01/appdata/silo-backup/manifest.json|f|stacks/backup-dmz/stage.sh" \
  "kdk-mon-01/_docker-volumes/monitoring_grafana-data/grafana.db|f|stacks/backup-collect/collect.sh" \
  "kdk-mon-01/_docker-volumes/monitoring_alertmanager-data|d|stacks/backup-collect/collect.sh" \
  "kdk-dkr-01/_docker-volumes/dashboard_mealplan-data/thaw.json|f|stacks/backup-dkr-01/stage.sh" \
  "kdk-dkr-01/_docker-volumes/network-sre-learning_progress-data/progress.db|f|stacks/backup-dkr-01/stage.sh"; do
  p=${spec%%|*}; r=${spec#*|}; k=${r%%|*}; fix=${r#*|}
  if [ "$k" = f ]; then [ -s "$DEST/$p" ] && continue
  else [ -d "$DEST/$p" ] && [ -n "$(ls -A "$DEST/$p" 2>/dev/null)" ] && continue; fi
  missing="$missing$fix|$p
"
done
for fix in stacks/backup-dmz/stage.sh stacks/backup-dkr-01/stage.sh stacks/backup-collect/collect.sh; do
  l=$(printf '%s' "$missing" | sed -n "s#^$fix|##p" | tr '\n' ' ')
  [ -n "$l" ] && add_prob "mirror: missing or empty: ${l% }: the copy did not run, or its source moved ($fix)"
done
# Silo's own nightly backup (04:00 local, after the 03:20 stage): the copy is the
# newest set with completed_at (~24-30h old at verify time). 48h = a missed night.
mf="$DEST/kdk-dkr-dmz-01/appdata/silo-backup/manifest.json"
if [ -s "$mf" ]; then
  ca=$(grep -o '"completed_at": *"[^"]*"' "$mf" 2>/dev/null | head -n 1 | sed 's/.*: *"//; s/"$//')
  ce=""; [ -n "$ca" ] && ce=$(epoch "$(printf '%s' "$ca" | cut -c1-19 | tr T ' ')")
  if [ -z "$ce" ]; then add_warn "silo-backup: completed_at '${ca:-none}' in $mf not readable (Silo's manifest format changed? stacks/backup-dmz/stage.sh)"
  elif [ $(( now - ce )) -gt 172800 ]; then
    add_warn "silo-backup: the newest complete Silo backup set finished $(( (now - ce) / 3600 ))h ago ($ca): Silo's own 04:00 nightly backup has not completed since (Silo admin -> Backups on kdk-dkr-dmz-01; docs/services/silo.md)"
  fi
fi
# Grafana writes grafana.db every few minutes, so the copy's mtime (kept by
# rsync) is minutes before collect ran (~09:22Z). 30h = collect copied a volume
# Grafana no longer writes (renamed volume, Grafana down for a day).
g="$DEST/kdk-mon-01/_docker-volumes/monitoring_grafana-data/grafana.db"
if [ -s "$g" ]; then
  ga=$(( now - $(date -r "$g" +%s) ))
  [ "$ga" -gt 108000 ] && add_warn "grafana.db in the mirror last changed $(( ga / 3600 ))h ago: collect copies a volume Grafana no longer writes, or Grafana on kdk-mon-01 is down (stacks/backup-collect/collect.sh volumes_of)"
fi
# The Proton login (rclone.conf: password, TOTP seed, session tokens, crypt
# password) must never sit in the mirror (finding 7, 2027-01). ~15-25 s over NFS.
cf=$( { ls -d "$DEST"/*/backup 2>/dev/null; find "$DEST" -path "$DEST/offsite" -prune -o -name rclone.conf -print 2>/dev/null; } | sort -u | head -n 4 | tr '\n' ' ')
[ -n "$cf" ] && add_prob "mirror: Proton config copy in the NAS mirror: ${cf% } (collect and the stages must not copy /opt/kdk-lab/backup: stacks/backup-collect/collect.sh, stacks/backup-dkr-01/stage.sh; delete it by hand, docs/backups.md)"

# 4. pack (stacks/backup-offsite/pack.sh, kdk-dkr-04):
#      date=D ts=EPOCH guard=ok|refused:<why> sets=N parts=N failed=<name[:missing],...>|none
#    Stale = not today or > 12h (pack runs ~09:25Z; verify can end ~16Z). With
#    /mnt/backup down on kdk-dkr-04 pack writes into the bare local dir, so here
#    it shows up as stale too. A missing/stale/refused pack is ONE line and skips
#    the per-archive checks below; a failed name skips its own.
pk="$DEST/.pack-status"; pack_ok=0; pk_failed=none
if [ ! -f "$pk" ]; then
  add_prob "pack: no status file ($pk): backup-offsite's pack service never ran on kdk-dkr-04 (stacks/backup-offsite/pack.sh)"
else
  pk_date=""; pk_ts=0; pk_guard=""
  # shellcheck disable=SC1090  # pack.sh status file
  eval "$( . "$pk" 2>/dev/null; echo "pk_date=${date:-} pk_ts=${ts:-0} pk_guard=${guard:-} pk_failed=${failed:-none}")"
  pa=$(( now - pk_ts ))
  if [ "$pk_date" != "$today" ] || [ "$pa" -gt 43200 ]; then
    add_prob "pack: status from ${pk_date:-?} (${pa}s old): pack did not run tonight, or wrote its status into the bare dir because /mnt/backup was not mounted on kdk-dkr-04 (stacks/backup-offsite/pack.sh)"
  elif [ "$pk_guard" != ok ]; then
    add_prob "pack: REFUSED ${pk_guard#refused:}: nothing packed or rotated tonight, the older sets are kept (pack guard, docs/services/backups.md#offsite-guard)"
  else
    pack_ok=1
    [ "$pk_failed" != none ] && add_prob "pack: FAILED $pk_failed: no archive tonight for these, the older sets are kept (the \`pack:\` lines of the backup-offsite pack log on kdk-dkr-04 say why; :missing = the source dir was missing or empty; stacks/backup-offsite/pack.sh)"
  fi
fi
failed_in() { case ",$pk_failed," in *",$1,"*|*",$1:"*) return 0 ;; esac; return 1; }

# 5. Tonight's archives (pack.sh parts <series>-D.tar.zst.part-NNN-of-MMM): every
#    one of the MMM must be there, then the joined stream must pass zstd -t (a
#    full read: ~280 MB/s from kdk-dkr-01 over NFS, 5.7 GB in 20.5 s measured
#    2027-01-02, so the ~7.5 GB set costs ~30 s). The old single file is accepted.
#    CAD library (docs/runbooks/cad-library.md): this host cannot see
#    /mnt/3d-prints, so pack copies the laptop's .last-sync marker (with its
#    mtime) to /dest/.3d-prints-last-sync; stale = WARN (the laptop may be away).
if [ "$pack_ok" = 1 ]; then
  if ! command -v zstd >/dev/null 2>&1; then
    add_warn "archives: not tested with zstd -t (apk add zstd failed: no WAN or Alpine mirror down; presence is still checked)"; ztest=0
  else ztest=1; fi
  for s in $HOSTS 3d-prints; do
    failed_in "$s" && continue
    parts=""; np=0; want=""
    for p in "$DEST/offsite/$s-$today".tar.zst.part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]; do
      [ -f "$p" ] || continue
      np=$((np + 1)); want=${p##*-of-}; parts="$parts $p"
    done
    f="$DEST/offsite/$s-$today.tar.zst"
    if [ "$np" -gt 0 ] && [ "$(printf %03d "$np")" != "$want" ]; then
      add_prob "archive $s-$today incomplete ($np of $want parts in /dest/offsite: a part was lost after pack; stacks/backup-offsite/pack.sh)"
    elif [ "$np" -eq 0 ] && [ ! -s "$f" ]; then
      add_prob "archive $s-$today missing/empty in /dest/offsite, though pack reports no failure (stacks/backup-offsite/pack.sh)"
    elif [ "$ztest" = 0 ]; then :
    elif [ "$np" -gt 0 ]; then
      # shellcheck disable=SC2086  # one path per word, names never hold spaces
      cat $parts | zstd -t -q 2>/dev/null || add_prob "archive $s-$today corrupt (zstd -t of the joined parts failed: unreadable set, the previous night's is the restore point; stacks/backup-offsite/pack.sh)"
    elif ! zstd -t -q "$f" 2>/dev/null; then
      add_prob "archive $s-$today corrupt (zstd -t failed; stacks/backup-offsite/pack.sh)"
    fi
  done
fi
m="$DEST/.3d-prints-last-sync"
if [ ! -f "$m" ]; then add_warn "3d-prints: no laptop .last-sync marker (cad-sync never ran?)"
else
  sage=$(( now - $(date -r "$m" +%s) ))
  [ "$sage" -gt 1209600 ] && add_warn "3d-prints: laptop cad-sync last ran $(( sage / 86400 ))d ago ($(cat "$m" 2>/dev/null))"
fi

# 6. offsite result (stacks/backup-offsite/offsite.sh):
#      rc=N ts=EPOCH date=ISO passes=N guard=ok|refused:<why>,... last_ok=EPOCH|0
#      max_delete=N stop=done|fatal|fast|budget|passes|none max_delete_hit=0|1 landed=...
#    rc 90 = no rclone run (guard: /data not NFS or every source refused).
#    FAIL at once: no/stale status, a guard refusal, exit 7 (the delete limit, or
#    another fatal error: auth, config), 3 fast failures that moved nothing (a dead
#    session or a usage error: the next night will not heal it).
#    Any other exit (10 = the time budget ran out, 143 = a frozen pass, 1 ...) is a
#    WARN while the last clean night (last_ok) is < 3 days old, else FAIL; the
#    per-series check below says what is missing on Proton. A status from before
#    2027-01 has none of the newer fields.
#    When /mnt/backup is down on kdk-dkr-04 the stage writes its status into the
#    bare local directory, so here it shows up as a stale status.
off_fresh=0
if [ ! -f "$DEST/.offsite-status" ]; then add_prob "offsite: no status file (/dest/.offsite-status; stacks/backup-offsite/offsite.sh)"
else
  rc=""; ts=0; guard=ok; passes=""; max_delete=""; last_ok=0; stop=""; max_delete_hit=""; landed=""
  # shellcheck disable=SC1091  # offsite.sh status file
  . "$DEST/.offsite-status" 2>/dev/null || true
  oage=$(( now - ${ts:-0} ))
  if [ "$oage" -gt 21600 ]; then
    add_prob "offsite: status stale (${oage}s): backup-offsite did not finish tonight, or wrote its status elsewhere because /mnt/backup was not mounted on kdk-dkr-04 (then it synced nothing)"
  else
    off_fresh=1
    case "${guard:-ok}" in
      ok) ;;
      *) add_prob "offsite: REFUSED ${guard#refused:} (left out tonight, its Proton copy is kept; docs/services/backups.md#offsite-guard)" ;;
    esac
    last_ok=${last_ok:-0}
    ex="rclone exit=${rc:-?} after ${passes:-?} passes${stop:+, stop=$stop}"
    [ "$landed" = list-failed ] && ex="$ex; per-host Proton age not checked tonight: the listing after the last pass failed"
    case "${rc:-1}" in
      0) ;;
      90) # no rclone run: the guard line above says why; with guard=ok only a
          # budget too small for one pass gets here
          [ "${guard:-ok}" = ok ] && add_prob "offsite: no rclone pass ran (rc=90, stop=${stop:-?}): OFFSITE_BUDGET_SECS leaves less than 120 s after the 570 s reserve (stacks/backup-offsite/offsite.sh, the stack's Komodo environment)" ;;
      7)
        case "${max_delete_hit:-}" in
          1) add_prob "offsite: delete limit hit (rclone exit 7, more than ${max_delete:-?} deletes pending; tonight's uploads are done, the remaining deletes run on the next clean night; docs/services/backups.md#offsite-delete-limit)" ;;
          0) add_prob "offsite: rclone fatal error (exit 7, not the delete limit: Proton auth or a config error; the ERROR lines in the backup-offsite offsite log on kdk-dkr-04; stacks/backup-offsite/README.md, Reseed)" ;;
          *) add_prob "offsite: rclone exit 7 (fatal: the delete limit or another fatal error; see the backup-offsite offsite log on kdk-dkr-04; docs/services/backups.md#offsite-delete-limit)" ;;
        esac ;;
      *)
        if [ "${stop:-}" = fast ]; then
          add_prob "offsite: 3 fast rclone failures in a row that moved nothing (last exit ${rc}): the Proton session is dead, Proton's API is down, or the command is wrong (ERROR lines in the backup-offsite offsite log on kdk-dkr-04; stacks/backup-offsite/README.md, Reseed)"
        elif [ "$last_ok" -gt 0 ] && [ $(( now - last_ok )) -lt 259200 ]; then
          add_warn "offsite: not fully in sync tonight ($ex), last clean night $(( (now - last_ok) / 3600 ))h ago; the next night resumes"
        elif [ "$last_ok" -gt 0 ]; then
          add_prob "offsite: $ex, no clean night for $(( (now - last_ok) / 86400 ))d (uploads or deletes are falling behind: the pass lines in the backup-offsite offsite log on kdk-dkr-04; stacks/backup-offsite/README.md)"
        else
          add_prob "offsite: $ex, no clean night on record (uploads are not completing: the pass lines in the backup-offsite offsite log on kdk-dkr-04; stacks/backup-offsite/README.md)"
        fi ;;
    esac
  fi
fi
#    Per archive series: the newest complete set that really is on Proton, from
#    /dest/.offsite-landed (`<series> <DATE|none> <first-seen DATE>`, written by
#    offsite.sh every run, from the clean sync or one listing; see its header).
#    Nights behind = today - that date (for none: since first seen, + 1). 0 = ok,
#    1-2 = WARN (the next night resumes), 3+ = FAIL. One line each for the WARNs
#    and the FAILs. Skipped when the offsite status is already stale (one line).
LF="$DEST/.offsite-landed"
if [ "$off_fresh" = 1 ]; then
  if [ ! -f "$LF" ]; then add_warn "offsite: no landing record ($LF, written by stacks/backup-offsite/offsite.sh from 2027-01): per-host Proton age not checked"
  elif [ $(( now - $(date -r "$LF" +%s) )) -gt 21600 ]; then add_warn "offsite: landing record $LF is stale, per-host Proton age not checked (stacks/backup-offsite/offsite.sh)"
  else
    dt=$(epoch "$today"); lw=""; lp=""
    for s in $HOSTS 3d-prints; do
      failed_in "$s" && continue
      line=$(awk -v s="$s" '$1 == s { print $2, $3; exit }' "$LF")
      if [ -z "$line" ]; then lw="$lw, $s (not recorded yet)"; continue; fi
      l=${line% *}; fs=${line#* }
      if [ "$l" = none ]; then e=$(epoch "$fs"); n=$(( (dt - ${e:-$dt}) / 86400 + 1 )); newest="none yet"
      else e=$(epoch "$l"); n=$(( (dt - ${e:-0}) / 86400 )); newest=$l; fi
      if [ "$n" -ge 3 ]; then lp="$lp, $s (newest $newest, $n nights)"
      elif [ "$n" -ge 1 ]; then lw="$lw, $s (newest $newest)"; fi
    done
    # carry / list-failed: offsite.sh had no evidence tonight (no run, a
    # fast-failure stop, a fatal exit 7, or the listing failed), so the dates are
    # an earlier night's. The offsite line above already covers tonight; only the
    # 3+ nights FAIL stays, marked as carried.
    cn=""; case "$landed" in carry|list-failed) cn=" (dates carried from an earlier night: landed=$landed)" ;; esac
    [ -n "$lp" ] && add_prob "offsite: no new archive set on Proton for 3+ nights: ${lp#, }$cn (uploads are not landing: the pass lines in the backup-offsite offsite log on kdk-dkr-04; docs/services/backups.md#offsite-landing)"
    # Without a good pack tonight there is no new set to land: the pack line says so.
    [ -n "$lw" ] && [ "$pack_ok" = 1 ] && [ -z "$cn" ] && add_warn "offsite: tonight's set not on Proton yet: ${lw#, } (retried the next night; FAIL after 3 nights)"
  fi
fi

# 7. Proxmox cloud-init template (monthly) -> warn only
if [ -z "$(find "$DEST/pve-templates" -type f -mtime -40 2>/dev/null | head -1)" ]; then
  add_warn "pve-template: no VM 9000 vzdump < 40d (see /var/log/kdk-template-backup.log on kdk-hyp-01)"
fi

# 8. Photo originals (backup-photos on kdk-dkr-04, docs/runbooks/photo-offsite.md):
#    one status line per remote (proton, b2: same rules, each its own seeding
#    window), written by photos.sh after its passes:
#      rc= ts= date= passes= guard=ok|refused:... last_ok=EPOCH|0 seed_start=EPOCH crashes=N
#      b2 also: db_rc= db_guard= db_last_ok=   (the Immich DB dumps on B2)
#    FAIL: no/stale status; rc=92 (remote not configured: B2 hand steps not done);
#      any guard refusal (a mount down, an empty or shrunken
#      source: that source was left out, its offsite copy is kept); rclone exit 2/7
#      (usage error, or fatal e.g. --max-delete exceeded); not in sync and no full
#      sync in 3 days; the first upload still not complete after 14 days;
#      b2 DB: guard refused (no immich dump to send), exit 2/7, or no good DB sync
#      in 3 days.
#    WARN: the first upload is still seeding (< 14 days since the first run), or
#      tonight hit the pass cap (exit 10) / a Proton or B2 blip / an rclone crash
#      (rc=91: Go panic, raw exit 2, retried like a cap) with a full sync < 3 days
#      ago; b2 DB sync failed tonight with a good one < 3 days ago.
for r in proton b2; do
  f="$DEST/.photos-status-$r"
  if [ ! -f "$f" ]; then add_prob "photos/$r: no status file (backup-photos never ran?)"; continue; fi
  rc=""; ts=0; passes=""; guard=""; last_ok=0; seed_start=0; crashes=0; db_rc=""; db_guard=""; db_last_ok=0
  # shellcheck disable=SC1090  # photos.sh status file
  . "$f" 2>/dev/null || true
  page=$(( now - ${ts:-0} ))
  if [ "$page" -gt 21600 ]; then add_prob "photos/$r: status stale (${page}s)"; continue; fi
  if [ "${rc:-1}" = 92 ]; then
    add_prob "photos/$r: not configured (/etc/kdk/backup-photos-b2/b2.env on kdk-dkr-04 missing or incomplete; owner hand steps in docs/runbooks/photo-offsite.md#b2)"; continue
  fi
  case "${guard:-?}" in ok) ;; *) add_prob "photos/$r: guard ${guard:-?} (left out tonight, offsite copy kept)" ;; esac
  rc=${rc:-1}; last_ok=${last_ok:-0}; seed_start=${seed_start:-$now}
  # 91 = the last pass crashed (rclone Go panic): an interrupted pass, like exit 10.
  ex="rclone exit=$rc after ${passes:-?} passes"
  [ "${crashes:-0}" -gt 0 ] 2>/dev/null && ex="$ex, $crashes crashed: rclone Go panic, retried"
  if [ "$rc" = 0 ] || [ "$rc" = 90 ]; then
    :   # in sync, or every source refused (already a FAIL above)
  elif [ "$rc" = 2 ] || [ "$rc" = 7 ]; then
    add_prob "photos/$r: rclone exit=$rc (2 = usage error, 7 = fatal, e.g. more than PHOTOS_MAX_DELETE deletes)"
  elif [ "$last_ok" -eq 0 ]; then
    sd=$(( (now - seed_start) / 86400 ))
    if [ "$sd" -lt 14 ]; then add_warn "photos/$r: first upload still seeding (day $((sd + 1)), $ex)"
    else add_prob "photos/$r: first upload not complete after ${sd}d ($ex)"; fi
  elif [ $(( now - last_ok )) -lt 259200 ]; then
    add_warn "photos/$r: not fully synced tonight ($ex), last full sync $(( (now - last_ok) / 3600 ))h ago"
  else
    add_prob "photos/$r: $ex, last full sync $(( (now - last_ok) / 86400 ))d ago"
  fi
  # The Immich DB dumps (b2 only; Proton gets them through the host offsite, section 6).
  [ "$r" = b2 ] || continue
  db_rc=${db_rc:-1}; db_last_ok=${db_last_ok:-0}
  if [ "${db_guard:-?}" != ok ]; then
    add_prob "photos/$r: Immich DB dumps not sent (guard ${db_guard:-?}: no immich-*.sql.gz in kdk-dkr-dmz-01/pgdump; B2 copy kept)"
  elif [ "$db_rc" = 0 ]; then
    :
  elif [ "$db_rc" = 2 ] || [ "$db_rc" = 7 ]; then
    add_prob "photos/$r: Immich DB dump sync rclone exit=$db_rc (2 = usage error, 7 = more than 5 deletes)"
  elif [ "$db_last_ok" -gt 0 ] && [ $(( now - db_last_ok )) -lt 259200 ]; then
    add_warn "photos/$r: Immich DB dump sync rclone exit=$db_rc tonight, last good $(( (now - db_last_ok) / 3600 ))h ago"
  elif [ "$db_last_ok" -eq 0 ] && [ $(( now - seed_start )) -lt 259200 ]; then
    add_warn "photos/$r: Immich DB dump sync rclone exit=$db_rc, none good yet (first nights of B2)"
  else
    add_prob "photos/$r: Immich DB dump sync rclone exit=$db_rc, no good sync in 3 days"
  fi
done

# push PRIORITY TITLE MESSAGE: Pushover, up to 3 tries (20 s, 40 s apart) on a
# network error, HTTP 429 or 5xx; another 4xx (bad token, say) is not retried.
# `curl -s` exits 0 on an HTTP error, so the HTTP code decides. Pushover takes at
# most 1024 characters: whole lines are kept up to ~900, the rest becomes a
# "+N more lines" note (the full text is on stdout). Sets PUSH=ok|failed; a failed
# send is logged to stderr and lands in the Loki line (pushover=failed).
PUSH=ok
push() {
  msg=$(printf '%b\n' "$3" | awk -v max=900 '
    !cut && len + length($0) + 1 <= max { print; len += length($0) + 1; next }
    { cut++ } END { if (cut) printf "(+%d more lines: docker logs backup-verify-verify-1 on kdk-dkr-01)\n", cut }')
  if ! command -v curl >/dev/null 2>&1; then
    PUSH=failed; echo "backup-verify: Pushover not sent: no curl (apk add failed: no WAN or Alpine mirror down)" >&2; return 0
  fi
  n=0; code=""; crc=0
  while :; do
    n=$((n + 1))
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 25 \
      --form-string "token=$PUSHOVER_TOKEN" --form-string "user=$PUSHOVER_USER" \
      --form-string "priority=$1" --form-string "title=$2" \
      --form-string "message=$msg" \
      "${PUSHOVER_URL:-https://api.pushover.net/1/messages.json}")
    crc=$?
    [ "$crc" = 0 ] && [ "$code" = 200 ] && { PUSH=ok; return 0; }
    case "$code" in 429|5[0-9][0-9]|000|"") ;; 4[0-9][0-9]) break ;; esac
    [ "$n" -ge 3 ] && break
    sleep $(( n * ${VERIFY_PUSH_SLEEP:-20} ))
  done
  PUSH=failed
  echo "backup-verify: Pushover send FAILED (http=${code:-none} curl_rc=$crc after $n tries): this run's result reached nobody by phone; Loki rule BackupVerifyPageLost e-mails a failed run" >&2
  return 0
}

# One status line per run straight to Loki, {job="backup-verify"} (rules
# BackupVerifyMissing and BackupVerifyPageLost, stacks/loki/rules/backups.yml).
# Pushed directly because it must not depend on container-log shipping (Alloy
# also ships stdout now, {job="docker", stack="backup-verify"}). Counts only: the
# problem text quotes marker and status-file contents, so it is left to stdout and
# Pushover. busybox wget, not the apk curl, so a WAN outage cannot stop the LAN
# push. Bounded by timeout; a failed push never changes the exit code. Sent AFTER
# Pushover so it can say whether the page went out; new fields go at the end
# (BackupVerifyMissing matches `status=(ok|warn) `).
loki_status() {   # $1 = ok|warn|fail
  [ -n "${LOKI_URL:-}" ] || return 0
  np=$(printf '%b' "$PROB" | grep -c '^- '); nw=$(printf '%b' "$WARN" | grep -c '^- ')
  body="{\"streams\":[{\"stream\":{\"job\":\"backup-verify\",\"host\":\"${NODE_NAME:-unknown}\"},\"values\":[[\"$(date +%s)000000000\",\"backup-verify status=$1 problems=$np warnings=$nw pushover=$PUSH\"]]}]}"
  timeout 15 wget -q -O /dev/null -T 10 --header 'Content-Type: application/json' \
    --post-data "$body" "${LOKI_URL%/}/loki/api/v1/push" >/dev/null 2>&1 \
    || echo "backup-verify: Loki status push failed" >&2
  return 0
}

if [ -n "$PROB" ]; then
  printf 'BACKUP VALIDATION FAILED:%b%b\n' "$PROB" "$WARN"
  push 1 "kdk-lab backup FAILED" "Validation failed:$PROB${WARN:+\nWARN:$WARN}"
  loki_status fail
  exit 1
elif [ -n "$WARN" ]; then
  printf 'BACKUP OK with warnings:%b\n' "$WARN"
  push 0 "kdk-lab backup: warnings" "Warnings:$WARN"
  loki_status warn
else
  echo "BACKUP OK -- all hosts fresh, pg dumps complete, mirror copies present, tonight's archives valid and on Proton, offsite clean, photos in sync (Proton + B2)"
  push -1 "kdk-lab backup OK" "All 6 hosts staged, 5 pg dumps complete, tonight's 7 archives valid and on Proton, offsite rclone exit=0, photo originals in sync on Proton and B2, Immich DB on B2, template present."
  loki_status ok
fi
