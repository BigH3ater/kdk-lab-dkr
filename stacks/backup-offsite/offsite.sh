#!/bin/sh
# Ship the offsite set to Proton, encrypted via the rclone crypt remote. The
# pack step (service `pack`, runs first) has written each host's archive as
# parts of at most 512 MiB into /data/offsite/ (<series>-DATE.tar.zst.part-NNN-of-MMM).
# rclone syncs ONLY those archives + the Proxmox template (pve-templates/) + the
# pg_dumps of kdk-dkr-01 and kdk-dkr-dmz-01 (<host>/pgdump/) -- a few dozen
# objects, not the thousands of churny small files that made the Proton API
# throw 502/422/empty-upload.
#
# Proton SESSION persistence (this is load-bearing -- do not reintroduce a
# throwaway config). rclone's protondrive backend logs in once with
# username/password + otp_secret_key (it computes the TOTP itself), then caches
# client_uid / client_access_token / client_refresh_token / client_salted_key_pass
# back into rclone.conf. Those cached tokens must survive between passes AND
# between nights, so we run against the WRITABLE host config /config/rclone.conf
# (mounted rw from /opt/kdk-lab/backup/rclone) and let rclone rotate the tokens
# in place. Proton rejects repeated logins that reuse an already-spent one-time
# 2FA with 422 "Incorrect login credentials (Code=8002)" (2026-10-30). rclone
# processes run strictly one after the other (the single-use refresh token,
# Code=10013), and backup-photos (same session) runs only after this stage.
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
#   timeout backstop       --max-duration did not stop a frozen pass on 12-09
#                          (2565 s of a 1500 s cap), so each pass also runs under
#                          `timeout` (cap + OFFSITE_KILL_GRACE 300 s, then KILL
#                          60 s later); a pass it ends is logged as exit=143 and
#                          retried like exit 10
#   one wall-clock budget  OFFSITE_BUDGET_SECS (9000 = the old 6 x 25 min) is the
#                          whole loop INCLUDING the worst case of the last pass
#                          (its cap + 300 + 60) and the landing listing below
#                          (OFFSITE_LIST_SECS 180 + 30). So a pass only starts
#                          with its cap clipped to BUDGET - elapsed - 570 s, and
#                          backup-photos (same Proton session, next stage) starts
#                          at most 9000 s after the first pass (plus the guard's
#                          few seconds)
#   OFFSITE_MAX_PASSES     (15) cap; exit 0 and 7 stop at once
#   fast failures          a pass that exits non-10 in under 120 s AND moved no
#                          bytes (the final stats line shows `0 B / `) counts; 3
#                          in a row stop the night (a dead session or a usage
#                          error must not turn into a login storm), 60 s apart.
#                          A short pass that moved data (the last parts of a set,
#                          then an error) resets the count: it made progress.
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
# Never shipped: dot files (offsite/ partials, pgdump.sh's .<db>-DATE.sql.gz.partial),
# *.partial anywhere, /data/.pgdump-status/ and every other top-level path (`- **`).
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
# last clean night (rc=0 with guard=ok: deletes of a refused source do not run, so
# they pile up; capped at 4; 3 when unknown). More deletes than that = rclone exit
# 7 with "--max-delete threshold reached" in its output (after the uploads; rclone
# deletes up to the limit, then stops): no retry, verify FAILs, the rest goes on
# the next clean night. Normal night ~56 of ~140 remote files. rclone exits 7 on
# other fatal errors too (auth, config); max_delete_hit= tells them apart.
#
# LANDING RECORD /data/.offsite-landed, for backup-verify's per-series age check:
# one line per archive series, `<series> <newest complete set on Proton: DATE|none>
# <first seen: DATE>` (a set = all MMM parts; an old single file counts as one).
# Where the date comes from, so no extra Proton process runs on a good night:
#   sync   the night ended rc=0 with offsite/ accepted: every local complete part
#          set is on Proton (rclone checked it), no listing
#   list   the night ended otherwise, but the session worked (some pass was not a
#          fast failure, and not a non-delete-limit exit 7): ONE `rclone lsf` of
#          proton-crypt:offsite after the last pass, under `timeout` (180 s),
#          sizes compared with the local parts
#   carry  no rclone run, a fast-failure stop, a fatal exit 7, or the listing
#          failed: the previous dates are kept
# The dumps are not listed: a clean night (last_ok) covers them, and verify pages
# when there has been none for 3 days.
#
# Writes /data/.offsite-status for backup-verify (tmp + mv), then always exits 0
# so the verify stage runs and is the single Pushover source:
#   rc=N ts=EPOCH date=ISO passes=N guard=ok|refused:<why>,... last_ok=EPOCH|0
#   max_delete=N stop=done|fatal|fast|budget|passes|none max_delete_hit=0|1
#   landed=sync|list|carry|list-failed
# rc = the last pass's rclone exit; 90 = no rclone run (guard). last_ok = the last
# clean night (carried forward). Log lines ("Nightly backups" dashboard; `rclone exit=N`):
#   offsite pass N: rclone exit=N secs=S moved=0|1
#   offsite rclone exit=N passes=N secs=S guard=... max_delete=N stop=... landed=...
# Test hooks (tests/offsite-test.sh): OFFSITE_DATA, OFFSITE_RCLONE_CONFIG,
# OFFSITE_MOUNTINFO, OFFSITE_KILL_GRACE, OFFSITE_FAIL_SLEEP, OFFSITE_LIST_SECS.
set -u
DATA=${OFFSITE_DATA:-/data}
CONF=${OFFSITE_RCLONE_CONFIG:-/config/rclone.conf}
MOUNTINFO=${OFFSITE_MOUNTINFO:-/proc/self/mountinfo}
PASS_SECS=${OFFSITE_PASS_SECS:-600}
BUDGET=${OFFSITE_BUDGET_SECS:-9000}
MAX_PASSES=${OFFSITE_MAX_PASSES:-15}
GRACE=${OFFSITE_KILL_GRACE:-300}
FAIL_SLEEP=${OFFSITE_FAIL_SLEEP:-60}
LIST_SECS=${OFFSITE_LIST_SECS:-180}
PGDUMP_HOSTS="kdk-dkr-01 kdk-dkr-dmz-01"
STATUS=$DATA/.offsite-status
LANDED=$DATA/.offsite-landed
PPAT='part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]'
PF=${TMPDIR:-/tmp}/offsite.$$
now=$(date +%s)

# Carried from the last status line (plain shell assignments, read in a subshell).
last_ok=0; prc=""; pts=0; pg=""
# shellcheck disable=SC1090  # our own status file
[ -f "$STATUS" ] && eval "$( . "$STATUS" 2>/dev/null; echo "last_ok=${last_ok:-0} prc=${rc:-} pts=${ts:-0} pg=${guard+set}")"
# Status lines from before 2027-01 have no last_ok and no guard=: a clean one
# still counts. A line WITH guard= always carries its own last_ok, so rc=0 there
# (a refused source, say) never bootstraps one.
[ "$last_ok" -eq 0 ] && [ "$prc" = 0 ] && [ -z "$pg" ] && last_ok=$pts

STOP=none; MAXHIT=0; LMODE=carry; OFFSITE_OK=0

# record_landing: rewrite $LANDED (see the header) from the previous record, the
# local part sets and, in list mode, $PF.remote. Never fails the run.
record_landing() {
  find "$DATA/offsite" -maxdepth 1 -type f -name '*.tar.zst*' ! -name '.*' -exec stat -c '%n|%s' {} + 2>/dev/null \
    | sed 's|^.*/||' > "$PF.local"
  [ "$LMODE" = list ] || : > "$PF.remote"
  [ -f "$LANDED" ] || : > "$LANDED" 2>/dev/null
  # parse NAME: S = series, D = date, I = part number, M = part count;
  # returns 1 for a part, 2 for an old single file, 0 for anything else.
  awk -F'|' -v mode="$LMODE" -v today="$(date +%F)" -v prevf="$LANDED" -v localf="$PF.local" -v remf="$PF.remote" '
    function parse(n,   b, t) {
      if (n ~ /^\./) return 0
      if (n ~ /\.tar\.zst\.part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]$/) {
        M = substr(n, length(n) - 2) + 0; I = substr(n, length(n) - 9, 3) + 0
        b = substr(n, 1, length(n) - 24); t = 1
      } else if (n ~ /\.tar\.zst$/) { b = substr(n, 1, length(n) - 8); t = 2 }
      else return 0
      if (b !~ /-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]$/) return 0
      D = substr(b, length(b) - 9); S = substr(b, 1, length(b) - 11)
      return (S == "") ? 0 : t
    }
    function add(n, sz,   k) {
      k = S "|" D; seen[S] = 1
      if (sz + 0 <= 0) { bad[k] = 1; return }
      if ((k in need) && need[k] != M) bad[k] = 1
      need[k] = M
      if (!((k, I) in got)) { got[k, I] = 1; cnt[k]++ }
    }
    function cand(s, d) { if (!(s in best) || d > best[s]) best[s] = d }
    FILENAME == prevf { if ($0 ~ /^#/ || NF == 0) next; split($0, a, " "); seen[a[1]] = 1; L[a[1]] = a[2]; F[a[1]] = a[3]; next }
    FILENAME == localf { t = parse($1); if (!t) next; seen[S] = 1
      if (t == 1) { lsz[$1] = $2; if (mode == "sync") add($1, $2) }
      next }
    FILENAME == remf { t = parse($1); if (!t) next
      if (t == 2) { seen[S] = 1; if ($2 + 0 > 0) cand(S, D); next }
      if (($1 in lsz) && lsz[$1] != $2) { seen[S] = 1; bad[S "|" D] = 1; next }
      add($1, $2); next }
    END {
      for (k in cnt) if (!(k in bad) && cnt[k] == need[k]) { split(k, p, "|"); cand(p[1], p[2]) }
      printf "# offsite.sh %s: series newest-complete-set-on-Proton first-seen\n", mode
      for (s in seen) {
        l = (s in L) ? L[s] : "none"
        if ((s in best) && (l == "none" || best[s] > l)) l = best[s]
        f = (s in F) ? F[s] : today
        print s, l, f
      }
    }' "$LANDED" "$PF.local" "$PF.remote" 2>/dev/null | sort > "$LANDED.tmp" \
    && mv "$LANDED.tmp" "$LANDED" || echo "offsite: landing record not written ($LANDED)"
  rm -f "$PF".*
}

# finish RC PASSES GUARD MAXDEL SECS: landing record, status file, final log line.
finish() {
  [ "$1" = 0 ] && [ "$3" = ok ] && last_ok=$(date +%s)
  record_landing
  echo "offsite rclone exit=$1 passes=$2 secs=$5 guard=$3 max_delete=$4 stop=$STOP landed=$LMODE"
  echo "rc=$1 ts=$(date +%s) date=$(date -Iseconds) passes=$2 guard=$3 last_ok=$last_ok max_delete=$4 stop=$STOP max_delete_hit=$MAXHIT landed=$LMODE" > "$STATUS.tmp" \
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
RULES="- /offsite/.*$NL- *.partial$NL"; REFUSED=""; ACCEPTED=0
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
  ACCEPTED=$((ACCEPTED + 1)); OFFSITE_OK=1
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
RULES="$RULES+ /pve-templates/**$NL- /*/pgdump/.*$NL"
# Only the two hosts that write dumps (not any top-level dir's pgdump/).
for h in $PGDUMP_HOSTS; do
  if [ -n "$(find "$DATA/$h/pgdump" -maxdepth 1 -type f -name '*.sql.gz' 2>/dev/null | head -1)" ]; then
    ACCEPTED=$((ACCEPTED + 1)); RULES="$RULES+ /$h/pgdump/**$NL"
  else
    refuse "/$h/pgdump/**" "$h-pgdump:empty"
  fi
done
RULES="$RULES- **$NL"
GUARD=${REFUSED:+refused:$REFUSED}; GUARD=${GUARD:-ok}

# Delete limit (see the header).
if [ -n "${OFFSITE_MAX_DELETE:-}" ]; then MAXDEL=$OFFSITE_MAX_DELETE
else
  missed=3; [ "$last_ok" -gt 0 ] && missed=$(( (now - last_ok) / 86400 ))
  [ "$missed" -gt 4 ] && missed=4
  dumps=0
  if [ -n "$pdate" ]; then
    for h in $PGDUMP_HOSTS; do
      dumps=$(( dumps + $(find "$DATA/$h/pgdump" -maxdepth 1 -type f -name "*-$pdate.sql.gz" 2>/dev/null | wc -l) ))
    done
  fi
  MAXDEL=$(( (tonight + dumps + 5) * (missed + 2) ))
fi

[ "$ACCEPTED" -gt 0 ] || { echo "offsite: every source refused, no rclone run"; finish 90 0 "$GUARD" "$MAXDEL" 0; }

# Rules -> positional "--filter" "<rule>" pairs (set -f: the globs must reach
# rclone literally).
set -f; set --; IFS=$NL
for r in $RULES; do set -- "$@" --filter "$r"; done
unset IFS; set +f

# rclone_pass TIMEOUT ARGS...: one rclone run under the timeout backstop. Its
# output streams through awk to the log line by line (nothing held back); awk
# notes "--max-delete threshold reached" in $PF.maxdel and a stats line that
# moved bytes (not "0 B / ...") in $PF.moved. Sets rc.
rclone_pass() {
  tsecs=$1; shift
  rm -f "$PF.rc" "$PF.maxdel" "$PF.moved"
  { timeout -s TERM -k 60 "$tsecs" rclone "$@" 2>&1; echo $? > "$PF.rc"; } \
    | awk -v p="$PF" '{ print; fflush() }
        /--max-delete threshold reached/ { print 1 > (p ".maxdel"); close(p ".maxdel") }
        / NOTICE: +[0-9.]+ [KMGTPE]?i?B \/ / { s = $0; sub(/.* NOTICE: +/, "", s)
          if (s !~ /^0 B \//) { print 1 > (p ".moved"); close(p ".moved") } }'
  rc=$(cat "$PF.rc" 2>/dev/null); rc=${rc:-1}
}

# The last pass, in the worst case, ends cap + GRACE + 60 s after it starts, and
# the landing listing needs LIST_SECS + 30: keep both inside the budget.
RESERVE=$((GRACE + 60 + LIST_SECS + 30))
pass=0; rc=90; t0=$(date +%s); fast=0; live=0
while :; do
  [ "$pass" -ge "$MAX_PASSES" ] && { STOP=passes; break; }
  left=$(( BUDGET - ($(date +%s) - t0) - RESERVE ))
  [ "$left" -lt 120 ] && { STOP=budget; break; }
  cap=$PASS_SECS; [ "$left" -lt "$cap" ] && cap=$left
  pass=$((pass + 1)); tp=$(date +%s)
  rclone_pass $((cap + GRACE)) sync "$DATA" proton-crypt: \
      --config "$CONF" \
      --transfers 1 --checkers 4 --retries 1 --low-level-retries 10 \
      --log-level NOTICE --stats 2m --stats-one-line --stats-log-level NOTICE \
      --max-duration "${cap}s" --max-delete "$MAXDEL" \
      --protondrive-replace-existing-draft=true \
      "$@"
  secs=$(( $(date +%s) - tp )); moved=0; [ -f "$PF.moved" ] && moved=1
  echo "offsite pass $pass: rclone exit=$rc secs=$secs moved=$moved"
  # 0 = in sync; 7 = fatal (incl. --max-delete hit): no retry. NOT 2: a Go panic
  # also exits 2 (go-proton-api panicked when --max-duration cancelled a folder
  # create, 2026-11-19, see backup-photos/photos.sh), and the old loop retried it.
  case $rc in
    0) STOP="done"; live=1; break ;;
    # exit 7 without the delete-limit message (auth, config): no listing either.
    7) STOP=fatal; live=0; [ -f "$PF.maxdel" ] && { MAXHIT=1; live=1; }; break ;;
  esac
  # Anything else (10 = pass cap, 143/137 = timeout backstop, 2 = usage error or
  # panic, 1/3/4/5/6 = errors) is retried by a fresh process. A fast non-cap
  # failure that moved nothing: back off, stop at 3 in a row.
  if [ "$rc" != 10 ] && [ "$secs" -lt 120 ] && [ "$moved" = 0 ]; then
    fast=$((fast + 1))
    [ "$fast" -ge 3 ] && { echo "offsite: 3 fast failures in a row, stopping"; STOP=fast; live=0; break; }
    [ $(( BUDGET - ($(date +%s) - t0) - RESERVE - FAIL_SLEEP )) -lt 120 ] && { STOP=budget; break; }
    sleep "$FAIL_SLEEP"
  else
    fast=0; live=1
  fi
done

# Landing evidence (see the header): no Proton process on a clean night.
if [ "$rc" = 0 ] && [ "$OFFSITE_OK" = 1 ]; then LMODE=sync
elif [ "$live" = 1 ]; then
  LMODE=list
  timeout -s TERM -k 30 "$LIST_SECS" rclone lsf proton-crypt:offsite --config "$CONF" \
      --files-only --format ps --separator '|' --low-level-retries 3 \
      > "$PF.remote" 2> "$PF.lserr"
  lrc=$?
  if [ "$lrc" != 0 ]; then
    echo "offsite landing: rclone lsf exit=$lrc, previous dates kept"; head -n 5 "$PF.lserr"; LMODE=list-failed
  fi
fi
finish "$rc" "$pass" "$GUARD" "$MAXDEL" $(( $(date +%s) - t0 ))
