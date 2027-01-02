#!/bin/sh
# Local test of pack.sh (split archives, excludes, rotation across the old
# single-file and the new part names, same-date re-run, manifest lines, CAD change
# list, the fail-closed guard, failed= for a missing source). backup-verify's
# checks of these files: stacks/backup-verify/tests/verify-test.sh.
# Runs in the image pack uses (alpine, busybox ash) on a fake /data tree in a temp
# dir with a fake mountinfo; nothing leaves the container. Needs GNU tar + zstd
# (apk-added here when missing, so the container needs the Alpine mirror):
#
#   docker run --rm -v "$PWD/stacks:/w:ro" alpine:3.25.1@sha256:... /bin/sh /w/backup-offsite/tests/pack-test.sh
#
# Exits non-zero on the first failed expectation.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
if ! tar --version 2>/dev/null | grep -q 'GNU tar' || ! command -v zstd >/dev/null 2>&1; then
  apk add --no-cache tar zstd >/dev/null 2>&1 || { echo "FAIL: apk add tar zstd"; exit 1; }
fi
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
D=$T/data; CAD=$T/src/3d-prints; MI=$T/mountinfo; O=$D/offsite
now=$(date +%s)
day() { date -u -d "@$((now - 86400 * $1))" +%F; }
D0=$(day 0); D1=$(day 1); D2=$(day 2); D3=$(day 3)
fail() { echo "FAIL: $*"; echo "--- last output:"; cat "$T/out" 2>/dev/null; exit 1; }
ok() { echo "ok   $*"; }
mi() { echo "100 1 0:50 /dkr $D rw,noatime - $1 172.16.30.2:/mnt/tankz3/backup rw" > "$MI"; }
run() { PACK_DATA=$D PACK_CAD_SRC=$CAD PACK_MOUNTINFO=$MI PACK_PART_SIZE=64k "$@" sh "$HERE/pack.sh" > "$T/out" 2>&1; }
pst() { tr ' ' '\n' < "$D/.pack-status" | sed -n "s/^$1=//p"; }
# snap DIR: every file under DIR with size + mtime (ns), sorted.
snap() { find "$1" -type f -exec stat -c '%n %s %.9Y' {} + | sort; }
rnd() { mkdir -p "$(dirname "$1")"; head -c "$2" /dev/urandom > "$1"; }

# --- the fake tree: real host layout, the three new excludes, near-miss names
for h in kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do
  mkdir -p "$D/$h"; : > "$D/$h/.last-backup"
done
S=$D/kdk-dkr-dmz-01/state
rnd "$D/kdk-dkr-01/hermes/data/state.db" 200000               # ~4 parts of 64k
rnd "$D/kdk-dkr-01/hermes/data/backups/config/config.yaml.pre-docker" 100   # near miss: kept
rnd "$D/kdk-dkr-01/obsidian/config.pre-reset-20261031/app.json" 100        # near miss: kept
rnd "$D/kdk-dkr-01/backup/rclone/rclone.conf" 50              # */backup: dropped
rnd "$D/kdk-dkr-01/pgdump/wger-$D0.sql.gz" 300                # */pgdump: dropped
rnd "$S/immich/model-cache/clip/model.onnx" 100000            # dropped
rnd "$S/immich/library-note.txt" 100                          # kept
rnd "$S/satisfactory/backups/1/save.sav" 100000               # dropped
rnd "$S/satisfactory/saved/server/save.sav" 5000              # kept (live saves)
rnd "$S/satisfactory/blueprint-backup-2026-12-21/bp.sbp" 100  # near miss: kept
rnd "$S/silo/config.pre-0.24.3/postgres/base" 100000          # dropped
rnd "$S/silo/config/silo/db.sqlite" 3000                      # kept
rnd "$S/audiobookshelf/config/absdatabase.sqlite" 2000        # kept
rnd "$D/kdk-dkr-02/home-assistant/configuration.yaml" 500
mkdir -p "$D/kdk-dkr-dmz-01/pgdump" "$D/pve-templates"
for db in authelia immich; do echo "$db" | gzip > "$D/kdk-dkr-dmz-01/pgdump/$db-$D0.sql.gz"; echo "$db old" | gzip > "$D/kdk-dkr-dmz-01/pgdump/$db-$D1.sql.gz"; done
rnd "$CAD/projects/drawer/base.step" 3000; echo "2027-01-01T03:16 mbp-dev" > "$CAD/.last-sync"
rnd "$CAD/projects/drawer/.~lock.notes.odt#" 10               # CAD exclude
# Old-format single archives of the three earlier nights (what offsite/ holds today).
mkdir -p "$O"
for d in "$D3" "$D2" "$D1"; do
  for h in kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do
    tar -cf - -C "$D" "$h/.last-backup" | zstd -q > "$O/$h-$d.tar.zst"
  done
  tar -cf - -C "$T/src" --exclude='.~lock*' 3d-prints | zstd -q > "$O/3d-prints-$d.tar.zst"
done
# The previous night's CAD archive lacks base.step's sibling, so tonight adds one.
rnd "$CAD/projects/drawer/lid.step" 1000
echo leftover > "$O/.kdk-dkr-01-$D1.tar.zst.partial"           # a killed old run

# 1. normal night
mi nfs4; run env
[ "$(pst guard)" = ok ] && [ "$(pst sets)" = 7 ] && [ "$(pst failed)" = none ] && [ "$(pst date)" = "$D0" ] || fail "status: $(cat "$D/.pack-status")"
n1=$(find "$O" -name "kdk-dkr-01-$D0.tar.zst.part-*" | wc -l | tr -d ' ')
[ "$n1" -ge 4 ] || fail "kdk-dkr-01: $n1 parts, want >= 4 of 64k"
i=0; for p in "$O"/kdk-dkr-01-"$D0".tar.zst.part-*; do
  i=$((i + 1)); [ "${p##*/}" = "kdk-dkr-01-$D0.tar.zst.part-$(printf %03d $i)-of-$(printf %03d "$n1")" ] || fail "part name ${p##*/}"
  [ "$i" -lt "$n1" ] && { [ "$(stat -c %s "$p")" = 65536 ] || fail "part $i is not 64k"; }
done
[ ! -e "$O/kdk-dkr-01-$D0.tar.zst" ] || fail "single-file archive written"
[ ! -e "$O/.kdk-dkr-01-$D1.tar.zst.partial" ] && [ ! -e "$D/.pack-tmp" ] || fail "partial / staging left behind"
ok "7 sets, kdk-dkr-01 in $n1 parts named part-NNN-of-$(printf %03d "$n1"), full 64k parts, no single file, no leftovers"

# 2. restore byte-identical + excludes (tar -X semantics on the real layout)
R=$T/restore; mkdir -p "$R"
cat "$O"/kdk-dkr-dmz-01-"$D0".tar.zst.part-* | zstd -dc | tar -xf - -C "$R" || fail "dmz restore"
cat "$O"/kdk-dkr-01-"$D0".tar.zst.part-* | zstd -dc | tar -xf - -C "$R" || fail "dkr-01 restore"
for x in kdk-dkr-dmz-01/state/immich/model-cache kdk-dkr-dmz-01/state/satisfactory/backups \
  kdk-dkr-dmz-01/state/silo/config.pre-0.24.3 kdk-dkr-01/backup kdk-dkr-01/pgdump; do
  [ ! -e "$R/$x" ] || fail "excluded path packed: $x"
done
for k in kdk-dkr-dmz-01/state/immich/library-note.txt kdk-dkr-dmz-01/state/satisfactory/saved/server/save.sav \
  kdk-dkr-dmz-01/state/satisfactory/blueprint-backup-2026-12-21/bp.sbp kdk-dkr-dmz-01/state/silo/config/silo/db.sqlite \
  kdk-dkr-dmz-01/state/audiobookshelf/config/absdatabase.sqlite kdk-dkr-01/hermes/data/state.db \
  kdk-dkr-01/hermes/data/backups/config/config.yaml.pre-docker kdk-dkr-01/obsidian/config.pre-reset-20261031/app.json; do
  cmp -s "$D/$k" "$R/$k" || fail "kept path missing or different after restore: $k"
done
ok "joined parts restore byte-identical; model-cache, satisfactory/backups, silo/config.pre-* dropped; saved/, silo/config, near-miss names kept"

# 3. rotation across both formats: D3 single gone, D2 + D1 singles kept, D0 parts
for h in kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04 3d-prints; do
  [ ! -e "$O/$h-$D3.tar.zst" ] && [ -f "$O/$h-$D2.tar.zst" ] && [ -f "$O/$h-$D1.tar.zst" ] || fail "rotation $h: $(ls "$O" | grep "^$h-" | tr '\n' ' ')"
done
ok "rotation keeps 3 nights across formats: $D3 single removed, $D2/$D1 singles kept, $D0 parts"

# 4. manifest: logical name, summed bytes, parts=, no prev across the format change
sum=$(cat "$O"/kdk-dkr-01-"$D0".tar.zst.part-* | wc -c | tr -d ' ')
grep -q "^backup-manifest date=$D0 kind=archive host=kdk-dkr-01 series=kdk-dkr-01 name=kdk-dkr-01-$D0.tar.zst bytes=$sum prev_bytes=none pct=none parts=$n1$" "$T/out" || fail "manifest kdk-dkr-01"
[ "$(grep -c "^backup-manifest date=$D0 kind=archive " "$T/out")" = 7 ] || fail "manifest: not 7 archive lines"
grep -q "^backup-manifest date=$D0 kind=pgdump host=kdk-dkr-dmz-01 series=immich name=immich-$D0.sql.gz bytes=[0-9]* prev_bytes=[0-9]* pct=" "$T/out" || fail "manifest pgdump"
ok "manifest: 7 archive lines, name=<series>-D.tar.zst, bytes = sum of parts, parts=$n1, prev none vs old format; pgdump lines unchanged"

# 5. CAD change list against the old single-file archive; marker copied
grep -q "^backup-change date=$D0 op=added path=\"projects/drawer/lid.step\"$" "$T/out" || fail "cad change added"
grep -q "^backup-change-summary date=$D0 added=1 changed=0 removed=0 truncated=false baseline=false files=3$" "$T/out" || fail "cad summary"
! grep -q 'lock.notes' "$T/out" || fail "CAD lock file packed"
[ -f "$D/.3d-prints-last-sync" ] || fail "marker not copied"
ok "CAD change list reads parts vs the old single file: lid.step added, lock file dropped, marker copied"

# 6. same-date re-run with a smaller kdk-dkr-01: surplus parts and a stray same-date
#    single are replaced, rotation unchanged
rnd "$D/kdk-dkr-01/hermes/data/state.db" 70000; echo x > "$O/kdk-dkr-01-$D0.tar.zst"
run env
n2=$(find "$O" -name "kdk-dkr-01-$D0.tar.zst.part-*" | wc -l | tr -d ' ')
[ "$n2" -lt "$n1" ] && [ -f "$O/kdk-dkr-01-$D0.tar.zst.part-001-of-$(printf %03d "$n2")" ] || fail "re-run: $n2 parts (was $n1): $(ls "$O" | grep kdk-dkr-01 | tr '\n' ' ')"
[ ! -e "$O/kdk-dkr-01-$D0.tar.zst" ] && [ -z "$(find "$O" -name "kdk-dkr-01-$D0.tar.zst.part-*-of-$(printf %03d "$n1")")" ] || fail "re-run left old-count parts or the single"
cat "$O"/kdk-dkr-01-"$D0".tar.zst.part-* | zstd -dc | tar -xOf - kdk-dkr-01/hermes/data/state.db | cmp -s - "$D/kdk-dkr-01/hermes/data/state.db" || fail "re-run restore"
ok "same-date re-run: $n1 -> $n2 parts, the old set and the stray single replaced, restore matches"

# 7. report-only on a later date: prev = the previous PART set, pct computed,
#    nothing written
for p in "$O"/kdk-dkr-01-"$D0".tar.zst.part-*; do cp "$p" "$T/nx.${p##*.part-}"; done
DN=$(date -u -d "@$((now + 86400))" +%F)
for p in "$T"/nx.*; do mv "$p" "$O/kdk-dkr-01-$DN.tar.zst.part-${p##*/nx.}"; done
snap "$D" > "$T/before"
REPORT_HOLD=0 PACK_DATA=$D PACK_CAD_SRC=$CAD PACK_MOUNTINFO=$MI sh "$HERE/pack.sh" --report-only > "$T/out" 2>&1
grep -q "^pack: report-only for $DN " "$T/out" || fail "report-only did not pick the newest date $DN"
s2=$(cat "$O"/kdk-dkr-01-"$DN".tar.zst.part-* | wc -c | tr -d ' ')
grep -q "^backup-manifest date=$DN kind=archive host=kdk-dkr-01 .* bytes=$s2 prev_bytes=$s2 pct=100.0 parts=$n2$" "$T/out" || fail "report-only prev"
snap "$D" > "$T/after"; cmp -s "$T/before" "$T/after" || { diff "$T/before" "$T/after"; fail "report-only changed files"; }
rm -f "$O"/kdk-dkr-01-"$DN".tar.zst.part-*
ok "--report-only: newest date found from part names, prev = previous part set (pct=100.0), nothing written"

# 8. guard: /data not NFS -> nothing packed or rotated, status says why
snap "$O" > "$T/before"; mi ext4; run env
[ "$(pst guard)" = "refused:not-nfs:ext4" ] && [ "$(pst sets)" = 0 ] || fail "not-nfs: $(cat "$D/.pack-status")"
snap "$O" > "$T/after"; cmp -s "$T/before" "$T/after" || fail "not-nfs: offsite/ changed"
grep -q '^pack: REFUSED (not-nfs:ext4)' "$T/out" || fail "not-nfs log line"
: > "$MI"; run env; [ "$(pst guard)" = "refused:not-nfs:none" ] || fail "no mount line: $(pst guard)"
ok "/data not NFS (ext4, or no mount at all): REFUSED, offsite/ untouched, status guard=refused:not-nfs:*"

# 9. guard: NFS but an empty tree (no host marker) -> refused
mi nfs4; for h in kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do mv "$D/$h/.last-backup" "$D/$h/.mk"; done
run env; [ "$(pst guard)" = "refused:empty-tree" ] || fail "empty tree: $(pst guard)"
snap "$O" | cmp -s "$T/before" - || fail "empty tree: offsite/ changed"
for h in kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do mv "$D/$h/.mk" "$D/$h/.last-backup"; done
ok "empty tree (no .last-backup anywhere): REFUSED, offsite/ untouched"

# 10. split fails (disk full, say) for every set: staged parts dropped, offsite/
#     untouched (tonight's earlier set and the older nights kept), status sets=0
#     with every name in failed= (offsite.sh then leaves the archives out)
mkdir -p "$T/fbin"; printf '#!/bin/sh\ncat > /dev/null; exit 1\n' > "$T/fbin/split"; chmod +x "$T/fbin/split"
snap "$O" > "$T/before"
PATH="$T/fbin:$PATH" run env
[ "$(pst guard)" = ok ] && [ "$(pst sets)" = 0 ] && [ "$(pst failed)" = "kdk-dkr-01,kdk-dkr-dmz-01,kdk-dkr-02,kdk-dkr-03,kdk-mon-01,kdk-dkr-04,3d-prints" ] || fail "split fails: $(cat "$D/.pack-status")"
snap "$O" > "$T/after"; cmp -s "$T/before" "$T/after" || fail "split fails: offsite/ changed"
[ ! -e "$D/.pack-tmp" ] || fail "split fails: staging left behind"
grep -q '^pack: kdk-dkr-01 failed (tar rc=0, split rc=1, parts=0), older archives kept$' "$T/out" || fail "split fails: log line"
ok "split failure: nothing published or rotated, staging cleaned, status sets=0 failed=<all 7>"
run env

# 11. a host dir missing (and the CAD share empty): packed as failed=<name>:missing,
#     the others still packed (backup-verify FAILs on failed=)
mv "$D/kdk-dkr-03" "$T/dkr-03-away"; mv "$CAD" "$T/cad-away"; mkdir "$CAD"
run env
[ "$(pst guard)" = ok ] && [ "$(pst sets)" = 5 ] && [ "$(pst failed)" = "kdk-dkr-03:missing,3d-prints:missing" ] || fail "missing host: $(cat "$D/.pack-status")"
grep -q '^pack: kdk-dkr-03 missing, FAILED$' "$T/out" && grep -q '^pack: .* empty or missing (is /mnt/3d-prints mounted on dkr-04?), FAILED$' "$T/out" || fail "missing host: log lines"
rmdir "$CAD"; mv "$T/cad-away" "$CAD"; mv "$T/dkr-03-away" "$D/kdk-dkr-03"
run env; [ "$(pst failed)" = none ] || fail "restored: $(cat "$D/.pack-status")"
ok "a missing host dir and an empty CAD share: failed=kdk-dkr-03:missing,3d-prints:missing, the 5 others packed"
echo "all pack tests passed"
