---
title: Security alerts (Loki ruler)
---

# Security alerts (Loki ruler)

What a security page means and what to check first. The rules live in
`stacks/loki/rules/<family>.yml`; the full list with severities is in
[Observability → Alert rules](../services/observability.md#alert-rules).
Pages arrive through Alertmanager on kdk-mon-01 (`source="loki"`); `info`
alerts are e-mailed as a digest (the `email-info` receiver), not paged.

## General

- **Find the log line.** Every alert is a LogQL count. Open Grafana → Explore →
  Loki, paste the rule's `expr` without the outer `sum(...) > N`, and look at the
  lines (the selector names host and container). For the DMZ Traefik:
  `{host="kdk-dkr-dmz-01", container="traefik"} | json | ...`.
- **Internet or LAN?** `entryPointName="tunnel"` = came through cloudflared;
  `websecure` = LAN, tailnet or a DMZ container. `ClientHost` is the real client
  on both (cloudflared's X-Forwarded-For on the tunnel).
- **Silence** (planned work, a known false positive):
  ```bash
  ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool --alertmanager.url=http://127.0.0.1:9093 \
    silence add alertname=<Name> --duration=4h --comment="<why>"'
  ```
  Or in the UI: `https://alertmanager.kmkdp.com` (Authelia) → Silences; the
  Pushover link opens it. A permanent false positive is a rule fix (PR), not a
  long silence. Adding or changing a rule: [Add a Loki alert rule](add-loki-alert-rule.md).
- **Inferred wording** (`kdk_inferred: "true"` label; promote or delete within 30 days): the log text was
  guessed from upstream docs, not seen here. When one fires, check the real line
  and tighten the regex; when you test one and it does not fire, fix the regex.
- **Real compromise?** Stop exposure first (Cloudflare dashboard → tunnel →
  remove the public hostname, or `docker stop` the app), keep the logs (Loki keeps
  30 days), then rotate the credentials the app held.

## Edge

`edge.yml`: Cloudflare tunnel traffic at the DMZ Traefik, and cloudflared itself.

| Alert | First checks |
|---|---|
| `EdgeNonUSTraffic` | Which host/path? Cloudflare → Security → WAF: the geo rule's expression and any skip rule that matches the path. Security Events shows what the edge let through |
| `EdgeAuthFailureBurst` | `sum by (ClientHost, RequestHost)` of the 401/403 lines; one IP = add it to a WAF block or rate-limit rule; many IPs on one host = credential stuffing, check that app's own lockout |
| `EdgeJellyfinAdminPathHit` (critical) | An admin path reached the origin through the tunnel at all (any status — Jellyfin answering 401/405 still means the edge block was missing). The WAF rule that blocks Jellyfin admin paths failed. Check the path in the line, the WAF rule expression, and Jellyfin's activity log for what the request did. Remove `jellyfin.kmkdp.com` from the tunnel until fixed. (The lab's own `kdk-edge-probe` is excluded here — it has its own rule below) |
| `EdgeJellyfinAdminPathProbe` (warning) | The lab's edge probe reached a Jellyfin admin path over the tunnel (any status): the Cloudflare block rule is missing that path. Same fix as above — correct the WAF rule expression. Warning, not critical, because it is the lab canarying itself, but it must stay visible even when nobody is reading the probe's PASS/FAIL table |
| `EdgeAbsAdminPathHit` (critical), `EdgeAbsAdminPathProbe` (warning) | An Audiobookshelf admin API path (`/api/users`, `/api/backups`, `/api/settings`, `/api/share` …, bare or under `/audiobookshelf`; since v3 also the web client's `/internal-api/backups/…` and `/internal-api/items/upload`) reached Traefik through the tunnel: the ABS branch of the "Block admin APIs" rule is missing that path. Fix the expression ([[audiobookshelf]] → Publishing has the current form); for the critical, check the audiobookshelf container log for what the request did and remove `audiobookshelf.kmkdp.com` from the tunnel until fixed. The Probe variant is the lab's own `kdk-edge-probe` row |
| `EdgeSpoofedCfHeaders` | A LAN client sent `Cf-*` headers and `strip-cf` was not applied on `websecure` (dmz-proxy compose: `--entrypoints.websecure.http.middlewares=strip-cf@file`). Fix the flag; find the client by `ClientHost` |
| `CloudflaredOutdated` (info) | The running cloudflared (`version`) has reported itself outdated for 14+ days; the newest release is named in the cloudflared line (`{container="cloudflared"} \|= "is outdated"`). Merge the open Renovate PR for `cloudflare/cloudflared` (a month bump such as 2026.11 → 2026.12 is its own PR, only a same-month patch rides the dmz patch group; `stacks/dmz-proxy` is a quiet-evening deploy). No PR = Renovate Dependency Dashboard: is it rate-limited, awaiting approval or erroring? Do not bump the tag by hand. A version less than 14 days behind is deliberately quiet: Renovate's PR is the notice. Security fixes come from advisory-watch, which watches cloudflared's GitHub advisories (`AdvisoryPinnedImageVulnerable`, or `AdvisoryNeedsReview` when the range cannot be compared) |
| `CloudflaredEdgeFlapping` | WAN: UniFi internet health; Cloudflare status page; `docker logs cloudflared` on dmz-01 |

## Identity

`identity.yml`: Authelia and lldap on kdk-dkr-dmz-01.

| Alert | First checks |
|---|---|
| `AutheliaFailedLoginBurst` | Postgres truth: `select time, username, remote_ip, auth_type from authentication_logs where successful = false and time > now() - interval '1 hour';` (`docker exec -it authelia-postgres psql -U authelia`). A public IP = block it at the WAF |
| `AutheliaUnknownUserBurst` | Wrong-username spray (usernames that do not exist; the edge probe's `edge-probe-nonexistent` is excluded). Regulation never bans these, so a public IP = block it at the WAF |
| `AutheliaRegulationBan` (inferred) | Fires on a login attempt rejected because the user or IP is already banned (Authelia logs nothing when it creates a ban). `authelia storage bans ip list` / `bans user list` (or `select * from banned_user where revoked = false;`). A family member locked out: `authelia storage bans user revoke <name>` (or `bans ip revoke <ip>`) |
| `AutheliaOidcClientAuthFailure` | Which client (line has `client_id`)? A wrong/rotated client secret after a change is the usual cause; an unknown client = probe |
| `AutheliaForbiddenNamedUser` | The user is signed in but the access rule denies them: expected after a group change, else check `access_control` in `stacks/identity/authelia/configuration.yml` |
| `AutheliaForwardAuthBadHeadersPublic` | Someone hit `/api/authz/forward-auth` directly from the internet: the tunnel must not route it. Check the public hostnames in the tunnel config |
| `AutheliaSecondFactorChanged` (info) | Expected right after you or a family member enrolled a key. If not: `select username, created_at from webauthn_credentials order by created_at desc;` and remove the device |
| `LldapBindFailures` | Which service binds as a user (Jellyfin LDAP plugin, Wizarr, Grafana)? A burst = password spraying through that service's login page |

## Jellyfin

`jellyfin.yml`: write paths in the DMZ Traefik log for `jellyfin.kmkdp.com`, and the Jellyfin text log.

| Alert | First checks |
|---|---|
| `JellyfinClientLogUpload`, `JellyfinSubtitleUpload`, `JellyfinLiveTvTunerChange` | These features are disabled for every user, so any write is a probe or a settings drift. Dashboard → Users → that user's permissions; Dashboard → Logs |
| `JellyfinApiKeyChange` | Dashboard → API Keys: is the key yours? Delete unknown keys |
| `JellyfinUserPolicyChange` | Dashboard → Activity: who changed which user? Writes from the proxy-dmz network (Wizarr, wizarr-sync) are excluded; anything else should be you |
| `JellyfinFfmpegSuspiciousArgs` (critical) | The ffmpeg argument-injection pattern. Stop the container, keep `/config/log`, check `/config` for new files (`find /config -newer /config/system.xml -type f`), rotate the admin password and API keys, then upgrade. Not a hit: Jellyfin's own `SubtitleEncoder` extracting embedded subtitles into `/config/data/data/subtitles/` on playback start; the rule excludes it since 2026-11-05 |
| `JellyfinFailedLoginBurst` | `docker logs jellyfin \| grep "has been denied"` for the IPs; Jellyfin has no lockout of its own, block at the WAF |
| `JellyfinLoginFromInternet` (info) | Expected for remote family use; act only if the user or IP is unexpected |
| `JellyfinPluginInstalled` | Dashboard → Plugins: is the plugin and its repository expected? |

## Wizarr

`wizarr.yml`.

| Alert | First checks |
|---|---|
| `WizarrInviteGuessBurst` | One client walking `/j/<code>`: block the IP at the WAF; check that no unknown invitation got used (Wizarr → Invitations) |
| `WizarrAdminRouterNon302` (critical) | A tunnel request for wizarr.kmkdp.com was answered (non-404) by a router other than `wizarr-public` (the `RouterName` label says which): `wizarr-admin` gained `tunnel` or a new router claims the host. Check `stacks/wizarr/compose.yaml` labels; remove the public hostname until fixed |
| `WizarrLdapExistingUserTouched` (critical) | An invite or the admin "create in LDAP" action reached an existing lldap account (posture finding F1). Read the line: `{container="wizarr"} \|= "LDAP user"`. **`Not creating LDAP user <name>: entry <dn> already exists`** (WARNING) = Wizarr refused and changed nothing, but its username pre-check was raced or bypassed. Benign when `Cannot look up LDAP user` is logged just before it (the pre-check failed open during an LDAP error, a plain name clash) or when the same invite was submitted twice within seconds (two `POST /invitation/process` from one client, the first created the account); otherwise find the invite code used at that time (Wizarr → Invitations) and delete it, and check that the account named in the line is unchanged in lldap. **`already exists, updating attributes` / `Updated LDAP user password`** = a build without the v2026.12.0 fix modified the account: check its groups in lldap, reset its password, delete the invite code and roll back the Wizarr image |
| `WizarrLdapUserCreated` (info) | lldap logged an LDAP add of a user entry (`ou=people`); Wizarr is the only LDAP writer, so expected right after an invite is accepted (`WizarrInviteAccepted` fires with it). Read from lldap's own log because Wizarr logs its "Created LDAP user" line at INFO, below its `LOG_LEVEL=WARNING`; needs `LLDAP_VERBOSE=true` (stacks/identity). Unexpected = Wizarr → Invitations and lldap users |
| `WizarrAdminLogin` (info) | Wizarr answered `/`, `/login` or `/admin` on the admin router (`OriginStatus` not 0, so Authelia let the client through). Expected when you open Wizarr. Unexpected = check who reached the admin UI |
| `WizarrInviteAccepted` (info) | An invite was accepted; expected right after you sent one. Unexpected = check Wizarr → Invitations for a code you did not issue |
| `EdgeWizarrAdminPathHit` | An admin path was requested over the tunnel: confirm it was you; the admin router should force the SSO redirect, so a tunnel client reaching it is worth a look. (The lab's own `kdk-edge-probe` is excluded here; it has its own rule below) |
| `EdgeWizarrAdminPathProbe` | The lab's edge probe (`/admin`, `/api/users`) reached the origin over the tunnel: the Cloudflare block for Wizarr admin paths is missing that path. Fix the WAF rule expression |
| `WizarrAdminMutation` (info) | Expected only while you work in Wizarr |

## Request apps

`request-apps.yml`: Seerr and Libreseerr.

| Alert | First checks |
|---|---|
| `SeerrFailedLoginBurst`, `SeerrLoginFailuresPerClient`, `LibreseerrLoginFailures` | Which client? One public IP = WAF block |
| `SeerrAdminWriteFromInternet` | A settings/user write succeeded through the tunnel: who (Seerr → Users → activity)? Only admins should manage settings |
| `SeerrUserCreated` (info) | Expected after a Wizarr invite (wizarr-sync imports into Seerr) |
| `LibreseerrUserProvisioned` (info) | Silent while Libreseerr's OIDC `auto_create_users` is off (as on 2026-12-29); it then logs "OIDC login rejected for ..." instead. Firing means someone turned auto-create on (that POST to `/api/oidc` also shows as `LibreseerrAdminWrite`) and a new Authelia user signed in: check Libreseerr users, and the OIDC setting if you did not change it |
| `LibreseerrAdminWrite` (info) | Expected while you administer it |
| `RequestAppsNonUSTraffic` | Same as `EdgeNonUSTraffic` for these two hosts |
| `SeerrErrorRate` | `docker logs seerr \| grep "\[error\]"`: usually Jellyfin/Radarr connectivity, not security |
| `RequestAppsContainerChange` (info) | A Seerr/Libreseerr container was recreated (`create`) or crashed (`die`); pulls alone no longer count. Expected after a deploy that changed the image (Renovate merge); otherwise check `docker events` history and the image digest |

## Mobile apps

`mobile-apps.yml`: Audiobookshelf, Immich, Tandoor.

| Alert | First checks |
|---|---|
| `AbsLoginFailures`, `ImmichLoginFailures`, `TandoorLoginFailures` | Which client? ABS and Tandoor have no lockout (Tandoor's 429s are allauth's per-IP limiter, counted too); block at the WAF |
| `AbsNewUserOrApiKey` | ABS → Settings → Users / API keys: expected? A new API key gets an expiry |
| `AbsLoginFromInternet` (info, phone) | Expected for remote family use. Unknown IP: the audiobookshelf log line `[LocalAuth] User "…" logged in from ip …` names the user (a v3 web login shows `::1`; match it by time to the Traefik line); change that user's password in ABS → Settings → Users (a password change ends all of the user's sessions) |
| `AbsMassDownload` | Which user/device? ABS → Settings → Sessions; if not a household device, change the user's password (ends their sessions) or delete the API key |
| `ImmichAdminApiFromInternet`, `TandoorAdminFromInternet` (critical) | Admin API reached through the tunnel: the WAF path block failed. Remove the public hostname until fixed |
| `ImmichMassDownload` | Which user session? Immich → Administration → Users → sessions: revoke unknown sessions |
| `TandoorSpaceOrUserCreated` (info, phone) | Who invited whom? Tandoor (kdkadmin, LAN) → space settings → members / invite links. Unexpected → delete the invite or member |
| `TandoorPasswordLoginFromInternet` (info, phone) | Which account? `docker exec tandoor-db psql -U tandoor -d tandoor -c "select u.username, s.ip, s.created_at from usersessions_usersession s join auth_user u on u.id = s.user_id order by s.created_at desc limit 5"`. Unknown → delete the session row and change that password |
| `TandoorUploadBurst` | Which client and space? Check the space's file storage, set `max_file_storage_mb` |

## Home Assistant

`home-assistant.yml`: kdk-dkr-02 (HA, Node-RED, zigbee2mqtt, Mosquitto) and kdk-dkr-03 (Scrypted; Homebridge was removed 2026-10-28). Several rules need a config change before they can fire (noted in the file).

| Alert | First checks |
|---|---|
| `HaFailedLogins`, `HaIpBanned` | HA log has the source IP; `ip_bans.yaml` in the HA config dir lists bans |
| `HaOidcLoginUnexpectedUser` | Settings → People: who is it? Remove the user and check the Authelia group that grants HA |
| `HaSecurityEvent` | User added/changed/removed: Settings → People |
| `NodeRedFlowsDeployed` (info), `NodeRedAuthFailures` | Expected when you deploy flows; failures = someone at the editor |
| `ZigbeePermitJoinOrNewDevice` | Expected while pairing; otherwise disable permit-join in z2m and check the new device list |
| `MosquittoAuthFailure` | A client with old credentials (after a rotation) or a probe on the LAN |
| `ScryptedHomebridgeAuthEvent` | Scrypted UI: users and plugins (the name predates the Homebridge removal) |

## Hosts

`hosts.yml`: syslog from every host plus docker-event-watch on the DMZ host. Its UPS rules (`UpsOnBattery`, `UpsLowBattery`, `NutClientCommsLost`) are not security signals; their runbook is [UPS power](pushover-alerts.md#ups-power).

| Alert | First checks |
|---|---|
| `HostSshLoginFromUnexpectedSource` (critical) | `journalctl -u ssh --since -1h` on that host. Admin sources: 10.1.30.0/24, 10.1.20.20, 100.64.0.0/10, 192.168.2.0/24. 192.168.2.3 (posture L-05) is not in the set until identified. Unknown = rotate `op://kdk-ops/kdkadmin-ssh-key` and check `~/.ssh/authorized_keys` on every host |
| `HostSudoFailure`, `HostSudoByUnexpectedUser` | Who ran it (`journalctl _COMM=sudo`)? Only `kdkadmin` has keys; any other account = lock it |
| `HostUnknownImageOnDmz` | An image no DMZ stack uses was pulled or run on kdk-dkr-dmz-01: `docker ps -a`, `docker images`; a legit new stack = add its repository to the allowlist in `hosts.yml` in the same PR (a local build = its `kdk/<name>` repository; image `create` events with a bare `sha256:` id are ignored, the container create carries the tag). Coverage check below |
| `KernelOopsOrLockup` | The kernel (`job="syslog", app="kernel"`) logged an oops (NULL dereference, `kernel BUG at`, general protection fault, panic), a soft/hard lockup, an RCU stall or a hung task. Not a security signal, it lives here because `hosts.yml` does. `journalctl -k -b -1` (or `-b 0` if it did not reboot) for the stack; a reboot usually follows (`HostRebooted`, [pushover-alerts.md](pushover-alerts.md#service-and-host-alerts)). Start from the first oops/BUG line and its `RIP:`. kdk-dkr-01 2026-10-31 and 2026-11-08: kswapd0 NULL dereference in `list_lru_add` on 6.12.113, then lockups, then a TCO watchdog reset |

**Keeping the `HostUnknownImageOnDmz` allowlist current.** The allowlist must
name the repository of every image any kdk-dkr-dmz-01 stack runs. Until
2026-12-29 nexroll, silo, satisfactory and the Jellyfin stream gate
(`nginxinc/nginx-unprivileged`) were missing, so the rule fired on every deploy
of them and was ignored. Run this from the repo root in the PR that adds or
re-images a DMZ stack; every line must say `ok`:

```bash
python3 - <<'PY'
import glob, re, tomllib
st = tomllib.load(open("komodo/resources.toml", "rb"))["stack"]
dirs = {s["config"]["run_directory"] for s in st if s["config"].get("server") == "kdk-dkr-dmz-01"}
allow = re.search(r'image!~"(.+?)" \[15m\]', open("stacks/loki/rules/hosts.yml").read()).group(1).replace("\\\\", "\\")
for d in sorted(dirs):
    for f in glob.glob(d + "/*compose*.y*ml"):
        for ref in re.findall(r'^\s*image:\s*"?([^\s"#]+)', open(f).read(), re.M):
            print("ok     " if re.fullmatch(allow, ref) else "MISSING", ref.split("@")[0], f)
PY
```

It reads only the repo. One-shot images a job pulls at run time without a
compose `image:` line (for example `curlimages/curl` for the net probe) are not
listed; compare with `sudo docker images --format '{{.Repository}}' | sort -u`
on the host when in doubt.

## Advisories

`advisories.yml`: weekly [advisory-watch](../services/advisory-watch.md) and [trivy-scan](../services/trivy-scan.md).

| Alert | First checks |
|---|---|
| `AdvisoryPinnedImageVulnerable` | Open the `url`. Bump the image (merge the Renovate PR or change the pin to `fixed_in` or later); if not exposed (feature unused), note the decision in the weekly log |
| `AdvisoryNeedsReview` (info) | The tag is not comparable (`latest`, floating, wrapper, NVD/RSS item): read the advisory and decide by hand; pinning an exact tag makes the next run decide itself |
| `TrivyFixableCritical` | A **new** fixable CRITICAL on the weekly run, two legs (the standing backlog only shows in Grafana → Security Advisories → Trivy table). (1) A (host, image repository, `top_cve`) not in the previous 15 days of scans: the summary names `top_cve`, `top_pkg` and `top_fixed`. (2) `fixable_critical` for a (host, repository) rose above its 15-day high while `top_cve` stayed put (report.py ranks the oldest CVE id first, so a new critical often hides behind it): the summary says "fixable_critical rose to N"; read that image's `job="trivy"` line and the Grafana table for which CVEs. One (host, repository) never pages through both legs. Then: is there a newer tag with the fix (Renovate PR / Dependency Dashboard)? For local `kdk/*` images bump the apk/apt refresh and rebuild. A tag or digest bump that keeps the same CVEs and count does not fire again; a count that falls and later climbs back to an earlier 15-day high does not fire |
| `AdvisoryWatchSilent`, `TrivyScanSilent` | The weekly job did not report: Komodo → Procedures → run history; `docker logs advisory-watch` / `trivy-scan-report`. `TrivyScanSilent` is per host (`host` label; one `or` leg per `trivy-scan-<host>` stack, 7 hosts): a new compose host needs its leg added in `advisories.yml`. Fires once after the first deploy until the first run |

## Shipping

`shipping.yml` (`scope: shipping`): one `LokiShippingStalled` rule per log
source, so one source cannot hide another (before 2026-12-29 a host's syslog
kept the rule quiet while its Docker logs were gone). The extra `host` label
names the silent host. Compose hosts are keyed on `{host, job="docker"}`
(Alloy through `obs-socket-proxy`); kdk-gw-01, kdk-dns-01 and kdk-hyp-01, which
run no Alloy, on `{host, job="syslog"}`. `DockerEventWatchBlind` watches the
crash pager's heartbeat.

kdk-dns-02, kdk-dns-03, kdk-nas-01 and kdk-pbs-01 ship no logs at all, so they
have no rule (it would fire forever). kdk-nas-01 (`10.1.3.5`) is already in
kdk-log-01's `log_clients_v4` set ("NAS syslog (when configured)" in
[network](../network.md)) but has sent nothing in 30 days; dns-02
(`10.1.1.121`), dns-03 (`10.1.1.122`) and pbs-01 (`10.1.1.102`) are not in that
set. Add a `{host, job="syslog"}` rule here once one of them ships.

| Alert | First checks |
|---|---|
| `LokiShippingStalled` (compose host) | No Docker container log line from that host for 30 min (syslog does not count), so crash paging there is probably blind too. On the host, the proxy first: `sudo docker inspect obs-socket-proxy --format '{{.State.Health.Status}}'` (`unhealthy` = the `obs-socket-proxy` row in [observability troubleshooting](../services/observability.md#troubleshooting); `sudo docker restart obs-socket-proxy` recovers it). Then `docker ps --filter name=alloy`, `docker logs alloy --tail 20`; `LOKI_HOST` must be `10.1.20.21`. Path: the host's IP must be in kdk-log-01's `log_clients_v4` set (`sudo nft list set inet kdk-input log_clients_v4`) and, for the DMZ, the UniFi rule `192.168.191.20 → 10.1.20.21:3100`. All hosts at once = kdk-log-01 or Loki down: `curl -s http://10.1.20.21:3100/ready` from mon-01 |
| `LokiShippingStalled` (kdk-gw-01, kdk-dns-01, kdk-hyp-01) | No syslog line from that device for 30 min. All three at once = the syslog receiver (the `loki` stack Alloy on kdk-log-01, `:514`). One device: its forwarder (kdk-hyp-01: `systemctl status rsyslog`, `/etc/rsyslog.d/60-syslog-kmkdp.conf`; kdk-gw-01: the UniFi remote-syslog setting) and its sender IP in `log_clients_v4` (gw-01 sends from `10.1.20.1`) |
| `DockerEventWatchBlind` | The host ships Docker logs but docker-event-watch logged no `event-watch heartbeat: events stream up` line for 15 min, so container crashes there page nobody. On the host: `sudo docker ps --filter name=docker-event-watch` (running?), then `sudo docker logs --since 1h docker-event-watch 2>&1 \| grep -E 'EVENTS STREAM FAILED\|heartbeat\|restored'` (the failure line carries the Docker CLI error) and `sudo docker exec docker-event-watch docker version --format '{{.Server.Version}}'`. Running but no heartbeat or failure lines at all = the script is stuck: `RestartStack observability-agent-<host>` in Komodo. All 7 hosts right after a merge = the new script did not deploy (compare the `kdk.config-sha` label on each host's `docker-event-watch`) |

## Cloudflare watch

`cloudflare.yml`: [cloudflare-watch](../services/cloudflare-watch.md), a
read-only edge watch for the `kmkdp.com` zone on [[kdk-log-01]]. Hourly lines
land on `{job="cloudflare-watch", container="cloudflare-watch"}`, the weekly line on
`{job="cloudflare-watch", container="cloudflare-watch-weekly"}` (keep the `job=`:
the host Alloy ships a `{job="docker"}` copy of the same lines). Each alert names the watch line's
`check`/`drift` fields to open in Grafana → Explore → Loki.

| Alert | First checks |
|---|---|
| `CloudflareTunnelUnhealthy` | The tunnel was not `healthy` on 2+ hourly checks. Cloudflare dashboard → Zero Trust → Networks → Tunnels; `docker logs cloudflared` on kdk-dkr-dmz-01; `curl -I https://sso.kmkdp.com`. Two runs = not a blip |
| `CloudflareEdgeCertExpiring` | Universal SSL edge cert under 14 days (`days_left` in the summary). Normally Cloudflare auto-renews; check the zone's SSL/TLS → Edge Certificates for a stuck validation |
| `CloudflareZoneSettingDrift` | A zone setting left the expected policy. Open the latest `check="zone_settings"` line, read `drift` (e.g. `min_tls_version='1.1' want '1.2'`); fix in the Cloudflare dashboard or update `EXPECTED_SETTINGS` in `watch.py` if the change was intended |
| `CloudflareRuleDrift` | The weekly `rule_drift` sha changed: a custom-firewall / rate-limit rule or a DNS record was edited. Review the change in the Cloudflare dashboard (Security → WAF, DNS). Intended? Nothing to do: the run already made it the new baseline. The alert is a one-time notice (2h window) and resolves ~2h after the Monday run; the `diff` stays in Loki (`{job="cloudflare-watch", container="cloudflare-watch-weekly"} \| json \| check="rule_drift"`) / Grafana |
| `CloudflareWatchMissing` | No hourly output for 3h: Komodo → Procedures → `cloudflare-watch` run history; `docker logs cloudflare-watch`; confirm `/etc/kdk/cloudflare-watch.env` exists (token). Fires once after the first deploy until the first run |
| `CloudflareWatchWeeklyMissing` | No Monday `rule_drift` line for 8 days, so `CloudflareRuleDrift` cannot fire either: Komodo → Procedures → `cloudflare-watch-weekly` run history; `docker logs cloudflare-watch-weekly` on kdk-log-01; same env file |
