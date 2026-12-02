#!/bin/sh
# PostgreSQL major-upgrade helper for the four DB-server stacks
# (docs/runbooks/postgres-major-upgrade.md). Runs ON the stack's host, as root.
# Used for 18 -> 19 on 2026-12-02 (all four stacks, row counts identical).
#
# usage: sudo sh pg-major-migrate.sh <stack> <T|A|B> <YYYY-MM-DD> <new-image>
#   stack      jellystat | tandoor | wger | identity
#   T          read-only rehearsal: new-major client connects, counts rows per table
#   A          stop app(s), count rows, dump with the new-major client, check the dump,
#              stop db, park the old data dir (+ chown 70:70 for tandoor/identity)
#   B          after the stack PR is merged and ONLY the db service is deployed:
#              wait for the new server, restore, recount; start app(s) only if the
#              counts match exactly
#   YYYY-MM-DD the window date, the SAME value for A and B (names the dump and the
#              parked dir; literal on purpose, the hosts may be on UTC)
#   new-image  e.g. postgres:19.0-alpine@sha256:... (the digest the stack PR pins)
#
# Secrets: the DB password comes from the stack .env via --env-file inside the
# one-off client container and is never printed. op inject writes KEY="value" and
# docker --env-file keeps the quotes, so the client strips them.
#
# Test hook: PGMIG_TEST_ROOT (unset in real use) prefixes every host path, so
# scripts/tests/test_pg_major_migrate.sh can run the guards offline with a stub docker.
set -eu
[ $# -eq 4 ] || { sed -n '6,18p' "$0"; exit 2; }
STACK=$1; PHASE=$2; D=$3; IMG=$4
NEXT=$(printf '%s\n' "$IMG" | sed -nE 's/^(docker\.io\/)?(library\/)?postgres:([0-9]+).*/\3/p')
[ -n "$NEXT" ] || { echo "cannot read the major from image '$IMG'"; exit 2; }
EXTRA=""; CHOWN=no
case $STACK in
  jellystat) DBSVC=jellystat-db; DBC=jellystat-db; DB=jfstat; U=jellystat; APPS="jellystat"; NET=jellystat_default
             DATA=/opt/kdk-lab/jellystat/postgres; DUMPS=/mnt/backup/dkr/kdk-dkr-01/pgdump; PW=POSTGRES_PASSWORD ;;
  wger)      DBSVC=db; DBC=wger-db; DB=wger; U=wger; APPS="web celery_worker celery_beat powersync"; NET=wger_backend
             DATA=/opt/kdk-lab/wger/postgres; DUMPS=/mnt/backup/dkr/kdk-dkr-01/pgdump; PW=WGER_POSTGRES_PASSWORD
             EXTRA="--exclude-schema=powersync" ;;
  tandoor)   DBSVC=db; DBC=tandoor-db; DB=tandoor; U=tandoor; APPS="web"; NET=tandoor_default
             DATA=/opt/kdk-lab/tandoor/postgres; DUMPS=/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump; PW=POSTGRES_PASSWORD; CHOWN=yes ;;
  identity)  DBSVC=postgres; DBC=authelia-postgres; DB=authelia; U=authelia; APPS="authelia"; NET=identity_default
             DATA=/opt/kdk-lab/identity/postgres; DUMPS=/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump; PW=AUTHELIA_POSTGRES_PASSWORD; CHOWN=yes ;;
  *) echo "unknown stack '$STACK'"; exit 2 ;;
esac
R=${PGMIG_TEST_ROOT:-}
DATA=$R$DATA; DUMPS=$R$DUMPS
CLONE=$R/opt/kdk-lab/stacks/$STACK/stacks/$STACK
DUMP=$DB-pre$NEXT-$D.dump
WORK=$R/root/pg$NEXT-$STACK; mkdir -p "$WORK"
COUNT_SQL="SELECT table_schema||'.'||table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_type='BASE TABLE' AND table_schema NOT IN ('pg_catalog','information_schema','powersync') ORDER BY 1;"

# run a shell snippet in a one-off new-major client on the stack network; PGPASSWORD de-quoted
client() {
  docker run --rm -i --network "$NET" --env-file "$CLONE/.env" -e PWV="$PW" -e PGHOST="$DBC" -e PGUSER="$U" \
    -v "$DUMPS:/dest" "$IMG" sh -c 'eval "P=\${$PWV}"; P=${P#\"}; P=${P%\"}; export PGPASSWORD="$P"; '"$1"
}
count() { client "psql -X -d $DB -tA -v ON_ERROR_STOP=1 -c \"$COUNT_SQL\"" ; }

# Phase-B guard (runs before any docker call). B DROPs the database, so it only
# runs right after a phase A for the SAME date: A leaves a marker holding the date,
# the dump for that date and the parked old dir must exist, and B renames the
# marker when done, so a second B (or a B with a stale/wrong date) stops here.
# B also refuses later if the target db already holds tables (not a fresh initdb).
if [ "$PHASE" = B ]; then
  [ -s "$WORK/before.txt" ] && [ "$(cat "$WORK/phase-a-done" 2>/dev/null)" = "$D" ] \
    || { echo "no phase A recorded for $D in $WORK (phase-a-done); stop"; exit 3; }
  [ -s "$DUMPS/$DUMP" ] || { echo "no dump $DUMPS/$DUMP; stop"; exit 3; }
  [ -d "$DATA.pg$(cat "$WORK/cur-major" 2>/dev/null)-$D" ] || { echo "no parked dir $DATA.pg<cur>-$D; stop"; exit 3; }
fi

cd "$CLONE"
case $PHASE in
T)
  echo "server: $(client "psql -X -d postgres -tA -c 'show server_version'")"
  count > "$WORK/test-$D.txt"; echo "tables=$(wc -l < "$WORK/test-$D.txt") rows=$(awk -F'|' '{s+=$2} END {print s}' "$WORK/test-$D.txt")"
  echo "PART-T-OK $STACK" ;;
A)
  CUR=$(( $(client "psql -X -d postgres -tA -c 'show server_version_num'") / 10000 ))
  [ "$CUR" -lt "$NEXT" ] || { echo "server is already $CUR (target $NEXT); stop"; exit 3; }
  echo "$CUR" > "$WORK/cur-major"
  [ -e "$DATA.pg$CUR-$D" ] && { echo "parked dir $DATA.pg$CUR-$D already exists; stop"; exit 3; }
  echo "== stop apps: $APPS"; docker compose stop $APPS
  trap 'echo "PHASE A ABORTED with the apps stopped. If \"== stop db + park\" was not printed, nothing is parked: cd $CLONE && docker compose up -d $APPS ; otherwise see the runbook Rollback (before the merge)."' EXIT
  echo "== count before"; count > "$WORK/before.txt"; wc -l < "$WORK/before.txt"
  echo "== dump with the $NEXT client"; client "pg_dump -d $DB -Fc $EXTRA -f /dest/$DUMP"
  NT=$(wc -l < "$WORK/before.txt")
  ND=$(client "pg_restore --list /dest/$DUMP" | grep -c ' TABLE DATA ' || true)
  ls -l "$DUMPS/$DUMP"; echo "tables=$NT table-data-entries=$ND"
  if [ "$ND" -lt "$NT" ] || [ "$NT" -eq 0 ]; then
    trap - EXIT; echo "DUMP CHECK FAILED: restarting apps, nothing parked"; docker compose up -d $APPS; exit 4
  fi
  echo "== stop db + park the $CUR data dir"; docker compose stop "$DBSVC"
  mv "$DATA" "$DATA.pg$CUR-$D"; mkdir "$DATA"
  if [ $CHOWN = yes ]; then chown 70:70 "$DATA"; fi
  ls -ld "$DATA" "$DATA.pg$CUR-$D"
  echo "$D" > "$WORK/phase-a-done"
  trap - EXIT
  echo "PART-A-OK $STACK (now: owner merges the stack PR, then DeployStack services=[$DBSVC])" ;;
B)
  echo "== keep apps stopped"; docker compose stop $APPS
  i=0; until client "psql -X -d postgres -tA -c 'show server_version'" 2>/dev/null | grep -q "^$NEXT\."; do
    i=$((i+1)); [ $i -gt 40 ] && { echo "$NEXT server not ready"; exit 5; }; sleep 3; done
  echo "server: $(docker exec "$DBC" postgres --version)"
  NUSER=$(client "psql -X -d $DB -tA -v ON_ERROR_STOP=1 -c \"SELECT count(*) FROM information_schema.tables WHERE table_type='BASE TABLE' AND table_schema NOT IN ('pg_catalog','information_schema')\"")
  [ "$NUSER" = 0 ] || { echo "$DB already has $NUSER tables: not a fresh cluster; stop (nothing dropped)"; exit 3; }
  if [ "$STACK" = wger ]; then
    client "psql -X -d postgres -v ON_ERROR_STOP=1 -c \"SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE database='wger'\""
  fi
  echo "== restore"
  client "psql -X -d postgres -v ON_ERROR_STOP=1 -c 'DROP DATABASE IF EXISTS $DB WITH (FORCE)' -c 'CREATE DATABASE $DB OWNER $U' && pg_restore --no-owner --no-acl --exit-on-error -d $DB /dest/$DUMP && echo RESTORE-OK"
  echo "== count after"; count > "$WORK/after.txt"
  if diff "$WORK/before.txt" "$WORK/after.txt"; then echo "COUNTS MATCH ($(wc -l < "$WORK/after.txt") tables)"
  else echo "COUNTS DIFFER: apps left stopped"; exit 6; fi
  echo "== start apps"; docker compose up -d $APPS
  if [ "$STACK" = wger ]; then
    sleep 10
    if ! { docker exec wger-web python3 manage.py setup-powersync-storage && docker restart wger-powersync; }; then
      mv "$WORK/phase-a-done" "$WORK/phase-b-done-$D"
      echo "DATA RESTORED, but PowerSync setup failed. When wger-web is healthy, run by hand:"
      echo "  docker exec wger-web python3 manage.py setup-powersync-storage && docker restart wger-powersync"
      exit 7
    fi
  fi
  mv "$WORK/phase-a-done" "$WORK/phase-b-done-$D"
  echo "PART-B-OK $STACK" ;;
*) echo "phase T, A or B"; exit 2 ;;
esac
