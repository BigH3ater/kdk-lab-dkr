#!/bin/sh
# Local test of stage.sh (backup-dkr-01's rsync step) with the real rsync on temp
# dirs: no host, no NFS. Run it in the image the stack uses:
#
#   docker run --rm --network none -v "$PWD/stacks/backup-dkr-01:/w:ro" --entrypoint /bin/sh \
#     instrumentisto/rsync-ssh:alpine3.23-r3@sha256:6cbad37c2fbdca4ac7ad9d1c1bb8990af9efd4dc76321b349935876cbb1e9e4a \
#     /w/tests/stage-test.sh
#
# Covers: --delete-excluded drops stale excluded paths from the mirror (stacks/,
# backup/rclone/, komodo/keys, a nested bazarr backup/) while the P rules keep
# pgdump/ (written before the rsync), .last-backup and _docker-volumes/; the two
# named volumes are copied; a missing/empty volume keeps its old copy and leaves
# the marker stale; a failed /opt/kdk-lab rsync leaves it stale.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
S=$T/src; D=$T/dest/kdk-dkr-01; V=$T/vols
fail() { echo "FAIL: $*"; echo "--- stage.sh output:"; cat "$T/out" 2>/dev/null; exit 1; }
ok() { echo "ok   $*"; }
mk() { mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" > "$1"; }

mk "$S/actual/data.db" actual
mk "$S/media/sonarr/config.xml" sonarr
mk "$S/komodo/postgres/PG_VERSION" 19
mk "$S/komodo/keys/core.key" key
mk "$S/stacks/proxy/compose.yaml" clone
mk "$S/backup/rclone/rclone.conf" old-proton-config
mk "$S/proxy/letsencrypt/acme.json" cert
mk "$V/dashboard_mealplan-data/thaw.json" '{"ticks":1}'
mk "$V/network-sre-learning_progress-data/progress.db" progress
# The mirror as it is today: stale excluded paths from before the excludes, the
# pg dumps written minutes earlier by the sidecars, yesterday's marker.
mk "$D/stacks/proxy/old.yaml" stale
mk "$D/backup/rclone/rclone.conf" old-proton-config
mk "$D/backup/rclone/rclone.conf.bak.1" old
mk "$D/media/bazarr/backup/bazarr_backup.zip" old
mk "$D/komodo/keys/core.key" must-go
mk "$D/pgdump/jellystat-2027-01-02.sql.gz" dump
mk "$D/pgdump/jfstat-pre19-2026-12-02.dump" keep
touch -d '2026-12-01' "$D/pgdump/jellystat-2027-01-02.sql.gz"
mk "$D/.last-backup" ""; touch -d '2026-12-01' "$D/.last-backup"

run() { STAGE_SRC=$S STAGE_DEST=$D STAGE_VOLS=$V "$@" sh "$HERE/stage.sh" > "$T/out" 2>&1; }
fresh() { [ -f "$D/.last-backup" ] && [ "$(( $(date +%s) - $(date -r "$D/.last-backup" +%s) ))" -lt 60 ]; }

# 1. normal night.
run env; rc=$?
[ "$rc" = 0 ] || fail "normal: exit $rc"
fresh || fail "normal: marker not touched"
for p in stacks backup media/bazarr/backup komodo/keys komodo/postgres proxy/letsencrypt; do
  [ ! -e "$D/$p" ] || fail "normal: $p still in the mirror"
done
[ -f "$D/pgdump/jellystat-2027-01-02.sql.gz" ] && [ -f "$D/pgdump/jfstat-pre19-2026-12-02.dump" ] || fail "normal: pgdump/ deleted"
[ -f "$D/actual/data.db" ] && [ -f "$D/media/sonarr/config.xml" ] || fail "normal: app state missing"
[ -f "$D/_docker-volumes/dashboard_mealplan-data/thaw.json" ] && [ -f "$D/_docker-volumes/network-sre-learning_progress-data/progress.db" ] || fail "normal: volumes not copied"
ok "normal: stale stacks/ backup/ bazarr backup/ komodo/keys removed, pgdump/ kept, volumes copied, marker fresh"

# 2. second night: _docker-volumes/ survives the --delete-excluded pass.
run env
[ -f "$D/_docker-volumes/dashboard_mealplan-data/thaw.json" ] && [ -f "$D/pgdump/jellystat-2027-01-02.sql.gz" ] && fresh || fail "second: volumes/pgdump lost"
ok "second run: _docker-volumes/ and pgdump/ survive"

# 3. a volume is gone (Docker binds an empty dir): old copy kept, marker stale.
mv "$V/network-sre-learning_progress-data" "$T/nsl.off"; mkdir "$V/network-sre-learning_progress-data"
touch -d '2026-12-01' "$D/.last-backup"
run env
grep -q 'volume network-sre-learning_progress-data missing or empty' "$T/out" || fail "empty volume: no log line"
[ -f "$D/_docker-volumes/network-sre-learning_progress-data/progress.db" ] || fail "empty volume: old copy deleted"
fresh && fail "empty volume: marker touched"
ok "empty volume: previous copy kept, marker stale, logged"
rmdir "$V/network-sre-learning_progress-data"; mv "$T/nsl.off" "$V/network-sre-learning_progress-data"

# 4. /opt/kdk-lab rsync fails (source missing): marker stale, mirror untouched.
touch -d '2026-12-01' "$D/.last-backup"
run env STAGE_SRC=$T/no-such-src
grep -q '/opt/kdk-lab rsync FAILED' "$T/out" || fail "rsync fail: no FAILED line"
fresh && fail "rsync fail: marker touched"
[ -f "$D/actual/data.db" ] || fail "rsync fail: mirror changed"
ok "failed /opt/kdk-lab rsync: marker stale, mirror kept"
# 5. rsync exit 24 ("file vanished", live SQLite) counts as success (fake rsync on PATH).
mkdir -p "$T/bin"; printf '#!/bin/sh\n/usr/bin/rsync "$@"; exit 24\n' > "$T/bin/rsync"; chmod +x "$T/bin/rsync"
touch -d '2026-12-01' "$D/.last-backup"
run env PATH="$T/bin:$PATH"
grep -q 'stage: /opt/kdk-lab rsync rc=24' "$T/out" || fail "rc 24: no rc=24 line"
fresh || fail "rc 24: marker not touched"
ok "rsync exit 24 on every copy: counted as success, marker fresh"
# 6. /opt/kdk-lab empty except the Komodo clone (unmounted / wiped): REFUSED,
#    mirror kept (pgdump/ and volumes too), marker stale.
mv "$S" "$T/src.off"; mkdir -p "$S/stacks/x"; echo clone > "$S/stacks/x/compose.yaml"
touch -d '2026-12-01' "$D/.last-backup"
run env
grep -q 'stage: /opt/kdk-lab REFUSED' "$T/out" || fail "empty src: no REFUSED line"
[ -f "$D/actual/data.db" ] || fail "empty src: mirror wiped"
fresh && fail "empty src: marker touched"
ok "empty /opt/kdk-lab (only stacks/): REFUSED, mirror kept, marker stale"
rm -r "$S"; mv "$T/src.off" "$S"
run env; fresh || fail "after empty src: marker not touched"
echo "all backup-dkr-01 stage tests passed"
