---
title: kdk-mon-01
host: kdk-mon-01
fqdn: none
ip: 10.1.20.30
role: monitor
tier: internal
status: live
provisioner: baremetal
hypervisor: none
vmid: none
console: physical (Raspberry Pi 5); keyboard + HDMI
standards: drifted
secrets: [pushover-kdk-lab, proton-bridge-smtp-incluster]
updated: 2027-01-01
tags: [homelab/host, role/monitor, status/live, tier/internal]
---

# kdk-mon-01 — out-of-cluster monitor

A Raspberry Pi 5 running the standalone monitoring stack so alerting survives a full outage of everything else: Prometheus, Grafana, Alertmanager (→ Pushover), blackbox + iDRAC exporters, and the iDRAC fan controllers.

**Related:** [[kdk-hyp-01]] · [[kdk-nas-01]] · [[komodo]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Independent metrics, uptime probes, alerting, and BMC fan control |
| Status | 🟢 Live — periphery active; stack up (2026-09-12) |
| Host | Raspberry Pi 5 (bare metal) |
| Address | `10.1.20.30` (VLAN 20) |
| OS | Debian 13, kernel `6.18.34+rpt-rpi-2712 aarch64` |
| Hardware | 4 cores / 7.9 GiB / 470 GB |
| Managed by | git-linked Komodo stack `monitoring-ext` (`stacks/monitoring`, project `monitoring`). The pre-Komodo `/opt/kdk-lab/monitoring/docker-compose.yml` and its boot unit `compose-monitoring.service` resurrected the old stack after the 2026-10-30 04:31 reboot; the unit is disabled and the file retired (`.retired-docker-compose.yml-20261030`). The config subdirs there are still bind-mounted by the git stack |
| Blast radius | No metrics, no uptime alerting, and BMC fans revert to firmware control |

## Access

| Path | How | Use when |
|---|---|---|
| Console | physical keyboard + HDMI on the Pi | SSH down |
| SSH | `ssh kdkadmin@10.1.20.30` | normal operation |

Admin: `kdkadmin`, key-only, `NOPASSWD:ALL`.

## Verify

```bash
ssh kdkadmin@10.1.20.30 'systemctl is-active periphery'                       # active
ssh kdkadmin@10.1.20.30 'sudo docker ps --format "{{.Names}} {{.Status}}"'    # prometheus/grafana/alertmanager Up
ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool check-config /etc/alertmanager/alertmanager.yml'  # SUCCESS
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| No alerts on the phone | Alertmanager → Pushover misconfig | validate creds: Pushover `users/validate.json` returns `status:1` |
| Alert config won't load | bad `alertmanager.yml` | `amtool check-config` before recreating the container |
| BMC fans loud (on auto) | a `fanctl-*` controller stopped | `docker restart fanctl-hyp` / `fanctl-nas`; each fails safe to BMC auto |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | Pushover (SaaS) | alert delivery |
| Needs | kdk-hyp-01 / kdk-nas-01 IPMI | fan control + iDRAC metrics |
| Needed by | operator | this is the alerting path for the whole lab |

## Observability

This host **is** the observability. Prometheus jobs: `idrac`, `node-external`, `blackbox-icmp/-dns/-http-app`, `prometheus-self`. Alert rules: `thermal.yml` (idrac-exporter: CPU/inlet temps, fan health, fans-pinned), `service.yml` (host/container/endpoint/cert, DNS/ICMP/DEE probes), `smart-home.yml`, `network.yml` (unpoller: stale exporter cache, UniFi gateway memory, devices off the controller). Alertmanager delivers to Pushover.

**Watched from outside:** the always-firing `Watchdog` (`alerting-pipeline.yml`) is read back from Alertmanager every minute by `deadman` on [[kdk-dkr-03]], which pages Pushover directly if it is missing for 10 min (this host down, its uplink down, Prometheus or Alertmanager dead or hung). See [Dead-man's switch](../runbooks/pushover-alerts.md#dead-mans-switch).

## Standards compliance

| Standard | Required | This host | Note |
|---|---|---|---|
| Hostname | `{site}-{role}-{nn}` | ✅ `kdk-mon-01` | |
| Admin account | `kdkadmin`, key-only, NOPASSWD | ✅ | |
| SSH hardening | `98-kdk-admin.conf` + kdkadmin key `from=` admin sources | ⚠️ drop-in present; ⏳ pending apply (2026-10-28) for the repo copy (adds `LoginGraceTime 20`) and the key `from=` | `hosts/README.md` |
| Kernel sysctl | `90-kdk-hardening.conf` (ptrace_scope 1, kptr/dmesg restrict, no redirects, martians, sysrq 0) | ⏳ pending apply (2026-10-28) | |
| Patching | unattended-upgrades: Debian + Raspberry Pi Foundation + Docker CE, reboot 04:30 | ⏳ pending apply (2026-10-28) | Pi Foundation origin missing today: kernel/libc/OpenSSL never auto-apply |
| Docker daemon | `daemon.json`: log rotation 10m×3, `live-restore`, `no-new-privileges`, `userland-proxy: false`, `icc: false` | ⏳ pending apply (2026-10-28) | [[docker-daemon]] |
| Host firewall | storage-net fence + DOCKER-USER unit (VMs with a storage NIC) | n/a | no storage NIC; `DOCKER-USER` empty |
| mDNS | avahi off (not used on mon-01) | ⏳ pending apply (2026-10-28) | `hosts/README.md` |
| Timezone | America/Chicago | ✅ | CDT |
| NTP | `ntp.kmkdp.com` primary | ⚠️ synced via public pools (timesyncd) | |
| Syslog | `syslog.kmkdp.com:514` | ✅ forwards (rsyslog TCP) to the receiver on [[kdk-log-01]] | restart rsyslog once after the DNS flip so the open TCP session re-resolves |

## Architecture

Containers: `prometheus-ext v3.16.0`, `grafana-ext 13.3.2`, `alertmanager-ext v0.35.1`, `blackbox-exporter v0.29.1`, `idrac-exporter 2.6.3`, and two `tigerblue77` fan controllers (`fanctl-hyp` → R720 BMC, `fanctl-nas` → R730xd BMC), plus the `observability-agent` (cAdvisor + Alloy). Alertmanager gossip `9094`, API `9093` (published on `10.1.20.30` for the Loki ruler on kdk-log-01; UI via `https://alertmanager.kmkdp.com` behind Authelia); Grafana on `10.1.20.30:3000` with "Sign in with Authelia" (local admin kept as break-glass); scrapers reach targets across the lab; the fan controllers steer the BMCs over IPMI as `idracrw`. Both **active**: R720 ~3000 RPM (20%), R730xd ~4800 RPM (20%). An 8h drive-temp watchdog on kdk-nas-01 (`/root/kdk-temp-watch.sh`) pages Pushover if the hottest HDD exceeds 44/48°C.

### Storage map

`N/A — OS disk only; Prometheus/Grafana data on local volumes, no external storage.` Backup: `backup-collect` pulls the Grafana volume (`grafana.db`, without `plugins/` and `unified-search/`) and the Alertmanager volume (silences, notification log) nightly into the NAS mirror (`kdk-mon-01/_docker-volumes/`); the Prometheus TSDB (7.8 GB, 30-day retention) is not backed up on purpose ([[backups]]).

## Configuration

| Path | What it is |
|---|---|
| `/opt/kdk-lab/monitoring/docker-compose.yml` | the stack (adopted, files on host) |
| `/opt/kdk-lab/monitoring/alertmanager/alertmanager.yml` | routes to the `pushover` receiver |
| `.../alertmanager/pushover-user-key`, `pushover-app-token` | 0600, owned by `nobody:65534` (the container UID) |

## Secret Rotation

| Secret (1P item) | Lands as | Class | Rotate live? |
|---|---|---|---|
| `pushover-kdk-lab` (`user_key`, `api_token`) | the two 0600 token files | 🟡 external party | rewrite both files (owned `65534`), recreate `alertmanager-ext` |
| `proton-bridge-smtp-incluster` | `proton-bridge-smtp-password` file | 🟡 external party | email path currently unused |
| `kdk-lab-idrac-fanctl-admin` (kdk-ops, `idracrw`) | fan-controller `.env` (IPMI ADMINISTRATOR) | 🟡 admin creds | rotate on both BMCs + 1P, redeploy the fan controllers |

## Out-of-band changes

Alertmanager routes to Pushover (ntfy webhook + in-cluster SMTP relay retired). Prometheus scrape/rules refreshed 2026-09-12: cAdvisor + the VMs' node_exporter added, all migrated `*.kmkdp.com` probed (`blackbox-service`), dead k3s/ntfy targets removed. The custom `idrac-fan-control` image was replaced by two `tigerblue77` controllers; both **enabled** — R720 ~3000 RPM (20%/72°C), R730xd ~4800 RPM (20%/65°C). NVMe cool on a dedicated riser fan; SAS HDDs steady ~39°C. An 8h temp watchdog on the NAS validates and pages Pushover on 44/48°C. The stack is adopted (files-on-host) and mirrored in `stacks/monitoring/`; full git-link deferred (see its README).

## Provisioning

Bare-metal Raspberry Pi 5, imaged manually; the monitoring stack predates the migration and was adopted in place. Rebuild: reflash, reinstall Docker + periphery, restore `/opt/kdk-lab/monitoring`.
