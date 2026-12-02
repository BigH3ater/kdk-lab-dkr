#!/bin/sh
# Offline test of scripts/pg-major-migrate.sh phase-B guards: a stub `docker` on PATH
# logs every call, PGMIG_TEST_ROOT points every host path into a temp dir.
# Proves a stray B exits non-zero BEFORE any docker call (no stop, no DROP).
# usage: sh scripts/tests/test_pg_major_migrate.sh
set -u
here=$(cd "$(dirname "$0")" && pwd); SCRIPT=$here/../pg-major-migrate.sh
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
IMG=postgres:19.0-alpine@sha256:cac45fb483caee3668946088a1c0532db89d5285c28dbfeac889b4068296e06f
D=2026-12-02; LOG=$T/docker.log
mkdir -p "$T/bin" "$T/opt/kdk-lab/stacks/tandoor/stacks/tandoor" "$T/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump" "$T/root/pg19-tandoor"
printf 'public.a|1\npublic.b|2\n' > "$T/counts"
cat > "$T/bin/docker" <<EOF
#!/bin/sh
echo "docker \$*" >> "$LOG"
case "\$*" in
  *"show server_version"*) echo 19.0 ;;
  *"postgres --version"*) echo "postgres (PostgreSQL) 19.0" ;;
  *"SELECT count(*) FROM information_schema"*) cat "$T/nuser" ;;
  *xpath*) cat "$T/counts" ;;
esac
EOF
chmod +x "$T/bin/docker"
W=$T/root/pg19-tandoor; fail=0
run() {  # name, expected rc, must-not-match regex for the docker log ('' = log must be empty)
  : > "$LOG"
  PATH="$T/bin:$PATH" PGMIG_TEST_ROOT=$T sh "$SCRIPT" tandoor B "$D" "$IMG" > "$T/out" 2>&1; rc=$?
  ok=yes; [ "$rc" = "$2" ] || ok=no
  if [ -z "$3" ]; then [ -s "$LOG" ] && ok=no; else grep -qE "$3" "$LOG" && ok=no; fi
  if [ $ok = yes ]; then echo "ok   $1 (rc=$rc, docker calls=$(wc -l < "$LOG"))"
  else echo "FAIL $1 (rc=$rc, want $2)"; sed 's/^/     /' "$T/out" "$LOG"; fail=1; fi
}
cp "$T/counts" "$W/before.txt"                       # tonight's state: before.txt exists, no marker
run "B without a phase-A marker"            3 ''
echo 2026-11-30 > "$W/phase-a-done"
run "B with a marker for another date"      3 ''
echo "$D" > "$W/phase-a-done"; echo 18 > "$W/cur-major"
run "B without the dump for the date"       3 ''
echo dump > "$T/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump/tandoor-pre19-$D.dump"
run "B without the parked dir"              3 ''
mkdir -p "$T/opt/kdk-lab/tandoor/postgres.pg18-$D"
echo 5 > "$T/nuser"
run "B against a db that already has tables" 3 "DROP DATABASE"
grep -q "SELECT count" "$LOG" || { echo "FAIL tables check never ran"; fail=1; }
echo 0 > "$T/nuser"
run "B on a fresh cluster (happy path)"     0 'no-such-call'
grep -q 'DROP DATABASE' "$LOG" || { echo "FAIL happy path never reached the restore"; fail=1; }
[ -e "$W/phase-b-done-$D" ] && [ ! -e "$W/phase-a-done" ] || { echo "FAIL marker not renamed"; fail=1; }
run "second B after a completed B"          3 ''
exit $fail
