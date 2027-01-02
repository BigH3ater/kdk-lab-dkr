#!/bin/sh
# One nightly pg_dump, written so a failed or cut-short dump can never replace
# or rotate out a good one. Shared by every pgdump-* sidecar of backup-dmz and
# backup-dkr-01 (the dkr-01 compose binds ../backup-dmz/pgdump.sh). POSIX sh:
# runs under busybox ash (postgres alpine images) and dash alike.
#
#   pgdump.sh NAME [pg_dump args...]       e.g. pgdump.sh wger -h wger-db -U wger wger
#
# Writes /dest/NAME-YYYY-MM-DD.sql.gz (UTC date: the container has no TZ, the
# same clock backup-verify and pack.sh use). Steps:
#   1. drop any leftover .NAME-*.partial (offsite ships */pgdump/**, so a stray
#      partial must not survive to the offsite stage)
#   2. pg_dump | gzip into /dest/.NAME-DATE.sql.gz.partial, keeping pg_dump's
#      own exit code (a pipeline only reports gzip's; `set -o pipefail` is not
#      in dash, so the rc goes through a file)
#   3. accept it only if gzip exited 0, pg_dump exited 0, `gzip -t` passes and
#      the last lines hold pg_dump's trailer `-- PostgreSQL database dump
#      complete` (pg_dump 17.6+/18+ print `\unrestrict <key>` after it, so the
#      trailer is looked for in the last 20 lines, not the last one)
#   4. only then mv it to NAME-DATE.sql.gz and rotate: keep the newest KEEP
#      dated files (by the date in the name, not mtime); other names in the
#      directory (e.g. jfstat-pre19-*.dump) are never touched
# A failed dump deletes only its own partial: yesterday's and older dumps stay,
# and a dump already written today (an earlier run) is kept.
#
# Outcome: one logfmt line on stdout (Loki {stack="backup-<x>", service="pgdump-<db>"})
#   pgdump name=NAME result=ok|fail reason=ok|pg_dump_exit|gzip_exit|gzip_test|no_trailer|rename bytes=N rc=N date=D
# and the same as a sourceable status file STATUS_DIR/NAME (default
# /status = /mnt/backup/dkr/.pgdump-status, outside every host dir: never packed,
# never shipped, never touched by an rsync --delete):
#   result=ok rc=0 reason=ok ts=EPOCH date=YYYY-MM-DD bytes=N file=NAME-DATE.sql.gz
#
# gzip's status is checked first: when gzip cannot write (disk full, NFS error)
# it exits 1 and pg_dump then dies of SIGPIPE (rc 141), so checking pg_dump
# first would label a full disk as a pg_dump failure. A pg_dump failure leaves
# gzip at 0 (it just sees EOF), so that still reads reason=pg_dump_exit.
#
# ALWAYS exits 0: the stage's rsync waits on every dump with
# `service_completed_successfully`, so a non-zero exit would skip the rsync,
# fail the Komodo stage and stop the rest of the night. backup-verify is the
# alarm: it pages when today's NAME-DATE.sql.gz is missing or fails `gzip -t`,
# which is what a failed dump leaves (it never writes today's file). The status
# file gives backup-verify the reason (and a WARN when it disagrees with a good
# dump).
set -u
name=${1:-}
[ -n "$name" ] || { echo "pgdump name= result=fail reason=usage (pgdump.sh NAME [pg_dump args])"; exit 0; }
shift
DEST=${PGDUMP_DEST:-/dest}
STATUS_DIR=${PGDUMP_STATUS_DIR:-/status}
KEEP=${PGDUMP_KEEP:-15}
PG_DUMP=${PGDUMP_BIN:-pg_dump}
TRAILER='-- PostgreSQL database dump complete'
DATE=$(date +%F)
final="$DEST/$name-$DATE.sql.gz"
part="$DEST/.$name-$DATE.sql.gz.partial"
rcf=$(mktemp 2>/dev/null) || rcf="$DEST/.$name.rc"

finish() {   # $1 = ok|fail  $2 = reason  $3 = rc
  bytes=0; [ -f "$final" ] && bytes=$(wc -c < "$final" | tr -d ' ')
  [ "$1" = ok ] || bytes=0
  echo "pgdump name=$name result=$1 reason=$2 bytes=$bytes rc=$3 date=$DATE"
  if mkdir -p "$STATUS_DIR" 2>/dev/null \
     && printf 'result=%s rc=%s reason=%s ts=%s date=%s bytes=%s file=%s\n' \
          "$1" "$3" "$2" "$(date +%s)" "$DATE" "$bytes" "${final##*/}" > "$STATUS_DIR/.$name.tmp" \
     && mv "$STATUS_DIR/.$name.tmp" "$STATUS_DIR/$name"; then :
  else
    echo "pgdump name=$name status file not written ($STATUS_DIR)" >&2
  fi
  rm -f "$rcf" "$part"
  exit 0
}

mkdir -p "$DEST"
rm -f "$DEST/.$name-"*.partial 2>/dev/null

{ "$PG_DUMP" "$@"; echo $? > "$rcf"; } | gzip -c > "$part"
grc=$?
prc=$(cat "$rcf" 2>/dev/null); prc=${prc:-255}

[ "$grc" = 0 ] || finish fail gzip_exit "$grc"
[ "$prc" = 0 ] || finish fail pg_dump_exit "$prc"
gzip -t "$part" 2>/dev/null || finish fail gzip_test 0
gzip -dc "$part" 2>/dev/null | tail -n 20 | grep -qxF -- "$TRAILER" || finish fail no_trailer 0
mv -f "$part" "$final" || finish fail rename 0

# Rotate: keep the newest KEEP dated dumps of this name (ISO dates sort by name).
ls "$DEST/$name"-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].sql.gz 2>/dev/null \
  | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f "$old"; done
finish ok ok 0
