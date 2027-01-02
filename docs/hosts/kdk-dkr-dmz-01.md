---
title: kdk-dkr-dmz-01
host: kdk-dkr-dmz-01
fqdn: none
ip: 192.168.191.20
role: docker-host
tier: dmz
status: live
provisioner: truenas-vm
hypervisor: kdk-nas-01
vmid: 23
console: TrueNAS UI → Virtualization → kdkdkrdmz01 → Console
standards: drifted
secrets: []
updated: 2027-01-01
tags: [homelab/host, role/docker-host, status/live, tier/dmz]
---

# kdk-dkr-dmz-01 — DMZ compose host

The DMZ Docker host: DMZ Traefik + cloudflared, Authelia/LLDAP identity, Seerr, Jellyfin (Arc A380 QSV), and a segmented Immich.

**Related:** [[kdk-nas-01]] · [[dmz-proxy]] · [[identity]] · [[jellyfin]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Runs the DMZ/public stacks and lab identity |
| WAN port forwards | udp+tcp `7777`, tcp `8888` → `satisfactory` game server ([[satisfactory]]); every other public service rides the Cloudflare tunnel |
| Status | 🟢 Live — periphery active, `/dev/dri` present (2026-09-12) |
| Host | VM 23 on kdk-nas-01 (TrueNAS `vm.*` API) |
| Address | `192.168.191.20/24` (VLAN 191, br191) · storage `172.16.30.51` |
| OS | Debian 13, kernel `6.12.107+deb13-amd64` (full kernel — required for i915) |
| Hardware | 8 vCPU / 31 GiB (32768 MiB VM since 2026-12-12) / 59 GB vmpool zvol · Intel Arc A380 passthrough · RTC `UTC` (effective from the VM's next start from TrueNAS) |
| Managed by | cloud-init (NoCloud seed ISO) at build; Komodo periphery thereafter |
| Blast radius | All public services + all lab authentication |

## Access

| Path | How | Use when |
|---|---|---|
| Console | TrueNAS UI → VM `kdkdkrdmz01` → Console | SSH down |
| SSH | `ssh kdkadmin@192.168.191.20` | normal operation |

Admin: `kdkadmin`, key-only, `NOPASSWD:ALL`.

## Verify

```bash
ssh kdkadmin@192.168.191.20 'systemctl is-active periphery'   # active
ssh kdkadmin@192.168.191.20 'ls /dev/dri'                     # card0 card1 renderD128
curl -s -o /dev/null -w '%{http_code}\n' https://sso.kmkdp.com/   # 200
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| No `/dev/dri` | booted the cloud kernel | boot full `linux-image-amd64` |
| Deploys fail rendering `.env` | can't reach Connect | needs firewall `192.168.191.20 → 10.1.20.20:8080` |
| Seerr can't reach arr | 443 to internal closed | needs `192.168.191.20 → 10.1.20.20:443` (open as of 2026-09-12) |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[kdk-nas-01]] | the VM + its NFS |
| Needs | [[op-connect]] (`:8080`) | secret rendering for deploys |
| Needed by | LAN + public | all `*.kmkdp.com` public services + SSO |

## Observability

Public hostnames probed by `blackbox-http-app` on [[kdk-mon-01]]; alerts → Pushover. `node_exporter` — Unverified.

## Standards compliance

| Standard | Required | This host | Note |
|---|---|---|---|
| Hostname | `{site}-{role}-{nn}` | ✅ `kdk-dkr-dmz-01` | |
| Admin account | `kdkadmin`, key-only, NOPASSWD | ✅ | |
| SSH hardening | `98-kdk-admin.conf` (no root login, no X11/TCP/agent forwarding, `AllowUsers kdkadmin`, `MaxAuthTries 3`) + kdkadmin key `from=` admin sources | ⏳ pending apply (2026-10-28) | Debian VM defaults today (X11/TCP forwarding on). `hosts/README.md` |
| Kernel sysctl | `90-kdk-hardening.conf` (ptrace_scope 1, kptr/dmesg restrict, no redirects, martians, sysrq 0) | ⏳ pending apply (2026-10-28) | |
| Kernel panic | `92-kdk-panic.conf` (`panic_on_oops=1`, `panic=10`; softlockup/hung-task panic stay off) | ⏳ pending install (PR 2026-11-08) | [host-kernel-crash](../runbooks/host-kernel-crash.md#panic-baseline) |
| Patching | unattended-upgrades: Debian + Docker CE origins | ⏳ pending apply (2026-10-28) | no automatic reboot (public edge); kernel reboot pending since 2026-09 |
| Docker daemon | `daemon.json`: log rotation 10m×3, `live-restore`, `no-new-privileges`, `userland-proxy: false`, `icc: false` | ⏳ pending apply (2026-10-28) | [[docker-daemon]] |
| Host firewall | storage-net fence (`inet kdk-storage`) + DOCKER-USER unit | ⏳ pending apply (2026-10-28) | `MODE=enforce`; also blocks containers -> host SSH/Periphery (`host_guard`). [[host-firewall]] |
| Timezone | America/Chicago | ✅ | CDT |
| NTP | `ntp.kmkdp.com` primary | ⚠️ synced via public pools (timesyncd) | |
| Syslog | `syslog.kmkdp.com:514` | ✅ forwarding to [[kdk-log-01]] since 2026-10-28 (rsyslog installed by hand; cloud-init now includes the package, PR #84) | copy `hosts/_common/rsyslog.d/90-kdk-loki.conf` to `/etc/rsyslog.d/`, restart rsyslog (needs UniFi `192.168.191.20 → 10.1.20.21:514`) |

> VS Code Remote-SSH on any lab host: see `hosts/README.md` (the sshd baseline sets `AllowTcpForwarding local`).


## Architecture

VLAN 191 (DMZ). Traefik `80/443`, periphery `8120`. Outbound: cloudflared to Cloudflare; DMZ→internal to `10.1.20.20:8080` (Connect) and `:443` (arr APIs via Seerr). Storage NIC `172.16.30.51` for NFS.

### Storage map

| Mount | Source | FS | Consumed by | Backup |
|---|---|---|---|---|
| `/mnt/media` (RO) | `172.16.30.2:/mnt/tankz3/media` | NFS | Jellyfin, Silo | tankz3 snapshots |
| `/mnt/appdata` | `…/appdata` | NFS | Seerr, Wizarr, Libreseerr, Immich library, Jellyfin metadata (`jellyfin/metadata`), ABS podcasts (`audiobookshelf/podcasts`), Satisfactory game files (`satisfactory-gamefiles`, ~2 GB), Silo artwork + own nightly backups (`silo/`) and transcode/download scratch (`silo-scratch`, its own dataset + NFS share, no snapshots; [[silo]]) | tankz3/appdata snapshots (hourly kept 2 days, daily kept 2 weeks, same pool). The nightly `backup-dmz` also copies the small app state to the NAS mirror and offsite: Seerr, Wizarr, Libreseerr, Satisfactory `FactoryGame/Mods/` and the newest Silo nightly backup set ([[backups]]). Immich originals: the photos stage. Jellyfin metadata, ABS podcasts, Silo artwork, game files: snapshots only (regenerable) |
| `/mnt/backup` | `…/backup` | NFS | backup-dmz | snapshots |
| `/mnt/insta360-flat` (RO) | `…/insta360-flat` | NFS (systemd unit `mnt-insta360\x2dflat.mount`, in `hosts/kdk-dkr-dmz-01/systemd/`, not fstab) | Immich external library (`immich-server` + `immich-albums`, both `:ro`; [[immich]]) | the NAS dataset is the only copy; Immich indexes it in place |
| `/opt/kdk-lab` | vmpool zvol | zfs | identity, immich, jellyfin config + DB, audiobookshelf config + metadata, Silo bundled PostgreSQL/Redis (`silo/config`) | nightly rsync + pg dumps → NAS → offsite; the VM disk `vmpool/vm-kdk-dkr-dmz-01-os` has daily ZFS snapshots kept 2 weeks on the same NAS pool. No replication and no PBS (the VM runs on the NAS, not on kdk-hyp-01) |

**Root disk.** `/dev/vda1` is only 59 GB and holds the OS, Docker images and `/opt/kdk-lab`. It hit 75 % (alert) on 2026-10-28; the fixes were moving the two growing write paths to `/mnt/appdata` (Jellyfin metadata 8.3 GB, ABS podcasts 7.5 GB) and the weekly `prune-images` Procedure (old image tags; see [Komodo GitOps](../komodo-gitops.md)). Keep only small state and SQLite DBs here; anything that grows with the library goes on the appdata NFS. Check: `ssh kdkadmin@192.168.191.20 'df -h /; sudo du -xsh /opt/kdk-lab/* | sort -h | tail'`.

## Configuration

| Path | What it is |
|---|---|
| `/opt/kdk-lab/<stack>` | per-stack state (incl. Authelia storage key, paired with its DB) |
| `/etc/komodo/op.env` | Connect host + token |

## Secret Rotation

Host holds no credential of its own; stack secrets are in [[identity]], [[immich]], [[dmz-proxy]].

## Out-of-band changes

Arc A380 (`0000:84:00.0` + audio) passed through via `midclt vm.device.create`. Full kernel installed by cloud-init. None outside that.

## Planned reboot or resize

This worked on 2026-12-12 (see [History](#history)). A memory or RTC change only takes effect
when TrueNAS starts the VM again: an in-guest `reboot` does not apply it (it only resets the
running QEMU process); a stop then start from TrueNAS (guest shutdown + `vm.start`, or
`vm.stop`/`vm.start`) does, because TrueNAS builds the domain from its settings at `vm.start`.

1. Silence the alerts for the window. dmz-01 carries 13 probe targets, so a ~9-minute stop
   fires `EndpointDown` and `CadvisorDown` as well as `HostRebooted`/`InstanceDown`, and
   `MonitoringBlackout` (critical) once 10 or more targets are down:
   ```sh
   ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool --alertmanager.url=http://127.0.0.1:9093 silence add "alertname=~HostRebooted|InstanceDown|CadvisorDown|EndpointDown|MonitoringBlackout" --duration=1h --comment="dmz-01 planned stop/start"'
   ```
   It prints the silence id. This mutes those five alerts **lab-wide** for the hour, not just
   for dmz-01. To end it early (and at step 6):
   ```sh
   ssh kdkadmin@10.1.20.30 'sudo docker exec alertmanager-ext amtool --alertmanager.url=http://127.0.0.1:9093 silence expire <id>'
   ```
   `docker-event-watch` pages Pushover directly, not through Alertmanager, so container-stop
   pages may still arrive. Background: [Security alerts](../runbooks/security-alerts.md),
   [Pushover alerts](../runbooks/pushover-alerts.md).
2. Save the running container list **outside `/tmp`**. `/tmp` is a tmpfs and is gone after
   the boot. Keep it in `~kdkadmin`:
   `ssh kdkadmin@192.168.191.20 'sudo docker ps --format "{{.Names}}" | sort > ~/containers-before.txt; wc -l < ~/containers-before.txt'`
3. Shut the guest down: `ssh kdkadmin@192.168.191.20 'sudo shutdown -h now'`, then wait
   until `ssh kdkadmin@10.1.3.5 'sudo midclt call vm.status 23'` reports `STOPPED`.
4. Change the VM, e.g. `ssh kdkadmin@10.1.3.5 "sudo midclt call vm.update 23 '{\"memory\": 32768}'"`.
5. Start it: `ssh kdkadmin@10.1.3.5 'sudo midclt call vm.start 23'`.
6. Verify: the [Verify](#verify) block above, plus
   `ssh kdkadmin@192.168.191.20 'free -g; findmnt -t nfs,nfs4; sudo docker ps --format "{{.Names}}" | sort | diff ~/containers-before.txt - && echo same-containers'`
   and `ssh kdkadmin@192.168.191.20 'sudo docker exec jellyfin ls /dev/dri'`. One-shot
   containers (`trivy-scan*`, `immich-albums`, `backup-dmz-*`, `wizarr-sync`) can show up in
   the diff depending on whether they were running; that is fine. Then expire the silence.

## History

- **2026-12-12: memory 24576 → 32768 MiB.** The guest now shows `MemTotal` 32865792 kB
  (~31.3 GiB); vCPU unchanged at 8. Per-container `mem_limit`s are unchanged: the
  long-running caps add up to ~41 GiB, so the host is still overcommitted, with ~8 GiB
  more headroom than before. The NAS had ~157 GB `vm.get_available_memory` before the
  change; with the A380 passed through, all guest memory is pinned when the VM starts.
  Done by the owner, validated 16:26–16:35 CST: all 28 containers back, `/dev/dri` in
  Jellyfin, NFS mounts up, public endpoints 200, no alerts.
- **2026-12-12: RTC `LOCAL` → `UTC`** on all four NAS VMs (see [[kdk-nas-01]] § VM
  clock). The guest expects a UTC hardware clock, so every boot started off by the UTC
  offset until timesyncd corrected it (the boot log showed `rtc_cmos: setting system
  clock to … 16:30:39 UTC` while real UTC was 22:30). Effective from the VM's next start
  from TrueNAS. Procedure for both changes: [Planned reboot or resize](#planned-reboot-or-resize).

## Provisioning

Built by `scripts/create-vm-kdk-dkr-dmz-01.sh` + `cloud-init/kdk-dkr-dmz-01-user-data.yaml` (NoCloud seed ISO, MAC-matched netplan). Rebuild: replay the script; state restores from `tankz3/backup/dkr/kdk-dkr-dmz-01` + pg dumps; Authelia storage key and its DB restore together.
