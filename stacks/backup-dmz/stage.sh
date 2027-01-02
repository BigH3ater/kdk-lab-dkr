#!/bin/sh
# backup-dmz rsync step (runs after the three pg dumps). Two parts, one marker:
#
# 1. /opt/kdk-lab -> /dest/kdk-dkr-dmz-01/state/ (rsync --delete --delete-excluded).
#    The excludes are paths that are live/torn (Postgres, Redis cluster dirs), certs,
#    repo clones or regenerable caches. --delete-excluded makes the mirror drop a
#    path once it is excluded (before 2027-01 the mirror still held ~14.8 GB of
#    them: Jellyfin metadata + cache, ABS podcasts, a torn tandoor/postgres copy).
#    state/ is written by this rsync only (the pg dumps and the marker live next to
#    it, in ../pgdump and ../.last-backup), so nothing in it needs protecting.
#
# 2. Small, irreplaceable app state that lives on the appdata NFS share instead of
#    /opt/kdk-lab -> /dest/kdk-dkr-dmz-01/appdata/<name>/ (a sibling of state/, so
#    part 1 never deletes it; pack.sh packs the whole host dir, so it goes offsite
#    in the DMZ archive):
#      jellyseerr (Seerr DB + settings, minus logs/ and cache/), wizarr (DB),
#      libreseerr (JSON state), satisfactory-mods (FactoryGame/Mods/, installed by
#      hand, steamcmd does not bring it back), silo-backup (ONLY the newest
#      complete Silo nightly backup set: pg_dump + restore set + manifest.json;
#      Silo writes it at 04:00 local, after this stage, so the copy is ~23.5 h old).
#      The copy is FLAT: appdata/silo-backup/ holds the set's files, not Silo's
#      backups/<server_id>/<set id>/ path; manifest.json has both ids
#      (docs/backups.md, "Restore the Silo backup set").
#    NOT copied, on purpose: Immich originals (the photos stage ships them),
#    Jellyfin metadata, ABS podcasts, Silo tmdb/tvdb artwork (re-fetchable), the
#    Satisfactory game files (steamcmd re-downloads them), silo-scratch.
#    Guard: /appdata must be an NFS mount in /proc/self/mountinfo (if the share is
#    down Docker binds the bare local mountpoint, and rsync --delete would wipe the
#    mirror copies) and each source must be a non-empty directory. A refused or
#    failed item keeps its previous copy.
#
# Empty-source guard (part 1): if /src has no file outside stacks/ and lost+found
# while state/ still holds files, the rsync is NOT run (--delete would empty
# state/ and the marker would say OK): `stage: state REFUSED`, state/ kept,
# marker stale. A missing /src is left to rsync (it fails without deleting).
#
# Marker: /dest/kdk-dkr-dmz-01/.last-backup is touched only when part 1 AND every
# item of part 2 succeeded, so a missing item pages through backup-verify's stale
# marker check ("kdk-dkr-dmz-01: stale backup"); the log says which part failed.
# rsync rc 24 ("file vanished", live files) counts as success. Always exits 0
# (the stage's gate waits on this container; backup-verify is the alarm).
set -u
SRC=${STAGE_SRC:-/src}
HOSTDIR=${STAGE_DEST:-/dest/kdk-dkr-dmz-01}
APP=${STAGE_APPDATA:-/appdata}
MOUNTINFO=${STAGE_MOUNTINFO:-/proc/self/mountinfo}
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

# fstype_of MOUNTPOINT: the filesystem type mounted exactly there (mountinfo
# field 5; the type follows the " - " separator), or empty.
fstype_of() {
  awk -v m="$1" '$5 == m { for (i = 7; i <= NF; i++) if ($i == "-") { t = $(i + 1); break } }
    END { print t }' "$MOUNTINFO" 2>/dev/null
}

# ---- 1. /opt/kdk-lab ---------------------------------------------------------
mkdir -p "$HOSTDIR/state"
have=""; [ -d "$SRC" ] && have=$(first_file "$SRC" stacks lost+found)
kept=$(first_file "$HOSTDIR/state" stacks lost+found)
if [ -d "$SRC" ] && [ -z "$have" ] && [ -n "$kept" ]; then
  echo "stage: state REFUSED: $SRC has no file outside stacks/ but state/ does (${kept#"$HOSTDIR"/}); source empty or not mounted? state/ kept"
  ok=0
else
  rsync -a --delete --delete-excluded \
    --exclude 'immich/postgres' --exclude 'identity/postgres' \
    --exclude 'tandoor/postgres' \
    --exclude 'dmz-proxy/letsencrypt' --exclude 'stacks/' \
    --exclude 'jellyfin/config/data/metadata' \
    --exclude 'jellyfin/config/cache' \
    --exclude 'audiobookshelf/podcasts' \
    --exclude 'jellyfin/config/data/transcodes' \
    --exclude 'silo/config/postgres' --exclude 'silo/config/redis' \
    "$SRC/" "$HOSTDIR/state/"
  rc=$?
  if rsync_ok "$rc"; then echo "stage: state rsync rc=$rc"
  else echo "stage: state rsync FAILED rc=$rc"; ok=0; fi
fi

# ---- 2. appdata ----------------------------------------------------------------
# copy_item SRC_REL NAME [rsync args]: /appdata/SRC_REL/ -> appdata/NAME/
copy_item() {
  s="$APP/$1"; d="$HOSTDIR/appdata/$2"; shift 2
  if [ ! -d "$s" ] || [ -z "$(ls -A "$s" 2>/dev/null)" ]; then
    echo "stage: appdata ${d##*/}: source ${s#"$APP"/} missing or empty, previous copy kept"; ok=0; return 0
  fi
  mkdir -p "$d"
  rsync -a --delete "$@" "$s/" "$d/"
  r=$?
  if rsync_ok "$r"; then echo "stage: appdata ${d##*/} rc=$r"
  else echo "stage: appdata ${d##*/} FAILED rc=$r"; ok=0; fi
}

t=$(fstype_of "$APP")
case "$t" in
  nfs|nfs4)
    copy_item jellyseerr jellyseerr --exclude '/logs/' --exclude '/cache/'
    copy_item wizarr wizarr
    copy_item libreseerr libreseerr
    # docs/services/satisfactory.md (Mods) disables the mods by renaming the folder
    # to Mods.disabled: that is a chosen state, not a loss, so keep the last copy
    # without failing the night.
    M=satisfactory-gamefiles/FactoryGame
    if [ ! -e "$APP/$M/Mods" ] && [ -d "$APP/$M/Mods.disabled" ]; then
      echo "stage: appdata satisfactory-mods: Mods/ is renamed to Mods.disabled (mods off), previous copy kept"
    else
      copy_item "$M/Mods" satisfactory-mods
    fi
    # Silo: the newest set named *-nightly whose manifest.json has completed_at
    # (the glob sorts by name = by time; one server id in practice).
    set=""
    for s in "$APP"/silo/artwork/backups/*/*-nightly; do
      [ -f "$s/manifest.json" ] && grep -q '"completed_at"' "$s/manifest.json" 2>/dev/null && set=$s
    done
    if [ -z "$set" ]; then
      echo "stage: appdata silo-backup: no complete *-nightly set under silo/artwork/backups, previous copy kept"; ok=0
    else
      # completed_at in the log: builder checks / people can see the set's age
      # (Silo writes it at 04:00 local, after this stage: ~23.5 h old is normal).
      cat_=$(grep -o '"completed_at": *"[^"]*"' "$set/manifest.json" | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/')
      echo "stage: appdata silo-backup: set ${set##*/} completed_at=${cat_:-unknown}"
      copy_item "${set#"$APP"/}" silo-backup
    fi
    ;;
  *)
    echo "stage: appdata: $APP is not an NFS mount (fstype '${t:-none}'; appdata share down?), every appdata copy kept as it was"; ok=0 ;;
esac

if [ "$ok" = 1 ]; then touch "$HOSTDIR/.last-backup"; echo "stage: OK, marker touched"
else echo "stage: INCOMPLETE, marker NOT touched (backup-verify will report kdk-dkr-dmz-01 stale)"; fi
exit 0
