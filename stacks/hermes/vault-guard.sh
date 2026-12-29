#!/bin/sh
# Wiki gold lock guard for the hermes stack (docs/services/hermes.md, "Wiki vault").
# Run by the Komodo pre_deploy as root on kdk-dkr-01, before compose builds or starts
# anything.
#
# Gold lives beside the vault (kodiak-wiki-gold) and compose mounts it read-only on the
# vault's wiki/ directory, the mount point. The agent can write the rest of the vault, so
# a mount point that is not a plain directory at container start would put gold somewhere
# else in the container and leave wiki/ under the agent's control. Order matters:
#   1. A running hermes container WITHOUT the read-only gold mount (its mountinfo, read
#      from the host) is stopped first, so nothing can change the vault between these
#      checks and `up`. With the lock in place the mount point is busy and cannot be
#      changed from inside, so the container keeps running (every merge redeploys).
#   2. Then the mount point must be a plain directory owned by uid 1000, never a symlink
#      or a file. It is created when missing (otherwise Docker would create it, as root).
#   3. The vault and the gold source are created when missing (uid 1000, mode 750) and
#      must not be symlinks.
# Exit 1 with "refusing to deploy: ..." stops the deploy.
set -eu
VAULT="${HERMES_VAULT:-/opt/kdk-lab/obsidian/kodiak-wiki}"
GOLD="${HERMES_GOLD:-/opt/kdk-lab/obsidian/kodiak-wiki-gold}"
NAME="${HERMES_CONTAINER:-hermes}"
LOCK=" /vault/kodiak-wiki/wiki ro,"
MP="$VAULT/wiki"

log() { echo "[vault-guard] $*"; }
refuse() { echo "[vault-guard] refusing to deploy: $*" >&2; exit 1; }

state=$(docker inspect -f '{{.State.Running}} {{.State.Restarting}} {{.State.Pid}}' "$NAME" 2>/dev/null) || state=absent
case "$state" in
absent) log "no $NAME container" ;;
"false false "*) log "$NAME is not running" ;;
*)
	pid=${state##* }
	if [ "${state%% *}" = true ] && [ "$pid" -gt 0 ] && [ -r "/proc/$pid/mountinfo" ]; then
		if grep -qF "$LOCK" "/proc/$pid/mountinfo"; then
			log "$NAME is running with the gold lock in place; leaving it running"
		else
			log "$NAME is running without the gold lock; stopping it before the checks"
			docker stop "$NAME" >/dev/null
		fi
	else
		log "cannot read the mountinfo of $NAME (state: $state); stopping it before the checks"
		docker stop "$NAME" >/dev/null
	fi
	;;
esac

for d in "$VAULT" "$GOLD"; do
	[ ! -L "$d" ] || refuse "$d is a symlink"
done
install -d -o 1000 -g 1000 -m 750 "$VAULT" "$GOLD"

[ ! -L "$MP" ] || refuse "$MP is a symlink; it must be a plain directory (the gold mount point)"
if [ -e "$MP" ] && [ ! -d "$MP" ]; then
	refuse "$MP is not a directory; it must be a plain directory (the gold mount point)"
fi
[ -d "$MP" ] || install -d -o 1000 -g 1000 -m 750 "$MP"
owner=$(stat -c %u "$MP")
[ "$owner" = 1000 ] || refuse "$MP is owned by uid $owner, not 1000"

# What is left in the mount point is hidden under the gold mount (gold lives in $GOLD).
n=$(find "$MP" -mindepth 1 -maxdepth 1 ! -name .gitkeep | wc -l)
[ "$n" -eq 0 ] || log "note: $n entries in $MP are hidden under the gold mount; gold is $GOLD"
log "ok: $MP is the mount point, gold is $GOLD"
