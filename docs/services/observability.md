---
title: Observability (metrics, logs, fan control)
host: kdk-mon-01, kdk-log-01
stack: monitoring, loki, observability-agent, node-exporter, deadman
tier: infra
status: live
storage: yes
secrets: [pushover-kdk-lab, kdk-lab-idrac-fanctl-admin]
updated: 2027-01-01
tags: [homelab/stack, tier/infra, status/live]
---

# Observability — metrics, logs, fan control

Metrics + alerting live on the independent monitor [[kdk-mon-01]]; logs live on the dedicated log VM [[kdk-log-01]] (moved off [[kdk-dkr-01]] 2026-10). Fans on both PowerEdge BMCs are steered by a community controller.

**Related:** [[kdk-mon-01]] · [[kdk-log-01]] · [[kdk-dkr-01]] · [[komodo]]

> `https://alertmanager.kmkdp.com` (Authelia, `internal-users`) fronts Alertmanager via the internal Traefik; direct fallback `http://10.1.20.30:9093` from an allowed source.

## At a glance

| Field | Value |
|---|---|
| Metrics/alerts | Prometheus + Alertmanager (→ Pushover for all; **critical also → email** via the Proton bridge) + Grafana on [[kdk-mon-01]]. Standard: [alerting](../runbooks/pushover-alerts.md#the-standard) |
| Logs | Loki 3.7.11 on [[kdk-log-01]] (`10.1.20.21`), storage on the VM disk (`/opt/kdk-lab/loki/data`, PBS vzdump of VM 320), 30-day retention; ruler: 19 rule files / 126 alerts (`stacks/loki/rules/`, see Alert rules) → Alertmanager |
| Collection | per-host `observability-agent` (cAdvisor + Alloy + **docker-event-watch**); `node-exporter` stack on kdk-dkr-01, kdk-dkr-dmz-01, kdk-log-01 and kdk-dkr-04 |
| Images | `prom/prometheus:v3.17.0`, `prom/alertmanager:v0.35.1`, `prom/blackbox-exporter:v0.30.0`, `grafana/grafana:13.4.1`, `ghcr.io/mrlhansen/idrac_exporter:2.6.3`, `tigerblue77/dell_idrac_fan_controller:v1.117` (`monitoring`); `grafana/loki:3.7.11`, `grafana/alloy:v1.23.0` (`loki`); `ghcr.io/google/cadvisor:v0.62.0`, `grafana/alloy:v1.23.0`, `docker:29.10.2-cli`, `ghcr.io/tecnativa/docker-socket-proxy:v0.5.0` (`observability-agent`); `prom/node-exporter:v1.13.1` (`node-exporter`); all digest-pinned |
| Weekly security jobs | [[advisory-watch]] (upstream advisories vs pinned tags, kdk-log-01) and [[trivy-scan]] (Trivy on every compose host, 7), both into Loki; Grafana → Security → Security Advisories |
| Fan control | two `tigerblue77` containers on [[kdk-mon-01]]; `fanctl-hyp` **active** (R720 ~3000 RPM, 20%), `fanctl-nas` **active** (R730xd ~4800 RPM, 20%) |
| Web UI | Grafana `https://grafana.kmkdp.com` (via Traefik on kdk-dkr-01; direct fallback `http://10.1.20.30:3000` when dkr-01 is down) — Prometheus + Loki datasources; Explore for logs |
| Dashboards | file-provisioned from `stacks/monitoring/grafana/dashboards/<Folder>/` (one Grafana folder per directory; list in `stacks/monitoring/README.md`). Backups → **Nightly backups** (uid `backups-nightly`) is the nightly-backups view ([[backups]] → Observability) |
| Blast radius | Loss of dashboards/log search; the mon-01 alerting path is independent of the rest |

## Verify

```bash
# Loki lines go via mon-01 (the laptop cannot reach Loki directly):
ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/ready'        # ready (Loki; from an allowlisted source)
curl -s http://10.1.20.30:9090/api/v1/targets | grep -c '"up"'        # cadvisor/node/blackbox targets up
ssh kdkadmin@10.1.20.30 'curl -sG http://10.1.20.21:3100/loki/api/v1/label/host/values'   # 10 hosts: the 7 compose hosts + kdk-hyp-01, kdk-gw-01, kdk-dns-01
ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/loki/api/v1/rules' | grep -c 'alert:'    # = the repo count: `grep -h -c '^\s*- alert:' stacks/loki/rules/*.yml | paste -sd+ | bc` in a checkout of the deployed commit
ssh kdkadmin@10.1.20.30 'sudo docker logs --tail 3 fanctl-hyp'        # temps logged, profile applied
```

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| Logs missing from a host (`LokiShippingStalled`) | compose host: no `{job="docker"}` line for 30m, so `obs-socket-proxy` broken (row below), that host's Alloy down, wrong LOKI_HOST, or its IP not allowed by kdk-log-01's nft / UniFi. kdk-gw-01 / kdk-dns-01 / kdk-hyp-01: no `{job="syslog"}` line for 30m, so their syslog forwarder or the receiver | `docker logs alloy` and `docker inspect obs-socket-proxy --format '{{.State.Health.Status}}'` on the host; every host uses `LOKI_HOST=10.1.20.21`. Syslog devices: [shipping runbook](../runbooks/security-alerts.md#shipping) |
| "timestamp too old" / "entry too far behind" after an Alloy recreate | before 2026-10-29 Alloy kept positions in the container FS (`--storage.path` unset → cwd-relative `data-alloy/`), so a recreate replayed every container log | fixed: positions now persist on the `alloy-data` volume (see Architecture); a first-ever start still does one benign replay |
| `obs-socket-proxy` unhealthy (`503 Service Unavailable` on `/_ping`); Alloy logs `Unable to refresh target groups ... 503`; no `{job="docker",host=...}` lines | before 2026-12-28 the proxy bound the socket FILE. With `live-restore`, a Docker CE package upgrade restarts `docker.service` and the systemd `docker.socket` unit but not the containers; `docker.socket` recreates `/run/docker.sock` with a new inode and the file bind keeps the deleted one (dkr-02, dkr-03, mon-01 after the 2026-12-28 apt upgrade; the VMs rebooted and were fine). Syslog still arrived, so the old host-wide `LokiShippingStalled` stayed quiet, and docker-event-watch rides the same proxy (and logged nothing). Since 2026-12-29 the rule keys on `job="docker"` and fires, and event-watch logs `EVENTS STREAM FAILED` | fixed: the proxy binds `/run` as `/host-run` (read-only, `bind.recursive: disabled`) with `SOCKET_PATH`. Check the live config: `sudo docker inspect obs-socket-proxy --format '{{json .HostConfig.Mounts}} {{.Config.Env}}'` shows `/run`→`/host-run`, `NonRecursive:true` and `SOCKET_PATH=/host-run/docker.sock`; then `sudo docker exec docker-event-watch docker ps -q \| wc -l` > 0. On a container that still has the old file bind, `sudo docker restart obs-socket-proxy` recovers it (touches nothing else) |
| DMZ host metrics/logs absent | DMZ→internal path | node/cadvisor pulled over LAN→DMZ; Alloy pushes via the UniFi rule `192.168.191.20 → 10.1.20.21:3100` |
| `FansPinnedHigh` firing | that BMC on auto (loud) | expected only if a controller is monitoring-only/stopped |
| Per-container panels empty | cAdvisor older than v0.55 can't read containers under the containerd-snapshotter image store (`failed to identify the read-write layer ID`) | runs `ghcr.io/google/cadvisor:v0.62.0` (gcr.io stops at v0.55.1) with `/var/lib/containerd` mounted; `count by (host) (container_memory_usage_bytes{name!=""})` should be > 0 on every host. Crash/unhealthy alerting is still `docker-event-watch`, not cAdvisor |
| Loki's own `level=info` ruler-evaluation or `get or create table` lines are missing from `{container="loki"}` | intended since 2026-11-11: the observability-agent Alloy drops them before shipping (`loki.process "drop_noise"` in `stacks/observability-agent/alloy/config.alloy`, ~876k of ~1.0M Loki lines/day). They quote rule LogQL that contains "error", so word-regex panels counted them as errors. Warn/error lines, startup, compaction, flushes and real query stats are kept; `docker logs loki` on kdk-log-01 still has everything | Grafana Explore, Loki, last 1 h: `sum(count_over_time({container="loki"} \|~ "^level=info ts=\\S+ caller=(table_manager\\.go:195\|compat\\.go\|evaluator_local\\.go) " [1h]))` is 0 after the deploy (was 21k-32k/h on 2026-11-11) |
| A security rule never fires | log text drifted, or `entryPointName="tunnel"` missing (dmz-proxy before the two-entrypoint split) | run the rule's expr in Grafana Explore over 7 d; see [security alerts runbook](../runbooks/security-alerts.md) |
| One-shot job output missing in Loki | before 2026-12-29 Alloy's `discovery.docker` listed running containers only and refreshed every 60 s, so a container that ran and exited between two refreshes was never tailed (7 d before the fix: 0 lines from backup-verify, storage-health, koreader-highlights, docs-to-vault, insta360-flat and the backup pgdump/rsync/gate steps; they run 0.2-5 s) | fixed: a `status` filter (running, restarting, paused, exited) in `stacks/observability-agent/alloy/config.alloy` keeps exited containers as targets, so a run ships within one refresh (<= 1 min) of its exit with its original timestamps. Lines that reach Loki more than 3 h after their own timestamp (the first deploy's backlog of old exited containers, or a host whose Alloy was down > 3 h) are accepted but stay **invisible to queries and rules**, hidden until the ingester flushes that chunk: about 30 min after the stream's last line (`chunk_idle_period`), or within about a minute when the chunk spans more than 2 h of timestamps (`max_chunk_age`): queriers read ingesters only for the last 3 h (`query_ingesters_within`, default), older ranges come from storage. The job-silence rules are not affected in practice: the short-window rules have windows under 3 h, and the longer ones key on the busy docker-event-watch stream or also need the direct push to be absent. On 2026-12-30 the backlog shipped at 00:15Z read as "not shipped" at 00:20Z and was complete when re-checked at 05:20Z. "Entry too far behind" is per stream (newest line minus 1 h), so new runs never hit it; it rejects only re-reads of lines the stream already holds (resume from a stale position after an Alloy recreate, the exit re-read), which are duplicates. Still missed: a container **removed** within ~1 min of starting (`docker run --rm`, `compose run --rm`), so a one-off you need in Loki must still live > 60 s (`pack.sh --report-only` holds 90 s). An exited container whose log is empty is re-tailed about once a minute; its three Alloy `level=info` tailer lines per pass are dropped before shipping (`loki_process_dropped_lines_total{reason="alloy_tailer_info_noise"}`). A container that was seen running is re-read once when it exits or is **stopped without being removed** (Komodo StopStack = `compose stop`): lines more than 1 h behind are rejected ("entry too far behind" 400s in `docker logs alloy`, nightly on kdk-dkr-04 when offsite exits ~11:45 UTC), and its last hour can be counted twice, because Loki 3.7 dedups identical lines only within a stream's current head block. A count-threshold rule on that container can page once; prefer **Destroy** over Stop on the DMZ (traefik, authelia). Jobs that also push straight to Loki now have a second, `{job="docker"}` copy of the same lines: select the push stream by `job=` (cloudflare-watch, grocery-planner, vault-lint, trivy, advisory-watch rules all do) |
| Pushover "container down (137)" for every service on a Komodo deploy, or "kdk container watch online" ×N per wave | old behaviour: 137 paged immediately and the startup ping always paged | fixed: 137/143 dies (and 130, SIGINT-stop images such as satisfactory) are deferred `EVENT_WATCH_DIE_GRACE`s (90) and cancelled if the container restarts (recreate); the online ping is log-only unless `EVENT_WATCH_ONLINE_PAGE=1`. Grep the agent log for `die grace: <name> restarted` to confirm a recreate was suppressed (`docker logs docker-event-watch` on the host) |

## Alert rules

Loki ruler rules live in `stacks/loki/rules/*.yml` (only `.yml` files there: the ruler parses every file and `RULES_SHA` hashes `rules/*.yml`). Every rule carries `severity` (critical / warning / info), `source: loki`, `scope: <file>` and `summary` / `description` / `runbook` annotations ([alerting standards](../reference/alerting-standards.md)). Alertmanager routes page-worthy alerts (critical + warning) to Pushover and additionally e-mails `severity="critical"` (any source) to the owner via the Proton bridge (receiver `critical-ops`, named `email-ops` until 2026-11-11, grouped `alertname, host`, repeat 1 h); non-critical `source="loki"` alerts go to Pushover grouped by `alertname, host` with a 12 h repeat, and `severity="info"` is e-mailed as a digest (receiver `email-info`, via the same bridge, grouped `alertname`, repeat 24 h) rather than paged. The full standard (channels, severity meanings, where rules live) is the [alerting runbook](../runbooks/pushover-alerts.md). The metric side also carries `stacks/monitoring/prometheus/rules/alerting-pipeline.yml`, which pages if Alertmanager's published :9093 or the Loki ruler's delivery path breaks (the 2026-10-30 gap), if Loki is down or its ruler stops evaluating (`LokiDown`, `LokiRulerStalled`: the log rules cannot report their own failure), and if the e-mail or Pushover leg fails (`AlertmanagerEmailDeliveryFailing` pages by Pushover, `AlertmanagerPushoverDeliveryFailing` by e-mail). Sources and LogQL come from the 2026-10 posture reports (vault `10.Homelab/Security/`). DMZ Traefik rules read `{host="kdk-dkr-dmz-01", container="traefik"} | json`; "from the internet" is `entryPointName="tunnel"` (fallback `ClientAddr=~"10\\.211\\.2\\.2:.*"`), never `request_Cf_Connecting_Ip!=""` (it is `-` on LAN lines). What to do per family: [security alerts runbook](../runbooks/security-alerts.md).

| Rule | File | Severity | Fires when | Runbook |
|---|---|---|---|---|
| `KomodoRunFailed` | `komodo.yml` | warning | A Komodo Procedure/Action/Build failed (Komodo's own alert via the `loki-komodo-alerts` alerter): 15-min jobs 2 in 40m, hourly jobs 2 in 2h10m, all others the first failure; clears on window expiry, not on recovery | [komodo-run-failed](../runbooks/pushover-alerts.md#komodo-run-failed) |
| `KomodoDeployFailed` | `komodo.yml` | warning | A stack's newest DeployStack failed outside a Procedure/sync run (deploy-changed, hand, webhook, Auto Redeploy), or a RunSync deploy the next sync did not retry (reported by the `deploy-failures` action as a Komodo Custom alert, 45 min lookback); first failure pages | [komodo-deploy-failed](../runbooks/pushover-alerts.md#komodo-deploy-failed) |
| `KomodoServerUnreachable` / `KomodoServerDockerUnavailable` | `komodo.yml` | warning | Komodo has had no periphery connection (or no Docker container list) for a server for 5m; clears when Komodo closes the alert | [komodo-server-unreachable](../runbooks/pushover-alerts.md#komodo-server-unreachable) |
| `KomodoStackUnhealthy` | `komodo.yml` | warning | Komodo StackUnhealthy/ContainerUnhealthy open for 15m (docker-event-watch pages the first unhealthy event) | [komodo-stack-unhealthy](../runbooks/pushover-alerts.md#komodo-stack-unhealthy) |
| `KomodoPeripheryVersionMismatch` | `komodo.yml` | info | A periphery is not on Core's version for 1h | [komodo-alerts](../runbooks/pushover-alerts.md#komodo-alerts) |
| `KomodoAlerterTest` | `komodo.yml` | warning | Test Alerter pressed on `loki-komodo-alerts`; clears after 10-16m | [komodo-alert-self-test](../runbooks/pushover-alerts.md#komodo-alert-self-test) |
| `KomodoAlertDeliveryFailing` | `komodo.yml` | warning | Komodo Core logged a failed alert send in 30m, retries left out (alerts are being dropped) (inferred wording) | [komodo-alert-delivery](../runbooks/pushover-alerts.md#komodo-alert-delivery) |
| `EdgeNonUSTraffic` | `edge.yml` | warning | Non-US request reached the origin through the tunnel (…): the Cloudflare geo rule or a skip rule has a gap | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeAuthFailureBurst` | `edge.yml` | warning | More than 60 401/403 per 5m from tunnel traffic for 5m (credential stuffing or a scanner) | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeJellyfinAdminPathHit` | `edge.yml` | critical | A Jellyfin admin path reached the origin through the tunnel: the Cloudflare WAF block rule was bypassed or is missing | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeJellyfinAdminPathProbe` | `edge.yml` | warning | The lab's edge probe reached a Jellyfin admin path through the tunnel: the Cloudflare block rule is missing that path | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeAbsAdminPathHit` | `edge.yml` | critical | An Audiobookshelf admin API path reached the origin through the tunnel: the Cloudflare WAF block rule was bypassed or is missing | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeAbsAdminPathProbe` | `edge.yml` | warning | The lab's edge probe reached an Audiobookshelf admin path through the tunnel: the Cloudflare block rule is missing that path | [edge](../runbooks/security-alerts.md#edge) |
| `EdgeSpoofedCfHeaders` | `edge.yml` | warning | Cf-Connecting-Ip seen on the LAN entrypoint (websecure): the strip-cf middleware is not applied there | [edge](../runbooks/security-alerts.md#edge) |
| `CloudflaredOutdated` | `edge.yml` | info | The running cloudflared version has reported itself outdated for 14+ days (same version 14 days ago and now): merge the Renovate PR for stacks/dmz-proxy | [edge](../runbooks/security-alerts.md#edge) |
| `CloudflaredEdgeFlapping` | `edge.yml` | warning | cloudflared lost its edge connection more than 4 times in 30m (WAN/ISP or Cloudflare side), held 5m | [edge](../runbooks/security-alerts.md#edge) |
| `AutheliaFailedLoginBurst` | `identity.yml` | warning | Authelia: more than 10 failed authentications in 15m from … | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaUnknownUserBurst` | `identity.yml` | warning | Authelia: more than 10 logins with unknown usernames in 15m from … (username spray) | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaRegulationBan` | `identity.yml` | warning | Authelia: login attempt from … rejected by a regulation ban (inferred) | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaOidcClientAuthFailure` | `identity.yml` | warning | Authelia: an OIDC authorization request failed (bad client, redirect URI or secret) | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaForbiddenNamedUser` | `identity.yml` | warning | Authelia denied a signed-in user by policy: … | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaForwardAuthBadHeadersPublic` | `identity.yml` | warning | Authelia forward-auth endpoint called with bad headers from public IP … (direct probe of /api/authz) | [identity](../runbooks/security-alerts.md#identity) |
| `AutheliaSecondFactorChanged` | `identity.yml` | info | Authelia: a 2FA device (TOTP/WebAuthn) was registered or removed (inferred wording) | [identity](../runbooks/security-alerts.md#identity) |
| `LldapBindFailures` | `identity.yml` | warning | lldap: more than 5 failed LDAP binds in 10m (password spraying via a service that binds as the user) (inferred wording) | [identity](../runbooks/security-alerts.md#identity) |
| `JellyfinClientLogUpload` | `jellyfin.yml` | warning | Jellyfin: POST to /ClientLog/Document (client log upload is disabled) | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinSubtitleUpload` | `jellyfin.yml` | warning | Jellyfin: subtitle upload (no user should have subtitle management) | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinLiveTvTunerChange` | `jellyfin.yml` | warning | Jellyfin: LiveTV tuner host or listing provider changed | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinApiKeyChange` | `jellyfin.yml` | warning | Jellyfin: API key created or deleted | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinUserPolicyChange` | `jellyfin.yml` | warning | Jellyfin: user created/deleted or user policy changed (from …) | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinFfmpegSuspiciousArgs` | `jellyfin.yml` | critical | Jellyfin started ffmpeg with drawtext/lavfi/system paths: possible argument injection | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinFailedLoginBurst` | `jellyfin.yml` | warning | Jellyfin: more than 10 denied logins in 10m | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinLoginFromInternet` | `jellyfin.yml` | info | Jellyfin: password login through the tunnel from … | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `JellyfinPluginInstalled` | `jellyfin.yml` | warning | Jellyfin: a plugin was installed or updated | [jellyfin](../runbooks/security-alerts.md#jellyfin) |
| `WizarrInviteGuessBurst` | `wizarr.yml` | warning | Wizarr: … hit /j or /join more than 30 times in 5m (invite-code guessing) | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrAdminRouterNon302` | `wizarr.yml` | critical | Wizarr: a tunnel request was served by router …, not wizarr-public | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrLdapExistingUserTouched` | `wizarr.yml` | critical | Wizarr reached an existing lldap account: its live refusal line (`Not creating LDAP user … already exists`, pre-check raced or bypassed) or the pre-v2026.12.0 update lines (posture finding F1) | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrLdapUserCreated` | `wizarr.yml` | info | lldap logged an LDAP add of a user entry (Wizarr is the only LDAP writer; read from lldap because Wizarr logs its own line at INFO, below `LOG_LEVEL=WARNING`) | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrAdminLogin` | `wizarr.yml` | info | Wizarr admin login (Authelia passed; Wizarr itself does no login) from … | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrInviteAccepted` | `wizarr.yml` | info | Wizarr: invite accepted from … | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `EdgeWizarrAdminPathHit` | `wizarr.yml` | warning | Wizarr: admin path requested over the tunnel from … | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `EdgeWizarrAdminPathProbe` | `wizarr.yml` | warning | The lab's edge probe reached a Wizarr admin path through the tunnel: the Cloudflare block rule is missing that path | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `WizarrAdminMutation` | `wizarr.yml` | info | Wizarr admin/settings mutation (expected only while you are working in Wizarr) | [wizarr](../runbooks/security-alerts.md#wizarr) |
| `SeerrFailedLoginBurst` | `request-apps.yml` | warning | Seerr: more than 10 failed sign-ins in 10m | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `SeerrLoginFailuresPerClient` | `request-apps.yml` | warning | Seerr: more than 5 failed login POSTs in 10m from … | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `SeerrAdminWriteFromInternet` | `request-apps.yml` | warning | Seerr: settings or user write succeeded through the tunnel | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `SeerrUserCreated` | `request-apps.yml` | info | Seerr: a user was created/imported or permissions changed (wizarr-sync imports invitees) | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `RequestAppsNonUSTraffic` | `request-apps.yml` | warning | Non-US request (…) reached Seerr/Libreseerr through the tunnel | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `LibreseerrLoginFailures` | `request-apps.yml` | warning | Libreseerr: more than 5 failed logins in 10m | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `LibreseerrUserProvisioned` | `request-apps.yml` | info | Libreseerr auto-provisioned an OIDC user (silent while its `auto_create_users` is off) | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `LibreseerrAdminWrite` | `request-apps.yml` | info | Libreseerr users/config/OIDC/LDAP write (expected only while you administer it) | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `SeerrErrorRate` | `request-apps.yml` | warning | Seerr logged more than 50 errors in 15m, held 5m | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `RequestAppsContainerChange` | `request-apps.yml` | info | Seerr/Libreseerr container recreated or crashed on kdk-dkr-dmz-01 | [request-apps](../runbooks/security-alerts.md#request-apps) |
| `AbsLoginFailures` | `mobile-apps.yml` | warning | Audiobookshelf: more than 5 failed logins in 10m | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `AbsNewUserOrApiKey` | `mobile-apps.yml` | warning | Audiobookshelf: an API key was created or a new OIDC user auto-registered | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `AbsLoginFromInternet` | `mobile-apps.yml` | info | Audiobookshelf: login through the tunnel from … (also pings the phone) | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `AbsMassDownload` | `mobile-apps.yml` | warning | Audiobookshelf: … made more than 10 download requests in 15m (bulk export or a stolen token) | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `ImmichLoginFailures` | `mobile-apps.yml` | warning | Immich: more than 5 failed logins in 10m | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `ImmichAdminApiFromInternet` | `mobile-apps.yml` | critical | Immich admin API reached through the tunnel | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `ImmichMassDownload` | `mobile-apps.yml` | warning | Immich: more than 500 original/download requests in 15m (bulk export or a stolen session) | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `TandoorLoginFailures` | `mobile-apps.yml` | warning | Tandoor: more than 5 failed logins in 10m | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `TandoorAdminFromInternet` | `mobile-apps.yml` | critical | Tandoor /admin reached through the tunnel | [mobile-apps](../runbooks/security-alerts.md#mobile-apps) |
| `HaFailedLogins` | `home-assistant.yml` | warning | Home Assistant: more than 3 invalid logins/tokens in 10m | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `HaIpBanned` | `home-assistant.yml` | warning | Home Assistant banned an IP after failed logins | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `HaOidcLoginUnexpectedUser` | `home-assistant.yml` | warning | Home Assistant: OIDC login by a user other than jmack/rach | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `HaSecurityEvent` | `home-assistant.yml` | warning | Home Assistant user added/changed/removed (SECURITY log line) | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `NodeRedFlowsDeployed` | `home-assistant.yml` | info | Node-RED flows were deployed or restarted | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `NodeRedAuthFailures` | `home-assistant.yml` | warning | Node-RED: more than 3 failed admin logins / permission denials in 10m | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `ZigbeePermitJoinOrNewDevice` | `home-assistant.yml` | warning | zigbee2mqtt: permit-join opened or a new device joined | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `MosquittoAuthFailure` | `home-assistant.yml` | warning | Mosquitto rejected a client (not authorised / bad credentials) | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `ScryptedHomebridgeAuthEvent` | `home-assistant.yml` | warning | …: login failure, new user or plugin install (inferred wording) | [home-assistant](../runbooks/security-alerts.md#home-assistant) |
| `HostSshLoginFromUnexpectedSource` | `hosts.yml` | critical | SSH login as … on … from … (not an admin source) | [hosts](../runbooks/security-alerts.md#hosts) |
| `HostSudoFailure` | `hosts.yml` | warning | sudo refused a request on … | [hosts](../runbooks/security-alerts.md#hosts) |
| `HostSudoByUnexpectedUser` | `hosts.yml` | warning | sudo used by … on … (only kdkadmin is expected) | [hosts](../runbooks/security-alerts.md#hosts) |
| `HostUnknownImageOnDmz` | `hosts.yml` | warning | Unknown image … pulled or run on kdk-dkr-dmz-01 | [hosts](../runbooks/security-alerts.md#hosts) |
| `UpsOnBattery` | `hosts.yml` | warning | upsmon (kdk-dkr-03 upsd container or kdk-hyp-01) logged an on-battery transition in the last 15m | [UPS power](../runbooks/pushover-alerts.md#ups-power) |
| `UpsLowBattery` | `hosts.yml` | critical | Low battery within 30m of an on-battery line, or upsmon started a power-fail shutdown; low battery on line power alone does not page | [UPS power](../runbooks/pushover-alerts.md#ups-power) |
| `NutClientCommsLost` | `hosts.yml` | warning | A syslog NUT client (kdk-hyp-01) logged `is unavailable` (no upsd answer for 5m+) and no reconnect since, held 2m | [UPS power](../runbooks/pushover-alerts.md#ups-power) |
| `AdvisoryPinnedImageVulnerable` | `advisories.yml` | warning | …:… is affected by … (…) | [advisories](../runbooks/security-alerts.md#advisories) |
| `AdvisoryNeedsReview` | `advisories.yml` | info | … (…) for …: pinned tag … not comparable, check by hand | [advisories](../runbooks/security-alerts.md#advisories) |
| `TrivyFixableCritical` | `advisories.yml` | warning | A new fixable CRITICAL: (host, image repository, top CVE) not reported in the previous 15 days, or that repository's fixable_critical count above its 15-day high | [advisories](../runbooks/security-alerts.md#advisories) |
| `AdvisoryWatchSilent` | `advisories.yml` | warning | No advisory-watch output in Loki for 8 days | [advisories](../runbooks/security-alerts.md#advisories) |
| `TrivyScanSilent` | `advisories.yml` | warning | No trivy-scan output from a host in Loki for 8 days (per host, 7 hosts) | [advisories](../runbooks/security-alerts.md#advisories) |
| `LokiShippingStalled` | `shipping.yml` | warning | No Docker container logs from a compose host for 30m (`job="docker"`, 7 rules), or no syslog from kdk-gw-01 / kdk-dns-01 / kdk-hyp-01 for 30m (3 rules) | [shipping](../runbooks/security-alerts.md#shipping) |
| `DockerEventWatchBlind` | `shipping.yml` | warning | docker-event-watch blind on a host: it still ships Docker logs but no `event-watch heartbeat: events stream up` line for 15m (held 15m) | [shipping](../runbooks/security-alerts.md#shipping) |
| `CloudflareTunnelUnhealthy` | `cloudflare.yml` | warning | Cloudflare tunnel for kmkdp.com reported unhealthy on 2+ hourly checks, held 5m | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `CloudflareEdgeCertExpiring` | `cloudflare.yml` | warning | Cloudflare edge cert for kmkdp.com expiring (… days left) | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `CloudflareZoneSettingDrift` | `cloudflare.yml` | warning | A Cloudflare zone setting for kmkdp.com drifted from policy | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `BackupFileShrank` | `backups.yml` | warning | A nightly backup file (archive or pg dump) is under 50% of the previous file's size (pack.sh `backup-manifest` pct < 50) | [backups](backups.md#observability) |
| `BackupVerifyMissing` | `backups.yml` | warning | No backup-verify ok/warn run for 31h, held 1h: neither its direct Loki status line (`{job="backup-verify"}`) nor its docker-event-watch exit `code=0`; the night never reached verify, or verify failed | [backups](backups.md#observability) |
| `BackupVerifyPageLost` | `backups.yml` | critical | backup-verify reported `status=fail` and its own Pushover send failed 3 times (`pushover=failed` in its Loki line); critical, so it is also e-mailed | [backups](backups.md#observability) |
| `CloudflareRuleDrift` | `cloudflare.yml` | warning | Cloudflare custom/rate-limit rules or DNS records for kmkdp.com changed since last week; one-time notice, resolves ~2h after the weekly run | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `CloudflareWatchMissing` | `cloudflare.yml` | warning | No cloudflare-watch output in Loki for 3h (hourly check silent) | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `CloudflareWatchWeeklyMissing` | `cloudflare.yml` | warning | No cloudflare-watch-weekly output in Loki for 8 days (Monday rule/DNS drift check silent) | [cloudflare-watch](../runbooks/security-alerts.md#cloudflare-watch) |
| `VaultLintFailed` | `vault-lint.yml` | warning | A daily vault-lint run pushed `status` other than ok (`vault_empty` / `lint_error`) in the last 2h (once per bad run) | [vault-lint](vault-lint.md#alerts) |
| `VaultLintMissing` | `vault-lint.yml` | warning | No vault-lint line in Loki for 26h (daily run missed or push failed), held 1h | [vault-lint](vault-lint.md#alerts) |
| `GroceryWeeklySilent` | `grocery.yml` | warning | No weekly grocery `task_created` line (`{job="grocery-planner", container="grocery-planner"}`) for 172h (7 d 4 h), held 1h: a missed Tuesday alerts that night | [grocery-planner](../runbooks/grocery-planner.md#troubleshooting) |
| `StorageHealthMissing` | `jobs.yml` | warning | No storage-health run on kdk-dkr-01 or kdk-dkr-04 for 2h30m, held 30m (no `{job="storage-health"}` status line and no container exit) | [scheduled-job-missing](../runbooks/pushover-alerts.md#scheduled-job-missing) |
| `ScheduledJobMissing` | `jobs.yml` | warning | A scheduled job left no run trace (docker-event-watch exit or start, or its own Loki push) for its cadence's window, one rule per cadence (15m, hourly, 6h, daily, weekly, 1st/15th), label `procedure` | [scheduled-job-missing](../runbooks/pushover-alerts.md#scheduled-job-missing) |
| `UnifiControllerUnresponsive` | `network.yml` | warning | The UDM Pro's mcad agent logged `transition Managed -> Selfrun` (it could not reach the local UniFi controller); resolves after the 10m window, not on recovery | [unifi-network](../runbooks/pushover-alerts.md#unifi-network) |
| `DeadmanCheckerSilent` | `deadman.yml` | warning | No `{job="deadman"}` heartbeat for 20m, held 10m: the dead-man's switch on kdk-dkr-03 is not running, so nothing independent watches kdk-mon-01 | [dead-mans-switch](../runbooks/pushover-alerts.md#dead-mans-switch) |
| `DeadmanCannotPage` | `deadman.yml` | warning | Two heartbeats in 15m report `pushover=rejected` or `missing`: the dead-man's switch could not page | [dead-mans-switch](../runbooks/pushover-alerts.md#dead-mans-switch) |
| `DeadmanPushoverUnreachable` | `deadman.yml` | warning | 6+ heartbeats in 1h report `pushover=unreachable`, held 15m: kdk-dkr-03 cannot reach api.pushover.net, so the dead-man's switch could not page | [dead-mans-switch](../runbooks/pushover-alerts.md#dead-mans-switch) |
| `KomodoManualDeploy` | `komodo.yml` | info | A person ran `DeployStack`/`RestartStack` by hand (Komodo Core log line not authenticated as the gitops `Action`) | [komodo-manual-deploy](../runbooks/pushover-alerts.md#komodo-manual-deploy) |

Not in Loki: long-lived HA tokens (`ha_llat_count`, Prometheus on kdk-mon-01). Rules marked *inferred wording* match log text that was not yet observed in this lab; confirm with one test event and tighten.

Check after a deploy:

```bash
ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/loki/api/v1/rules' | grep -c 'alert:'   # = the repo count (see Verify above)
ssh kdkadmin@10.1.20.21 'sudo docker logs loki 2>&1 | grep -i -E "rule|ruler" | grep -i -E "err|fail" | tail'   # empty
```

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[kdk-log-01]] (VM 320 on kdk-hyp-01) | no log ingestion or search |
| Needs | idrac-exporter (BMC Redfish; only the `sensors` + `power` groups, set as `CONFIG_METRICS_SENSORS_ENABLED` / `CONFIG_METRICS_POWER_ENABLED` from v3.0.0, the v2 names `CONFIG_METRICS_SENSORS` / `CONFIG_METRICS_POWER` kept until 3.0.0 is verified; every group defaults to off; the exporter runs 2.6.3 because 3.0.0 panics on integer env settings and Renovate holds it below 3) | thermal alerting is blind |
| Needed by | operator | the only alerting + log-search path for the lab |

## Observability

This *is* the observability. Prometheus jobs: `idrac`, `node-external` (13), `cadvisor` (7, one per compose host), `blackbox-icmp/-dns/-http-app/-dee`, `blackbox-service` (44 targets incl. every admin.kmkdp.com tile: app health paths with the strict `http_2xx` module, route-level `/` probes with `http_app`, and TCP checks for LDAPS (`tcp_tls`) and the Proton bridge SMTP banner (`smtp_banner`); the module is set per target group, see the comments in `prometheus.yml`). Alert rules: `thermal.yml` (idrac-exporter), `service.yml` (host/container/endpoint/cert, and the `probes` group: AdGuard VIP/resolvers, ICMP-only targets, DEE slots, see [probe jobs](../runbooks/pushover-alerts.md#probe-jobs); plus storage: ZFS pool state, missing pools and free space, quota datasets, inodes, NFS mounts hung or missing, see [Storage alerts](../runbooks/pushover-alerts.md#storage-alerts)), `smart-home.yml`, `network.yml` (unpoller: stale exporter cache, UniFi gateway memory, devices off the controller), `alerting-pipeline.yml` (Alertmanager, Loki and the delivery legs). All route to Pushover (except `Watchdog`, which goes to the `blackhole` receiver); Loki ruler alerts arrive at the same Alertmanager (`source="loki"`).

**Who watches mon-01.** The `deadman` stack on [[kdk-dkr-03]] checks every minute that Alertmanager lists `Watchdog` and Prometheus is ready, and pages Pushover directly (not through Alertmanager) after 10 min of failure, at least once, then once on recovery. Its own heartbeat goes to Loki (`deadman.yml`). A whole-site power or internet loss is still silent until it ends. See [Dead-man's switch](../runbooks/pushover-alerts.md#dead-mans-switch).

## Architecture

`loki:3100` on kdk-log-01, published on `10.1.20.21` only and fenced by its nft allowlist, with an Alloy syslog receiver on `:514` tcp+udp (`syslog.kmkdp.com` → 10.1.20.21). The same Alloy runs a `loki.source.api` receiver on `10.1.20.21:3500` for Komodo's alerter `loki-komodo-alerts` (stream `{job="komodo-alerts"}`, no `host` label, every other label dropped; no auth, nft admits it from kdk-dkr-01 only, that is Core or a host-network process there), see [Komodo alerts](../runbooks/pushover-alerts.md#komodo-alerts). Before lines reach Loki the receiver's `loki.process "redact"` replaces the value after an `authkey` field (`authkey:`/`authkey=`/`x_authkey`/JSON-quoted, any case) with `[redacted]`, because the UniFi gateway's `mcad` logs its device key in clear text on every config provision; the rest of the line and all labels are unchanged, and nothing else is masked. The Loki ruler reads `stacks/loki/rules/` and sends to Alertmanager `10.1.20.30:9093`, which routes `source="loki"` to Pushover grouped by `alertname, host`. Each host runs cAdvisor (`:9280`) + Alloy (Docker log discovery of running **and exited** containers → Loki, so a one-shot that exits within seconds still ships its output); that Alloy pins `--storage.path=/var/lib/alloy/data` to a named `alloy-data` volume, so its `loki.source.docker` positions (`positions.yml`) persist across a `--force-recreate` and the agent resumes tailing instead of replaying old lines (which Loki rejects as "entry too far behind"). Only positions are written there — `loki.write` has no WAL enabled, so none is kept. The three VMs (dkr-01, dmz-01, log-01) add node-exporter (`:9100`); the Pis have it as a package. Fan controllers reach the R720/R730xd BMCs by IPMI as `idracrw`. Container-state alerting is per-host: `docker-event-watch` tails the Docker events API and pages Pushover on a container crash (die with a non-graceful exit) or unhealthy status, and logs (never pages) every container `create` and image `pull` with its image reference for the Loki rules; its script is a compose `config` hashed into the `kdk.config-sha` label by the agent `pre_deploy`, so an edit recreates it (compose itself does not hash `configs:` content). A die with exit **137 (SIGKILL) or 143 (SIGTERM)** — how Komodo recreates/stops a container — or **130 (SIGINT)**, the same for images whose stop signal is SIGINT (satisfactory), is deferred for `EVENT_WATCH_DIE_GRACE` seconds (default 90) and only pages if no `start` for the same container name arrives in that window, so a recreate wave no longer pages "container down (137)" for every service; a 130/137/143 that does **not** come back still pages. Every other non-zero exit (a genuine crash) pages at once, unchanged. The startup "kdk container watch online" push is now **log-only** unless `EVENT_WATCH_ONLINE_PAGE=1` (it fired once per host on every deploy wave). The watcher cannot page about its own blindness (it reaches Docker through the same `obs-socket-proxy` as Alloy), so since 2026-12-29 it makes it visible in logs instead: a failed `docker events` stream logs `EVENTS STREAM FAILED … (rc=…, try N, failing Ns): <docker error>` (first failure, then at most every 5 min; `events stream restored …` once it is back), and a ticker logs `event-watch heartbeat: events stream up` every `EVENT_WATCH_HEARTBEAT` seconds (300) only while the stream runs and a bounded `docker events --since/--until` call through the proxy succeeds (`event-watch heartbeat SKIPPED` otherwise). `DockerEventWatchBlind` fires on a host that still ships Docker logs but no heartbeat; a host whose whole Docker source is gone fires `LokiShippingStalled` instead.   User-facing apps are also covered by `EndpointDown` (the 44 `blackbox-service` probes: an anonymous health path per app where one exists, else the route; plus LDAPS, the SMTP bridge and 1Password Connect).

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/loki/` | Loki + syslog Alloy (git-linked to kdk-log-01); `rules/` = Loki ruler rules |
| `stacks/observability-agent/`, `stacks/node-exporter/` | per-host agents |
| `stacks/deadman/` | dead-man's switch for mon-01 on kdk-dkr-03 (long-running, `deploy = true`; state in the named volume `deadman_deadman-state`; reads `/etc/kdk/pushover.env`) |
| `stacks/monitoring/` | the mon-01 stack, git-linked as Komodo stack `monitoring-ext` (`auto_pull = false`; secrets hand-rendered on the Pi, mon-01 has no `op`); `post_deploy` reloads Alertmanager |
| `/opt/kdk-lab/loki/data` on kdk-log-01 | Loki data (VM disk). The old `/mnt/loki` NFS dataset on kdk-dkr-01 is released after 2026-11-28 |

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `pushover-kdk-lab` | alert delivery | 🟡 external party | rewrite the two 0600 token files (uid 65534), recreate alertmanager |
| `kdk-lab-idrac-fanctl-admin` (kdk-ops, `idracrw`) | BMC fan control | 🟡 admin creds | rotate on both BMCs + 1P, redeploy the fan controllers |

## User Guide

Open Grafana at `https://grafana.kmkdp.com` and sign in with **Authelia** (members of `internal-users` land as Admin); the local `admin` login (1P `grafana-admin`) stays as break-glass, and `http://10.1.20.30:3000` works when kdk-dkr-01 is down. Explore → Loki datasource to search logs by label (`{host="kdk-dkr-01"}`, then `|= "error"`). To make the servers quiet, set `MONITORING_ONLY_MODE: "false"` on a fan controller in the mon-01 stack and redeploy; watch fan RPM drop in Grafana.
