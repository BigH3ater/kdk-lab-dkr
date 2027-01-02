---
title: Alerting standard (Pushover + email)
---

# Alerting standard (Pushover + email)

> This page was "Add a Pushover alert"; it is now the lab's alerting standard
> and still covers how to add one. Inbound links to `pushover-alerts.md` are
> unchanged.

## The standard

The canonical contract is [Alerting standards](../reference/alerting-standards.md)
(severity, naming, labels, annotations, `for:` defaults, inhibition, routing,
how to test). The summary below is the operational view.

**Channels.** Two transports, both terminating at Alertmanager on
[[kdk-mon-01]] (`stacks/monitoring/alertmanager/alertmanager.yml`):

| Channel | Gets | Why |
|---|---|---|
| **Pushover** | **every page-worthy** alert (critical + warning), firing and resolved | SaaS, shares no failure domain with the lab; the channel that must always work |
| **Email** | **`severity=critical`** (additionally) and the **`severity=info` digest** | critical: a durable second record of what matters most; info: app-notification/provenance alerts (owner decision 2026-10-30). Through the in-lab Proton bridge (`10.1.20.20:25`) |

A critical alert is delivered to **both** Pushover and email (the `critical-ops`
receiver, named `email-ops` until 2026-11-11, carries both configs), so email going down never loses a page. Info
alerts are email-only and batched into a ~6 h digest (the `email-info`
receiver), so they never page and never flood.

**Severity.** Every rule carries one:

| `severity` | Meaning | Routing |
|---|---|---|
| `critical` | something is broken or unsafe now; act | Pushover (high) **+ email** |
| `warning` | degraded or suspicious; look soon | Pushover (high) |
| `info` | expected while you work on X; a provenance record | **email digest only** (not paged) |

An `info` rule may additionally carry **`notify: phone`** (security-adjacent
signals only — 2FA change, admin write, login from the internet): it then also
pings a **quiet Pushover** (priority -1) within seconds *and* still lands in the
e-mail digest (the route sets `continue: true`). It requires `severity: info`;
do not set it on warning/critical, which already page. See
[Alerting standards §3/§7](../reference/alerting-standards.md).

**`source` label.** Set on every rule; Alertmanager routes on it:

- `source: loki` — a log-based rule evaluated by the Loki ruler on
  [[kdk-log-01]] (`stacks/loki/rules/*.yml`).
- `source: external-monitor` — a metric rule on kdk-mon-01's Prometheus
  (`stacks/monitoring/prometheus/rules/*.yml`).

**Where rules live and how routing picks them up.**

| Kind | Lives in | Evaluated by | Delivered to AM |
|---|---|---|---|
| Metric threshold/`up` | `stacks/monitoring/prometheus/rules/*.yml` | Prometheus (kdk-mon-01) | internal `alertmanager:9093` |
| Log pattern (LogQL) | `stacks/loki/rules/*.yml` | Loki ruler (kdk-log-01) | published `10.1.20.30:9093` |

The alerting pipeline watches itself: `stacks/monitoring/prometheus/rules/alerting-pipeline.yml`
pages (`AlertmanagerDown`, `LokiDown`, `LokiRulerStalled`,
`AlertmanagerEmailDeliveryFailing`, `AlertmanagerPushoverDeliveryFailing`,
`LokiRulerNotificationsDropped`, `LokiRulerCannotNotify`,
`LokiRulerNoAlertmanager`, `LokiRulerConfigReloadFailed`) if the published
:9093, Loki itself, the Loki ruler's delivery path or one of the two transports
breaks — the gap that hid a 1.5 h outage on 2026-10-30 (hosts/README.md
"Legacy boot units").

**How to add a rule:** a metric rule → section **C** below; a log rule →
[Add a Loki alert rule](add-loki-alert-rule.md). Pick `severity` from the table,
always set `source`, and give a `runbook` annotation.

---

There are three places an alert can come from. Pick by what you're alerting on.

## A. A container that crashed or went unhealthy — nothing to do

Every compose host runs `observability-agent`, whose `docker-event-watch`
service tails the Docker event stream and pages on any compose service that
dies with a non-graceful exit (not `0`/`143`) or reports `unhealthy`. New
services are covered automatically. A container Komodo recreates can exit 137
(SIGKILL after the stop timeout) and page as "container down": that is a
recreate, not a crash. The watcher also sends a quiet "kdk container watch
online" when it starts, and logs (never pages) every `create` and image `pull`
for the Loki rules. To get the *unhealthy* signal, give the
service a `healthcheck:` in its compose. The watchdog deliberately ignores
ad-hoc `docker run` containers (no compose project) and one-shot `backup-*`
stacks, so those don't page from here.

## B. A custom condition on a schedule — add to a verify one-shot

Point-in-time checks (an endpoint down, a count that rose, a file that
shouldn't exist) belong in a **verify** stack: an alpine one-shot that runs the
checks and pages, driven by a Komodo procedure on a cron. Two exist to copy
from: `stacks/backup-verify` and `stacks/tdarr-verify`.

1. Add checks to the stack's `verify.sh`. Keep it **silent when clean** — only
   POST on a real failure, or it becomes hourly noise. Compare against a
   baseline file under `/etc/kdk/` when alerting on a *rise* rather than a raw
   count.

   ```sh
   . /pushover.env
   code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' http://10.1.1.130:8484/healthz)
   if [ "$code" != "200" ]; then
     curl -s -o /dev/null https://api.pushover.net/1/messages.json \
       --form-string token="$PUSHOVER_TOKEN" --form-string user="$PUSHOVER_USER" \
       --form-string title="kdk DEE wrapper down" \
       --form-string message="healthz returned $code" --form-string priority="1"
   fi
   ```

2. Mount creds into the one-shot in `compose.yaml`:

   ```yaml
   volumes:
     - /etc/kdk/pushover.env:/pushover.env:ro
     - ./verify.sh:/verify.sh:ro
   ```

3. Schedule it with a Komodo `[[procedure]]` on a cron. **Avoid the
   `gitops-sync` slots** (`0 */15` — every :00/:15/:30/:45): a concurrent
   `RunSync` holds the stack lock and your run fails "Resource is busy". Land it
   off those minutes, e.g. `0 40 * * * *`. Use `schedule_format = "Cron"` (the
   default "English" format mis-parses a cron string and fires erratically).

4. Add the job to the `ScheduledJobMissing` rule of its cadence in
   `stacks/loki/rules/jobs.yml`, so a run that never happens also pages
   ([Scheduled job missing](#scheduled-job-missing)).

Then push — see [Deploy a new service](deploy-new-service.md) for the GitOps
mechanics.

## C. A metric threshold — Alertmanager on kdk-mon-01

Rate/threshold alerts over Prometheus metrics (CPU, disk, memory, scrape-down)
are Alertmanager's job, not a shell POST. That stack (`stacks/monitoring` on
`kdk-mon-01`) reads Pushover **and** the Proton bridge SMTP password as secret
**files** (`alertmanager/pushover-user-key`, `pushover-app-token`,
`proton-bridge-smtp-password`), not the env file — add a rule to its Prometheus
rules (`stacks/monitoring/prometheus/rules/*.yml`, `source: external-monitor`)
and, if a new route is needed, a route in the Alertmanager config there. A
`severity: critical` rule is e-mailed automatically; no routing change needed.
Keep `kdk-mon-01` lean; heavy collectors belong on `kdk-dkr-01`.

Each Prometheus rule group carries a `scope` label (= the group) and a
`runbook` annotation pointing at the matching section below.

## Service and host alerts

`stacks/monitoring/prometheus/rules/service.yml` (`scope: hosts` for the host
group, `service` for endpoints/certs, `containers`, `availability`). Host and
service availability from kdk-mon-01's external vantage point.

| Alert | First checks |
|---|---|
| `InstanceDown` (critical) | `node_exporter` on the host is unscrapable 5m. Is the host up (ping / console)? If up, is the exporter running? |
| `EndpointDown` (critical) | A `blackbox-service` probe failed 5m: an app health path (strict 2xx, so an Authelia 401 there means a missing bypass), a route-level `/` (Authelia 401 / allowlist 403 count as up, so DOWN = Traefik 404, the container is gone or unhealthy), or a TCP check (LDAPS TLS on `lldap.kmkdp.com:6360`, Proton bridge SMTP banner on `10.1.20.20:25`). Confirm it is an outage, not a deploy blip; check the stack on its host |
| `CadvisorDown` | cAdvisor on the host is unscrapable 5m; container metrics are blind. Restart the `cadvisor` service |
| `NetExporterDown` | A network exporter on kdk-dkr-01 (unpoller / adguard / snmp) is down 10m; the Network dashboards are blind, and with unpoller down so are the UniFi metric alerts. An unpoller that answers but cannot poll the controller does **not** trip this (it serves a cached snapshot, `up` stays 1): that is `UnifiExporterStale` ([UniFi network](#unifi-network)). Check the `net-exporters` stack |
| `HostDiskSpaceLow` | Root filesystem under 10% free 30m. Clear space or grow the disk on the named instance. ZFS pools, datasets, NFS mounts and inodes: [Storage alerts](#storage-alerts) |
| `HostMemoryHigh` | Available memory under 10% for 15m (kdk-nas-01 is excluded — its RAM is ZFS ARC). Find the hungry process/container |
| `HostRebooted` | `node_boot_time_seconds` changed in the last 10m: the host rebooted, even if it was back before `InstanceDown`'s 5m (kdk-dkr-01, 2026-11-08: down ~90 s, nothing paged). Unplanned? `journalctl -b -1 -k \| tail -50` on the host for a lockup/panic (see `KernelOopsOrLockup`, [security-alerts.md#hosts](security-alerts.md#hosts)), then the hypervisor task log. Silence it for a planned reboot |
| `TLSCertExpiringSoon` | An LE cert for a probed name expires in under 14 days. Check the Traefik cf resolver (most names) or the roborock-cert lego one-shot (api-slave.kmkdp.com). `lldap.kmkdp.com:6360` (LDAPS): LLDAP does not get its cert from Traefik ACME directly; `lldap-certs-dumper` on kdk-dkr-dmz-01 dumps the DMZ Traefik's renewed cert to disk, and LLDAP reads it only at start, so the fix is to restart `lldap` (check `docker logs lldap-certs-dumper` first if the dumped file is old too) |

## Storage alerts

`stacks/monitoring/prometheus/rules/service.yml`, `hosts` group (`scope: hosts`),
added 2026-12-29 (alert audit M6). They cover the ZFS pools on kdk-hyp-01
(`rpool`) and kdk-nas-01 (`boot-pool`, `tankz3`, `vmpool`), quota datasets, the
ext4/xfs inode tables, and the NFS client mounts as each host's node_exporter
sees them. Tests: `stacks/monitoring/prometheus/tests/storage_test.yml`.

| Alert | First checks |
|---|---|
| `ZfsPoolDegraded` | A pool has been DEGRADED for 5m (`node_zfs_zpool_state`): a disk failed or dropped out, data is still served without full redundancy. `sudo zpool status -x <pool>` on the host (NAS: `ssh kdkadmin@10.1.3.5`), identify the disk, replace or reseat it. A warning, not critical, because it can last days: the pool stays DEGRADED while the disk is on order **and through the replacement resilver, until the resilver finishes** |
| `ZfsPoolNotOnline` (critical) | A pool has been FAULTED / SUSPENDED / UNAVAIL / REMOVED / OFFLINE for 5m: its data is unavailable or I/O is suspended. `sudo zpool status -v <pool>`, then the disks, HBA and cabling it names |
| `ZfsPoolMissing` (critical) | The host's node_exporter is up but has reported no state for an expected pool (`tankz3`, `vmpool`, `boot-pool` on the NAS, `rpool` on hyp-01) for 10m: the pool is not imported (e.g. after a boot), so its datasets and shares are gone. `sudo zpool list`; `sudo zpool import` lists importable pools without importing. A new or retired pool needs its line in the rule |
| `ZfsPoolSpaceLow` | The pool's free space (its root dataset's `avail`) is under a fixed amount per pool, about 10% of its size: `tankz3` 8 TiB, `vmpool` 160 GiB, `rpool` 150 GiB, `boot-pool` 40 GiB. A percentage does not work here: a dataset's df size is its own data plus the pool's free space, and node_exporter has no pool-size metric. `sudo zfs list -o name,used,usedbysnapshots -s used -r <pool>` for the growth. A new pool needs a line in the rule. The PBS datastore is the zvol `tankz3/vm-kdkpbs01-datastore` (5 TB, the disk of the TrueNAS VM `kdkpbs01`; checked 2027-01-01), so `tankz3`'s line covers the pool it sits on. How full the datastore is inside PBS is not this rule's job. `tankz3/PBS` is an old datastore directory that looks unused ([Backups](../backups.md#what-protects-vm-disks-and-the-pbs-datastore)) |
| `ZfsDatasetSpaceLow` | A dataset under 10% free **and** under 100 GiB free 30m. In practice a quota (e.g. `tankz3/laptop-backup`, 300 GiB) or a pool that is truly full. `sudo zfs get quota,refquota,used <dataset>`. The k3s leftovers `vmpool/nfs/vols/pvc-*` are excluded (two are at 0 free; owner clean-up item), and `/` belongs to `HostDiskSpaceLow` |
| `HostInodesLow` | Under 10% free inodes on an ext4/xfs filesystem 30m: writes fail with "No space left on device" while `df -h` shows space. `sudo df -i` and look for a tree of millions of small files |
| `NfsMountUnresponsive` | `statfs()` on an NFS mount failed for 5m. The mounts are `hard`, so a dead path hangs; node_exporter then marks the mount stuck (`device_error="mountpoint timeout"`) until it answers. Same checks as [Troubleshoot a hung mount](storage-network.md#troubleshoot-a-hung-mount). Fires on every NFS client (dkr-01, dkr-04, dmz-01); on dkr-01 and dkr-04 the hourly `storage-health` job pages the same fault straight to Pushover. Silence it for a planned NAS reboot |
| `NfsMountMissing` | One of kdk-dkr-dmz-01's four unit mounts (`/mnt/media`, `/mnt/backup`, `/mnt/appdata`, `/mnt/insta360-flat`) is not mounted 10m (not while the exporter or its filesystem collector is down). `systemctl status 'mnt-*.mount'`, then restart the unit; containers that started on the empty directory need a restart afterwards. `/mnt/appdata/silo-scratch` is not checked: it is an on-demand NFSv4 submount that comes and goes. A mount retired on purpose: delete its line from the rule. dkr-01 and dkr-04 have the same check in `storage-health` (`NFS_MOUNTS`) |

## Monitoring blackout

`stacks/monitoring/prometheus/rules/service.yml`, `availability` group (`scope:
availability`). `MonitoringBlackout` (critical) fires when **10 or more** scrape
targets and/or blackbox probes are unreachable at once (`count(up==0) +
count(probe_success==0) >= 10`, `for: 2m`) — a correlated reachability loss, not
one service. It **inhibits** the per-target reachability alerts
(`InstanceDown` / `EndpointDown` / `SmartHomeEndpointDown` / `CadvisorDown` /
`NetExporterDown` / `SmartHomeProbeExporterDown` / `IdracExporterDown`, the
Komodo `KomodoServerUnreachable` / `KomodoServerDockerUnavailable`, the
[probe-job](#probe-jobs) `DnsResolverDown` / `PingTargetDown` /
`DeeEncoderDown`, and `LokiDown`) so a blackout pages **once** (the 2026-10-27 02:10–02:50 event
was ~18 targets down → 15+ pages without this). `DnsServiceDown` is not
inhibited: kdk-mon-01 resolves through the AdGuard VIPs, so a full DNS outage
can fire the blackout too, and the DNS page is the cause. It is delivered only
while `.54` (or any resolver) still answers: kdk-mon-01 and the Alertmanager
container resolve only through `10.1.1.53`/`.54`, and the mail bridge host only
through `.53`. With every replica or both VIPs down, the Pushover API cannot be
resolved and nothing is delivered until DNS returns; a non-AdGuard fallback
resolver for Alertmanager is a separate follow-up.

| Alert | First checks |
|---|---|
| `MonitoringBlackout` (critical) | Don't assume each service failed. Open Alertmanager to see which targets are down; they are usually one host/subnet or the monitor's own uplink. With `DnsServiceDown` firing as well, fix DNS first. Otherwise check the kdk-mon-01 uplink/DNS and the path to the affected hosts first, then the stacks |

## Probe jobs

`stacks/monitoring/prometheus/rules/service.yml`, `probes` group (`scope:
probes`). The `blackbox-dns`, `blackbox-icmp` and `blackbox-dee` jobs in
`prometheus.yml` had no rule of their own until 2026-12-29 (alert audit M5);
they only counted towards `MonitoringBlackout`. The guards keep one fault to
one page: a resolver or ping target whose host is a `node-external` host is
`InstanceDown`'s page, and a kdk-mon-01 uplink loss (probes and node scrapes
down together) is `MonitoringBlackout`'s.

| Alert | First checks |
|---|---|
| `DnsServiceDown` (critical) | The VIP `10.1.1.53` (clients use `.53`/`.54`; only `.53` is probed), or all three AdGuard replicas, failed the `scrypted.kmkdp.com` lookup for 3m while at least one resolver host answers its node scrape. Clients on `.53` fail or wait for the `.54` fallback. `dig @10.1.1.53 scrypted.kmkdp.com` and the same against `.54` and `.120`/`.121`/`.122`; then keepalived on the replica holding the VIP. Inhibits `DnsResolverDown` |
| `DnsResolverDown` | One replica (`10.1.1.120`–`.122`) failed the lookup for 5m while its host is up; the VIP still serves. Check that host's AdGuard container, and adguardhome-sync if it answers with the wrong address (the probe needs a `10.1.30.x` A record) |
| `PingTargetDown` | No ICMP reply for 5m from a target with no node_exporter: the gateway `10.1.1.1`, the UniFi console `10.1.3.1` (both kdk-gw-01) or a BMC (`10.1.3.86` hyp-01, `10.1.3.25` nas-01). A BMC's `IdracExporterDown` is inhibited for the same `instance`; on recovery `IdracExporterDown` (120 s scrape) can outlive `PingTargetDown` and send one stray warning, which resolves on its own. A dead gateway is not this alert: it cuts every off-VLAN target and fires `MonitoringBlackout` |
| `DeeEncoderDown` | A DEE wrapper `/healthz` (`kdk-dee-01` `10.1.1.130`, `kdk-dee-02` `10.1.1.131`, Windows VMs on kdk-hyp-01) failed for 10m. Tdarr lossless-audio jobs on that slot fail. Check the VM in Proxmox and its `dee-wrapper` scheduled task ([kdk-dee-01](../hosts/kdk-dee-01.md)). tdarr-verify (hourly) pages the same fault straight to Pushover |

Backtest, 2026-11-29 to 12-29 (30 s steps, live Prometheus): every failure of
these jobs longer than 1 min fell in three events, the rest were single
30–60 s probe misses (DEE 12-09 to 12-11, the dkr-01 ping 12-01), and none of
the four rules would have paged for any of them (all times UTC). 12-12 22:28
UTC was the DMZ VM, 3 min (`MonitoringBlackout` fired 22:29–22:31 UTC);
12-17 00:17 UTC was a ~2 min network blip with 61 targets down (shorter than
every `for:`; the blackout stayed pending); 12-28 18:26–18:35 UTC was
kdk-hyp-01 down ~9 min with its VMs, dns-01 and both DEE slots included
(`MonitoringBlackout` fired 18:27–18:36 UTC; dns-01's host was down; DEE stayed
under 10m).

## Smart-home availability

`stacks/monitoring/prometheus/rules/smart-home.yml` (`scope: smart-home`). The
out-of-cluster monitor that answers the 2026-08-30 Home Assistant outage.

| Alert | First checks |
|---|---|
| `SmartHomeEndpointDown` (critical) | A smart-home app endpoint (HA / Scrypted) failed its probe 3m. `docker compose ps` on kdk-dkr-01 / kdk-dkr-02; `docker compose up -d` converges the stack |
| `SmartHomeProbeExporterDown` | Prometheus cannot scrape the blackbox exporter on kdk-mon-01; `SmartHomeEndpointDown` is blind until it recovers. Restart the probe exporter |

## Thermal alerts

`stacks/monitoring/prometheus/rules/thermal.yml` (`scope: thermal`). Keyed on
idrac-exporter (Redfish), independent of any fan controller.

| Alert | First checks |
|---|---|
| `IdracExporterDown` | The BMC is unscrapable 5m; thermal alerting for that host is blind. Check idrac-exporter and BMC reachability |
| `HostCpuTempHigh` | CPU above 82C for 5m. Check load and airflow on the named host |
| `HostCpuTempCritical` (critical) | CPU above 92C. If a fan controller manages this BMC, release fans to auto now: `ipmitool -I lanplus -L ADMINISTRATOR -H <bmc> -U idracrw -E raw 0x30 0x30 0x01 0x00` |
| `HostInletTempHigh` | Inlet air above 30C for 10m — ambient/room cooling issue |
| `FanUnhealthy` | A chassis fan reports a non-OK health status |
| `FansPinnedHigh` | Peak fan speed above 10000 RPM for 20m. Expected while the fan controller is in monitoring-only mode; otherwise sustained load or stopped fan control |

## UPS power

`stacks/loki/rules/hosts.yml` (`scope: hosts`), Loki ruler. The rules read the
upsmon notify lines that the `nut` container on kdk-dkr-03 (`service_name="upsd"`)
and kdk-hyp-01's `nut-monitor` (syslog) both write. upsmon logs each change only
once, so each alert holds for its window and then resolves. A resolved alert
does not mean the power is back. Check first, read-only:
`ssh kdkadmin@10.1.30.22 'sudo docker exec nut-upsd-1 upsc eaton-5px@localhost' | grep -E 'ups.status|battery.(charge|runtime):'`.
See [NUT](../services/nut.md) for the setup and the attended-only rules.
**Never restart or recreate the nut container to clear one of these alerts.**

| Alert | First checks |
|---|---|
| `UpsOnBattery` | The UPS went on battery: a mains loss, or possibly its monthly battery self-test. It pages on the first on-battery line and resolves 15m later. `ups.status` `OB` = still on battery; `OL` = power is back. A 5 s blip (2026-12-10 03:11Z) pages once. If it stays `OB`, hyp-01 and the NAS shut down by themselves at low battery, which comes at `battery.runtime` 360 s: about **4-7 min after going on battery** at today's load (`battery.runtime` read 623-780 s on 2026-12-29). Check `upsc eaton-5px@10.1.30.22 \| grep -E '^(ups.status\|battery.runtime):'` |
| `UpsLowBattery` (critical) | Low battery within 30m of an on-battery line, or upsmon logged a power-fail shutdown (`Executing automatic power-fail shutdown`, `Auto logout and shutdown proceeding`, `forced shutdown in progress`). kdk-hyp-01 (with kdk-dkr-01, kdk-log-01, kdk-dee-01) and kdk-nas-01 are powering off. kdk-log-01 runs this ruler as a VM on hyp-01, and hyp-01 shuts down as soon as low battery is set on battery (1m evaluation plus a 30s group wait), so this page may never be sent. If low battery is already set when mains drops, hyp-01 goes down within seconds and **neither** UPS rule may be sent. `UpsOnBattery` is dependable only when the shutdown is minutes away. When power is back and `ups.status` is `OL`, start hyp-01 from iDRAC. A shutdown line while `OL` is the 2026-10-26 failure (comms lost during a battery self-test), see [NUT](../services/nut.md#incident-2026-10-26-upsd-restart-shut-proxmox-down-ups-was-fine). Low battery **on line power** does not page: the runtime estimate dips under the 360 s override at load peaks (19 lines from 11-30 to 12-13) |
| `NutClientCommsLost` | upsmon on that host logged `UPS … is unavailable` (more than 5 min without an answer from upsd) and has not reconnected, held 2m. That client gets no shutdown signal while this fires. The ~2 min blips (a kdk-dkr-03 or switch reboot) never reach it. It reliably covers upsd or kdk-dkr-03 being down. It does **not** cover a network-path outage from hyp-01: rsyslog queues the lines, Loki stamps them on arrival, and the batch arrives with `established` and cancels the alert. Check that kdk-dkr-03 is up and `nut-upsd-1` is running; run `upsc eaton-5px@10.1.30.22 ups.status` from the client and `journalctl -u nut-monitor -n 30` on it. Stale data from upsd (it lost the card at 10.1.3.63) also shows here: see [NUT troubleshooting](../services/nut.md#troubleshooting) |

## Alerting pipeline

`stacks/monitoring/prometheus/rules/alerting-pipeline.yml` (`scope:
alerting-pipeline`). Watches the alerting path itself — the gap that let
Alertmanager's :9093 publish disappear for ~1.5 h on 2026-10-30 with nothing
noticing. Prometheus pages these via its internal `alertmanager:9093` target, so
the page still gets out when the published host-port is what broke.

| Alert | First checks |
|---|---|
| `AlertmanagerDown` (critical) | Prometheus cannot scrape Alertmanager on 10.1.20.30:9093 for 5m; kdk-log-01's ruler delivers here, so log alerts are dropped. Check the `alertmanager-ext` port publish and `docker ps` on kdk-mon-01 |
| `LokiDown` (critical) | Prometheus cannot scrape Loki on 10.1.20.21:3100 for 7m (or the `loki` scrape job is gone). Every rule in `stacks/loki/rules/` is evaluated by Loki, so all log alerts are blind. `sudo docker ps` and `sudo docker logs --tail 50 loki` on kdk-log-01. Inhibited while `InstanceDown` for 10.1.20.21:9100 fires (the host page covers it) and during `MonitoringBlackout` |
| `LokiRulerStalled` (critical) | Loki answers but its ruler is stuck: a rule group has not evaluated for 10 min and twice its interval, no groups are loaded, or over half the evaluations fail, for 10m. `sudo docker logs --tail 100 loki` on kdk-log-01; `ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/prometheus/api/v1/rules'` for groups with a `lastError` or an old `lastEvaluation` |
| `AlertmanagerEmailDeliveryFailing` (warning, arrives by Pushover) | E-mail sends through the Proton bridge (10.1.20.20:25) keep failing for 10m (per-attempt counter, so a retrying 6 h digest still shows), or one failed outright. Info alerts are e-mail only and criticals lose their e-mail copy. `sudo docker logs --tail 50 alertmanager-ext` on kdk-mon-01, then the bridge on kdk-dkr-01. It only sees a failure when there is mail to send |
| `AlertmanagerPushoverDeliveryFailing` (critical, also by e-mail) | A Pushover notification ran out of retries in the last 30m. Alertmanager re-sends on the next flush while the alert still fires, so the page is late, or lost if the alert resolved first; while Pushover is still failing this one reaches you by e-mail only. `sudo docker logs --tail 50 alertmanager-ext` on kdk-mon-01 for the reason (auth, rate limit, network) |
| `LokiRulerNotificationsDropped` (warning) | The ruler discarded alerts it could not send to :9093 (4 on 2026-12-16 ~23:55Z, while the mon-01 monitoring stack restarted). Still-firing alerts are re-sent, so they may only be late; a one-off log alert may be lost. Look in the Alertmanager UI and `sudo docker logs loki` on kdk-log-01 around the drop. Inhibited by `AlertmanagerDown`, `LokiRulerCannotNotify` and `LokiRulerNoAlertmanager`, but its 30m window outlasts the inhibit, so it can page just after an Alertmanager outage or an `alertmanager-ext` recreate ends: expected |
| `LokiRulerCannotNotify` (critical) | `loki_prometheus_notifications_errors_total` on kdk-log-01 rising 10m; the ruler's log alerts are not reaching :9093. Check the published :9093 and kdk-log-01 → kdk-mon-01 reachability |
| `LokiRulerNoAlertmanager` (critical) | The ruler discovered zero Alertmanagers 10m. Check `alertmanager_url` in `stacks/loki/loki-config.yaml` and that 10.1.20.30:9093 is published and reachable |
| `LokiRulerConfigReloadFailed` | The ruler rejected its `rules/` directory, so recent edits are not active. `docker logs loki` on kdk-log-01 for the parse error |
| `Watchdog` (`severity: heartbeat`) | **Always firing, never pages.** The dead-man's switch below reads it. Routed to the `blackhole` receiver and hidden on admin.kmkdp.com; it stays listed in the Alertmanager UI. Do not silence, rename or delete it |

## Dead-man's switch

Every rule above is delivered by Alertmanager on kdk-mon-01, so a dead mon-01,
a hung Prometheus or a dead Alertmanager pages nobody through that path
(`AlertmanagerDown` goes through the Alertmanager it reports on). The
`deadman` stack closes that gap from outside (added 2026-12-29):

```text
Prometheus (mon-01) --Watchdog, always firing--> Alertmanager (mon-01) --> blackhole receiver (no notification)
                                                        ^
deadman (kdk-dkr-03, every 60 s) --GET /api/v2/alerts--+   and GET :9090/-/ready
   |  failing 10 min: a Pushover page, straight to api.pushover.net (priority 1), at least once
   |  healthy 2 min after that: a "recovered" message (priority 0), at least once
   +--> heartbeat every 5 min to Loki {job="deadman"} --> stacks/loki/rules/deadman.yml
```

- **What counts as failing:** Alertmanager does not answer, or answers without
  `Watchdog` (Prometheus re-sends it every minute with `endsAt` 4 min ahead and
  Alertmanager drops it from `/api/v2/alerts` once `endsAt` passes, so it is gone
  within ~4 min of Prometheus stopping; deadman never compares `endsAt` with its
  own clock), or Prometheus
  `/-/ready` is not 200. A Prometheus that is ready but no longer evaluating
  pages after about 14 min (4 min for `Watchdog` to expire, then the 10 min);
  everything else after 10 min. One check covers mon-01 down, its uplink down,
  Alertmanager down or hung, Prometheus down or not evaluating, and the
  Prometheus → Alertmanager hop.
- **Why kdk-dkr-03 and a container.** A Pi 5 on VLAN 30: not mon-01, not a VM on
  kdk-hyp-01 (dkr-01 runs Komodo Core, log-01 runs Loki), not on kdk-nas-01
  (dkr-04). It runs continuously, so it needs no Komodo schedule and keeps
  working while Core is down. Home Assistant on kdk-dkr-02 was the alternative:
  it has no Pushover integration (it would need the secret in HA plus an HA
  restart), and every HA upgrade restarts the watcher; one stdlib Python script
  in its own container has fewer moving parts.
- **Timing and repeats.** Every duration uses the monotonic clock, so a
  wall-clock step (dkr-03 sets its clock after containers start at boot) never
  shortens or stretches the 10 min. A failing streak ends only after 2 min
  healthy (the same hold as the recovery message), so a crash loop with a good
  check now and then still pages. A page counts as sent only on HTTP 200 with
  `{"status":1}`; anything else is retried after 5, 10, 20, 40 min, then hourly
  (internet down: the page arrives when it is back, unless the pipeline
  recovered first, then nothing is sent). Delivery is **at least once**: if
  Pushover accepted a page but the reply was lost, the retry repeats it, at
  most once an hour after the first hour. The state file (named volume
  `deadman_deadman-state`) keeps only `paged` and the down-since time for the
  message text, so a restart neither repeats an accepted page nor loses the
  recovery message, and a restart never resumes an old failing streak.
- **Credentials:** `/etc/kdk/pushover.env` on kdk-dkr-03, the file every
  docker-event-watch reads (identical to kdk-dkr-01's, sha256 compared
  2026-12-29; staged from 1Password `pushover-komodo` per the
  [[kdk-dkr-04]] build notes). No new secret. Checked with
  Pushover's `users/validate.json` (sends nothing) at start and every 30 min
  (every 5 min while it fails). The
  file is read once at process start: after rotating it, restart the container
  (`RestartStack deadman` in Komodo; a restart also re-binds a replaced file).

When the deadman page arrives (`kdk-lab ALERTING DOWN (kdk-mon-01)`): every
Alertmanager-routed alert is lost until it recovers. Is kdk-mon-01 up (ping
10.1.20.30, console)? Then `docker ps` there for `prometheus-ext` and
`alertmanager-ext`, and `curl -s http://10.1.20.30:9093/api/v2/alerts | grep -c Watchdog` (the publish is bound to
10.1.20.30 only; `localhost` is refused even when Alertmanager is fine).
A planned mon-01 outage longer than 10 min pages and sends "recovered"
afterwards; that is expected. To avoid it, stop the `deadman` stack first and
start it after the work (`DeadmanCheckerSilent` fires if that takes over 30 min).

**Before blocking anything on kdk-mon-01:** kdk-dkr-03 (10.1.30.22) must reach
`10.1.20.30:9093` and `:9090`. A firewall rule that cuts it looks exactly like a
dead mon-01 and pages 10 min later (see the note in `stacks/monitoring/compose.yaml`).

| Alert (about the watcher) | First checks |
|---|---|
| `DeadmanCheckerSilent` (Loki) | No heartbeat for 20m + 10m: nothing independent watches mon-01. `sudo docker ps -a --filter name=deadman` and `sudo docker logs --tail 50 deadman` on kdk-dkr-03, then the `deadman` stack in Komodo. A stuck loop also turns the container unhealthy and a crash exits non-zero; dkr-03's docker-event-watch pages both directly |
| `DeadmanCannotPage` (Loki) | The heartbeat says `pushover=rejected` (Pushover refuses the token/user) or `missing` (the env file lacks them). Compare `sha256sum /etc/kdk/pushover.env` on kdk-dkr-03 with kdk-dkr-01's (compare, do not print), then restart the container |
| `DeadmanPushoverUnreachable` (Loki) | 6+ heartbeats in 1h say `pushover=unreachable`: kdk-dkr-03 gets no answer from api.pushover.net (its DNS, egress or TLS, or a Pushover outage), while mon-01's own path may still work. On kdk-dkr-03: `sudo docker logs --tail 20 deadman`, `getent hosts api.pushover.net`, `curl -s -o /dev/null -w '%{http_code}' https://api.pushover.net/1/sounds.json` (400 = reachable). During a real internet outage it also fires and arrives once paging works again |

**Removing or rolling it back.** Order matters: with deadman running and
`Watchdog` gone, it pages "ALERTING DOWN" 10 min later.

1. **Stop** the stack: Komodo → Stacks → `deadman` → **Stop** (without Komodo:
   `sudo docker stop deadman` on kdk-dkr-03). The container stays, exited, so
   Komodo shows the stack as `stopped`, and `deploy-changed` skips stopped stacks
   (`komodo/resources.toml`, the `state === "stopped"` test). Do **not** Destroy
   or `docker rm` it: a removed container shows as `down`, and the next merge
   that touches `resources.toml` (the revert itself) would redeploy it. Do
   **not** Delete the resource yet either: while `[[stack]] deadman` is still in
   `resources.toml`, the next RunSync re-creates and deploys it.
2. Merge the removal (or `git revert`) of the repo change.
3. Only after that merge, delete the `deadman` stack resource in Komodo (if the
   sync did not already remove it) and `sudo docker rm deadman` on kdk-dkr-03.
4. If step 2 lands more than ~30 min after step 1, `DeadmanCheckerSilent` fires
   in between: silence it in Alertmanager for the gap.

**What it cannot cover (stated plainly).** It runs in the same house. A whole-site
power cut that outlasts the UPS, or an internet outage, takes down the checker or its
path to Pushover along with everything else, and nothing pages until power and
internet are back; the page then arrives late, or not at all if mon-01 came back
first. Whether kdk-dkr-03 and kdk-mon-01 share a switch or the UPS is not
documented; assume they do, so a dead switch or UPS takes both. Covering that needs a watcher outside the lab (a cloud cron or a
heartbeat service), which the owner has not chosen. It also does not see an
Alertmanager that answers its API but fails to send notifications; that case is
`AlertmanagerPushoverDeliveryFailing` (critical, so also by e-mail) in the table above. If kdk-dkr-03
and mon-01 fail together, the dkr-03 failure pages through mon-01 and is lost
with it. A SIGKILL or OOM restart loop of the deadman container itself
(exit 137, back within event-watch's 90 s grace) pages nothing and can keep the
heartbeat fresh; it used about 16 MiB of its 64 MiB limit, so this is unlikely.

Follow-up (not done): the retry backoff caps at 1 h, so after connectivity
returns a still-undelivered page can take up to ~60 min more to go out.

Check it is working:

```bash
ssh kdkadmin@10.1.30.22 'sudo docker ps --filter name=deadman --format "{{.Names}} {{.Status}}"'        # Up ... (healthy)
ssh kdkadmin@10.1.20.30 'curl -s "http://10.1.20.30:9093/api/v2/alerts?filter=alertname=%22Watchdog%22"' | grep -c '"Watchdog"'   # 1
ssh kdkadmin@10.1.20.30 'curl -sG http://10.1.20.21:3100/loki/api/v1/query_range --data-urlencode "query={job=\"deadman\"}" --data-urlencode since=30m --data-urlencode limit=3'   # status ok, pushover ok
```

## Containers

`stacks/monitoring/prometheus/rules/service.yml`, `containers` group (`scope:
containers`). Kernel OOM-kills of individual containers, from cAdvisor's
`container_oom_events_total`.

| Alert | First checks |
|---|---|
| `ContainerOOMKilled` | A container hit its `mem_limit` and the kernel OOM killer fired (host stayed up). Check the container's memory ceiling and the workload that ballooned (for `tdarr-node`: a software-decoded 4K source or a DEE remux) |

## UniFi network

`stacks/monitoring/prometheus/rules/network.yml` (unpoller, `job="unpoller"`)
and `stacks/loki/rules/network.yml` (gateway syslog, `{job="syslog",
host="kdk-gw-01"}`), all `scope: network`, all `warning`. Added after
2026-12-16: the UniFi Network controller on the UDM Pro kdk-gw-01 stalled
at 23:49:46Z after its memory crept from ~0.71 to 0.84-0.88 over three weeks;
kdk-csw-01, kdk-agg-01 and kdk-ap-01/02/03 lost their controller connection and
nothing paged for six days. They stayed off because `unifi.kmkdp.com` had no DNS
record: their default inform name `unifi` rode the `*.kmkdp.com` wildcard to
10.1.20.20:8080 (1Password Connect), not the controller. PR #671 added the record
on 2026-12-22 and all five came back without re-adoption; two of the APs needed a
PoE port cycle first.

**First check for every UniFi alert: is unpoller's data fresh?** unpoller
(v5.10.2) serves `/metrics` from a background cache. When it cannot poll the
controller it keeps returning the last snapshot with HTTP 200, so `up` stays 1
and `NetExporterDown` does not fire; after a restart with no successful poll
it exports no `unpoller_device_*` series at all. Query
`unpoller_prometheus_cache_age_seconds` (normal ~40 s; -1 = no poll since start).
On 2026-12-16 it rose from 37 s at 23:47Z to 1175 s at 00:06Z: the all-device
freeze in that window was unpoller's cache, not the controller's records.
`unpoller_controller_up` stayed 1 and `unpoller_prometheus_refresh_failures_total`
did not move until 00:11Z, so neither is a staleness signal.

| Alert | First checks |
|---|---|
| `UnifiExporterStale` | Cache age above 600 s, or -1, for 5m (true only 2026-12-17 00:00-00:06Z in 28 days; the peak before was 295 s). The other UniFi metric alerts are frozen or empty meanwhile, and `UnifiDeviceDisconnected` is held off by its gate. `sudo docker logs --tail 50 unpoller` on kdk-dkr-01 (poll errors, timeouts, 401 = API key), then: does the UniFi UI on kdk-gw-01 load? If the UI is also stuck, see `UnifiControllerUnresponsive`. A **RESOLVED** only means the cache age is back in range or the metric is gone: confirm the age before calling it a recovery |
| `UnifiDeviceDisconnected` | The device's controller record has not changed for 25m+ while unpoller's cache is fresh (`changes(unpoller_device_uptime_seconds[15m]) == 0 and on(job, instance) cache age 0-600 s`, `for: 10m`; unpoller exports no state metric, so a frozen uptime is the signal). Check the cache age first (above). **Which devices are listed?** kdk-gw-01 or every device = the controller answers but stopped updating its records: go to `UnifiControllerUnresponsive` below. One or a few devices: is the device powered and linked (its port on the upstream switch, PoE), and does its management address answer a ping from a LAN host? **Pings but stays off:** check that `unifi.kmkdp.com` answers 10.1.3.1 on every resolver, then restart the device (a PoE port cycle for an AP), because it can hold on to an old address. UniFi's site-wide power supervisor cuts PoE for 120 s to a device that has been silent for 15 minutes, so turn it off before reconnecting several at once. In the UniFi UI such a device shows as **not adopted / adoption failed**, although its controller record still says `adopted: true` and the official UniFi Network API reports its state as `CONNECTION_INTERRUPTED`: it lost its connection to the controller, it was not removed. When unpoller is unreachable (`NetExporterDown`) the alert resolves at once (the cache-age series goes stale) and a still-frozen device fires again 10m after unpoller returns. kdk-asw-02 is excluded in the rule (offline since 2026-03-12); drop the exclusion when it is reconnected or removed |
| `UnifiGatewayMemoryHigh` | The UDM Pro's memory averaged above 80% over 6h, held 30m. Look at the trend (Grafana → Network → UniFi): a creep over weeks is the 2026-12 shape (above 0.80 from 2026-12-04T20:24Z, controller stall on 12-16); after the 2026-12-17 restart it sat at 0.59-0.70. Restarting the UniFi console clears a stalled controller and drops the memory, but it **interrupts internet and inter-VLAN routing for about 5 minutes**: do it in a quiet window, never as a reflex |
| `UnifiControllerUnresponsive` | mcad, the gateway's own device agent, logged `[STATE] transition Managed -> Selfrun`: it could not reach the local controller (one match in 28 days, 2026-12-16T23:53:48Z, four minutes after the stall). Does the UniFi UI load and is its device list current? A UniFi Network application update or restart may also log this line and would then be benign; that is **untested** (the 2026-12-17 gateway restart logged no such line). Expect `UnifiDeviceDisconnected` about 45-55 minutes later if devices lose the controller (2026-12-16: it would have fired about 44 minutes after this line for four devices and 54 for kdk-ap-01). A **RESOLVED** about 10 minutes later only means the line left the `[10m]` window: on 2026-12-16 mcad went back to `Managed` at 23:59:35Z while unpoller still had no fresh data. A restart of the console is the known way to clear a stalled controller (see the row above for the cost); it did not restore the five devices on 2026-12-17, because DNS was sending them elsewhere (see `UnifiDeviceDisconnected`). There is no `LokiShippingStalled` rule for kdk-gw-01, so this alert is blind if the gateway's syslog stops arriving |

The default route groups every device into one Pushover,
`[FIRING] UnifiDeviceDisconnected (N)`, repeated every 4 h. Its text does not
mark which devices have recovered (a recovered one is still listed in the next
message; `[RESOLVED]` only comes when all have), so read per-device state in
the Alertmanager UI (`https://alertmanager.kmkdp.com`). To quiet a
device you already know about, silence it by name, so that a new one still pages:

```bash
ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool --alertmanager.url=http://127.0.0.1:9093 \
  silence add alertname=UnifiDeviceDisconnected "name=<device>" \
  --duration=24h --comment="<why>"'
```

## Alerting standard

The severity ladder, the required `severity` / `source` / `scope` labels and
`summary` / `runbook` annotations, the `for` minimums and the Alertmanager
grouping/repeat targets are defined once in [The standard](#the-standard)
above. Per-rule conventions for new Loki rules are in
[Add a Loki alert rule](add-loki-alert-rule.md). `LokiShippingStalled` carries
`scope: shipping` plus a static `host` label (`absent_over_time` has no series to carry it).

## Komodo manual deploy

`KomodoManualDeploy` (`stacks/loki/rules/komodo.yml`, `severity: info`) is a
quiet note that a **person** ran `DeployStack`/`RestartStack` instead of letting
a repo push reconcile the fleet through gitops-sync. The signal is Komodo Core's
`EXECUTE REQUEST … method="DeployStack" … username="…"` log line
(`container="komodo-core-1"` on kdk-dkr-01): the gitops `deploy-changed` action
authenticates as `username="Action"`, so a line whose method is a deploy and
whose username is **not** `"Action"` is a hand deploy. Heuristic limits, stated
honestly: it keys on the username string, so a future non-human automation that
authenticates as a named user would also show here, and a hand deploy whose
operator somehow logged as `"Action"` would be missed. Expected while you deploy
by hand; otherwise make the stack's on-host files match the repo so the next
gitops tick does not revert your change.

## deploy-changed head lookup failing

`KomodoDeployChangedHeadLookupFailing` (`stacks/loki/rules/komodo.yml`,
`severity: warning`) fires when the gitops `deploy-changed` action could not read
HEAD from `api.github.com` on 4 ticks within an hour. A failed lookup skips that
tick's deploys (it no longer falls back to Komodo's `latest_hash`, which
redeployed the fleet on 2026-11-08), so while it fires **merges are not reaching
the hosts**. The signal is Core's `WRITE REQUEST … method="CreateVariable|UpdateVariableValue" … username="Action"`
line: each failed tick bumps the Komodo variable `DEPLOY_CHANGED_HEAD_FAILS`,
and the first good tick deletes it.

1. [githubstatus.com](https://www.githubstatus.com/history) → API Requests. The
   action calls the API anonymously; 2026-11-08 10:36-12:32Z was a GitHub
   incident for unauthenticated users only.
2. Komodo UI → Actions → `deploy-changed` → latest Update: the `head lookup
   failed: <reason>` line (`TypeError: fetch failed` = network/DNS/TLS from
   Core; `HTTP 5xx` = GitHub; `HTTP 403` = anonymous rate limit).
3. Once GitHub answers again the next tick deploys whatever changed; nothing to
   re-run by hand.

## Komodo alerts

Komodo raises its own alerts (a failed Procedure or Action, an unreachable
periphery, an unhealthy stack). Until 2026-12-29 it had **no alerter**, so
none of them reached anyone: `failure_alert` (on by default for every
Procedure and Action) went nowhere, and Komodo never stores
ProcedureFailed/ActionFailed alerts, so they were lost. Since then they
take the lab's one route:

```text
Komodo Core (kdk-dkr-01)
  alerter loki-komodo-alerts (komodo/resources.toml, Custom endpoint: the Alert as JSON)
  -> http://10.1.20.21:3500/loki/api/v1/raw   (loki.source.api in the loki stack's Alloy, kdk-log-01)
  -> Loki stream {job="komodo-alerts"}
  -> Loki ruler, group komodo-alerts in stacks/loki/rules/komodo.yml (severity, debounce, resolve)
  -> Alertmanager on kdk-mon-01 (source="loki" route) -> Pushover; critical also e-mail
```

The alerter's `alert_types` allowlist sends ProcedureFailed, ActionFailed,
BuildFailed, RepoBuildFailed, ServerUnreachable, ServerDockerUnavailable,
ServerVersionMismatch, StackUnhealthy, ContainerUnhealthy, Custom and Test.
It leaves out the high-volume types: StackStateChange (5,753 in two weeks, the
one-shots exiting by design), ResourceSyncPendingUpdates (1,365, every merge),
ScheduleRun, ServerCpu/Mem/Disk (the node_exporter rules own host pressure) and
the image-update types (Renovate owns versions).

| Alert | Severity | Fires when | Clears |
|---|---|---|---|
| `KomodoRunFailed` | warning | 15-min jobs (`gitops-sync` and its two actions, `wizarr-sync`, `deploy-failures`): 2 failures in 40m. Hourly jobs (`tdarr-*`, `storage-health`, `koreader-highlights`, `cloudflare-watch`): 2 in 2h10m. Any other name, including a new job: the first failure | window expiry after the last failure (40m / 2h10m / 90m) |
| `KomodoDeployFailed` | warning | a stack's newest DeployStack failed and no Procedure or sync run reported it (deploy-changed, a hand deploy, a git webhook, Auto Redeploy, or a RunSync deploy that the next sync did not retry); the first failure pages | about 2h after the failure (90m after the last of up to 3 reports); sooner after a good deploy (reports stop) |
| `KomodoServerUnreachable` | warning | Core has had no periphery connection to a server for 5m | Komodo reconnects |
| `KomodoServerDockerUnavailable` | warning | periphery answers but Docker lists no containers, 5m | Docker lists them again |
| `KomodoStackUnhealthy` | warning | a running service has failed its healthcheck for 15m+ | Komodo sees it healthy |
| `KomodoPeripheryVersionMismatch` | info (digest) | periphery and Core on different versions for 1h | versions match |
| `KomodoAlerterTest` | warning | someone pressed **Test Alerter** | 10-16m later |
| `KomodoAlertDeliveryFailing` | warning | Core's own log shows a failed alert send in 30m (alerts are being lost) | 30m after the last failed send |

**What "resolved" means.** ProcedureFailed, ActionFailed and the failed-deploy
reports are one-off events. Komodo sends them once and sends nothing when
the next run succeeds. Their rules count events in a window, so the RESOLVED
push means "no new failure in the window", **not** "the job works again". A
weekly job that failed stays broken until its next good run; check that run.
ServerUnreachable, ServerDockerUnavailable, StackUnhealthy and the version
mismatch are stateful: Komodo sends an open and a close, the rules keep the
last state per resource over 7 days (30 days for the version mismatch, the
Loki limit), and a real recovery clears them. Two ways this goes wrong:

- If the close message is lost (the receiver was down at that moment), the
  alert stays firing for up to 7 days (30 for the version mismatch). Check the resource in Komodo, and if it
  is fine there, silence the alert in Alertmanager.
- Komodo sends the open once and never re-sends it. A state that lasts longer
  than the window (a server unreachable or a stack unhealthy for over 7 days, a
  version mismatch for over 30) drops out of it and the alert falsely RESOLVES
  while the fault is still there. Treat a RESOLVED after exactly 7 (or 30) days
  as "aged out", and check Komodo.

**Trade-offs, stated plainly.**

- Komodo alerts depend on two lab hosts: kdk-log-01 (receiver, Loki, ruler)
  and kdk-mon-01 (Alertmanager). If Alertmanager is down, they are lost along
  with every other lab alert. Since 2026-12-29 the [dead-man's switch](#dead-mans-switch)
  on kdk-dkr-03 pages Pushover directly when Alertmanager is down for 10 min,
  so the outage itself is no longer silent; the Komodo alerts sent during it
  are still lost.
- If the receiver on kdk-log-01 is unreachable, Core does not retry a refused
  or timed-out connection; the alert is dropped and Core logs the failure.
  `KomodoAlertDeliveryFailing` reads that log line on the other path (Core's
  container log, via the kdk-dkr-01 Alloy to Loki :3100), so the loss itself pages.
  One exception: a `SendAlert` (the failed-deploy reports) records a failed
  delivery only in its own Update, not in Core's log. The `deploy-failures`
  action therefore waits for each SendAlert and fails if one was not delivered.
  That `ActionFailed` goes through the logged path and trips this alert.
- Two delivery gaps. Only the first is silent:
  - The receiver (Alloy `loki.source.api`) answers 204 when it has the line,
    before Loki has accepted it. If Loki then rejects or loses it (Loki down
    past Alloy's retries), Core counts the alert as delivered and nothing
    pages for that alert. Loki down for long trips the Loki and shipping
    alerts instead.
  - After Core is recreated it has a new container address, and kdk-dkr-01's
    DOCKER-USER line follows it on the next 5-min timer run. Alerts sent in
    that gap are refused and dropped. Core logs each refused send, so
    `KomodoAlertDeliveryFailing` fires if an alert was sent in that gap
    (after a Komodo upgrade, expect it at most once).
- The receiver has no auth. Anything that can reach kdk-log-01:3500 (Core,
  or any host-network process on kdk-dkr-01, which DOCKER-USER does not see)
  can post a fake Komodo alert. The receiver keeps only `job="komodo-alerts"`,
  so it cannot write into other streams. Loki's own push port `:3100` has no
  auth either, and every lab host that ships logs can reach it, so any of them
  can forge or flood the `{job="komodo-alerts"}` stream there. That is an
  existing lab-wide weakness, not added here; owner to accept or follow up.
- A failed deploy pages on its first failure (about a dozen a month on the
  2026-12 history, most of them real: grocery-weekly, media). Registry flaps
  inside gitops-sync count as gitops-sync failures and are debounced by the
  2-in-40m rule. The biggest source, the `dns` stage (dns-reconcile: 13 of the
  54 gitops-sync failures in 2026-12, all Docker Hub 502s on its per-run
  pull), no longer pulls since `auto_pull = false` (2026-12-29).
- Komodo's built-in Pushover endpoint was not used: it pages once per failed run
  with no grouping, silences or repeat control. The 2026-12-29 gitops-sync
  break alone would have sent 36 pushes. Jobs that `curl` Pushover directly
  (section B) are the older pattern. Do not copy it for Komodo.
- The cadence lists in `KomodoRunFailed` are names in the rule. A **new**
  15-min or hourly job pages on every isolated failure until its name is added
  to the matching list in `stacks/loki/rules/komodo.yml`.
- `KomodoStackUnhealthy` overlaps docker-event-watch (section A), which pages
  the first `unhealthy` event at once. The Komodo rule adds only the
  "still unhealthy after 15m" page and a RESOLVED.

## Komodo run failed

`KomodoRunFailed`: a Procedure, Action, Build or Repo build failed (labels
`type`, `name`, `cadence`).

1. Komodo UI → Procedures (or Actions) → `<name>` → the latest failed Update:
   the failed stage and its error.
2. `gitops-sync` failing means merges are not reaching the fleet. A
   `sync`-stage failure is usually a stack that RunSync deploys failing (the
   2026-12-29 hermes build error). A `dns`-stage failure is the dns-reconcile
   one-shot's deploy: its `pre_deploy` (`op inject`), the git pull, or a
   Docker Hub 5xx in the first run after a Renovate digest bump (it has
   `auto_pull = false`, so it only pulls a missing image). `reconcile.py`
   failing does not fail the deploy (`up -d` returns before it runs; it pages
   Pushover itself). This alert only fires after two ticks in a row.
3. A DeployStack stage failing inside a job's Procedure (grocery-weekly,
   immich-albums, …) is the job's own stack: its pre_deploy or image pull.

`KomodoRunFailed` only sees runs that happen and fail. A disabled procedure, a
schedule that never fires, or Komodo Core being down sends nothing, and a
one-shot's DeployStack succeeds once its container starts, so its exit code is
not Komodo's. Those cases page as
[Scheduled job missing](#scheduled-job-missing).

## Scheduled job missing

`ScheduledJobMissing` (labels `procedure`, `host`, `cadence`),
`StorageHealthMissing` (`host`) and `BackupVerifyMissing` (`backups.yml`):
a scheduled job left no trace of a run for longer than its window
(`stacks/loki/rules/jobs.yml` header: the windows and the 30-day backtest).

- The run trace is docker-event-watch's exit line for the job's container,
  `event name=… action=die code=N project=<stack>`, in
  `{host="<host>", container="docker-event-watch"}`. That does not depend on
  Komodo. backup-verify and storage-health also push their own status line
  (`{job="backup-verify"}` / `{job="storage-health", host=…}`,
  `status=ok|warn|fail` plus counts; backup-verify adds `pushover=ok|failed`), and cloudflare-watch-weekly pushes
  `{job="cloudflare-watch", container="cloudflare-watch-weekly"}`.
- Either signal keeps backup-verify and storage-health quiet.
  `BackupVerifyMissing` wants an **ok or warn** run, so it also fires when
  verify ran and failed (its own Pushover page has the reasons). It clears at
  the next good night. When that page itself could not be sent (Pushover down, no
  WAN), `BackupVerifyPageLost` (critical, so also e-mailed) says so within the
  hour: the reasons are then only in `sudo docker logs backup-verify-verify-1` on
  kdk-dkr-01 ([backups](../services/backups.md#observability)).

1. **Many jobs on one host at once.** Alertmanager groups by alertname + host
   but re-notifies when a new alert joins the group, so a blind event-watch on
   kdk-dkr-01 gives about 2-4 pages in the first hour (the hourly jobs cross
   their windows at different minutes), then more as slower jobs join:
   - Komodo Core is down, so nothing is scheduled. Check `komodo-core-1` on
     kdk-dkr-01.
   - Or that host's docker-event-watch, obs-socket-proxy or Alloy is blind:
     the runs happen, but no exit reaches Loki. Run
     `sudo docker logs --since 1h docker-event-watch` on the host. An empty
     log while jobs run means it is blind.
2. **One job:** Komodo UI → Procedures → `<procedure>`:
   - Is the procedure (or its stage) disabled?
   - Did it run at the expected time? A schedule that parses wrong fires
     erratically or never; `schedule_format` must be `Cron`.
   - Did its DeployStack fail? That pages `KomodoRunFailed` too.
3. `roborock-cert-apply` and `identity-ldaps-refresh` only restart a service.
   Their trace is that container's `action=start`, so a deploy restart also
   counts. After 18 days with neither, check the certificate the service
   serves before it expires. `insta360-flat` is also keyed on its start,
   because a night with a new trip can run for hours.

Not covered by these rules, and why:
- `prune-images`: PruneImages runs in periphery, so there is no container.
  The effect (disk) is `HostDiskSpaceLow` on `/`.
- `gitops-sync` and `publish-docs`: covered by `KomodoRunFailed`
  and the docs probe.
- The `deploy-failures` Action: it runs inside Komodo with no container, so
  only a failed run pages (`KomodoRunFailed`); a run that never happens does
  not.
- Jobs with their own rule: grocery-weekly (`GroceryWeeklySilent`),
  vault-lint, advisory-watch, trivy-scan and cloudflare-watch.

## Komodo deploy failed

`KomodoDeployFailed`: a stack's newest deploy failed, and no Procedure or
sync run reported it. Komodo 2.4 has no deploy-failed alert type, and
deploy-changed queues its deploys without waiting for them. The
`deploy-failures` action (`komodo/resources.toml`, every 15 min at
:08/:23/:38/:53) therefore reads the finished DeployStack Updates, failed and
successful, that started in the last 45 min, and keeps the newest per stack. A
failure that a later deploy fixed is not reported. A deploy that runs longer
than about 30 min before it fails can be missed. It skips deploys run by a
Procedure, which fail it and page as `KomodoRunFailed`, and sends one Komodo
`Custom` alert per stack (`DeployStack failed: <stack>`). Every other failed
deploy is reported: deploy-changed's, a hand deploy, a git webhook, Auto
Redeploy. None of them raise a Komodo alert of their own, and a stack left on
a failed deploy matters whoever started it.

A deploy run by RunSync fails RunSync (Core 2.4.0 and later; 2.3.x left
RunSync green). A stack that RunSync retries and that fails on every tick
therefore pages once, as `KomodoRunFailed`. But RunSync only retries a
Running stack whose config or files differ. A failed deploy after a repo FILE
change keeps the old deployed contents, so the next sync sees "File contents
have changed" and retries it every tick (`KomodoRunFailed`). A failed deploy
after a `resources.toml` CONFIG diff is not retried: the same sync applied the
config, so the next sync sees no diff. Neither is one cut off before its
contents were recorded. gitops-sync then fails just once (below the 2-in-40m
threshold) and the next sync is green. So once a RunSync that started after
the failed deploy has finished, green or red (red can be another stack), and
no later deploy of that stack exists, the action reports it: about 23 min
after the failure, from the second slot. A failure that the next tick's retry
fixes is never reported (the dns-reconcile midnight `Compose Pull` "lease does
not exist" errors, 14 in 2026-12). Known extra pages: a next RunSync that fails
before its deploy stage (git fetch error, "Found file errors", the busy-sync
guard) still counts as a later finished sync, and a deploy killed by a Komodo
upgrade ("Komodo shutdown") is reported too.

1. Komodo UI → Stacks → `<stack>` → Updates → the failed Deploy: the stage
   (`Pre Deploy`, `Compose Pull`, `Compose Up`) and its error.
2. Fix the cause in the repo; the next merge redeploys it. Or Deploy it by
   hand once the cause is fixed.

## Komodo server unreachable

`KomodoServerUnreachable` / `KomodoServerDockerUnavailable` (label `server`).

1. `ssh kdkadmin@<host> 'systemctl is-active periphery docker'`. Both should be `active`.
2. If the host itself is down, `InstanceDown` (critical) is the real page; this
   one follows from it. A fleet-wide loss is inhibited by `MonitoringBlackout`.
3. Periphery up but still unreachable: the firewall path from kdk-dkr-01 to
   `<host>:8120` (kdk-dkr-01 DOCKER-USER `allow_dst <ip> tcp 8120`, the host's
   own nft) and the periphery log (`journalctl -u periphery -n 50`).

## Komodo stack unhealthy

`KomodoStackUnhealthy` (labels `type`, `stack`): a running service has
failed its compose `healthcheck` for 15m+. The stack page in Komodo names the
service. On the host,
`sudo docker inspect <container>` → `State.Health.Log` shows the probe output.
Fix the service, or the healthcheck if the probe is wrong. Clears when Komodo
sees it healthy.

## Komodo alert delivery

`KomodoAlertDeliveryFailing`: Core logged `Failed to send alert …` in the last
30m. Komodo alerts are being **dropped** (no retry on a refused connection).
Lines ending `| Retrying in …` (a 429/5xx retry) do not count. Firing once
just after Core was recreated (a Komodo upgrade) is most likely the 5-min
DOCKER-USER lag (an alert sent before the rule followed Core's new address);
the alert itself is lost, and the page clears after 30m. The rule is `kdk_inferred` until it has fired on a real
failure.

**On kdk-dkr-01 as kdkadmin** (`ssh kdkadmin@10.1.20.20`)

```sh
sudo docker logs --since 1h komodo-core-1 2>&1 | grep -m3 'Failed to send alert'   # the reason (refused / timed out / HTTP status)
sudo iptables -S DOCKER-USER | grep -c 'dport 3500'                                   # 2: one RETURN per Core container address
```

**On kdk-log-01 as kdkadmin** (`ssh kdkadmin@10.1.20.21`)

```sh
sudo docker ps --filter name=loki-syslog --format '{{.Status}}'      # Up ... (healthy)
sudo ss -lnt | grep ':3500 '                                          # 10.1.20.21:3500 listening
sudo nft list chain inet kdk-input allow_new | grep 3500              # tcp dport 3500 ip saddr @komodo_core_v4 accept
```

## Komodo alert self-test

Prove the whole path after a change to any part of it (the alerter, the
receiver, the rules, Alertmanager, either firewall line). Two harmless tests:

**1. Transport, about 2 minutes.** Komodo UI → Alerters → `loki-komodo-alerts`
→ **Test Alerter**. Within about 2 minutes Pushover shows `[FIRING]
KomodoAlerterTest`. 10-16 minutes later it shows `[RESOLVED]` (10m window plus
Alertmanager's 5m group interval).

**2. A failed Procedure, about 2 minutes, clears in 10-16.** Komodo UI →
Procedures → `alert-selftest` → **Run**. Its only stage runs the
`alert-selftest` action, which only throws an error. It touches no stack,
host or file. The Procedure shows Failed, and within about 2 minutes Pushover
shows `[FIRING] KomodoRunFailed` "Komodo alert-selftest failed (expected:
self-test)". 10-16 minutes later it shows `[RESOLVED]` (its rule has a 10m
window; real jobs use 40m / 2h10m / 90m). All `KomodoRunFailed` alerts share
one Alertmanager group (no `host` label): if another one is already firing,
the self-test arrives with that group's next notification, up to 5 minutes
later (group interval), in the same push.

**3. A real recovery, about 15 minutes.** This test shows a stateful alert
clearing because the fault ended, not because a window ran out. Pick a quiet
moment, with no merge in flight and not near a :00/:15/:30/:45 gitops tick.
Stopping periphery stops only Komodo's agent: the containers on the host keep
running, and only deploys to that host fail while it is down.

**On kdk-dkr-03 as kdkadmin** (`ssh kdkadmin@10.1.30.22`)

```sh
sudo systemctl stop periphery
# wait ~8 min: Komodo opens ServerUnreachable, the rule holds it 5m, then
# Pushover shows [FIRING] KomodoServerUnreachable "Komodo cannot reach periphery on kdk-dkr-03"
sudo systemctl start periphery
systemctl is-active periphery   # active
# within ~1-6 min Pushover shows [RESOLVED] KomodoServerUnreachable
```

Check each hop if a push does not arrive:

**Laptop** (Loki answers only lab hosts, so the queries run on kdk-mon-01; `jq` runs locally)

```sh
# 1. the line reached Loki (expect a Test or ProcedureFailed count)
ssh kdkadmin@10.1.20.30 "curl -sG http://10.1.20.21:3100/loki/api/v1/query_range \
  --data-urlencode 'query={job=\"komodo-alerts\"}' --data-urlencode start=\$(date -u -d '-15 min' +%s)000000000" \
  | grep -o '\\"type\\":\\"[A-Za-z]*\\"' | sort | uniq -c
# 2. the ruler holds the alert (state firing, health ok)
ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/prometheus/api/v1/rules' \
  | jq -r '.data.groups[] | select(.name=="komodo-alerts") | .rules[] | "\(.name) \(.labels.cadence // "") \(.state) \(.health)"'
# 3. Alertmanager has it
ssh kdkadmin@10.1.20.30 "sudo docker exec alertmanager-ext amtool --alertmanager.url=http://127.0.0.1:9093 alert query alertname=~'Komodo.*'"
```

No line in step 1: the alerter or the path to the receiver. See
[Komodo alert delivery](#komodo-alert-delivery). The line is there but the
alert is not: the rule (step 2 shows `health` and `lastError`).

## Test it

Fire a one-off Pushover from the host to confirm creds and reachability before
relying on the logic:

```sh
ssh kdkadmin@<host> "set -a; . /etc/kdk/pushover.env; \
  curl -s -o /dev/null -w '%{http_code}\n' https://api.pushover.net/1/messages.json \
  --form-string token=\$PUSHOVER_TOKEN --form-string user=\$PUSHOVER_USER \
  --form-string title='kdk test' --form-string message='ignore' --form-string priority=-1"
```

A `200` means delivered. Use priority `-1` for tests so it doesn't buzz.

To test the Alertmanager routing end-to-end (both channels), post a fake alert
and watch for a Pushover **and**, when `severity=critical`, an email:

```sh
# critical -> Pushover + email ; expires on its own
ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool \
  --alertmanager.url=http://127.0.0.1:9093 alert add RouteTest \
  source=external-monitor severity=critical \
  --annotation=summary="route test" --end=$(date -u -d +5min +%FT%TZ)'
```

`amtool check-config /etc/alertmanager/alertmanager.yml` (inside the container)
validates a config change before it is deployed.
