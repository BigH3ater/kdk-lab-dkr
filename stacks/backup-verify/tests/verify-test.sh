#!/bin/sh
# Local test of verify.sh on a fake /dest tree: a full normal night must give
# zero problems AND zero warnings; then each case changes ONE thing and expects
# exactly one FAIL or WARN line (the cause and where to fix it), plus the
# Pushover retry / failure path and the Loki status line. Runs in the image
# verify uses (alpine, busybox ash); zstd is apk-added here (the container needs
# the Alpine mirror), apk, curl and wget are fakes on PATH, so nothing is
# installed by verify.sh and nothing is sent:
#
#   docker run --rm -v "$PWD/stacks:/w:ro" alpine:3.25.1@sha256:... /bin/sh /w/backup-verify/tests/verify-test.sh
#
# Exits non-zero on the first failed expectation.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
VERIFY=$HERE/verify.sh
command -v zstd >/dev/null 2>&1 || apk add --no-cache zstd >/dev/null 2>&1 || { echo "FAIL: apk add zstd"; exit 1; }
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
V=$T/dest
now=$(date +%s)
day() { date -u -d "@$((now - 86400 * $1))" +%F; }
D0=$(day 0); D1=$(day 1); D2=$(day 2); D3=$(day 3)
HOSTS="kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04"
TRAILER='-- PostgreSQL database dump complete'
fail() { echo "FAIL: $*"; echo "--- verify stdout:"; cat "$T/out"; echo "--- stderr:"; cat "$T/err"; exit 1; }
ok() { echo "ok   $*"; }
ago() { touch -d "@$((now - $2))" "$1"; }

# --- fakes: apk (no install), curl (Pushover; CURL_PLAN = HTTP code per call,
#     000 = no connection), wget (Loki; records the pushed body)
mkdir -p "$T/bin" "$T/curlbin"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/apk"
cat > "$T/bin/wget" <<EOF
#!/bin/sh
while [ \$# -gt 0 ]; do [ "\$1" = --post-data ] && { shift; printf '%s\n' "\$1" >> "$T/loki"; }; shift; done
exit 0
EOF
cat > "$T/curlbin/curl" <<EOF
#!/bin/sh
n=\$(( \$(cat "$T/curl.n" 2>/dev/null || echo 0) + 1 )); echo \$n > "$T/curl.n"
for a; do case \$a in message=*) printf '%s' "\${a#message=}" > "$T/msg.\$n" ;; priority=*) echo "\${a#priority=}" > "$T/prio.\$n" ;; esac; done
code=\$(echo "\${CURL_PLAN:-200}" | awk -F, -v n=\$n '{ print \$n }'); code=\${code:-200}
[ "\$code" = 000 ] && { printf 000; exit 7; }
printf '%s' "\$code"
EOF
chmod +x "$T/bin/"* "$T/curlbin/curl"
printf 'PUSHOVER_TOKEN=x\nPUSHOVER_USER=y\n' > "$T/pushover.env"

# dump DB HOST [trailer|notrailer]: a gzip pg dump of today with pg_dump 18's
# `\unrestrict` line after the trailer.
dump() {
  f=$V/$2/pgdump/$1-$D0.sql.gz; mkdir -p "$V/$2/pgdump"
  { echo "-- dump of $1"; echo "CREATE TABLE t (i int);"; head -c 2000 /dev/urandom | od -An | head -n 30
    [ "${3:-trailer}" = trailer ] && { echo "$TRAILER"; echo; echo '\unrestrict abc123'; }; } | gzip > "$f"
  echo "result=ok rc=0 reason=ok ts=$((now - 10000)) date=$D0 bytes=$(wc -c < "$f" | tr -d ' ') file=${f##*/}" > "$V/.pgdump-status/$1"
}
# archive SERIES DATE [PARTSIZE]: a real zstd stream cut into part-NNN-of-MMM.
archive() {
  head -c 6000 /dev/urandom | zstd -q -1 > "$T/stream"
  rm -f "$T"/sp.*
  split -b "${3:-2k}" -a 3 "$T/stream" "$T/sp."
  m=$(ls "$T"/sp.* | wc -l | tr -d ' '); i=0
  for p in $(ls "$T"/sp.* | sort); do
    i=$((i + 1)); mv "$p" "$V/offsite/$1-$2.tar.zst.part-$(printf %03d $i)-of-$(printf %03d "$m")"
  done
}
ost() {   # offsite status; args override key=value pairs
  rc=0 ts=$((now - 600)) passes=2 guard=ok last_ok=$((now - 600)) max_delete=56 stop="done" max_delete_hit=0 landed=sync
  for kv; do eval "$kv"; done
  echo "rc=$rc ts=$ts date=x passes=$passes guard=$guard last_ok=$last_ok max_delete=$max_delete stop=$stop max_delete_hit=$max_delete_hit landed=$landed" > "$V/.offsite-status"
}
landed() {   # landed SERIES DATE|none FIRST: rewrite one line
  grep -v "^$1 " "$V/.offsite-landed" > "$T/l"; echo "$1 $2 $3" >> "$T/l"; cat "$T/l" > "$V/.offsite-landed"
}
all_landed() { for s in $HOSTS 3d-prints; do landed "$s" "$1" "$D3"; done; }   # every series at DATE

# --- a normal night, as the stages leave it
fixture() {
  rm -rf "$V"; mkdir -p "$V/offsite" "$V/pve-templates" "$V/.pgdump-status"
  for h in $HOSTS; do mkdir -p "$V/$h"; ago "$V/$h/.last-backup" 10000; done
  for db in authelia immich tandoor; do dump "$db" kdk-dkr-dmz-01; done
  for db in jellystat wger; do dump "$db" kdk-dkr-01; done
  A=$V/kdk-dkr-dmz-01/appdata
  mkdir -p "$A/jellyseerr/db" "$A/wizarr" "$A/libreseerr" "$A/satisfactory-mods/SML" "$A/silo-backup"
  echo db > "$A/jellyseerr/db/db.sqlite3"; echo db > "$A/wizarr/database.db"; echo '{}' > "$A/libreseerr/config.json"
  echo mod > "$A/satisfactory-mods/SML/SML.uplugin"
  ca=$(date -u -d "@$((now - 93600))" +%Y-%m-%dT%H:%M:%S.051316069Z)   # 26 h ago: Silo's 04:00 set
  printf '{\n  "created_at": "%s",\n  "completed_at": "%s",\n  "files": []\n}\n' "$ca" "$ca" > "$A/silo-backup/manifest.json"
  mkdir -p "$V/kdk-mon-01/_docker-volumes/monitoring_grafana-data" "$V/kdk-mon-01/_docker-volumes/monitoring_alertmanager-data"
  echo g > "$V/kdk-mon-01/_docker-volumes/monitoring_grafana-data/grafana.db"
  ago "$V/kdk-mon-01/_docker-volumes/monitoring_grafana-data/grafana.db" 10800
  echo x > "$V/kdk-mon-01/_docker-volumes/monitoring_alertmanager-data/silences"
  mkdir -p "$V/kdk-dkr-01/_docker-volumes/dashboard_mealplan-data" "$V/kdk-dkr-01/_docker-volumes/network-sre-learning_progress-data"
  echo '{}' > "$V/kdk-dkr-01/_docker-volumes/dashboard_mealplan-data/thaw.json"
  ago "$V/kdk-dkr-01/_docker-volumes/dashboard_mealplan-data/thaw.json" 5000000   # months old: fine
  echo p > "$V/kdk-dkr-01/_docker-volumes/network-sre-learning_progress-data/progress.db"
  echo "date=$D0 ts=$((now - 9000)) guard=ok sets=7 parts=20 failed=none" > "$V/.pack-status"
  for s in $HOSTS 3d-prints; do archive "$s" "$D0"; archive "$s" "$D1"; done
  echo "vma" > "$V/pve-templates/vzdump-qemu-9000.vma.zst"
  echo "2027-01-01T03:16 mbp-dev" > "$V/.3d-prints-last-sync"
  ost
  { echo "# offsite.sh sync: series newest-complete-set-on-Proton first-seen"
    for s in $HOSTS 3d-prints; do echo "$s $D0 $D3"; done; } > "$V/.offsite-landed"
  ago "$V/.offsite-landed" 600
  echo "rc=0 ts=$((now - 300)) date=x passes=1 guard=ok last_ok=$((now - 300)) seed_start=$((now - 900000)) crashes=0" > "$V/.photos-status-proton"
  echo "rc=0 ts=$((now - 300)) date=x passes=1 guard=ok last_ok=$((now - 300)) seed_start=$((now - 900000)) crashes=0 db_rc=0 db_guard=ok db_last_ok=$((now - 300))" > "$V/.photos-status-b2"
}

# vrun [VAR=value ...]: run verify.sh; $T/out = stdout, $T/rc = exit code.
vrun() {
  rm -f "$T/loki" "$T/curl.n" "$T"/msg.* "$T"/prio.*
  env PATH="$T/bin:$T/curlbin:$PATH" VERIFY_DEST="$V" VERIFY_PUSHOVER_ENV="$T/pushover.env" \
    VERIFY_PUSH_SLEEP=0 LOKI_URL=http://loki.test NODE_NAME=kdk-dkr-01 "$@" sh "$VERIFY" > "$T/out" 2> "$T/err"
  echo $? > "$T/rc"
}
# one fail|warn TEXT: exactly one "- " line, it contains TEXT, and the run's
# outcome matches (fail: exit 1 + Pushover priority 1; warn: exit 0 + priority 0).
one() {
  n=$(grep -c '^- ' "$T/out")
  [ "$n" = 1 ] || fail "want exactly 1 line with '$2', got $n"
  grep -qF -- "$2" "$T/out" || fail "want '$2'"
  case $1 in
    fail) [ "$(cat "$T/rc")" = 1 ] && grep -q '^BACKUP VALIDATION FAILED:' "$T/out" && [ "$(cat "$T/prio.1")" = 1 ] || fail "not a FAIL run" ;;
    warn) [ "$(cat "$T/rc")" = 0 ] && grep -q '^BACKUP OK with warnings:' "$T/out" && [ "$(cat "$T/prio.1")" = 0 ] || fail "not a WARN run" ;;
  esac
}
clean() {
  [ "$(grep -c '^- ' "$T/out")" = 0 ] && [ "$(cat "$T/rc")" = 0 ] && grep -q '^BACKUP OK --' "$T/out" || fail "${1:-normal night}: not clean"
}

# 1. a normal night: zero problems, zero warnings, a quiet Pushover, Loki ok
fixture; vrun; clean
[ "$(cat "$T/curl.n")" = 1 ] && [ "$(cat "$T/prio.1")" = -1 ] || fail "normal night: Pushover calls/priority"
grep -q '"backup-verify status=ok problems=0 warnings=0 pushover=ok"' "$T/loki" || fail "normal night: Loki line $(cat "$T/loki")"
grep -q '"job":"backup-verify","host":"kdk-dkr-01"' "$T/loki" || fail "Loki labels"
# BackupVerifyMissing matches `status=(ok|warn) ` (with the space)
grep -qE 'status=(ok|warn) ' "$T/loki" || fail "Loki line no longer matches BackupVerifyMissing"
ok "normal night: 0 problems, 0 warnings (dumps with the trailer + \\unrestrict, 7 part sets zstd-tested, mirror copies, Silo set 26 h old, grafana.db 3 h, thaw.json months old), Pushover -1 once, Loki 'status=ok ... pushover=ok'"

# 2. pg dumps
fixture; rm "$V/kdk-dkr-dmz-01/pgdump/immich-$D0.sql.gz"; echo "result=ok rc=0 reason=ok ts=$((now - 90000)) date=$D1 bytes=1 file=x" > "$V/.pgdump-status/immich"; vrun
one fail "pgdump immich missing/empty ($D0; stack backup-dmz, service pgdump-immich; stacks/backup-dmz/pgdump.sh)"
fixture; dump tandoor kdk-dkr-dmz-01 notrailer; vrun
one fail "pgdump tandoor incomplete (no '$TRAILER' line at the end: pg_dump was cut short)"
fixture; f=$V/kdk-dkr-01/pgdump/wger-$D0.sql.gz; head -c 100 "$f" > "$T/cut"; cat "$T/cut" > "$f"; vrun
one fail "pgdump wger corrupt (gzip -dc failed)"
fixture; rm "$V/kdk-dkr-01/pgdump/jellystat-$D0.sql.gz"
echo "result=fail rc=0 reason=no_trailer ts=$((now - 9000)) date=$D0 bytes=0 file=jellystat-$D0.sql.gz" > "$V/.pgdump-status/jellystat"; vrun
one fail "pgdump jellystat: tonight's dump failed (reason=no_trailer rc=0), the older dumps are kept (stack backup-dkr-01, service pgdump-jellystat"
fixture; rm "$V/.pgdump-status/authelia"; vrun
one warn "pgdump authelia: no status file $V/.pgdump-status/authelia, though today's dump is valid"
fixture; echo "result=fail rc=1 reason=pg_dump_exit ts=$((now - 9000)) date=$D0 bytes=0 file=x" > "$V/.pgdump-status/wger"; vrun
one warn "pgdump wger: status says result=fail date=$D0 (reason=pg_dump_exit), though today's dump is valid: an earlier run today wrote it"
ok "pg dumps: missing / no trailer / truncated = FAIL; status fail + no dump = FAIL with the reason; valid dump + missing or failed status = WARN only"

# 3. the mirror (PR #744's copies), freshness, no Proton config
fixture; : > "$V/kdk-dkr-dmz-01/appdata/wizarr/database.db"; rm -r "$V/kdk-dkr-dmz-01/appdata/satisfactory-mods/SML"; vrun
one fail "mirror: missing or empty: kdk-dkr-dmz-01/appdata/wizarr/database.db kdk-dkr-dmz-01/appdata/satisfactory-mods/SML: the copy did not run, or its source moved (stacks/backup-dmz/stage.sh)"
fixture; rm "$V/kdk-mon-01/_docker-volumes/monitoring_alertmanager-data/silences"; vrun
one fail "mirror: missing or empty: kdk-mon-01/_docker-volumes/monitoring_alertmanager-data: the copy did not run, or its source moved (stacks/backup-collect/collect.sh)"
fixture; rm "$V/kdk-dkr-01/_docker-volumes/network-sre-learning_progress-data/progress.db"; vrun
one fail "(stacks/backup-dkr-01/stage.sh)"
fixture; ca=$(date -u -d "@$((now - 180000))" +%Y-%m-%dT%H:%M:%S.000000001Z)
printf '{"created_at": "%s", "completed_at": "%s"}\n' "$ca" "$ca" > "$V/kdk-dkr-dmz-01/appdata/silo-backup/manifest.json"; vrun
one warn "silo-backup: the newest complete Silo backup set finished 50h ago ($ca)"
fixture; echo '{"created_at": "x"}' > "$V/kdk-dkr-dmz-01/appdata/silo-backup/manifest.json"; vrun
one warn "silo-backup: completed_at 'none'"
fixture; ago "$V/kdk-mon-01/_docker-volumes/monitoring_grafana-data/grafana.db" 111600; vrun
one warn "grafana.db in the mirror last changed 31h ago"
fixture; mkdir -p "$V/kdk-dkr-04/backup/rclone"; echo x > "$V/kdk-dkr-04/backup/rclone/rclone.conf"; vrun
one fail "mirror: Proton config copy in the NAS mirror: $V/kdk-dkr-04/backup $V/kdk-dkr-04/backup/rclone/rclone.conf (collect and the stages"
fixture; mkdir -p "$V/kdk-dkr-02/app"; echo x > "$V/kdk-dkr-02/app/rclone.conf"; echo x > "$V/offsite/rclone.conf"; vrun
one fail "mirror: Proton config copy in the NAS mirror: $V/kdk-dkr-02/app/rclone.conf (collect"
ok "mirror: missing/empty copies = one FAIL per script to fix; Silo set 50 h / unreadable and grafana.db 31 h = WARN; a <host>/backup dir or an rclone.conf anywhere (not offsite/) = FAIL"

# 4. pack status (6.5 h old is normal: verify can end ~16Z)
fixture; echo "date=$D0 ts=$((now - 23400)) guard=ok sets=7 parts=20 failed=none" > "$V/.pack-status"; vrun; clean "pack status 6.5 h old"
fixture; rm "$V/.pack-status"; rm "$V"/offsite/kdk-dkr-02-"$D0".*; vrun
one fail "pack: no status file ($V/.pack-status): backup-offsite's pack service never ran on kdk-dkr-04"
fixture; echo "date=$D0 ts=$((now - 46800)) guard=ok sets=7 parts=20 failed=none" > "$V/.pack-status"; vrun
one fail "pack: status from $D0 (468"
fixture; echo "date=$D1 ts=$((now - 9000)) guard=ok sets=7 parts=20 failed=none" > "$V/.pack-status"; vrun
one fail "pack: status from $D1"
fixture; echo "date=$D0 ts=$((now - 9000)) guard=refused:empty-tree sets=0 parts=0 failed=none" > "$V/.pack-status"; rm "$V"/offsite/*-"$D0".*; vrun
one fail "pack: REFUSED empty-tree: nothing packed or rotated tonight"
fixture; echo "date=$D0 ts=$((now - 9000)) guard=ok sets=5 parts=18 failed=kdk-dkr-03:missing,3d-prints" > "$V/.pack-status"
rm "$V"/offsite/kdk-dkr-03-"$D0".* "$V"/offsite/3d-prints-"$D0".*; landed kdk-dkr-03 "$D1" "$D3"; vrun
one fail "pack: FAILED kdk-dkr-03:missing,3d-prints: no archive tonight for these"
ok "pack: 6.5 h old = fine; missing / 13 h / yesterday's / refused / failed= = ONE FAIL each (archive and landing lines for those skipped)"

# 5. tonight's archives
fixture; rm "$V/offsite/kdk-dkr-01-$D0.tar.zst.part-002-of-003"; vrun
one fail "archive kdk-dkr-01-$D0 incomplete (2 of 003 parts in /dest/offsite"
fixture; p=$V/offsite/kdk-dkr-dmz-01-$D0.tar.zst.part-002-of-003; head -c 500 "$p" > "$T/cut"; cat "$T/cut" > "$p"; vrun
one fail "archive kdk-dkr-dmz-01-$D0 corrupt (zstd -t of the joined parts failed"
fixture; rm "$V"/offsite/kdk-mon-01-"$D0".*; vrun
one fail "archive kdk-mon-01-$D0 missing/empty in /dest/offsite, though pack reports no failure"
fixture; rm "$V"/offsite/3d-prints-"$D0".*; head -c 3000 /dev/urandom | zstd -q > "$V/offsite/3d-prints-$D0.tar.zst"; vrun; clean "old single 3d-prints"
ok "archives: a missing part = incomplete, a truncated part = corrupt (zstd -t of the joined stream), a missing set = FAIL; the old single file is accepted"

# 6. offsite status and the landing record
fixture; ost rc=10 stop=budget passes=14 last_ok=$((now - 90000)); vrun
one warn "offsite: not fully in sync tonight (rclone exit=10 after 14 passes, stop=budget), last clean night 25h ago"
fixture; ost rc=10 stop=budget passes=14 last_ok=$((now - 300000)); vrun
one fail "offsite: rclone exit=10 after 14 passes, stop=budget, no clean night for 3d"
# what offsite.sh really writes on these nights: landed=carry, last night's dates
fixture; ost rc=1 stop=fast passes=3 landed=carry; all_landed "$D1"; vrun
one fail "offsite: 3 fast rclone failures in a row that moved nothing (last exit 1): the Proton session is dead, Proton's API is down"
fixture; ost rc=7 stop=fatal max_delete_hit=1; vrun
one fail "offsite: delete limit hit (rclone exit 7, more than 56 deletes pending"
fixture; ost rc=7 stop=fatal max_delete_hit=0 landed=carry; all_landed "$D1"; vrun
one fail "offsite: rclone fatal error (exit 7, not the delete limit"
fixture; ost rc=10 stop=budget passes=14 last_ok=$((now - 90000)) landed=list-failed; all_landed "$D1"; vrun
one warn "offsite: not fully in sync tonight (rclone exit=10 after 14 passes, stop=budget; per-host Proton age not checked tonight: the listing after the last pass failed)"
fixture; ost rc=1 stop=fast passes=3 landed=carry; all_landed "$D1"; landed kdk-dkr-02 "$D3" "$D3"; vrun
[ "$(grep -c '^- ' "$T/out")" = 2 ] && grep -qF "offsite: no new archive set on Proton for 3+ nights: kdk-dkr-02 (newest $D3, 3 nights) (dates carried from an earlier night: landed=carry)" "$T/out" || fail "carried 3+ nights"
fixture; ost rc=90 passes=0 stop=budget landed=carry; vrun
one fail "offsite: no rclone pass ran (rc=90, stop=budget)"
fixture; echo "rc=7 ts=$((now - 600)) date=x passes=1 guard=ok last_ok=0 max_delete=56" > "$V/.offsite-status"; vrun
one fail "offsite: rclone exit 7 (fatal: the delete limit or another fatal error"
fixture; echo "rc=10 ts=$((now - 600)) date=x" > "$V/.offsite-status"; vrun
one fail "offsite: rclone exit=10 after ? passes, no clean night on record"
fixture; ost guard=refused:offsite:pack-stale; vrun
one fail "offsite: REFUSED offsite:pack-stale (left out tonight"
fixture; ost ts=$((now - 30000)); vrun
one fail "offsite: status stale (300"
fixture; rm "$V/.offsite-landed"; vrun
one warn "offsite: no landing record"
fixture; landed kdk-dkr-dmz-01 "$D1" "$D3"; vrun
one warn "offsite: tonight's set not on Proton yet: kdk-dkr-dmz-01 (newest $D1) (retried the next night; FAIL after 3 nights)"
fixture; landed kdk-dkr-dmz-01 "$D2" "$D3"; landed 3d-prints none "$D0"; vrun
one warn "offsite: tonight's set not on Proton yet: kdk-dkr-dmz-01 (newest $D2), 3d-prints (newest none yet)"
fixture; landed kdk-dkr-dmz-01 "$D3" "$D3"; landed kdk-dkr-02 none "$D2"; vrun
one fail "offsite: no new archive set on Proton for 3+ nights: kdk-dkr-dmz-01 (newest $D3, 3 nights), kdk-dkr-02 (newest none yet, 3 nights)"
fixture; grep -v '^kdk-dkr-04 ' "$V/.offsite-landed" > "$T/l"; cat "$T/l" > "$V/.offsite-landed"; vrun
one warn "offsite: tonight's set not on Proton yet: kdk-dkr-04 (not recorded yet)"
ok "offsite: exit 10 = WARN while the last clean night is < 3 d, else FAIL; fast stop / exit 7 (limit, other, old status) / refused / stale / no pass = FAIL; landing 1-2 nights behind = WARN, 3+ = FAIL, one line each; carried dates (carry / list-failed) add no WARN, a carried 3+ FAIL says so"

# 7. Pushover: retries, a lost page is visible, long messages fit
fixture; ost rc=1 stop=fast; vrun CURL_PLAN=500,500,500
[ "$(cat "$T/curl.n")" = 3 ] && grep -q 'Pushover send FAILED (http=500 curl_rc=0 after 3 tries)' "$T/err" || fail "500 x3: $(cat "$T/curl.n") calls"
grep -q '"backup-verify status=fail problems=1 warnings=0 pushover=failed"' "$T/loki" && [ "$(cat "$T/rc")" = 1 ] || fail "500 x3: Loki/rc $(cat "$T/loki")"
fixture; vrun CURL_PLAN=000,200
[ "$(cat "$T/curl.n")" = 2 ] && grep -q 'pushover=ok' "$T/loki" && [ ! -s "$T/err" ] || fail "000,200: $(cat "$T/curl.n") calls, $(cat "$T/loki")"
fixture; vrun CURL_PLAN=400
[ "$(cat "$T/curl.n")" = 1 ] && grep -q 'http=400 .* after 1 tries' "$T/err" && grep -q 'status=ok .*pushover=failed' "$T/loki" || fail "400: $(cat "$T/curl.n") calls"
fixture; vrun CURL_PLAN=429,503,200
[ "$(cat "$T/curl.n")" = 3 ] && grep -q 'pushover=ok' "$T/loki" || fail "429,503,200"
fixture; vrun PATH="$T/bin:$PATH"
grep -q 'Pushover not sent: no curl' "$T/err" && grep -q 'status=ok .*pushover=failed' "$T/loki" && [ "$(cat "$T/rc")" = 0 ] || fail "no curl: $(cat "$T/err")"
fixture; for h in $HOSTS; do rm "$V/$h/.last-backup"; done; rm "$V"/kdk-dkr-01/pgdump/*; rm "$V"/kdk-dkr-dmz-01/pgdump/*
rm "$V"/offsite/*-"$D0".*; echo "date=$D0 ts=$((now - 9000)) guard=ok sets=0 parts=0 failed=none" > "$V/.pack-status"; vrun
np=$(grep -c '^- ' "$T/out"); len=$(wc -c < "$T/msg.1" | tr -d ' ')
[ "$np" -ge 15 ] && [ "$len" -le 1024 ] && grep -q '^(+[0-9]* more lines: docker logs backup-verify-verify-1 on kdk-dkr-01)$' "$T/msg.1" || fail "long message: $np lines, $len chars"
ok "Pushover: HTTP 500 retried 3x then pushover=failed in Loki + stderr (exit unchanged); 000 and 429/503 retried until 200; 400 not retried; no curl = failed; $np lines -> a $len-char message with a '+N more lines' note"

echo "all verify tests passed"
