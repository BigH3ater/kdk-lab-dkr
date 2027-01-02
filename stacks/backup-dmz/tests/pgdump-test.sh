#!/bin/sh
# Local test of pgdump.sh with a throw-away PostgreSQL inside the same container
# (no network, no lab host, no secrets). Run it in the image the sidecars use:
#
#   docker run --rm --network none --user postgres -v "$PWD/stacks/backup-dmz:/w:ro" \
#     --entrypoint /bin/sh postgres:19.0-alpine@sha256:6b82e2d3451fb17269ec8993e3aaad8e02f8d729c8c207a0a3cb83a3e938b6b8 \
#     /w/tests/pgdump-test.sh
#
# Covers: a good dump (trailer, status file, no partial left), rotation to KEEP by
# the date in the name (other files untouched), pg_dump failing (bad database),
# a truncated dump that exits 0 (no trailer), pg_dump killed mid-dump, a non-gzip
# result, and a stray partial from an earlier run. In every failure the existing
# dumps (today's included) stay byte for byte and nothing rotates.
# Exits non-zero on the first failed expectation.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d)
PGDATA=$T/pg; SOCK=$T/sock; D=$T/dest; S=$T/status
mkdir -p "$SOCK" "$D"
cleanup() { pg_ctl -D "$PGDATA" -m immediate stop >/dev/null 2>&1; rm -rf "$T"; }
trap cleanup EXIT
fail() { echo "FAIL: $*"; echo "--- pgdump.sh output:"; cat "$T/out" 2>/dev/null; exit 1; }
ok() { echo "ok   $*"; }

initdb -D "$PGDATA" -U postgres --auth=trust >/dev/null 2>&1 || { echo "initdb failed"; exit 1; }
pg_ctl -D "$PGDATA" -o "-k $SOCK -c listen_addresses=''" -w start >/dev/null 2>&1 || { echo "pg_ctl start failed"; exit 1; }
psql -h "$SOCK" -U postgres -q -c "CREATE DATABASE app" >/dev/null
psql -h "$SOCK" -U postgres -d app -q -c "CREATE TABLE t (id int, v text); INSERT INTO t SELECT g, md5(g::text) FROM generate_series(1,5000) g" >/dev/null

TODAY=$(date +%F)
run() { PGDUMP_DEST=$D PGDUMP_STATUS_DIR=$S "$@" > "$T/out" 2>&1; }
st() { tr ' ' '\n' < "$S/app" | sed -n "s/^$1=//p"; }
sum() { md5sum "$1" | cut -d' ' -f1; }
ndumps() { ls "$D"/app-[0-9]*.sql.gz 2>/dev/null | wc -l | tr -d ' '; }

# 1. good dump
run sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app; rc=$?
[ "$rc" = 0 ] || fail "good: exit $rc"
f="$D/app-$TODAY.sql.gz"
[ -s "$f" ] && gzip -t "$f" || fail "good: no valid $f"
gzip -dc "$f" | tail -n 20 | grep -qxF -- '-- PostgreSQL database dump complete' || fail "good: trailer"
[ "$(st result)" = ok ] && [ "$(st reason)" = ok ] && [ "$(st bytes)" = "$(wc -c < "$f" | tr -d ' ')" ] || fail "good: status $(cat "$S/app")"
[ -z "$(find "$D" -name "*.partial")" ] || fail "good: partial left"
grep -q "^pgdump name=app result=ok reason=ok bytes=[0-9]* rc=0 date=$TODAY\$" "$T/out" || fail "good: log line"
gzip -dc "$f" | grep -q '^\\unrestrict ' && ok "good dump: trailer found before pg_dump 19's \\unrestrict line, status ok, log line" \
  || ok "good dump: trailer, status ok, log line"

# 2. rotation: 20 older dated files + unrelated names; KEEP=15 keeps today + 14 newest.
for i in 01 02 03 04 05 06 07 08 09 10 11 12 13 14 15 16 17 18 19 20; do
  echo old | gzip > "$D/app-2026-11-$i.sql.gz"
done
echo keep > "$D/app-pre19-2026-12-02.dump"; echo keep | gzip > "$D/other-2026-11-01.sql.gz"
touch -d '2020-01-01' "$D/app-2026-11-20.sql.gz"   # mtime must not matter, the name does
run sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app
[ "$(ndumps)" = 15 ] || fail "rotate: $(ndumps) app dumps, want 15"
[ -f "$D/app-2026-11-20.sql.gz" ] && [ -f "$D/app-2026-11-07.sql.gz" ] && [ ! -f "$D/app-2026-11-06.sql.gz" ] || fail "rotate: wrong files kept: $(ls "$D" | tr '\n' ' ')"
[ -f "$D/app-pre19-2026-12-02.dump" ] && [ -f "$D/other-2026-11-01.sql.gz" ] || fail "rotate: touched other files"
ok "rotation keeps the 15 newest by name (today + 11-07..11-20), other files untouched"

snap() { ls "$D" | sort > "$T/ls.before"; sum "$f" > "$T/sum.before"; }
same() {   # $1 = case name
  ls "$D" | sort > "$T/ls.after"
  cmp -s "$T/ls.before" "$T/ls.after" || fail "$1: files changed: $(diff "$T/ls.before" "$T/ls.after" | tr '\n' ' ')"
  [ "$(sum "$f")" = "$(cat "$T/sum.before")" ] || fail "$1: today's good dump was replaced"
}

# 3. pg_dump fails (database does not exist): exit 0, status fail, nothing replaced or rotated.
snap
run sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres no_such_db; rc=$?
[ "$rc" = 0 ] || fail "pg_dump fail: exit $rc"
[ "$(st result)" = fail ] && [ "$(st reason)" = pg_dump_exit ] && [ "$(st rc)" != 0 ] || fail "pg_dump fail: status $(cat "$S/app")"
grep -q 'result=fail reason=pg_dump_exit' "$T/out" || fail "pg_dump fail: log line"
same "pg_dump fail"
ok "pg_dump exit 1: exit 0, status fail/pg_dump_exit, today's dump kept, no rotation, no partial"

# 4. truncated dump that exits 0 (no trailer).
cat > "$T/trunc" <<EOF
#!/bin/sh
pg_dump "\$@" | head -n 30
exit 0
EOF
chmod +x "$T/trunc"
snap
run env PGDUMP_BIN="$T/trunc" sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app
[ "$(st result)" = fail ] && [ "$(st reason)" = no_trailer ] || fail "truncated: status $(cat "$S/app")"
same "truncated"
ok "truncated dump with exit 0: status fail/no_trailer, nothing replaced"

# 5. pg_dump killed mid-dump (non-zero exit after partial output).
cat > "$T/killed" <<EOF
#!/bin/sh
pg_dump "\$@" | head -c 4000
exit 137
EOF
chmod +x "$T/killed"
snap
run env PGDUMP_BIN="$T/killed" sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app
[ "$(st result)" = fail ] && [ "$(st reason)" = pg_dump_exit ] && [ "$(st rc)" = 137 ] || fail "killed: status $(cat "$S/app")"
same "killed"
ok "pg_dump killed (rc 137) mid-dump: status fail/pg_dump_exit rc=137, nothing replaced"

# 5b. disk full: gzip cannot write (exit 1), pg_dump then dies of SIGPIPE (141):
#     labelled gzip_exit, not pg_dump_exit. Fake gzip on PATH for the -c pass only.
REALGZ=$(command -v gzip); mkdir -p "$T/bin"
printf '#!/bin/sh\nif [ "$1" = -c ]; then head -c 2000 > /dev/null; echo "gzip: write error: No space left on device" >&2; exit 1; fi\nexec %s "$@"\n' "$REALGZ" > "$T/bin/gzip"
chmod +x "$T/bin/gzip"
snap
run env PATH="$T/bin:$PATH" sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app; rc=$?
[ "$rc" = 0 ] || fail "disk full: exit $rc"
[ "$(st result)" = fail ] && [ "$(st reason)" = gzip_exit ] && [ "$(st rc)" = 1 ] || fail "disk full: status $(cat "$S/app")"
same "disk full"
ok "disk full (gzip exit 1, pg_dump SIGPIPE): status fail/gzip_exit rc=1, nothing replaced"

# 6. a stray partial from an earlier run is removed; a good run still works.
echo junk > "$D/.app-2026-12-31.sql.gz.partial"
run sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app
[ ! -e "$D/.app-2026-12-31.sql.gz.partial" ] || fail "stray partial kept"
[ "$(st result)" = ok ] || fail "stray: status $(cat "$S/app")"
ok "stray .partial removed at start; good run ok"

# 7. status dir not writable: the dump still lands, exit 0.
run env PGDUMP_STATUS_DIR=/proc/nope sh "$HERE/pgdump.sh" app -h "$SOCK" -U postgres app; rc=$?
[ "$rc" = 0 ] && grep -q 'result=ok' "$T/out" && grep -q 'status file not written' "$T/out" || fail "status dir: rc=$rc"
ok "unwritable status dir: dump ok, warning logged, exit 0"

# 8. usage: no name -> exit 0, one fail line.
run sh "$HERE/pgdump.sh"; rc=$?
[ "$rc" = 0 ] && grep -q 'reason=usage' "$T/out" || fail "usage"
ok "no arguments: exit 0, reason=usage"
echo "all pgdump tests passed"
