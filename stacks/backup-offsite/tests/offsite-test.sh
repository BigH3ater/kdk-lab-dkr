#!/bin/sh
# Local test of offsite.sh with the real rclone binary and a LOCAL directory as
# "proton-crypt:" (a test rclone.conf with an alias remote of that name, in a temp
# dir): the guard, the filters (parts in, old single-file archives left out but
# deleted once gone locally, partials / staging / host trees never shipped), the
# delete limit (and telling its exit 7 from other fatal ones), last_ok only on a
# clean night, the pass loop (exit 10 retried, 7 not, fast failures that moved
# nothing bounded, the wall-clock budget, the timeout backstop), the landing
# record (sync / one listing / carry) and the status line verify reads. No
# network, no real config, nothing touches Proton.
#
#   docker run --rm --network none -v "$PWD/stacks/backup-offsite:/w:ro" --entrypoint /bin/sh \
#     rclone/rclone:1.76.1@sha256:... /w/tests/offsite-test.sh
#
# Exits non-zero on the first failed expectation.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
D=$T/data; R=$T/remote; MI=$T/mountinfo; O=$D/offsite
now=$(date +%s)
day() { date -u -d "@$((now - 86400 * $1))" +%F; }
D0=$(day 0); D1=$(day 1); D2=$(day 2); D3=$(day 3)
printf '[proton-crypt]\ntype = alias\nremote = %s\n' "$R" > "$T/rclone.conf"
fail() { echo "FAIL: $*"; echo "--- offsite.sh output:"; cat "$T/out"; exit 1; }
ok() { echo "ok   $*"; }
mi() { echo "100 1 0:50 /dkr $D rw,noatime - $1 172.16.30.2:/mnt/tankz3/backup rw" > "$MI"; }
run() { OFFSITE_DATA=$D OFFSITE_RCLONE_CONFIG=$T/rclone.conf OFFSITE_MOUNTINFO=$MI OFFSITE_FAIL_SLEEP=0 "$@" sh "$HERE/offsite.sh" > "$T/out" 2>&1; }
st() { tr ' ' '\n' < "$D/.offsite-status" | sed -n "s/^$1=//p"; }
has() { [ -f "$R/$1" ]; }
pack_status() { echo "date=$D0 ts=${1:-$now} guard=${2:-ok} sets=${3:-3} parts=4 failed=none" > "$D/.pack-status"; }
snap() { find "$1" -type f -exec stat -c '%n %s %Y' {} + 2>/dev/null | sort; }
lnd() { awk -v s="$1" '$1 == s { print $2 }' "$D/.offsite-landed"; }

# Local tree as the first night after the change: D0 in parts, D1/D2 old singles.
mkdir -p "$O" "$D/pve-templates" "$D/kdk-dkr-01/pgdump" "$D/kdk-dkr-dmz-01/pgdump" "$D/kdk-dkr-01/hermes" "$D/.pack-tmp" "$R"
for s in kdk-dkr-01 kdk-dkr-dmz-01 3d-prints; do
  for d in "$D2" "$D1"; do echo "$s $d single" > "$O/$s-$d.tar.zst"; done
done
for i in 1 2 3; do echo "dkr-01 part $i" > "$O/kdk-dkr-01-$D0.tar.zst.part-00$i-of-003"; done
echo "dmz part" > "$O/kdk-dkr-dmz-01-$D0.tar.zst.part-001-of-001"
echo "cad part" > "$O/3d-prints-$D0.tar.zst.part-001-of-001"
echo half > "$O/.kdk-dkr-01-$D1.tar.zst.partial"; echo staged > "$D/.pack-tmp/p.aaa"
echo secret-ish > "$D/kdk-dkr-01/hermes/state.db"; echo x > "$D/.photos-state"
# pgdump.sh's in-flight file and status dir, and a pgdump/ under another host dir
mkdir -p "$D/.pgdump-status" "$D/kdk-dkr-02/pgdump"; echo result=ok > "$D/.pgdump-status/wger"
echo half | gzip > "$D/kdk-dkr-01/pgdump/.wger-$D0.sql.gz.partial"; echo x > "$D/kdk-dkr-01/pgdump/stray.partial"
echo other | gzip > "$D/kdk-dkr-02/pgdump/other-$D0.sql.gz"
for db in wger jellystat; do for d in "$D1" "$D0"; do echo "$db $d" | gzip > "$D/kdk-dkr-01/pgdump/$db-$d.sql.gz"; done; done
for db in authelia immich; do for d in "$D1" "$D0"; do echo "$db $d" | gzip > "$D/kdk-dkr-dmz-01/pgdump/$db-$d.sql.gz"; done; done
echo vma > "$D/pve-templates/vzdump-qemu-9000.vma.zst"
# "Proton" as it is now: D3/D2/D1 singles, except the DMZ D1 one that never landed,
# plus an older dump that rotated out locally.
mkdir -p "$R/offsite" "$R/kdk-dkr-01/pgdump"
for s in kdk-dkr-01 kdk-dkr-dmz-01 3d-prints; do
  for d in "$D3" "$D2" "$D1"; do cp "$O/$s-$d.tar.zst" "$R/offsite/" 2>/dev/null || echo "$s $d single" > "$R/offsite/$s-$d.tar.zst"; done
done
rm "$R/offsite/kdk-dkr-dmz-01-$D1.tar.zst"
echo old | gzip > "$R/kdk-dkr-01/pgdump/wger-$D3.sql.gz"
# Old-format status (before this change): no last_ok.
echo "rc=10 ts=$((now - 80000)) date=2027-01-01T11:57:56+00:00" > "$D/.offsite-status"

# 1. transition night
mi nfs4; pack_status; run env
[ "$(st rc)" = 0 ] && [ "$(st guard)" = ok ] && [ "$(st passes)" = 1 ] || fail "transition: $(cat "$D/.offsite-status")"
for i in 1 2 3; do has "offsite/kdk-dkr-01-$D0.tar.zst.part-00$i-of-003" || fail "part $i not shipped"; done
has "offsite/kdk-dkr-dmz-01-$D0.tar.zst.part-001-of-001" && has "offsite/3d-prints-$D0.tar.zst.part-001-of-001" || fail "D0 parts"
! has "offsite/kdk-dkr-dmz-01-$D1.tar.zst" || fail "the old single that never landed was uploaded"
has "offsite/kdk-dkr-01-$D1.tar.zst" && has "offsite/kdk-dkr-dmz-01-$D2.tar.zst" || fail "old singles still local were deleted on the remote"
! has "offsite/kdk-dkr-01-$D3.tar.zst" && ! has "offsite/3d-prints-$D3.tar.zst" && ! has "kdk-dkr-01/pgdump/wger-$D3.sql.gz" || fail "remote-only old files not deleted"
[ -z "$(find "$R" -name '.*' -o -name 'p.aaa' -o -name 'state.db' -o -name '.photos-state' -o -name '.pack-status' -o -name '*.partial' -o -name wger -o -path '*kdk-dkr-02*')" ] || fail "shipped: $(find "$R" -name '.*' -o -name 'p.aaa' -o -name 'state.db' -o -name '*.partial' -o -path '*kdk-dkr-02*')"
has "kdk-dkr-dmz-01/pgdump/immich-$D0.sql.gz" && has "pve-templates/vzdump-qemu-9000.vma.zst" || fail "dumps / template"
grep -q '^offsite pass 1: rclone exit=0 secs=[0-9]* moved=1$' "$T/out" && grep -q '^offsite rclone exit=0 passes=1 secs=[0-9]* guard=ok max_delete=[0-9]* stop=done landed=sync$' "$T/out" || fail "log lines"
[ "$(st stop)" = "done" ] && [ "$(st max_delete_hit)" = 0 ] && [ "$(st landed)" = sync ] || fail "status fields: $(cat "$D/.offsite-status")"
# landing record from the clean sync: tonight's local part sets, no listing
[ "$(lnd kdk-dkr-01)" = "$D0" ] && [ "$(lnd kdk-dkr-dmz-01)" = "$D0" ] && [ "$(lnd 3d-prints)" = "$D0" ] || fail "landed (sync): $(cat "$D/.offsite-landed")"
grep -q "^kdk-dkr-01 $D0 $D0$" "$D/.offsite-landed" || fail "landed first-seen: $(cat "$D/.offsite-landed")"
# max_delete: (5 parts + 4 dumps dated D0 + 5) x (3 missed: no last_ok yet + 2) = 70
[ "$(st max_delete)" = 70 ] && [ "$(st last_ok)" -ge "$now" ] || fail "max_delete/last_ok: $(cat "$D/.offsite-status")"
ok "transition: D0 parts + dumps + template shipped; the never-landed old single not retried; local old singles kept remote; remote-only D3 files deleted; partial/staging/host tree/dot files, pgdump partials, .pgdump-status and another host's pgdump/ never shipped; max_delete=70; last_ok set; landing record = tonight's sets (sync, no listing)"

# 2. the next night: last_ok fresh -> missed 0 -> (9 + 5) x 2 = 28
run env; [ "$(st max_delete)" = 28 ] && [ "$(st rc)" = 0 ] || fail "steady max_delete: $(cat "$D/.offsite-status")"
ok "steady state: max_delete = (files dated tonight + 5) x 2 = 28"

# 3. once pack rotates an old single out locally, sync deletes it remotely
rm "$O/kdk-dkr-01-$D2.tar.zst"; run env
! has "offsite/kdk-dkr-01-$D2.tar.zst" && [ "$(st rc)" = 0 ] || fail "rotated single not deleted remotely"
ok "an old single rotated out locally is deleted on the remote"

# 4. GUARD: /data is not NFS -> no rclone run, remote untouched, rc=90
snap "$R" > "$T/before"; mv "$O" "$T/offsite-away"; mkdir "$O"; mi ext4; run env
[ "$(st rc)" = 90 ] && [ "$(st guard)" = "refused:not-nfs:ext4" ] && [ "$(st passes)" = 0 ] || fail "not-nfs: $(cat "$D/.offsite-status")"
snap "$R" | cmp -s "$T/before" - || fail "not-nfs: remote changed"
! grep -q 'offsite pass' "$T/out" || fail "not-nfs: rclone ran"
: > "$MI"; run env; [ "$(st guard)" = "refused:not-nfs:none" ] || fail "no mountinfo line"
ok "/data not NFS (local offsite/ emptied too): no rclone run, rc=90 guard=refused:not-nfs:*, remote untouched"

# 5. GUARD: NFS, but tonight's pack produced nothing / is stale / refused / missing:
#    the remote archives are kept, the dumps and template still sync
mi nfs4
for case in "empty|$now|ok|0|offsite:pack-empty" "stale|$((now - 30000))|ok|3|offsite:pack-stale" \
  "refused|$now|refused:not-nfs:ext4|0|offsite:pack-refused.not-nfs.ext4" "missing|||0|offsite:no-pack-status"; do
  IFS='|' read -r name ts g sets want <<EOF
$case
EOF
  if [ "$name" = missing ]; then rm -f "$D/.pack-status"; else pack_status "$ts" "$g" "$sets"; fi
  echo "new $name" | gzip > "$D/kdk-dkr-01/pgdump/wger-new-$name.sql.gz"
  run env
  [ "$(st guard)" = "refused:$want" ] && [ "$(st rc)" = 0 ] || fail "pack $name: $(cat "$D/.offsite-status")"
  has "offsite/kdk-dkr-01-$D0.tar.zst.part-001-of-003" && has "offsite/3d-prints-$D1.tar.zst" || fail "pack $name: remote archives deleted"
  has "kdk-dkr-01/pgdump/wger-new-$name.sql.gz" || fail "pack $name: dumps not synced"
done
ok "pack empty / stale / refused / missing: offsite/ left out (remote archives kept), dumps still sync, guard names the reason"

# 6. GUARD: a pgdump dir emptied -> its remote dumps kept, the rest syncs
for i in 1 2 3; do echo "dkr-01 part $i" > "$O/kdk-dkr-01-$D0.tar.zst.part-00$i-of-003"; done
echo "dmz part" > "$O/kdk-dkr-dmz-01-$D0.tar.zst.part-001-of-001"; echo "cad part" > "$O/3d-prints-$D0.tar.zst.part-001-of-001"
pack_status; mkdir "$T/dmz-away"; mv "$D/kdk-dkr-dmz-01/pgdump/"* "$T/dmz-away/"; lo=$(st last_ok); sleep 1; run env
[ "$(st guard)" = "refused:kdk-dkr-dmz-01-pgdump:empty" ] && [ "$(st rc)" = 0 ] || fail "pgdump empty: $(cat "$D/.offsite-status")"
has "kdk-dkr-dmz-01/pgdump/immich-$D0.sql.gz" || fail "pgdump empty: remote dumps deleted"
[ "$(st last_ok)" = "$lo" ] || fail "pgdump empty: rc=0 with a refused source moved last_ok ($lo -> $(st last_ok))"
! has "offsite/kdk-dkr-01-$D1.tar.zst" || fail "pgdump empty: the rest did not sync (D1 single still remote)"
mv "$T/dmz-away/"* "$D/kdk-dkr-dmz-01/pgdump/"
ok "a pgdump dir emptied: left out (remote dumps kept), guard=refused:kdk-dkr-dmz-01-pgdump:empty, the rest synced, last_ok NOT moved"
# 6b. a status with guard= and last_ok=0 never bootstraps last_ok from rc=0
#     (the reviewer's night: rc=0 guard=refused:offsite:no-pack-status last_ok=0)
echo "rc=0 ts=$((now - 3600)) date=x passes=1 guard=refused:offsite:no-pack-status last_ok=0 max_delete=70" > "$D/.offsite-status"
mv "$D/.pack-status" "$T/ps-away"; run env
[ "$(st last_ok)" = 0 ] && [ "$(st max_delete)" = 25 ] || fail "refused twice: $(cat "$D/.offsite-status")"
mv "$T/ps-away" "$D/.pack-status"; pack_status
ok "refused + rc=0 twice in a row: last_ok stays 0, the delete limit still counts 3 missed nights ((0 + 5) x 5 = 25 with no pack status)"

# 7. DELETE LIMIT: 12 remote-only dumps, limit 5 -> rclone exit 7, one pass, at
#    most 5 deleted, the upload done; status for verify
for i in 01 02 03 04 05 06 07 08 09 10 11 12; do echo o | gzip > "$R/kdk-dkr-01/pgdump/jellystat-2026-11-$i.sql.gz"; done
echo "dkr-01 part 3 v2" > "$O/kdk-dkr-01-$D0.tar.zst.part-003-of-003"
run env OFFSITE_MAX_DELETE=5 OFFSITE_MAX_PASSES=4
[ "$(st rc)" = 7 ] && [ "$(st passes)" = 1 ] && [ "$(st max_delete)" = 5 ] && [ "$(st max_delete_hit)" = 1 ] && [ "$(st stop)" = fatal ] || fail "max-delete: $(cat "$D/.offsite-status")"
[ "$(st landed)" = list ] && grep -q "^kdk-dkr-01 $D0 " "$D/.offsite-landed" || fail "max-delete: landing not listed: $(cat "$D/.offsite-status")"
left=$(find "$R/kdk-dkr-01/pgdump" -name 'jellystat-2026-11-*' | wc -l | tr -d ' ')
[ "$left" -ge 7 ] || fail "max-delete: deleted $((12 - left)) > 5"
grep -q 'part 3 v2' "$R/offsite/kdk-dkr-01-$D0.tar.zst.part-003-of-003" || fail "max-delete: upload not done"
ok "delete limit 5 with 12 pending: rclone exit 7, max_delete_hit=1, 1 pass (no retry), $((12 - left)) deleted, tonight's upload done, landing listed"
run env; [ "$(st rc)" = 0 ] || fail "after limit: rc=$(st rc)"

# 8-11. The pass loop, with a fake rclone first on PATH (scripted exit per sync
# call: 10 = pass cap, fail = exit 1 at once, hang = sleep past the backstop,
# real = the real rclone); it also records each call's arguments.
REAL=$(command -v rclone); mkdir -p "$T/bin"
cat > "$T/bin/rclone" <<EOF
#!/bin/sh
n=\$(( \$(cat "$T/calls" 2>/dev/null || echo 0) + 1 )); echo \$n > "$T/calls"
echo "\$*" > "$T/args.\$n"
case \$(echo "\$PLAN" | cut -d, -f\$n) in
  10) exit 10 ;;
  2) exit 2 ;;
  fail) exit 1 ;;
  failmoved) echo "2027/01/02 01:49:17 NOTICE:    1.000 MiB / 3.000 MiB, 33%, 0 B/s, ETA -"; exit 1 ;;
  failzero) echo "2027/01/02 01:49:17 NOTICE:           0 B / 3.000 MiB, 0%, 0 B/s, ETA -"; exit 1 ;;
  7) echo "2027/01/02 01:49:17 ERROR : Couldn't decrypt ..."; exit 7 ;;
  hang) exec sleep 30 ;;   # exec: the pass pipe closes when timeout kills it, as with rclone
  *) exec "$REAL" "\$@" ;;
esac
EOF
chmod +x "$T/bin/rclone"
fake() { rm -f "$T/calls" "$T"/args.*; plan=$1; shift; run env PATH="$T/bin:$PATH" PLAN="$plan" "$@"; }
echo new > "$O/kdk-dkr-01-$D0.tar.zst.part-002-of-003"

# 8. exit 10 twice, then in sync; flags of a pass
fake 10,10,real
[ "$(st rc)" = 0 ] && [ "$(st passes)" = 3 ] || fail "10,10,real: $(cat "$D/.offsite-status")"
a=" $(cat "$T/args.1") "
for fl in "sync $D proton-crypt:" "--config $T/rclone.conf" "--transfers 1" "--checkers 4" "--retries 1" \
  "--low-level-retries 10" "--max-duration 600s" "--max-delete 28" "--protondrive-replace-existing-draft=true" \
  "--filter - /offsite/.*" "--filter - *.partial" "--filter + /offsite/*.tar.zst.part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]" \
  "--filter - /*/pgdump/.*" "--filter + /kdk-dkr-01/pgdump/**" "--filter + /kdk-dkr-dmz-01/pgdump/**" "--filter - **"; do
  case $a in *" $fl "*) ;; *) fail "pass args: missing '$fl' in$a" ;; esac
done
case $a in *"/*/pgdump/**"*) fail "pass args: the any-host pgdump include is back" ;; esac
[ "$(grep -c '^offsite pass [0-9]*: rclone exit=' "$T/out")" = 3 ] || fail "pass lines"
ok "exit 10, 10, then 0: 3 passes, rc=0; each pass --transfers 1 --retries 1 --max-duration 600s --max-delete 28, the filters"

# 9. the budget is wall clock: a pass's cap is what is left MINUS the reserve for
#    the worst case of that pass (grace + 60 s KILL) and the listing (+ 30 s);
#    < 120 s = no pass; OFFSITE_MAX_PASSES caps the count (exit 10 comes back at
#    once here). Default reserve 300+60+180+30 = 570: 690 s budget = 120 s cap.
fake 10,real OFFSITE_BUDGET_SECS=592 OFFSITE_KILL_GRACE=1 OFFSITE_LIST_SECS=1
grep -q -- '--max-duration 500s ' "$T/args.1" && [ "$(st passes)" = 2 ] && [ "$(st rc)" = 0 ] || fail "budget clip: $(cat "$T/args.1")"
fake 10,real OFFSITE_BUDGET_SECS=690
grep -q -- '--max-duration 120s ' "$T/args.1" && [ "$(st passes)" = 2 ] || fail "budget 690: $(cat "$T/args.1")"
fake 10,10 OFFSITE_BUDGET_SECS=689
[ "$(st passes)" = 0 ] && [ "$(st rc)" = 90 ] && [ "$(st stop)" = budget ] && [ ! -e "$T/calls" ] || fail "budget < 120: $(cat "$D/.offsite-status")"
fake 10,10,10,real OFFSITE_MAX_PASSES=3
[ "$(st passes)" = 3 ] && [ "$(st rc)" = 10 ] || fail "max passes: $(cat "$D/.offsite-status")"
grep -q '^offsite rclone exit=10 passes=3 ' "$T/out" || fail "max passes: final line"
[ "$(st stop)" = passes ] && [ "$(st landed)" = list ] && grep -q '^lsf proton-crypt:offsite ' "$T/args.4" || fail "max passes: landing listing: $(cat "$D/.offsite-status")"
ok "wall-clock budget: cap = budget - elapsed - reserve (500 s of 592 with a 92 s reserve, 120 s of 690 with the default 570); < 120 s = no pass; 3 passes max -> rc=10 stop=passes, then ONE lsf of proton-crypt:offsite"

# 10. fast failures: exit 1 at once, nothing moved, three times -> stop (no login
#     storm), and no listing after (the session is likely dead)
fake fail,failzero,fail,fail,fail OFFSITE_MAX_PASSES=15
[ "$(st rc)" = 1 ] && [ "$(st passes)" = 3 ] && [ "$(st stop)" = fast ] && [ "$(st landed)" = carry ] || fail "fast fail: $(cat "$D/.offsite-status")"
grep -q '^offsite: 3 fast failures in a row, stopping$' "$T/out" && [ "$(cat "$T/calls")" = 3 ] || fail "fast fail log / extra rclone call"
fake fail,10,fail,real
[ "$(st rc)" = 0 ] && [ "$(st passes)" = 4 ] || fail "fail,10,fail,real: $(cat "$D/.offsite-status")"
fake failmoved,failmoved,failmoved,failmoved,real OFFSITE_MAX_PASSES=15
[ "$(st rc)" = 0 ] && [ "$(st passes)" = 5 ] || fail "failmoved x4: $(cat "$D/.offsite-status")"
grep -q '^offsite pass 1: rclone exit=1 secs=[0-9]* moved=1$' "$T/out" || fail "moved=1 log"
ok "3 fast failures that moved nothing stop the night (stop=fast, no listing); an exit 10, or a short pass that moved bytes, resets the count"

# 11. the timeout backstop kills a pass that ignores --max-duration; the next runs
fake hang,real OFFSITE_PASS_SECS=1 OFFSITE_KILL_GRACE=1 OFFSITE_BUDGET_SECS=400
grep -q '^offsite pass 1: rclone exit=143 secs=[0-9]* moved=0$' "$T/out" && [ "$(st rc)" = 0 ] && [ "$(st passes)" = 2 ] || fail "backstop: $(grep 'offsite pass' "$T/out")"
ok "a pass that hangs past its cap is ended by the timeout backstop (exit=143) and the next pass runs"

# 12. exit 2 (a usage error, or a Go panic, which exits 2 too) is retried by a
#     fresh process: once -> the next pass syncs; every time -> 3 fast failures stop
fake 2,real
[ "$(st rc)" = 0 ] && [ "$(st passes)" = 2 ] || fail "2,real: $(cat "$D/.offsite-status")"
fake 2,2,2,2,2 OFFSITE_MAX_PASSES=15
[ "$(st rc)" = 2 ] && [ "$(st passes)" = 3 ] || fail "2 x5: $(cat "$D/.offsite-status")"
ok "exit 2 (usage error or panic): retried; exit 2 then 0 = rc=0 in 2 passes; constant exit 2 stops after 3"

# 13. exit 7 without the delete-limit message (auth, config): max_delete_hit=0,
#     no retry, no listing, landing carried
cp "$D/.offsite-landed" "$T/landed.before"
fake 7
[ "$(st rc)" = 7 ] && [ "$(st max_delete_hit)" = 0 ] && [ "$(st landed)" = carry ] && [ "$(cat "$T/calls")" = 1 ] || fail "exit 7 other: $(cat "$D/.offsite-status")"
grep -v '^#' "$T/landed.before" > "$T/l1"; grep -v '^#' "$D/.offsite-landed" > "$T/l2"
cmp -s "$T/l1" "$T/l2" || fail "exit 7 other: landing changed"
ok "exit 7 without '--max-delete threshold reached': max_delete_hit=0, one pass, no listing, landing carried"

# 14. the listing decides per series on a night that did not end in sync: a set
#     counts only with all MMM parts, each the local size; an old single counts.
#     Start from an empty record to see the listing alone.
rm -f "$D/.offsite-landed" "$R/offsite/kdk-dkr-dmz-01-$D0.tar.zst.part-001-of-001"
echo "wrong size" > "$R/offsite/3d-prints-$D0.tar.zst.part-001-of-001"
echo "dmz D1 single, still on Proton" > "$R/offsite/kdk-dkr-dmz-01-$D1.tar.zst"
fake 10,real OFFSITE_MAX_PASSES=1
[ "$(st landed)" = list ] || fail "listing: $(cat "$D/.offsite-status")"
[ "$(lnd kdk-dkr-01)" = "$D0" ] && [ "$(lnd kdk-dkr-dmz-01)" = "$D1" ] && [ "$(lnd 3d-prints)" = none ] || fail "listing: $(cat "$D/.offsite-landed"); remote: $(ls "$R/offsite" | tr '\n' ' ')"
grep -q "^kdk-dkr-dmz-01 $D1 $D0$" "$D/.offsite-landed" || fail "listing first-seen"
# the listing fails (or hangs past OFFSITE_LIST_SECS): dates carried
cp "$D/.offsite-landed" "$T/landed.before"
fake 10,fail OFFSITE_MAX_PASSES=1
[ "$(st landed)" = list-failed ] && grep -q '^offsite landing: rclone lsf exit=1, previous dates kept$' "$T/out" || fail "lsf fail: $(cat "$D/.offsite-status")"
[ "$(lnd kdk-dkr-dmz-01)" = "$D1" ] || fail "lsf fail: dates not carried"
fake 10,hang OFFSITE_MAX_PASSES=1 OFFSITE_LIST_SECS=1
[ "$(st landed)" = list-failed ] && [ "$(lnd kdk-dkr-01)" = "$D0" ] || fail "lsf hang: $(cat "$D/.offsite-status")"
# a new series with nothing anywhere yet: none, first seen today
echo "n part" > "$O/kdk-dkr-04-$D0.tar.zst.part-001-of-001"
fake 10,real OFFSITE_MAX_PASSES=1
grep -q "^kdk-dkr-04 none $D0$" "$D/.offsite-landed" || fail "new series: $(cat "$D/.offsite-landed")"
ok "listing: full part sets of the local size only (dmz missing part -> its $D1 single on Proton, 3d-prints wrong size -> none); lsf failure or hang keeps the dates; a series seen nowhere = none, first seen today"
echo "all offsite tests passed"
