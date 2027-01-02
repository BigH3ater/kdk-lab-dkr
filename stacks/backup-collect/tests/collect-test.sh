#!/bin/sh
# Local test of collect.sh with the real rsync and a fake ssh (tests/fake-ssh.sh)
# that plays the four hosts from temp dirs and enforces the known_hosts check.
# No network, no lab host, no key. Run it in the image the stack uses:
#
#   docker run --rm --network none -v "$PWD/stacks/backup-collect:/w:ro" --entrypoint /bin/sh \
#     instrumentisto/rsync-ssh:alpine3.23-r3@sha256:6cbad37c2fbdca4ac7ad9d1c1bb8990af9efd4dc76321b349935876cbb1e9e4a \
#     /w/tests/collect-test.sh
#
# Covers: /backup/ (rclone.conf) never copied and removed from the mirror, stacks/
# dropped, named volumes copied (Grafana without plugins/ + unified-search/) and
# kept by the next /opt/kdk-lab pass, a wrong host key or an unreachable host
# fails only that host (its marker stays stale), a missing volume keeps its old
# copy and leaves the marker stale, the committed known_hosts parses.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
R=$T/remotes; D=$T/dest; KH=$T/known_hosts
fail() { echo "FAIL: $*"; echo "--- collect.sh output:"; cat "$T/out" 2>/dev/null; exit 1; }
ok() { echo "ok   $*"; }

# The committed known_hosts: one ed25519 line per pulled host, valid keys.
for ip in 10.1.30.21 10.1.30.22 10.1.20.30 10.1.20.22; do
  [ "$(grep -c "^$ip ssh-ed25519 " "$HERE/known_hosts")" = 1 ] || fail "known_hosts: no single ed25519 line for $ip"
done
ssh-keygen -l -f "$HERE/known_hosts" > /dev/null 2>&1 || fail "known_hosts: ssh-keygen cannot parse it"
[ "$(grep -cv '^$' "$HERE/known_hosts")" = 4 ] || fail "known_hosts: extra lines"
ok "known_hosts: 4 ed25519 host keys, parsed by ssh-keygen"

mk() { mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" > "$1"; }
: > "$KH"
for spec in kdk-dkr-02:10.1.30.21 kdk-dkr-03:10.1.30.22 kdk-mon-01:10.1.20.30 kdk-dkr-04:10.1.20.22; do
  ip=${spec##*:}; k="AAAAfake${ip}"
  mkdir -p "$R/$ip/root/opt/kdk-lab"; echo "$k" > "$R/$ip/hostkey"; echo "$ip ssh-ed25519 $k" >> "$KH"
  mk "$R/$ip/root/opt/kdk-lab/stacks/clone/compose.yaml" clone
  mk "$R/$ip/root/opt/kdk-lab/app/data.db" "state of $ip"
  mk "$R/$ip/root/opt/kdk-lab/app/backup/keep.txt" "a nested backup/ dir is app state, kept"
done
mk "$R/10.1.20.22/root/opt/kdk-lab/backup/rclone/rclone.conf" "[proton] secret"
V=$R/10.1.20.30/root/var/lib/docker/volumes
mk "$V/monitoring_grafana-data/_data/grafana.db" grafana
mk "$V/monitoring_grafana-data/_data/plugins/loki/plugin.json" plugin
mk "$V/monitoring_grafana-data/_data/unified-search/bleve/x" index
mk "$V/monitoring_alertmanager-data/_data/silences" silences
# The mirror as it is today: the Proton config copied by older runs, a stale clone.
mk "$D/kdk-dkr-04/backup/rclone/rclone.conf" "[proton] old secret"
mk "$D/kdk-dkr-02/stacks/clone/old.yaml" stale

run() {
  COLLECT_SSH_BIN="sh $HERE/tests/fake-ssh.sh" FAKE_REMOTES=$R COLLECT_KNOWN_HOSTS=$KH \
  COLLECT_KEY=/dev/null COLLECT_DEST=$D "$@" sh "$HERE/collect.sh" > "$T/out" 2>&1
}
fresh() { [ -f "$D/$1/.last-backup" ] && [ "$(( $(date +%s) - $(date -r "$D/$1/.last-backup" +%s) ))" -lt 60 ]; }

# 1. normal night.
run env; rc=$?
[ "$rc" = 0 ] || fail "normal: exit $rc"
for h in kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do fresh "$h" || fail "normal: $h marker not fresh"; done
[ ! -e "$D/kdk-dkr-04/backup" ] || fail "normal: kdk-dkr-04/backup still in the mirror"
[ -f "$D/kdk-dkr-04/app/data.db" ] || fail "normal: dkr-04 app state missing"
[ -f "$D/kdk-dkr-02/app/backup/keep.txt" ] || fail "normal: nested app backup/ dropped"
[ ! -e "$D/kdk-dkr-02/stacks" ] && [ ! -e "$D/kdk-dkr-03/stacks" ] || fail "normal: stacks/ in the mirror"
G=$D/kdk-mon-01/_docker-volumes
[ -f "$G/monitoring_grafana-data/grafana.db" ] && [ -f "$G/monitoring_alertmanager-data/silences" ] || fail "normal: volumes not copied"
[ ! -e "$G/monitoring_grafana-data/plugins" ] && [ ! -e "$G/monitoring_grafana-data/unified-search" ] || fail "normal: grafana plugins/unified-search copied"
ok "normal: 4 markers fresh, dkr-04 backup/ (rclone.conf) removed and not copied, stacks/ dropped, nested app backup/ kept, mon-01 volumes copied without plugins/"

# (Sizes differ per night: the test runs within one second, and rsync's quick check
# compares size + mtime at one-second resolution.)
# 2. second night: the /opt/kdk-lab pass (--delete-excluded) keeps _docker-volumes/ and the marker.
echo grafana-two > "$V/monitoring_grafana-data/_data/grafana.db"
run env
[ "$(cat "$G/monitoring_grafana-data/grafana.db")" = grafana-two ] && [ -f "$G/monitoring_alertmanager-data/silences" ] || fail "second: volumes lost or stale"
fresh kdk-mon-01 || fail "second: mon-01 marker"
ok "second run: _docker-volumes/ survives the --delete-excluded pass, grafana.db updated"

# 3. kdk-dkr-03 presents a different host key; kdk-dkr-02 is unreachable.
echo AAAAother > "$R/10.1.30.22/hostkey"; mv "$R/10.1.30.21/hostkey" "$R/10.1.30.21/hostkey.off"
for h in kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04; do touch -d '2026-12-01' "$D/$h/.last-backup"; done
run env
grep -q 'Host key verification failed' "$T/out" || fail "hostkey: no verification failure logged"
fresh kdk-dkr-03 && fail "hostkey: dkr-03 marker touched despite a wrong key"
fresh kdk-dkr-02 && fail "unreachable: dkr-02 marker touched"
fresh kdk-mon-01 && fresh kdk-dkr-04 || fail "hostkey: the other hosts did not stage"
[ -f "$D/kdk-dkr-03/app/data.db" ] || fail "hostkey: dkr-03's old copy was touched"
ok "wrong host key (dkr-03) and unreachable host (dkr-02): only those markers stay stale, old copies kept"
echo "AAAAfake10.1.30.22" > "$R/10.1.30.22/hostkey"; mv "$R/10.1.30.21/hostkey.off" "$R/10.1.30.21/hostkey"

# 4. the Alertmanager volume is gone on mon-01: old copy kept, marker stale, Grafana still updated.
mv "$V/monitoring_alertmanager-data" "$T/am.off"; echo grafana-three-x > "$V/monitoring_grafana-data/_data/grafana.db"
touch -d '2026-12-01' "$D/kdk-mon-01/.last-backup"
run env
grep -q 'kdk-mon-01 volume monitoring_alertmanager-data missing or empty' "$T/out" || fail "missing volume: no log line"
fresh kdk-mon-01 && fail "missing volume: marker touched"
[ -f "$G/monitoring_alertmanager-data/silences" ] || fail "missing volume: old copy deleted"
[ "$(cat "$G/monitoring_grafana-data/grafana.db")" = grafana-three-x ] || fail "missing volume: grafana not updated"
fresh kdk-dkr-02 && fresh kdk-dkr-03 && fresh kdk-dkr-04 || fail "missing volume: other hosts"
ok "missing mon-01 volume: logged, marker stale, previous copy kept, Grafana still copied"
mv "$T/am.off" "$V/monitoring_alertmanager-data"

# 5. the volume exists but is empty (recreated): same, the copy is not wiped.
mv "$V/monitoring_grafana-data/_data" "$T/gr.off"; mkdir "$V/monitoring_grafana-data/_data"
touch -d '2026-12-01' "$D/kdk-mon-01/.last-backup"
run env
grep -q 'kdk-mon-01 volume monitoring_grafana-data missing or empty' "$T/out" || fail "empty volume: no log line"
[ -f "$G/monitoring_grafana-data/grafana.db" ] || fail "empty volume: copy wiped"
fresh kdk-mon-01 && fail "empty volume: marker touched"
ok "empty mon-01 Grafana volume: copy kept, marker stale"
rmdir "$V/monitoring_grafana-data/_data"; mv "$T/gr.off" "$V/monitoring_grafana-data/_data"

# 6. dkr-02's /opt/kdk-lab lost its app state (only the Komodo clone left, e.g. a
#    rebuilt host or an unmounted disk): REFUSED, mirror kept, marker stale.
mv "$R/10.1.30.21/root/opt/kdk-lab/app" "$T/app02.off"
touch -d '2026-12-01' "$D/kdk-dkr-02/.last-backup"
run env
grep -q 'kdk-dkr-02 /opt/kdk-lab REFUSED' "$T/out" || fail "empty src: no REFUSED line"
[ -f "$D/kdk-dkr-02/app/data.db" ] || fail "empty src: mirror wiped"
fresh kdk-dkr-02 && fail "empty src: marker touched"
fresh kdk-dkr-03 && fresh kdk-mon-01 && fresh kdk-dkr-04 || fail "empty src: other hosts"
ok "empty remote /opt/kdk-lab (only stacks/): REFUSED, mirror kept, marker stale, other hosts fine"
mv "$T/app02.off" "$R/10.1.30.21/root/opt/kdk-lab/app"

# 7. kdk-dkr-04 as it really is: /opt/kdk-lab holds only stacks/ and backup/, the
#    mirror only the marker. Not refused, marker fresh, still no backup/ copied.
rm -r "$R/10.1.20.22/root/opt/kdk-lab/app" "$D/kdk-dkr-04/app"
run env
fresh kdk-dkr-04 || fail "dkr-04 steady state: marker not touched"
[ ! -e "$D/kdk-dkr-04/backup" ] && ! grep -q 'kdk-dkr-04 /opt/kdk-lab REFUSED' "$T/out" || fail "dkr-04 steady state"
ok "kdk-dkr-04 with only stacks/ + backup/ and a marker-only mirror: not refused, marker fresh"
echo "all collect tests passed"
