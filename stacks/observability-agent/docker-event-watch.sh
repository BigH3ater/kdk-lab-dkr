#!/bin/sh
# Per-host container watchdog: pages Pushover when a container crashes
# (die with a non-graceful exit code) or reports an unhealthy health status.
# It also LOGS (never pages) container `create` and image `pull` events with the
# image reference, so the Loki rules HostUnknownImageOnDmz and
# RequestAppsContainerChange (stacks/loki/rules/) can see what got pulled/run.
# Uses the Docker API (socket), so it is independent of the storage driver
# that breaks cAdvisor name resolution on this host. NODE_NAME comes from the
# container env; Pushover creds from the mounted /pushover.env.
#
# Deploy-noise guards (2026-10-30):
#   - A die with exit 137 (SIGKILL) or 143 (SIGTERM) is how Komodo recreates or
#     stops a container, and 130 (SIGINT) is the same for images whose STOPSIGNAL
#     is SIGINT (satisfactory, 2026-12-12), so none is paged immediately. Instead
#     it is deferred for EVENT_WATCH_DIE_GRACE seconds and the page is cancelled
#     if a `start` for the SAME container name arrives in time (a recreate). A
#     130/137/143 that does NOT come back still pages -- the service went down
#     and stayed down.
#     Every other non-zero exit (a real crash) pages at once, as before.
#   - The "kdk container watch online" startup ping is log-only unless
#     EVENT_WATCH_ONLINE_PAGE=1; it fired once per host on every deploy wave.
#
# Blind-watcher visibility (2026-12-29, after the 2026-12-28 obs-socket-proxy
# stale-inode outage, when every `docker events` call failed for ~11 h and this
# script logged nothing):
#   - A stream that ends with an error logs "EVENTS STREAM FAILED" with the
#     Docker CLI's error text: on the first failure, then at most every 5 min
#     while it keeps failing. A clean end (rc 0, no stderr) logs one line.
#   - A background ticker logs "event-watch heartbeat: events stream up" every
#     EVENT_WATCH_HEARTBEAT seconds (300), but only while the long-running
#     stream is up AND a bounded `docker events --since/--until` call through
#     the proxy succeeds. Otherwise it logs "event-watch heartbeat SKIPPED".
#     Loki rule DockerEventWatchBlind (stacks/loki/rules/shipping.yml) fires
#     when a host still ships Docker logs but no heartbeat. The ticker runs
#     beside the event loop, so it shows the watcher stopped, the stream down
#     or the Docker API unreachable; it does not prove the loop below is still
#     reading (a stuck reader would keep beating). A hung stream (connects,
#     then goes silent) logs no FAILED line either: if the proxy or daemon is
#     what hangs, the bounded probe times out too, so only "heartbeat SKIPPED"
#     is logged and the rule fires; if only that one long connection hangs
#     while new calls work, the heartbeat goes on (same limit as a stuck
#     reader). Never paged from here: if the proxy is down this script
#     cannot reach Docker either, and Alloy (same proxy) cannot ship these
#     lines until it recovers, so the per-host LokiShippingStalled rule owns
#     that case.
set -u
# Grace window (seconds) to wait for a recreate `start` before paging a 130/137/143
# die. busybox date/read only; state lives in /tmp like the rate-limit state.
GRACE="${EVENT_WATCH_DIE_GRACE:-90}"
WATCH_ONLINE_PAGE="${EVENT_WATCH_ONLINE_PAGE:-0}"
apk add --no-cache curl >/dev/null 2>&1 || true
. /pushover.env
log() { echo "$(date '+%F %T') $*" >&2; }   # stderr = unbuffered, visible in docker logs
notify() {
  log "PUSH[$3]: $1 -- $2"
  curl -s -o /dev/null --max-time 10 https://api.pushover.net/1/messages.json \
    --form-string token="$PUSHOVER_TOKEN" --form-string user="$PUSHOVER_USER" \
    --form-string title="$1" --form-string message="$2" --form-string priority="${3:-1}"
}
# Per-container rate limit for crash/unhealthy pages. A restart:unless-stopped
# container that can't start pages every ~25s otherwise (NUT 2026-10-07: 525
# pages in 12h; 2026-10-17: 896). First page is priority 1; while the problem
# persists, at most one priority-0 reminder per COOLDOWN with the suppressed
# count. State is per-kind in /tmp (a watcher restart re-arms the first page).
COOLDOWN=14400
page_limited() {   # $1 = state key, $2 = title, $3 = message
  st="/tmp/rl-$1"; now=$(date +%s); last=0; n=0
  [ -f "$st" ] && read -r last n < "$st"
  if [ ! -f "$st" ] || [ $((now - last)) -ge "$COOLDOWN" ]; then
    if [ "${n:-0}" -gt 0 ]; then
      notify "$2" "$3 (still failing: +${n} more since the last page)" 0
    else
      notify "$2" "$3" 1
    fi
    echo "$now 0" > "$st"
  else
    echo "$last $((n + 1))" > "$st"
    log "  rate-limited: $1 (suppressed $((n + 1)) since last page)"
  fi
}
# Defer a 130/137/143 die: record it, wait GRACE in the background, then page only
# if no `start` for the same name arrived AFTER the die (i.e. it was not a
# recreate and the service stayed down). Backgrounded so the event loop keeps
# reading, like the unhealthy debounce below.
defer_die() {   # $1 = container name, $2 = exit code
  dname="$1"; dcode="$2"; dts=$(date +%s)
  echo "$dts" > "/tmp/die-${dname}"
  ( sleep "$GRACE"
    st=0; [ -f "/tmp/start-${dname}" ] && read -r st < "/tmp/start-${dname}"
    if [ "${st:-0}" -ge "$dts" ]; then
      log "  die grace: ${dname} restarted within ${GRACE}s (code ${dcode}) -- recreate, no page"
    else
      page_limited "die-${dname}" "kdk container down: ${NODE_NAME}" \
        "${dname} exited (code ${dcode}) on ${NODE_NAME} and did not restart within ${GRACE}s"
    fi
  ) &
}
if [ "$WATCH_ONLINE_PAGE" = "1" ]; then
  notify "kdk container watch online" "Docker-event watcher started on ${NODE_NAME}." -1
else
  log "kdk container watch online on ${NODE_NAME} (startup ping log-only; set EVENT_WATCH_ONLINE_PAGE=1 to page)"
fi
# Stream state shared with the heartbeat ticker (files: the pipe sides are subshells).
STREAM_UP=/tmp/events-stream-up      # exists while `docker events` runs
FAILING=/tmp/events-failing          # "<first-fail-epoch> <tries>" while it fails
HEARTBEAT="${EVENT_WATCH_HEARTBEAT:-300}"
rm -f "$STREAM_UP" "$FAILING"
( sleep 15   # let the first stream connect
  while true; do
    now=$(date +%s)
    # timeout: --until bounds the query, not the wait (the proxy's events
    # backend has no server timeout), and a hung probe would stop the ticker.
    if [ -f "$STREAM_UP" ] && timeout 10 docker events --since "$((now - 1))" --until "$now" \
         --filter type=container >/dev/null 2>&1; then
      if [ -f "$FAILING" ]; then
        read -r fs ft 2>/dev/null < "$FAILING" || { fs=$now; ft=0; }
        log "events stream restored on ${NODE_NAME} after $((now - fs))s (${ft} failed tries)"
        rm -f "$FAILING"
      fi
      log "event-watch heartbeat: events stream up on ${NODE_NAME}"
    else
      log "event-watch heartbeat SKIPPED on ${NODE_NAME}: events stream down or Docker API unreachable"
    fi
    sleep "$HEARTBEAT"
  done
) &
last_fail_log=0; last_clean_log=0; clean_n=0
while true; do
  # Same-key filters OR, different keys AND:
  #   (container|image) x (die|start|health_status|create|pull).
  # `start` is tracked so a just-seen 130/137/143 die can be recognised as a recreate.
  # rc and stderr go to files: the pipe would lose docker's exit status.
  { date +%s > "$STREAM_UP"; cp "$STREAM_UP" /tmp/events.start
    docker events --filter type=container --filter type=image \
      --filter event=die --filter event=start --filter event=health_status \
      --filter event=create --filter event=pull \
      --format '{{.Actor.Attributes.name}}|{{.Action}}|{{.Actor.Attributes.exitCode}}|{{index .Actor.Attributes "com.docker.compose.project"}}|{{.Type}}|{{.Actor.Attributes.image}}|{{.Actor.ID}}' 2>/tmp/events.err
    echo "$?" > /tmp/events.rc
    rm -f "$STREAM_UP"; } |
  while IFS='|' read -r name action code project etype image actor; do
    # Image pull: log the reference for Loki, nothing else (Actor.ID = the ref).
    if [ "$etype" = "image" ]; then
      log "event type=image action=$action image=$actor"
      continue
    fi
    log "event name=$name action=$action code=$code project=$project image=$image"
    # Container create: logged above for Loki, never paged.
    [ "$action" = "create" ] && continue
    # Only alert on containers that are part of a long-running compose SERVICE.
    # Skip:
    #   - ad-hoc `docker run` (no compose project) -- diagnostics, one-off tools;
    #     these exit non-zero routinely and are not services.
    #   - one-shot backup stacks (backup-*) -- they exit by design; backup-verify
    #     is their dedicated alert and would otherwise double-page.
    case "$project" in
      "") log "  ignore: no compose project (ad-hoc container)"; continue ;;
      backup-*) log "  ignore: one-shot backup stack ($project)"; continue ;;
    esac
    case "$action" in
      start)
        # Remember the restart so a 130/137/143 die just seen for this name is
        # recognised as a recreate and its deferred page is cancelled.
        date +%s > "/tmp/start-${name}" 2>/dev/null || true ;;
      die)
        case "${code:-0}" in
          0) : ;;        # clean exit
          130|137|143)   # SIGINT / SIGKILL / SIGTERM: how Komodo recreates/stops -> defer
            defer_die "$name" "$code" ;;
          *) page_limited "die-${name}" "kdk container down: ${NODE_NAME}" \
               "${name} exited (code ${code}) on ${NODE_NAME}" ;;
        esac ;;
      *unhealthy*)
        # Debounce transient health flaps (e.g. fanctl BMC/IPMI blips recover in
        # ~30s): re-check after 60s in the background and only page if STILL
        # unhealthy. Backgrounded so the event loop keeps reading new events.
        ( sleep 60
          h=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo gone)
          if [ "$h" = "unhealthy" ]; then
            page_limited "unhealthy-${name}" "kdk container unhealthy: ${NODE_NAME}" \
              "${name} is unhealthy on ${NODE_NAME}"
          else
            log "  unhealthy debounced: ${name} recovered (now ${h})"
          fi
        ) & ;;
    esac
  done
  rc=$(cat /tmp/events.rc 2>/dev/null || echo '?')
  err=$(tr '\n' ' ' < /tmp/events.err 2>/dev/null | cut -c1-200)
  now=$(date +%s)
  if [ "$rc" = "0" ] && [ -z "$err" ]; then
    # At most one line per 300 s, like the FAILED line: a stream that keeps
    # ending with rc 0 would otherwise log every ~3 s. Reconnects as before.
    clean_n=$((clean_n + 1))
    if [ $((now - last_clean_log)) -ge 300 ]; then
      log "events stream ended cleanly on ${NODE_NAME}, reconnecting (${clean_n} clean end(s) since the last such line)"
      last_clean_log=$now; clean_n=0
    fi
  else
    fs=$now; ft=0; st=$now
    read -r st 2>/dev/null < /tmp/events.start || st=$now
    # A stream that ran >= 60s was healthy: this is a new failure episode.
    [ $((now - ${st:-$now})) -ge 60 ] && rm -f "$FAILING"
    [ -f "$FAILING" ] && read -r fs ft 2>/dev/null < "$FAILING"
    ft=$((${ft:-0} + 1))
    echo "${fs:-$now} $ft" > "$FAILING"
    if [ "$ft" -eq 1 ] || [ $((now - last_fail_log)) -ge 300 ]; then
      log "EVENTS STREAM FAILED on ${NODE_NAME} (rc=${rc}, try ${ft}, failing $((now - ${fs:-$now}))s): ${err:-no error text} -- crash paging is blind until it recovers"
      last_fail_log=$now
    fi
  fi
  sleep 3   # reconnect if the events stream drops
done
