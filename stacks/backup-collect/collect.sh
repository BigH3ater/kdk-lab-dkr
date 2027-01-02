#!/bin/sh
# Pull /opt/kdk-lab over SSH into the shared backup tree from the hosts that do
# not stage their own copy: kdk-dkr-02/03 and kdk-mon-01 (not on the storage NFS
# net) and kdk-dkr-04 (on the storage net since 2026-10-30, but pulled the same
# way). Best-effort per host: a failed pull leaves that host's .last-backup marker
# stale, which backup-verify turns into a Pushover alert -- one host failing never
# blocks the rest or the offsite/verify stages.
# Remote reads use `sudo rsync` (app data is root-owned; kdkadmin has NOPASSWD
# sudo). SSH key is the op-rendered /key (see the stack's pre_deploy).
#
# Per host, into /dest/<host>/:
#   1. /opt/kdk-lab/ (rsync --delete --delete-excluded). Never copied, and removed
#      from the mirror if an older run left it there:
#        stacks/   Komodo repo clones (on GitHub)
#        /backup/  kdk-dkr-04's Proton rclone config (credentials). Restore
#                  source: 1Password + the reseed steps in
#                  stacks/backup-offsite/README.md, never the NAS.
#      Protected (`P`, listed first; with --delete-excluded an exclude no longer
#      shields the receiver): .last-backup and _docker-volumes/.
#   2. Docker named volumes listed in volumes_of() ->
#      /dest/<host>/_docker-volumes/<volume>/ (sudo rsync of
#      /var/lib/docker/volumes/<volume>/_data/). Packed with the host archive.
# The marker /dest/<host>/.last-backup is touched only when every part of that
# host succeeded; rsync rc 24 ("file vanished": live files) counts as success.
#
# Empty-source guards (fail closed: mirror copy kept, marker stale, log line):
#   /opt/kdk-lab: one `sudo find ... -print -quit` over SSH first. If the host
#     answers (rc 0) with no file outside stacks/, backup/ and lost+found while
#     the mirror still holds files outside its protected paths, the rsync is not
#     run (`<host> /opt/kdk-lab REFUSED`): --delete would empty the mirror. This
#     does not fire for kdk-dkr-04, whose /opt/kdk-lab holds only stacks/ and
#     backup/ (its mirror holds only the marker). If the probe itself fails
#     (host down, key mismatch) the rsync runs and fails with its own error.
#   volumes: the remote _data dir must exist and be non-empty, else
#     `<host> volume <v> missing or empty`, previous copy kept.
#
# Host keys are checked (StrictHostKeyChecking=yes) against the committed
# known_hosts (this dir, mounted at /known_hosts): ed25519 keys read from each
# host's /etc/ssh/ssh_host_ed25519_key.pub and matched against ssh-keyscan from
# kdk-dkr-01 (2027-01-01). A rebuilt host gets a new key: its pull then fails
# (stale marker -> backup-verify pages) until known_hosts is updated in a PR
# (docs/backups.md, "Host keys for backup-collect").
set -u
KNOWN_HOSTS=${COLLECT_KNOWN_HOSTS:-/known_hosts}
KEY=${COLLECT_KEY:-/key}
DEST=${COLLECT_DEST:-/dest}
HOSTS=${COLLECT_HOSTS:-kdk-dkr-02:10.1.30.21 kdk-dkr-03:10.1.30.22 kdk-mon-01:10.1.20.30 kdk-dkr-04:10.1.20.22}
REMOTE_USER=${COLLECT_USER:-kdkadmin}
SSH="${COLLECT_SSH_BIN:-ssh} -i $KEY -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o ConnectTimeout=30 -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KNOWN_HOSTS -o GlobalKnownHostsFile=/dev/null ${COLLECT_SSH_EXTRA:-}"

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
# remote_first IP FIND_ARGS: the same, run on the host over SSH (GNU find there).
# Prints the hit; returns ssh's/find's rc.
remote_first() {
  rip=$1; shift
  # shellcheck disable=SC2086  # $SSH is a word list by design
  $SSH "$REMOTE_USER@$rip" "sudo find $* -type f -print -quit" 2>/dev/null
}

# volumes_of HOST: the named volumes to pull from HOST (space-separated).
#   kdk-mon-01: Grafana's grafana.db (users, prefs, annotations, API keys; the
#     dashboards and datasources are file-provisioned from git) and Alertmanager's
#     silences + notification log. NOT Prometheus (monitoring_prometheus-data,
#     7.8 GB TSDB, 30-day retention: metrics history only, and the Pi stays lean).
volumes_of() {
  case "$1" in
    kdk-mon-01) echo "monitoring_grafana-data monitoring_alertmanager-data" ;;
    *) echo "" ;;
  esac
}
# volume_excludes VOLUME: rsync args for that volume.
#   grafana plugins/ (576 MB): the plugins Grafana 13 preinstalls itself on start
#   (decoupled core datasources + apps); unified-search/: a rebuildable index.
volume_excludes() {
  case "$1" in
    monitoring_grafana-data) echo "--exclude /plugins/ --exclude /unified-search/" ;;
    *) echo "" ;;
  esac
}

for spec in $HOSTS; do
  name="${spec%%:*}"; ip="${spec##*:}"
  echo "== collecting $name ($ip) =="
  ok=1
  mkdir -p "$DEST/$name"
  O=/opt/kdk-lab
  have=$(remote_first "$ip" "$O -mindepth 1 -path $O/stacks -prune -o -path $O/backup -prune -o -path $O/lost+found -prune -o"); prc=$?
  kept=$(first_file "$DEST/$name" stacks backup _docker-volumes .last-backup lost+found)
  if [ "$prc" -eq 0 ] && [ -z "$have" ] && [ -n "$kept" ]; then
    echo "   $name /opt/kdk-lab REFUSED: no file outside stacks/ and backup/ on the host but the mirror has (${kept#"$DEST/$name"/}); host dir empty or not mounted? mirror kept"
    ok=0
  else
    rsync -a --delete --delete-excluded --timeout=300 \
         -e "$SSH" \
         --rsync-path="sudo rsync" \
         --filter 'P /.last-backup' --filter 'P /_docker-volumes/' \
         --exclude 'stacks/' --exclude '/backup/' --exclude '/_docker-volumes/' \
         "$REMOTE_USER@$ip:$O/" "$DEST/$name/"
    rc=$?
    if rsync_ok "$rc"; then echo "   $name /opt/kdk-lab rc=$rc"
    else echo "   $name /opt/kdk-lab FAILED (rc=$rc)"; ok=0; fi
  fi
  for v in $(volumes_of "$name"); do
    vd=/var/lib/docker/volumes/$v/_data
    vf=$($SSH "$REMOTE_USER@$ip" "sudo find $vd -mindepth 1 -print -quit" 2>/dev/null); vrc=$?
    if [ "$vrc" -ne 0 ] || [ -z "$vf" ]; then
      echo "   $name volume $v missing or empty (rc=$vrc), previous copy kept"; ok=0; continue
    fi
    mkdir -p "$DEST/$name/_docker-volumes/$v"
    # shellcheck disable=SC2046  # volume_excludes is a fixed list of words
    rsync -a --delete --timeout=300 -e "$SSH" --rsync-path="sudo rsync" \
         $(volume_excludes "$v") \
         "$REMOTE_USER@$ip:/var/lib/docker/volumes/$v/_data/" "$DEST/$name/_docker-volumes/$v/"
    r=$?
    if rsync_ok "$r"; then echo "   $name volume $v rc=$r"
    else echo "   $name volume $v FAILED (rc=$r)"; ok=0; fi
  done
  if [ "$ok" = 1 ]; then
    touch "$DEST/$name/.last-backup"
    echo "   $name OK"
  else
    echo "   $name INCOMPLETE -- marker left stale for backup-verify"
  fi
done
exit 0
