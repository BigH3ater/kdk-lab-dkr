#!/bin/sh
# backup-dkr-01 rsync step (runs after the Jellystat + wger pg dumps). One marker
# for two parts:
#
# 1. /opt/kdk-lab -> /dest/kdk-dkr-01/ itself (rsync --delete --delete-excluded).
#    The destination is the host dir, so it also holds files OTHER steps write:
#      pgdump/           the pg dumps (written just before this, by pgdump.sh)
#      .last-backup      this step's own marker
#      _docker-volumes/  part 2 below
#    Each is protected with a `P` (protect) rule, listed FIRST: with
#    --delete-excluded an exclude only hides a path on the sending side, so without
#    them the delete pass would remove them (it did remove pgdump/ every night in
#    2026-10 before `--exclude 'pgdump/'` was added). --delete-excluded makes the
#    mirror drop paths once they are excluded (the stale stacks/ clone, the old
#    backup/rclone/ copy of the Proton config, bazarr's old backup/ zips).
#
# 2. Docker named volumes with real state that /opt/kdk-lab does not hold
#    -> /dest/kdk-dkr-01/_docker-volumes/<volume>/ (packed with the host archive):
#      dashboard_mealplan-data              Thaw-tab ticks (thaw.json)
#      network-sre-learning_progress-data   learning-app progress (progress.db)
#    Each is bound read-only at /vols/<volume> (compose.yaml). A missing or empty
#    source keeps its previous copy (Docker creates an empty dir for a bind whose
#    volume is gone).
#
# Empty-source guard (part 1): if /src has no file outside stacks/, backup/ and
# lost+found (an unmounted or wiped /opt/kdk-lab, or a fresh host where Komodo
# has only cloned the repo) while the mirror still holds files outside its
# protected paths, the rsync is NOT run: --delete would empty the mirror and the
# marker would say OK. The mirror is kept, the marker stays stale, the log says
# `stage: /opt/kdk-lab REFUSED`. A missing /src is left to rsync (it fails
# without deleting anything).
#
# Marker /dest/kdk-dkr-01/.last-backup is touched only when both parts succeeded,
# so a failed volume copy pages through backup-verify's stale-marker check; the
# log says which part failed. rsync rc 24 ("file vanished": live SQLite/media)
# counts as success. Always exits 0 (the gate waits on this container).
set -u
SRC=${STAGE_SRC:-/src}
HOSTDIR=${STAGE_DEST:-/dest/kdk-dkr-01}
VOLS=${STAGE_VOLS:-/vols}
VOLUMES=${STAGE_VOLUMES:-dashboard_mealplan-data network-sre-learning_progress-data}
ok=1

rsync_ok() { [ "$1" -eq 0 ] || [ "$1" -eq 24 ]; }

# first_file DIR [REL...]: print the first regular file under DIR, skipping the
# top-level paths REL (pruned), or nothing. -print -quit stops at the first hit,
# so this is cheap even on a large tree.
first_file() {
  d=$1; shift
  n=$#; i=0
  while [ "$i" -lt "$n" ]; do p=$1; shift; set -- "$@" -path "$d/$p" -prune -o; i=$((i + 1)); done
  find "$d" -mindepth 1 "$@" -type f -print -quit 2>/dev/null
}

# ---- 1. /opt/kdk-lab ---------------------------------------------------------
# `komodo/keys` (Core key pair + the 2.4 encryption.key) never goes to the NAS or
# offsite: it would sit next to the Komodo DB dumps it protects. Off-host copies:
# the VM 300 vzdump (whole dir) and 1Password for encryption.key
# (docs/runbooks/komodo-2.4-upgrade.md). `backup/` = the old Proton rclone.conf.
mkdir -p "$HOSTDIR"
have=""; [ -d "$SRC" ] && have=$(first_file "$SRC" stacks backup lost+found)
kept=$(first_file "$HOSTDIR" stacks backup pgdump _docker-volumes .last-backup lost+found)
if [ -d "$SRC" ] && [ -z "$have" ] && [ -n "$kept" ]; then
  echo "stage: /opt/kdk-lab REFUSED: $SRC has no file outside stacks/ and backup/ but the mirror does (${kept#"$HOSTDIR"/}); source empty or not mounted? mirror kept"
  ok=0
else
  rsync -a --delete --delete-excluded \
    --filter 'P /pgdump/' --filter 'P /.last-backup' --filter 'P /_docker-volumes/' \
    --exclude 'tdarr-temp' --exclude 'sabnzbd-incomplete' \
    --exclude 'komodo/postgres' --exclude 'komodo/keys' \
    --exclude 'jellystat/postgres' \
    --exclude 'wger/postgres' --exclude 'wger/static' \
    --exclude 'proxy/letsencrypt' \
    --exclude 'stacks/' --exclude 'backup/' \
    --exclude 'pgdump/' --exclude '/_docker-volumes/' \
    "$SRC/" "$HOSTDIR/"
  rc=$?
  if rsync_ok "$rc"; then echo "stage: /opt/kdk-lab rsync rc=$rc"
  else echo "stage: /opt/kdk-lab rsync FAILED rc=$rc"; ok=0; fi
fi

# ---- 2. named volumes ----------------------------------------------------------
for v in $VOLUMES; do
  s="$VOLS/$v"; d="$HOSTDIR/_docker-volumes/$v"
  if [ ! -d "$s" ] || [ -z "$(ls -A "$s" 2>/dev/null)" ]; then
    echo "stage: volume $v missing or empty, previous copy kept"; ok=0; continue
  fi
  mkdir -p "$d"
  rsync -a --delete "$s/" "$d/"
  r=$?
  if rsync_ok "$r"; then echo "stage: volume $v rc=$r"
  else echo "stage: volume $v FAILED rc=$r"; ok=0; fi
done

if [ "$ok" = 1 ]; then touch "$HOSTDIR/.last-backup"; echo "stage: OK, marker touched"
else echo "stage: INCOMPLETE, marker NOT touched (backup-verify will report kdk-dkr-01 stale)"; fi
exit 0
