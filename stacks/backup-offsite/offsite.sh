#!/bin/sh
# Ship the offsite set to Proton, encrypted via the rclone crypt remote. The
# pack step (service `pack`, runs first) has written each host's archive as
# parts of at most 512 MiB into /data/offsite/ (<series>-DATE.tar.zst.part-NNN-of-MMM).
# rclone syncs ONLY those archives + the Proxmox template (pve-templates/) + each
# host's pg_dumps (*/pgdump/) -- a few dozen objects, not the thousands of churny
# small files that made the Proton API throw 502/422/empty-upload.
#
# Proton SESSION persistence (this is load-bearing -- do not reintroduce a
# throwaway config). rclone's protondrive backend logs in once with
# username/password + otp_secret_key (it computes the TOTP itself), then caches
# client_uid / client_access_token / client_refresh_token / client_salted_key_pass
# back into rclone.conf. Those cached tokens must survive between passes AND
# between nights, so we run against the WRITABLE host config /config/rclone.conf
# (mounted rw from /opt/kdk-lab/backup/rclone) and let rclone rotate the tokens
# in place. Proton rejects repeated logins that reuse an already-spent one-time
# 2FA with 422 "Incorrect login credentials (Code=8002)" (2026-10-30). Passes run
# strictly one after the other (the single-use refresh token, Code=10013), and
# backup-photos (same session) runs only after this stage.
#
# NO --backup-dir (it would overlap the sync root: rclone exit 7). Generational
# history lives on the NAS: `pack` keeps 3 nights per host, each pg_dump keeps 15.
#
# PASSES (rclone issue #10224, open in 1.76.1): the Proton backend leaks upload
# permits on every failed block upload; after about three 502s a process freezes
# with zero traffic until --max-duration ends it, and every 502 restarts the file
# in flight from zero. Only a NEW rclone process gets its permits back. So:
#   --transfers 1          one part in flight: a freeze or a 502 costs one part
#   --retries 1            no in-process retry (it would reuse the leaked
#                          permits); the next pass is the retry
#   short passes           OFFSITE_PASS_SECS (600) each, a fresh process each
#   one time budget        OFFSITE_BUDGET_SECS (9000 = the old 6 x 25 min), so
#                          backup-photos (same Proton session, next stage) starts
#                          no later than before; the last pass is clipped to it
#   OFFSITE_MAX_PASSES     (15) cap, and 3 fast failures (< 120 s, not exit 10) in
#                          a row stop the night (a dead session or a usage error
#                          must not turn into a login storm); exit 7 stops at once
#   timeout backstop       --max-duration did not stop a frozen pass on 12-09
#                          (2565 s of a 1500 s cap), so each pass also runs under
#                          `timeout` (cap + 300 s, then KILL 60 s later); a pass
#                          it ends is logged as exit=143 and retried like exit 10.
# No stall watchdog on purpose: a frozen process has no open connection, so
# rclone's --timeout never fires, and killing rclone on a guess risks cutting a
# token refresh of the single-use refresh token (a dead session = owner reseed).
# The short cap bounds a freeze to OFFSITE_PASS_SECS. Numbers: README.md.
#
# GUARD (fail closed, before any rclone run; rclone sync never deletes what its
# filters exclude, so a refused part keeps its Proton copy):
#   /data not NFS (mountinfo)   -> no rclone run at all, rc=90
#   offsite/ archives           -> left out unless /data/.pack-status is < 6 h
#                                  old, guard=ok, sets>0, and parts of its date exist
#   <host>/pgdump (dkr-01, dmz) -> left out when it holds no *.sql.gz
#   pve-templates/              -> left out when empty
# Old single-file archives (<series>-DATE.tar.zst, before 2027-01-02) still in
# offsite/ are left out too: the ones already on Proton stay there until pack
# rotates them out locally (then sync deletes them), and the one that never
# landed (kdk-dkr-dmz-01-2027-01-01, 7.2 GB, the file that froze every pass) is
# not retried -- it would eat the night's passes.
#
# DELETE LIMIT: --max-delete, unless OFFSITE_MAX_DELETE is set,
#   (files dated tonight + 5) x (missed nights + 2)
# files dated tonight = tonight's parts + dumps = what rotates out per night (~23);
# +5 = the monthly template pair and one-offs; missed nights = whole days since the
# last rc=0 (deletes only run on a clean pass, so they pile up; capped at 4; 3 when
# unknown). More deletes than that = rclone exit 7 (after the uploads; rclone
# deletes up to the limit, then stops): no retry, verify FAILs, the rest goes on
# the next clean night. Normal night ~56 of ~140 remote files.
#
# Writes /data/.offsite-status for backup-verify (tmp + mv), then always exits 0
# so the verify stage runs and is the single Pushover source:
#   rc=N ts=EPOCH date=ISO passes=N guard=ok|refused:<why>,... last_ok=EPOCH|0 max_delete=N
# rc = the last pass's rclone exit; 90 = no rclone run (guard). last_ok = the last
# rc=0 (carried forward). Log lines ("Nightly backups" dashboard; `rclone exit=N`):
#   offsite pass N: rclone exit=N secs=S
#   offsite rclone exit=N passes=N secs=S guard=... max_delete=N
# Test hooks (tests/offsite-test.sh): OFFSITE_DATA, OFFSITE_RCLONE_CONFIG,
# OFFSITE_MOUNTINFO, OFFSITE_KILL_GRACE, OFFSITE_FAIL_SLEEP.
set -u
DATA=${OFFSITE_DATA:-/data}
CONF=${OFFSITE_RCLONE_CONFIG:-/config/rclone.conf}
MOUNTINFO=${OFFSITE_MOUNTINFO:-/proc/self/mountinfo}
PASS_SECS=${OFFSITE_PASS_SECS:-600}
BUDGET=${OFFSITE_BUDGET_SECS:-9000}
MAX_PASSES=${OFFSITE_MAX_PASSES:-15}
GRACE=${OFFSITE_KILL_GRACE:-300}
FAIL_SLEEP=${OFFSITE_FAIL_SLEEP:-60}
PGDUMP_HOSTS="kdk-dkr-01 kdk-dkr-dmz-01"
STATUS=$DATA/.offsite-status
PPAT='part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]'
now=$(date +%s)

# Carried from the last status line (plain shell assignments, read in a subshell).
last_ok=0; prc=""; pts=0
# shellcheck disable=SC1090  # our own status file
[ -f "$STATUS" ] && eval "$( . "$STATUS" 2>/dev/null; echo "last_ok=${last_ok:-0} prc=${rc:-} pts=${ts:-0}")"
# Status lines from before 2027-01 have no last_ok: a clean one still counts.
[ "$last_ok" -eq 0 ] && [ "$prc" = 0 ] && last_ok=$pts

# finish RC PASSES GUARD MAXDEL SECS: status file + final log line.
finish() {
  [ "$1" = 0 ] && last_ok=$(date +%s)
  echo "offsite rclone exit=$1 passes=$2 secs=$5 guard=$3 max_delete=$4"
  echo "rc=$1 ts=$(date +%s) date=$(date -Iseconds) passes=$2 guard=$3 last_ok=$last_ok max_delete=$4" > "$STATUS.tmp" \
    && mv "$STATUS.tmp" "$STATUS"
  exit 0
}

# GUARD 1: /data must be the NFS backup tree (photos.sh / pack.sh use the same check).
fst=$(awk -v m="$DATA" '$5 == m { for (i = 7; i <= NF; i++) if ($i == "-") { t = $(i + 1); break } }
  END { print t }' "$MOUNTINFO" 2>/dev/null)
case $fst in
  nfs|nfs4) ;;
  *) echo "offsite: REFUSED: $DATA is not the NFS backup tree (fstype ${fst:-none}; is /mnt/backup mounted on kdk-dkr-04?): no rclone run, the Proton copy is not touched"
     finish 90 0 "refused:not-nfs:${fst:-none}" 0 0 ;;
esac

# GUARD 2: per source. Rules go in order, first match wins; a refused source gets
# its `- ` rule before the `+ ` rules.
NL='
'
RULES="- /offsite/.*$NL"; REFUSED=""; ACCEPTED=0
refuse() { RULES="$RULES- $1$NL"; REFUSED="$REFUSED${REFUSED:+,}$2"; echo "offsite: REFUSED $2: left out tonight, its Proton copy is not touched"; }

pdate=""; pguard=""; psets=0; pkts=0
# shellcheck disable=SC1091  # written by pack.sh at run time
[ -f "$DATA/.pack-status" ] && eval "$( . "$DATA/.pack-status" 2>/dev/null; echo "pdate=${date:-} pguard=${guard:-} psets=${sets:-0} pkts=${ts:-0}")"
tonight=0
if [ -n "$pdate" ]; then
  tonight=$(find "$DATA/offsite" -maxdepth 1 -type f -name "*-$pdate.tar.zst.part-*" 2>/dev/null | wc -l | tr -d ' ')
fi
if [ ! -f "$DATA/.pack-status" ]; then why=no-pack-status
elif [ $((now - pkts)) -gt 21600 ]; then why=pack-stale
elif [ "$pguard" != ok ]; then why="pack-${pguard:-unknown}"
elif [ "$psets" -eq 0 ] || [ "$tonight" -eq 0 ]; then why=pack-empty
else why=""; fi
if [ -n "$why" ]; then
  refuse "/offsite/**" "offsite:$(echo "$why" | tr ' :' '_.')"
else
  ACCEPTED=$((ACCEPTED + 1))
  # Old single-file archives: never uploaded, never deleted while still local.
  for f in "$DATA"/offsite/*-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].tar.zst; do
    [ -f "$f" ] && RULES="$RULES- /offsite/${f##*/}$NL"
  done
fi
RULES="$RULES+ /offsite/*.tar.zst.$PPAT$NL+ /offsite/*.tar.zst$NL- /offsite/**$NL"
if [ -n "$(find "$DATA/pve-templates" -maxdepth 1 -type f 2>/dev/null | head -1)" ]; then
  ACCEPTED=$((ACCEPTED + 1))
else
  refuse "/pve-templates/**" "pve-templates:empty"
fi
RULES="$RULES+ /pve-templates/**$NL"
for h in $PGDUMP_HOSTS; do
  if [ -n "$(find "$DATA/$h/pgdump" -maxdepth 1 -type f -name '*.sql.gz' 2>/dev/null | head -1)" ]; then
    ACCEPTED=$((ACCEPTED + 1))
  else
    refuse "/$h/pgdump/**" "$h-pgdump:empty"
  fi
done
RULES="$RULES+ /*/pgdump/**$NL- **$NL"
GUARD=${REFUSED:+refused:$REFUSED}; GUARD=${GUARD:-ok}

# Delete limit (see the header).
if [ -n "${OFFSITE_MAX_DELETE:-}" ]; then MAXDEL=$OFFSITE_MAX_DELETE
else
  missed=3; [ "$last_ok" -gt 0 ] && missed=$(( (now - last_ok) / 86400 ))
  [ "$missed" -gt 4 ] && missed=4
  dumps=0; [ -n "$pdate" ] && dumps=$(find "$DATA"/*/pgdump -maxdepth 1 -type f -name "*-$pdate.sql.gz" 2>/dev/null | wc -l | tr -d ' ')
  MAXDEL=$(( (tonight + dumps + 5) * (missed + 2) ))
fi

[ "$ACCEPTED" -gt 0 ] || { echo "offsite: every source refused, no rclone run"; finish 90 0 "$GUARD" "$MAXDEL" 0; }

# Rules -> positional "--filter" "<rule>" pairs (set -f: the globs must reach
# rclone literally).
set -f; set --; IFS=$NL
for r in $RULES; do set -- "$@" --filter "$r"; done
unset IFS; set +f

pass=0; rc=90; t0=$(date +%s); fast=0
while [ "$pass" -lt "$MAX_PASSES" ]; do
  left=$(( BUDGET - ($(date +%s) - t0) ))
  [ "$left" -lt 120 ] && break
  cap=$PASS_SECS; [ "$left" -lt "$cap" ] && cap=$left
  pass=$((pass + 1)); tp=$(date +%s)
  timeout -s TERM -k 60 $((cap + GRACE)) \
    rclone sync "$DATA" proton-crypt: \
      --config "$CONF" \
      --transfers 1 --checkers 4 --retries 1 --low-level-retries 10 \
      --log-level NOTICE --stats 2m --stats-one-line --stats-log-level NOTICE \
      --max-duration "${cap}s" --max-delete "$MAXDEL" \
      --protondrive-replace-existing-draft=true \
      "$@"
  rc=$?; secs=$(( $(date +%s) - tp ))
  echo "offsite pass $pass: rclone exit=$rc secs=$secs"
  # 0 = in sync; 7 = fatal (incl. --max-delete hit): no retry. NOT 2: a Go panic
  # also exits 2 (go-proton-api panicked when --max-duration cancelled a folder
  # create, 2026-11-19, see backup-photos/photos.sh), and the old loop retried it.
  case $rc in 0|7) break ;; esac
  # Anything else (10 = pass cap, 143/137 = timeout backstop, 2 = usage error or
  # panic, 1/3/4/5/6 = errors) is retried by a fresh process. Fast non-cap
  # failures: back off, stop at 3 in a row (a real usage error stops there).
  if [ "$rc" != 10 ] && [ "$secs" -lt 120 ]; then
    fast=$((fast + 1)); [ "$fast" -ge 3 ] && { echo "offsite: 3 fast failures in a row, stopping"; break; }
    sleep "$FAIL_SLEEP"
  else
    fast=0
  fi
done
finish "$rc" "$pass" "$GUARD" "$MAXDEL" $(( $(date +%s) - t0 ))
