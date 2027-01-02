#!/bin/sh
# Local test of stage.sh (backup-dmz's rsync step) with the real rsync on temp
# dirs and a fake /proc/self/mountinfo: no host, no NFS. Run it in the image the
# stack uses:
#
#   docker run --rm --network none -v "$PWD/stacks/backup-dmz:/w:ro" --entrypoint /bin/sh \
#     instrumentisto/rsync-ssh:alpine3.23-r3@sha256:6cbad37c2fbdca4ac7ad9d1c1bb8990af9efd4dc76321b349935876cbb1e9e4a \
#     /w/tests/stage-test.sh
#
# Covers: --delete-excluded drops the stale excluded paths from state/ (Jellyfin
# metadata + cache, ABS podcasts, a torn tandoor/postgres copy) while pgdump/ and
# the marker next to state/ stay; the appdata items land in appdata/ (Seerr without
# logs/cache, newest COMPLETE Silo nightly set only); appdata not NFS -> nothing
# copied, old copies kept, marker stale; an empty item -> that copy kept, marker stale.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
S=$T/src; H=$T/dest/kdk-dkr-dmz-01; A=$T/appdata; MI=$T/mountinfo
fail() { echo "FAIL: $*"; echo "--- stage.sh output:"; cat "$T/out" 2>/dev/null; exit 1; }
ok() { echo "ok   $*"; }
mk() { mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" > "$1"; }
mi() { echo "300 1 0:60 / $A ro,noatime - $1 172.16.30.2:/mnt/tankz3/appdata ro" > "$MI"; }

mk "$S/identity/config/configuration.yml" authelia
mk "$S/jellyfin/config/data/data/jellyfin.db" jf
mk "$S/jellyfin/config/data/metadata/library/x.jpg" art
mk "$S/tandoor/postgres/PG_VERSION" 19
mk "$S/satisfactory/saved/server/world.sav" save
mk "$S/silo/config/silo/settings.json" silo
mk "$S/silo/config/postgres/data/PG_VERSION" 18
mk "$A/jellyseerr/db/db.sqlite3" seerr
mk "$A/jellyseerr/settings.json" settings
mk "$A/jellyseerr/logs/overseerr.log" log
mk "$A/jellyseerr/cache/img/x" cache
mk "$A/wizarr/database.db" wizarr
mk "$A/libreseerr/requests.json" '[]'
mk "$A/satisfactory-gamefiles/FactoryGame/Mods/SML/SML.uplugin" sml
mk "$A/satisfactory-gamefiles/FactoryGame/Content/big.pak" game-file
B=$A/silo/artwork/backups/49a33f4e
mk "$B/20261231T100000.016Z-nightly/db.dump" old-dump
mk "$B/20261231T100000.016Z-nightly/manifest.json" '{"id":"20261231","completed_at":"2026-12-31T10:00:02Z"}'
mk "$B/20270101T100000.024Z-nightly/db.dump" new-dump
mk "$B/20270101T100000.024Z-nightly/manifest.json" '{"id":"20270101","completed_at":"2027-01-01T10:00:03Z"}'
mk "$B/20270101T211747.088Z-before-upgrade/db.dump" upgrade-dump
mk "$B/20270101T211747.088Z-before-upgrade/manifest.json" '{"completed_at":"x"}'
mk "$B/20270102T100000.000Z-nightly/db.dump" in-progress   # being written: no manifest yet
mk "$A/silo/artwork/tmdb/poster.jpg" art
# The mirror today: stale excluded paths in state/, dumps + marker next to it.
mk "$H/state/jellyfin/config/data/metadata/library/old.jpg" stale
mk "$H/state/jellyfin/config/cache/img.jpg" stale
mk "$H/state/audiobookshelf/podcasts/ep1.mp3" stale
mk "$H/state/tandoor/postgres/base/1/1259" torn
mk "$H/state/jellyfin/config/data/transcodes/x.ts" stale
mk "$H/pgdump/immich-2027-01-02.sql.gz" dump
mk "$H/.last-backup" ""; touch -d '2026-12-01' "$H/.last-backup"

run() { STAGE_SRC=$S STAGE_DEST=$H STAGE_APPDATA=$A STAGE_MOUNTINFO=$MI "$@" sh "$HERE/stage.sh" > "$T/out" 2>&1; }
fresh() { [ -f "$H/.last-backup" ] && [ "$(( $(date +%s) - $(date -r "$H/.last-backup" +%s) ))" -lt 60 ]; }
AD=$H/appdata

# 1. normal night (appdata is NFS).
mi nfs4; run env; rc=$?
[ "$rc" = 0 ] || fail "normal: exit $rc"
fresh || fail "normal: marker not touched"
for p in jellyfin/config/data/metadata jellyfin/config/cache audiobookshelf/podcasts tandoor/postgres jellyfin/config/data/transcodes silo/config/postgres; do
  [ ! -e "$H/state/$p" ] || fail "normal: state/$p still in the mirror"
done
[ -f "$H/state/jellyfin/config/data/data/jellyfin.db" ] && [ -f "$H/state/satisfactory/saved/server/world.sav" ] && [ -f "$H/state/silo/config/silo/settings.json" ] || fail "normal: app state missing"
[ -f "$H/pgdump/immich-2027-01-02.sql.gz" ] || fail "normal: pgdump/ touched"
[ -f "$AD/jellyseerr/db/db.sqlite3" ] && [ -f "$AD/jellyseerr/settings.json" ] || fail "normal: seerr"
[ ! -e "$AD/jellyseerr/logs" ] && [ ! -e "$AD/jellyseerr/cache" ] || fail "normal: seerr logs/cache copied"
[ -f "$AD/wizarr/database.db" ] && [ -f "$AD/libreseerr/requests.json" ] || fail "normal: wizarr/libreseerr"
[ -f "$AD/satisfactory-mods/SML/SML.uplugin" ] && [ ! -e "$AD/satisfactory-mods/big.pak" ] || fail "normal: mods"
[ "$(cat "$AD/silo-backup/db.dump")" = new-dump ] && grep -q 20270101 "$AD/silo-backup/manifest.json" || fail "normal: silo set: $(ls "$AD/silo-backup" 2>&1)"
[ "$(ls "$AD/silo-backup" | wc -l | tr -d ' ')" = 2 ] || fail "normal: silo-backup holds more than one set"
grep -q 'silo-backup: set 20270101T100000.024Z-nightly completed_at=2027-01-01T10:00:03Z$' "$T/out" || fail "normal: silo set log line"
[ ! -e "$AD/tmdb" ] && [ ! -e "$AD/silo" ] || fail "normal: artwork copied"
ok "normal: 5 stale excluded paths dropped from state/, pgdump/ kept, appdata items copied (seerr w/o logs+cache, Mods only, newest complete Silo nightly set only), marker fresh"

# 2. the next Silo nightly completes: silo-backup/ now holds that set only.
mk "$B/20270102T100000.000Z-nightly/db.dump" newer-dump
mk "$B/20270102T100000.000Z-nightly/manifest.json" '{"completed_at":"2027-01-02T10:00:03Z"}'
run env
[ "$(cat "$AD/silo-backup/db.dump")" = newer-dump ] && grep -q 2027-01-02 "$AD/silo-backup/manifest.json" || fail "next set"
ok "next night: silo-backup/ replaced by the newer set"

# 3. appdata share down: the bind is a bare local dir (not NFS, empty).
mv "$A" "$T/appdata.off"; mkdir "$A"; mi ext4; touch -d '2026-12-01' "$H/.last-backup"
run env
grep -q "appdata: $A is not an NFS mount (fstype 'ext4'" "$T/out" || fail "down: no log line"
[ -f "$AD/jellyseerr/db/db.sqlite3" ] && [ -f "$AD/silo-backup/db.dump" ] && [ -f "$AD/satisfactory-mods/SML/SML.uplugin" ] || fail "down: appdata copies deleted"
fresh && fail "down: marker touched"
[ -f "$H/state/identity/config/configuration.yml" ] || fail "down: state rsync did not run"
ok "appdata not NFS: every appdata copy kept, marker stale, state/ still synced"
rmdir "$A"; mv "$T/appdata.off" "$A"

# 4. NFS but one item empty (wizarr wiped): its copy kept, marker stale, others updated.
mi nfs4; mv "$A/wizarr" "$T/wizarr.off"; mkdir "$A/wizarr"; echo seerr2-longer > "$A/jellyseerr/settings.json"
touch -d '2026-12-01' "$H/.last-backup"
run env
grep -q 'appdata wizarr: source wizarr missing or empty' "$T/out" || fail "empty item: no log line"
[ -f "$AD/wizarr/database.db" ] || fail "empty item: old wizarr copy deleted"
[ "$(cat "$AD/jellyseerr/settings.json")" = seerr2-longer ] || fail "empty item: seerr not updated"
fresh && fail "empty item: marker touched"
ok "empty wizarr dir: previous copy kept, marker stale, the other items still copied"
rmdir "$A/wizarr"; mv "$T/wizarr.off" "$A/wizarr"

# 5. no complete Silo nightly set: previous copy kept, marker stale.
for m in "$B"/*-nightly/manifest.json; do mv "$m" "$m.off"; done
touch -d '2026-12-01' "$H/.last-backup"
run env
grep -q 'no complete \*-nightly set' "$T/out" || fail "no set: no log line"
[ "$(cat "$AD/silo-backup/db.dump")" = newer-dump ] || fail "no set: old copy changed"
fresh && fail "no set: marker touched"
ok "no complete Silo set: previous copy kept, marker stale"
for m in "$B"/*-nightly/manifest.json.off; do mv "$m" "${m%.off}"; done

# 6. mods switched off by hand (Mods -> Mods.disabled, as in satisfactory.md): not a
#    failure; the previous copy stays and the marker is touched.
mv "$A/satisfactory-gamefiles/FactoryGame/Mods" "$A/satisfactory-gamefiles/FactoryGame/Mods.disabled"
touch -d '2026-12-01' "$H/.last-backup"
run env
grep -q 'Mods/ is renamed to Mods.disabled' "$T/out" || fail "mods off: no log line"
[ -f "$AD/satisfactory-mods/SML/SML.uplugin" ] || fail "mods off: previous copy deleted"
fresh || fail "mods off: marker not touched"
ok "Mods.disabled: previous copy kept, no failure, marker fresh"
mv "$A/satisfactory-gamefiles/FactoryGame/Mods.disabled" "$A/satisfactory-gamefiles/FactoryGame/Mods"

# 7. rsync exit 24 ("file vanished", live files) counts as success (fake rsync on PATH).
mkdir -p "$T/bin"; printf '#!/bin/sh\n/usr/bin/rsync "$@"; exit 24\n' > "$T/bin/rsync"; chmod +x "$T/bin/rsync"
touch -d '2026-12-01' "$H/.last-backup"
run env PATH="$T/bin:$PATH"
grep -q 'stage: state rsync rc=24' "$T/out" || fail "rc 24: no rc=24 line"
fresh || fail "rc 24: marker not touched"
ok "rsync exit 24 on every copy: counted as success, marker fresh"

# 8. /opt/kdk-lab empty (zvol not mounted: a bare dir): REFUSED, state/ kept,
#    appdata still copied, marker stale.
mv "$S" "$T/src.off"; mkdir "$S"
touch -d '2026-12-01' "$H/.last-backup"
run env
grep -q 'stage: state REFUSED' "$T/out" || fail "empty src: no REFUSED line"
[ -f "$H/state/identity/config/configuration.yml" ] || fail "empty src: state/ wiped"
fresh && fail "empty src: marker touched"
ok "empty /opt/kdk-lab: REFUSED, state/ kept, marker stale"
rmdir "$S"; mv "$T/src.off" "$S"

# 9. clean again -> marker fresh.
run env; fresh || fail "recovery: marker not touched"
ok "all parts ok again: marker fresh"
echo "all backup-dmz stage tests passed"
