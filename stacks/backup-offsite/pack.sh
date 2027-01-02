#!/bin/sh
# Pack step for backup-offsite, runs BEFORE the rclone passes. Writes ONE
# zstd-compressed tar per host per night, SPLIT into parts of at most PART_SIZE
# (512 MiB):  /data/offsite/<host>-YYYY-MM-DD.tar.zst.part-NNN-of-MMM
# built from /data/<host>/ with the regenerable + must-never-leave paths dropped.
# Restore = concatenate the parts in name order and unpack:
#   cat <host>-YYYY-MM-DD.tar.zst.part-* | zstd -dc | tar -xf -
# (docs/services/backups.md#restore). MMM = the part count, so a missing part is
# visible from any one name.
#
# Why pack: the offsite rclone sync never finished a night when it pushed the raw
# tree -- thousands of churny small files. Proton Drive's API chokes on small-file
# VOLUME, so the tree ships as a handful of large archives.
# Why parts (2027-01): rclone's Proton backend freezes a whole rclone process after
# about three block-upload 502s (rclone issue #10224, upstream Proton-API-Bridge
# permit leak, not fixed in 1.76.1), and every 502 restarts the file in flight from
# zero. With one 7 GB file per host a night never finished; with <= 512 MiB parts a
# freeze or a 502 costs one part, and offsite.sh runs many short passes (each a
# fresh process). Numbers in stacks/backup-offsite/README.md.
#
# zstd + GNU tar are apk-added at runtime when missing -- same pattern as
# backup-verify's curl; alpine is already pinned + in the advisory-watch catalog,
# so no new image. busybox split cuts the parts. Best-effort: always exits 0
# (offsite.sh + backup-verify are the source of truth). Keeps the newest KEEP
# NIGHTS per host locally (by the date in the name, old single-file
# <host>-DATE.tar.zst archives and part sets alike). Also packs the CAD library
# (/src/3d-prints, read-only) as offsite/3d-prints-YYYY-MM-DD.tar.zst.part-*.
#
# GUARD (fail closed): before writing anything it checks that /data is the real
# backup tree -- an NFS mount (/proc/self/mountinfo; with /mnt/backup down on
# kdk-dkr-04 Docker binds a bare local directory) that holds at least one host's
# .last-backup marker. Otherwise it packs nothing, rotates nothing, and says why
# in the status file. Every run writes /data/.pack-status (outside offsite/, never
# shipped), which offsite.sh reads before it syncs:
#   date=D ts=EPOCH guard=ok|refused:<why> sets=N parts=N failed=<name,...>|none
# failed= lists every archive not written tonight: <name> when tar/split/mv
# failed, <name>:missing when its source dir is missing or empty. backup-verify
# FAILs on it (and on a missing, stale or refused status).
# Parts are staged in /data/.pack-tmp/ (same filesystem, outside every offsite
# filter) and renamed into offsite/ only after tar and split both succeeded, so a
# half-written part never reaches offsite/. A re-run on the same date replaces that
# date's whole set (old-format file and surplus parts included).
#
# After packing it REPORTS what the night produced, as logfmt lines on stdout
# (Alloy ships them to Loki as {stack="backup-offsite", service="pack"}; the
# Grafana "Nightly backups" dashboard and the BackupFileShrank rule read them):
#   backup-manifest date=D kind=archive|pgdump host=H series=S name=F bytes=N prev_bytes=N|none pct=P|none [parts=N]
#     one per archive set in /data/offsite/ and per /data/<host>/pgdump/ dump dated D;
#     for an archive name= is the logical <series>-D.tar.zst, bytes= the sum of its
#     parts, parts= their count; prev = the same series' previous PART set (an
#     old single-file archive is not compared, so the one-off drop when the
#     2027-01 excludes landed does not fire BackupFileShrank) or the previous dump
#     of that DB; pct = bytes*100/prev_bytes.
#   backup-change date=D op=added|changed|removed path="..."      (at most 300)
#   backup-change-summary date=D added=N changed=N removed=N truncated=true|false baseline=false files=N
#     the file list (path, size, mtime) of the newest 3d-prints archive against the
#     previous one (either format). With no previous archive: ONE summary line
#     with baseline=true.
# Reporting is best-effort (a subshell, errors ignored) and never fails pack.
#
# Usage: pack.sh                          guard, pack, rotate, copy the marker, status, report (nightly)
#        pack.sh --report-only [DATE]     ONLY report, from the files already on disk:
#            no pack, no rotation, no marker copy, nothing in /data is written.
#            DATE defaults to the newest archive date in /data/offsite. Then sleeps
#            REPORT_HOLD seconds (default 90): Alloy's discovery.docker refreshes
#            every 60 s and only sees RUNNING containers, so a container that exits
#            sooner is never shipped (the dkr-01 one-shot gap).
# Test hooks (tests/pack-test.sh): PACK_DATA, PACK_CAD_SRC, PACK_MOUNTINFO,
# PACK_PART_SIZE (busybox split -b syntax, e.g. 1m).
# shellcheck disable=SC2086,SC2231  # $DPAT / $PPAT are glob patterns, unquoted on purpose
set -u
KEEP=3
DATE=$(date +%F)
DATA=${PACK_DATA:-/data}
OUT=$DATA/offsite
CADSRC=${PACK_CAD_SRC:-/src/3d-prints}
MOUNTINFO=${PACK_MOUNTINFO:-/proc/self/mountinfo}
PART_SIZE=${PACK_PART_SIZE:-512m}
STATUS=$DATA/.pack-status
STAGE=$DATA/.pack-tmp
HOSTS="kdk-dkr-01 kdk-dkr-dmz-01 kdk-dkr-02 kdk-dkr-03 kdk-mon-01 kdk-dkr-04"
CHANGE_MAX=300
MODE=pack
DPAT='[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
PPAT='part-[0-9][0-9][0-9]-of-[0-9][0-9][0-9]'
# --report-only is looked for in EVERY argument (and a YYYY-MM-DD anywhere is the
# date), so `compose run pack /pack.sh --report-only` without --entrypoint (which
# runs `/bin/sh /pack.sh /pack.sh --report-only`) still only reports, never packs.
RDATE=""
for a in "$@"; do
  case "$a" in
    --report-only) MODE=report ;;
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) RDATE=$a ;;
  esac
done

# set_files SERIES DATE [parts]: the files of one archive set, one per line, in
# restore order: its parts (the glob sorts them) or, with none, the old-format
# single SERIES-DATE.tar.zst (skipped with "parts").
set_files() {
  sf_n=0
  for sf_f in "$OUT/$1-$2.tar.zst."$PPAT; do
    [ -f "$sf_f" ] && { echo "$sf_f"; sf_n=1; }
  done
  if [ "$sf_n" = 0 ] && [ "${3:-}" != parts ] && [ -f "$OUT/$1-$2.tar.zst" ]; then
    echo "$OUT/$1-$2.tar.zst"
  fi
  return 0
}
# set_bytes SERIES DATE [parts]: total bytes of that set (0 = none).
set_bytes() {
  set_files "$@" | while read -r sb_f; do stat -c %s "$sb_f"; done | awk '{ s += $1 } END { print s + 0 }'
}
# set_dates SERIES [parts]: the dates SERIES has a set for, oldest first.
set_dates() {
  for sd_f in "$OUT/$1-"$DPAT.tar.zst "$OUT/$1-"$DPAT.tar.zst.$PPAT; do
    [ -f "$sd_f" ] || continue
    if [ "${2:-}" = parts ]; then case $sd_f in *.tar.zst) continue ;; esac; fi
    sd_b=${sd_f##*/}; sd_b=${sd_b#"$1"-}; echo "${sd_b%%.tar.zst*}"
  done | sort -u
}
# prev_date SERIES DATE [parts]: SERIES' newest set date before DATE, or empty.
prev_date() {
  set_dates "$1" "${3:-}" | awk -v c="$2" '$0 < c { p = $0 } END { print p }'
}
# date_of FILE: the YYYY-MM-DD before .tar.zst in an offsite file name.
date_of() {
  do_b=${1##*/}; do_b=${do_b%%.tar.zst*}; echo "${do_b#"${do_b%??????????}"}"
}

if [ "$MODE" = report ]; then
  DATE=$RDATE
  if [ -z "$DATE" ]; then
    for f in "$OUT"/*-$DPAT.tar.zst "$OUT"/*-$DPAT.tar.zst.$PPAT; do
      [ -f "$f" ] || continue
      d=$(date_of "$f")
      awk -v a="$d" -v c="$DATE" 'BEGIN { exit !(a > c) }' && DATE=$d
    done
  fi
fi

# prev_of DIR SERIES DATE EXT: basename of SERIES' newest file in DIR dated
# before DATE (SERIES-YYYY-MM-DD.EXT), or empty. The glob sorts by name, and
# ISO dates sort by name, so the last match before DATE wins.
prev_of() {
  cur="$2-$3$4"; best=""
  for p in "$1/$2"-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"$4"; do
    [ -f "$p" ] || continue
    b=${p##*/}
    awk -v a="$b" -v c="$cur" 'BEGIN { exit !(a < c) }' && best=$b
  done
  printf '%s' "$best"
}

# manifest KIND HOST SERIES DIR FILE PREV: one backup-manifest line (pg dumps).
manifest() {
  bytes=$(stat -c %s "$4/$5" 2>/dev/null) || return 0
  pb=none; pct=none
  if [ -n "$6" ] && pb=$(stat -c %s "$4/$6" 2>/dev/null); then
    pct=$(awk -v b="$bytes" -v p="$pb" 'BEGIN { if (p > 0) printf "%.1f", b * 100 / p; else print "none" }')
  else
    pb=none
  fi
  echo "backup-manifest date=$DATE kind=$1 host=$2 series=$3 name=$5 bytes=$bytes prev_bytes=$pb pct=$pct"
}

# arc_manifest SERIES: one backup-manifest line for SERIES' archive set of DATE.
arc_manifest() {
  am_b=$(set_bytes "$1" "$DATE"); am_n=$(set_files "$1" "$DATE" | wc -l | tr -d ' ')
  am_p=$(prev_date "$1" "$DATE" parts); am_pb=none; am_pct=none
  if [ -n "$am_p" ]; then
    am_pb=$(set_bytes "$1" "$am_p" parts)
    am_pct=$(awk -v b="$am_b" -v p="$am_pb" 'BEGIN { if (p > 0) printf "%.1f", b * 100 / p; else print "none" }')
  fi
  echo "backup-manifest date=$DATE kind=archive host=$1 series=$1 name=$1-$DATE.tar.zst bytes=$am_b prev_bytes=$am_pb pct=$am_pct parts=$am_n"
}

# cad_list DATE: "path<TAB>size<TAB>mtime" for every regular file in the
# 3d-prints archive of DATE (either format), path without the leading 3d-prints/.
# GNU tar's default quoting (escape) turns tabs/newlines in names into \t / \n,
# so one line per file.
cad_list() {
  # shellcheck disable=SC2046  # one path per line, names never hold spaces
  cat $(set_files 3d-prints "$1") 2>/dev/null | zstd -dcq 2>/dev/null | tar --full-time -tvf - 2>/dev/null | awk '
    /^-/ {
      if (!match($0, /^[^ ]+ +[^ ]+ +[0-9]+ +[0-9-]+ +[0-9:]+ /)) next
      split(substr($0, 1, RLENGTH), f, / +/)
      p = substr($0, RLENGTH + 1); sub(/^3d-prints\//, "", p)
      printf "%s\t%s\t%s %s\n", p, f[3], f[4], f[5]
    }'
}

# cad_changes: added/changed/removed between the newest two 3d-prints archives.
cad_changes() {
  [ -n "$(set_files 3d-prints "$DATE")" ] || return 0
  if ! tar --version 2>/dev/null | grep -q 'GNU tar' || ! command -v zstd >/dev/null 2>&1; then
    echo "pack: report: GNU tar/zstd missing, CAD change list skipped"; return 0
  fi
  tmpd=$(mktemp -d) || return 0
  cad_list "$DATE" > "$tmpd/new"
  prev=$(prev_date 3d-prints "$DATE")
  if [ -z "$prev" ]; then
    echo "backup-change-summary date=$DATE added=0 changed=0 removed=0 truncated=false baseline=true files=$(wc -l < "$tmpd/new" | tr -d ' ')"
    rm -rf "$tmpd"; return 0
  fi
  cad_list "$prev" > "$tmpd/old"
  # Paths are always quoted, with \ and " escaped, so the line stays logfmt.
  awk -F '\t' -v date="$DATE" -v max="$CHANGE_MAX" '
    function q(s) { gsub(/\\/, "\\\\", s); gsub(/"/, "\\\"", s); return "\"" s "\"" }
    function out(op, p) {
      cnt[op]++
      if (shown < max) { printf "backup-change date=%s op=%s path=%s\n", date, op, q(p); shown++ }
      else trunc = "true"
    }
    FILENAME == ARGV[1] { n++; np[n] = $1; nv[$1] = $2 FS $3; next }
    { m++; op_[m] = $1; ov[$1] = $2 FS $3 }
    END {
      trunc = "false"
      for (i = 1; i <= n; i++) { p = np[i]; if (!(p in ov)) out("added", p); else if (ov[p] != nv[p]) out("changed", p) }
      for (i = 1; i <= m; i++) { p = op_[i]; if (!(p in nv)) out("removed", p) }
      printf "backup-change-summary date=%s added=%d changed=%d removed=%d truncated=%s baseline=false files=%d\n",
        date, cnt["added"], cnt["changed"], cnt["removed"], trunc, n
    }' "$tmpd/new" "$tmpd/old"
  rm -rf "$tmpd"
}

# report: the manifest for DATE (archives, then every host's pg dumps), then the
# CAD change list. Reads only.
report() {
  for s in $(for f in "$OUT"/*-"$DATE".tar.zst "$OUT"/*-"$DATE".tar.zst.$PPAT; do
      [ -f "$f" ] || continue
      b=${f##*/}; echo "${b%-"$DATE".tar.zst*}"
    done | sort -u); do
    arc_manifest "$s"
  done
  for d in "$DATA"/*/pgdump; do
    [ -d "$d" ] || continue
    h=${d%/pgdump}; h=${h##*/}
    for f in "$d"/*-"$DATE".sql.gz; do
      [ -f "$f" ] || continue
      b=${f##*/}; s=${b%-"$DATE".sql.gz}
      manifest pgdump "$h" "$s" "$d" "$b" "$(prev_of "$d" "$s" "$DATE" .sql.gz)"
    done
  done
  cad_changes
}

# need_tools: GNU tar + zstd, apk-added only when missing.
need_tools() {
  if tar --version 2>/dev/null | grep -q 'GNU tar' && command -v zstd >/dev/null 2>&1; then return 0; fi
  apk add --no-cache tar zstd >/dev/null 2>&1
}

if [ "$MODE" = report ]; then
  # tar + zstd are only needed for the CAD change list; the manifest works without.
  need_tools || echo "pack: apk add tar zstd failed"
  if [ -z "$DATE" ]; then
    echo "pack: report-only: no dated archives in $OUT, nothing to report"
  else
    echo "pack: report-only for $DATE (no pack, no rotation, nothing written)"
    ( report ) || echo "pack: report failed (ignored)"
  fi
  sleep "${REPORT_HOLD:-90}"
  exit 0
fi

# write_status GUARD: the one status line offsite.sh reads (tmp + mv, atomic).
SETS=0; PARTS=0; FAILED=""
write_status() {
  echo "date=$DATE ts=$(date +%s) guard=$1 sets=$SETS parts=$PARTS failed=${FAILED:-none}" > "$STATUS.tmp" \
    && mv "$STATUS.tmp" "$STATUS"
}
# refuse WHY: pack nothing, rotate nothing, say why (status + log), exit 0.
refuse() {
  echo "pack: REFUSED ($1): nothing packed, nothing rotated; offsite leaves the archives out tonight"
  write_status "refused:$1" 2>/dev/null || echo "pack: could not write $STATUS"
  exit 0
}
# clean_stage: empty the staging dir (flat files only, created by this script).
clean_stage() { rm -f "$STAGE"/p.* "$STAGE"/.tar-rc 2>/dev/null; return 0; }

# GUARD. fstype of the mount whose mount point is exactly $DATA (field 5 of
# mountinfo; the type follows the " - " separator); the bind of the NFS
# /mnt/backup/dkr reports nfs4. Same check as backup-photos' photos.sh.
fst=$(awk -v m="$DATA" '$5 == m { for (i = 7; i <= NF; i++) if ($i == "-") { t = $(i + 1); break } }
  END { print t }' "$MOUNTINFO" 2>/dev/null)
case $fst in nfs|nfs4) ;; *) refuse "not-nfs:${fst:-none}" ;; esac
nm=0
for host in $HOSTS; do [ -f "$DATA/$host/.last-backup" ] && nm=$((nm + 1)); done
[ "$nm" -gt 0 ] || refuse "empty-tree"
need_tools || refuse "no-tools"
mkdir -p "$OUT" "$STAGE" || refuse "no-offsite-dir"
# Leftovers of a killed run (both only ever written by this script).
clean_stage; rm -f "$OUT"/.*.partial 2>/dev/null

# Dropped from every host archive, read by `tar -X` (patterns are matched by
# tar itself, so NOT shell-globbed here). GNU tar wildcards cross '/', so a
# pattern like */cache drops a dir named `cache` at any depth; a pattern that
# matches nothing is ignored, so one list covers every host. Patterns are kept
# SPECIFIC on purpose: an earlier `*cache*` / `*/metadata` would have eaten real
# state -- homebridge `cachedAccessories` + `IdentifierCache.json` (HomeKit
# re-pair), HA `unifiprotect_cache`, arr `cache.db`, and Audiobookshelf's own
# `metadata/` (which holds ABS backups + covers). So:
#   backup/  = rclone.conf (the Proton creds themselves -- must never go offsite)
#   stacks/  = Komodo repo clones (already on GitHub)
#   pgdump/  = already ships as its own single .sql.gz files
#   caches   = only dirs literally named cache/.cache/Cache/__pycache__
#   jellyfin config/data/{metadata,transcodes} = re-fetchable artwork (6.5 G);
#              the real Jellyfin DB (config/data/data) is kept
#   immich/model-cache = Immich's ML models (2.1 G), re-downloaded on start
#   satisfactory/backups = the game image's own rotating copies of saved/
#              (3.6 G); saved/ itself (the live saves) stays in the archive
#   silo/config.pre-* = the by-hand rollback copy taken before a Silo upgrade
#              (0.7 G incl. a stopped postgres dir); the live silo/config stays
#   These three stay in the NAS mirror (/mnt/backup/dkr/<host>/...); only the
#   offsite archive drops them.
#   the rest = logs, art, node_modules and other regenerable churn
EXFILE=/tmp/pack-excludes
cat > "$EXFILE" <<'EOF'
*/backup
*/stacks
*/pgdump
*/lost+found
*/node_modules
*/cache
*/Cache
*/.cache
*/__pycache__
*/Definitions
*/MediaCover
*/jellyfin/config/data/metadata
*/jellyfin/config/data/transcodes
*/immich/model-cache
*/satisfactory/backups
*/silo/config.pre-*
*/logs
*.log
*/Tdarr/DB2/JobReports
*/tandoor/staticfiles
*/audiobookshelf/podcasts
*/proton-bridge/*/updates
EOF

# pack_one NAME PARENT DIR EXCLUDES: tar + zstd PARENT/DIR (archive paths start
# with DIR/), split into PART_SIZE parts in $STAGE, then publish them as
# $OUT/NAME-$DATE.tar.zst.part-NNN-of-MMM and keep the newest KEEP dates for NAME.
pack_one() {
  name=$1; parent=$2; dir=$3; excl=$4
  clean_stage
  echo "pack: $name -> $name-$DATE.tar.zst.part-* ($PART_SIZE parts)"
  # --warning=no-file-ignored silences the "socket ignored" notices (bridge
  # .gnupg sockets); --ignore-failed-read keeps going if a live file vanishes.
  # zstd -T0 uses all cores; level 3 keeps memory tiny (fits mem_limit). tar's
  # own exit code goes through a file (the pipeline's is split's).
  { tar --use-compress-program="zstd -T0 -3 -q" -X "$excl" \
      --warning=no-file-ignored --ignore-failed-read \
      -cf - -C "$parent" "$dir"
    echo $? > "$STAGE/.tar-rc"; } | split -b "$PART_SIZE" -a 3 - "$STAGE/p."
  src=$?
  trc=$(cat "$STAGE/.tar-rc" 2>/dev/null); trc=${trc:-none}
  n=$(find "$STAGE" -maxdepth 1 -type f -name 'p.*' | wc -l | tr -d ' ')
  # tar rc=1 = a file changed/vanished mid-read (live state) -- archive is still
  # good, keep it. Any other tar code, a split error (disk full) or no part at
  # all is a real failure: drop the staged parts, keep the older nights.
  if { [ "$trc" != 0 ] && [ "$trc" != 1 ]; } || [ "$src" != 0 ] || [ "$n" -eq 0 ] || [ "$n" -gt 999 ]; then
    echo "pack: $name failed (tar rc=$trc, split rc=$src, parts=$n), older archives kept"
    clean_stage; FAILED="$FAILED${FAILED:+,}$name"; return 0
  fi
  # Publish: drop any earlier set of the same date (a re-run, either format),
  # then rename the parts in (same filesystem; busybox split names them p.aaa,
  # p.aab, ... so the glob is in stream order). offsite.sh syncs only after the
  # status line at the end says this pack finished.
  rm -f "$OUT/$name-$DATE.tar.zst" "$OUT/$name-$DATE.tar.zst."$PPAT
  mm=$(printf %03d "$n"); i=0
  for p in "$STAGE"/p.*; do
    i=$((i + 1))
    mv "$p" "$OUT/$name-$DATE.tar.zst.part-$(printf %03d "$i")-of-$mm" \
      || { echo "pack: $name: mv failed"; clean_stage; FAILED="$FAILED${FAILED:+,}$name"; return 0; }
  done
  clean_stage
  SETS=$((SETS + 1)); PARTS=$((PARTS + n))
  # Keep the newest KEEP dates for this name (both formats); delete older ones.
  set_dates "$name" | sort -r | tail -n +$((KEEP + 1)) | while read -r old; do
    echo "pack: $name: rotate out $old"
    rm -f "$OUT/$name-$old.tar.zst" "$OUT/$name-$old.tar.zst."$PPAT
  done
}

# Only these explicit host dirs are packed (each via `tar -C /data <host>`), so
# the archive never recurses /data/offsite (our own output) or /data/.pack-tmp --
# both are siblings of the host dirs, not under one.
for host in $HOSTS; do
  [ -d "$DATA/$host" ] || { echo "pack: $host missing, FAILED"; FAILED="$FAILED${FAILED:+,}$host:missing"; continue; }
  pack_one "$host" "$DATA" "$host" "$EXFILE"
done

# CAD library: the owner's laptop ~/cad, pushed every 15 min by cad-sync to
# kdk-nas-01 tankz3/3d-prints, mounted read-only on dkr-04 at /mnt/3d-prints
# (docs/runbooks/cad-library.md). Its OWN exclude list: the host list above
# drops dirs named backup/stacks/cache/logs/Definitions..., which could be real
# CAD project folders. Only regenerable noise is dropped here. Lock files come in
# two shapes: LibreOffice's `.~lock.<name>#` (.~lock*) and SolidCraft's
# `.~<name>.sc.lock` (.~*.lock); keep both in step with hosts/mbp-dev/cad-sync.sh.
# An empty /src/3d-prints means the NFS mount is down (Docker bind-mounts the
# bare mountpoint dir): skip, so a dead mount never rotates good archives out;
# it goes into failed= as 3d-prints:missing, and backup-verify FAILs on that.
CADEX=/tmp/pack-excludes-3d-prints
cat > "$CADEX" <<'EOF'
*.log
__pycache__
.~lock*
.~*.lock
EOF
if [ -n "$(ls -A "$CADSRC" 2>/dev/null)" ]; then
  pack_one 3d-prints "${CADSRC%/*}" "${CADSRC##*/}" "$CADEX"
  # backup-verify runs on kdk-dkr-01 and cannot see /mnt/3d-prints, so hand it
  # the laptop's sync marker (content + mtime) at the backup root. Outside
  # offsite/, so it is never shipped to Proton.
  if [ -f "$CADSRC/.last-sync" ]; then
    cat "$CADSRC/.last-sync" > "$DATA/.3d-prints-last-sync.tmp" \
      && touch -r "$CADSRC/.last-sync" "$DATA/.3d-prints-last-sync.tmp" \
      && mv "$DATA/.3d-prints-last-sync.tmp" "$DATA/.3d-prints-last-sync"
  else
    rm -f "$DATA/.3d-prints-last-sync"
  fi
else
  echo "pack: $CADSRC empty or missing (is /mnt/3d-prints mounted on dkr-04?), FAILED"
  FAILED="$FAILED${FAILED:+,}3d-prints:missing"
fi

rmdir "$STAGE" 2>/dev/null
write_status ok || echo "pack: could not write $STATUS"
echo "pack: done ($SETS sets, $PARTS parts tonight, failed=${FAILED:-none}; $(find "$OUT" -maxdepth 1 -type f -name '*.tar.zst*' ! -name '.*' | wc -l | tr -d ' ') files in $OUT)"
( report ) || echo "pack: report failed (ignored)"
exit 0
