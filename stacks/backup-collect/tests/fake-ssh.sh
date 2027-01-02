#!/bin/sh
# Test-only stand-in for ssh (collect-test.sh): no network. Plays the remote
# host from $FAKE_REMOTES/<ip>/: `hostkey` is the key the "server" presents,
# `root/` is its filesystem. Like real ssh with StrictHostKeyChecking=yes it
# refuses a host whose key line is not in UserKnownHostsFile; then it runs the
# remote command locally with `sudo` dropped and absolute paths re-rooted.
kh=""; strict=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) case "$2" in
          UserKnownHostsFile=*) kh=${2#*=} ;;
          StrictHostKeyChecking=*) strict=${2#*=} ;;
        esac
        shift 2 ;;
    -i|-l|-p|-F) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
host=${1#*@}; shift
key=$(cat "$FAKE_REMOTES/$host/hostkey" 2>/dev/null) || { echo "ssh: connect to host $host port 22: No route to host" >&2; exit 255; }
[ "$strict" = yes ] || { echo "fake-ssh: StrictHostKeyChecking is '$strict', want yes" >&2; exit 255; }
grep -qxF "$host ssh-ed25519 $key" "$kh" 2>/dev/null || { echo "Host key verification failed." >&2; exit 255; }
root="$FAKE_REMOTES/$host/root"
# The remote command reaches ssh as words a remote shell would re-split
# (--rsync-path "sudo rsync" is one word): split them the same way.
# shellcheck disable=SC2048,SC2086
set -- $*
[ "$1" = sudo ] && shift
n=$#; i=0
while [ "$i" -lt "$n" ]; do
  a=$1; shift
  case "$a" in /*) a="$root$a" ;; esac
  set -- "$@" "$a"; i=$((i + 1))
done
exec "$@"
