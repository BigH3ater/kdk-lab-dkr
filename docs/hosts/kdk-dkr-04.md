---
title: kdk-dkr-04
host: kdk-dkr-04
fqdn: kdk-dkr-04.kmkdp.com
ip: 10.1.20.22
role: docker-host
tier: internal
status: live
provisioner: truenas-vm
hypervisor: kdk-nas-01
vmid: kdkdkr04
console: TrueNAS UI → Virtualization → kdkdkr04 → Console
standards: baseline-at-build
secrets: []
updated: 2027-01-01
tags: [homelab/host, role/docker-host, status/live, tier/internal]
---

# kdk-dkr-04 — second internal compose host

A second internal Docker host, added 2026-10-30 to split heavy render/encode
work off the over-committed kdk-dkr-01 (load 14 on 2026-10-30: a Tdarr ffmpeg at
~790 % CPU, two WeasyPrint renders OOM-killed). It is a TrueNAS VM on kdk-nas-01,
which was running only ~13 vCPU of VMs at load ~3. Phase A stood the host up,
hardened and enrolled in Komodo, with only the agent stacks; the workloads in
the Runs row below moved in after that.

**Related:** [[kdk-nas-01]] · [[kdk-dkr-01]] · [[komodo-gitops]] · [[network]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Internal compose host for heavy CPU/memory work moved off kdk-dkr-01 |
| Status | 🟢 Live — periphery enrolled in Komodo; agents up, nightly and weekly one-shots exit 0 (checked 2026-12-06) |
| Host | VM `kdkdkr04` on kdk-nas-01 (TrueNAS `vm.*` API) |
| Address | `10.1.20.22/27` (VLAN 20, br20) · storage `172.16.30.52` (br0) |
| OS | Debian 13 (trixie) genericcloud, stock cloud kernel |
| Hardware | 12 vCPU / 32 GiB / 120 GB vmpool zvol · no PCI passthrough |
| Docker pool | `10.214.0.0/16` size 24 ([[docker-ipam]]) |
| Managed by | cloud-init (NoCloud seed ISO) at build; Komodo periphery thereafter |
| Runs | agents (node-exporter, observability-agent) + the `offsite` and `photos` stages of `nightly-backups` (`backup-offsite`, `backup-photos`), the hourly `storage-health-dkr04` (migration B1, 2026-10-30), the nightly `insta360-flat` one-shot ([[insta360-flat]], 2026-11), and the weekly `trivy-scan-dkr04` one-shot ([[trivy-scan]], 2026-12) |
| Blast radius | Its own agents, the nightly offsite and photo backups, insta360-flat and its trivy scan (best-effort; `backup-verify` on dkr-01 still pages) |

## Access

| Path | How | Use when |
|---|---|---|
| Console | TrueNAS UI → VM `kdkdkr04` → Console | SSH down |
| SSH | `ssh kdkadmin@10.1.20.22` | normal operation |

Admin: `kdkadmin`, key-only, `NOPASSWD:ALL`, **not** in the `docker` group.

## Verify

```bash
ssh kdkadmin@10.1.20.22 'cat /etc/os-release | head -1; sudo docker info --format "{{.SecurityOptions}} {{json .DefaultAddressPools}}"'
ssh kdkadmin@10.1.20.22 'systemctl is-active kdk-storage-fence kdk-docker-user; sudo nft list table inet kdk-storage >/dev/null && echo fence-ok'
ssh kdkadmin@10.1.20.22 'sudo ss -lntp | grep -E ":22 |:8120 "'   # sshd + periphery on 10.1.20.22
```

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[kdk-nas-01]] | the VM itself (zvol + compute); `/mnt/media` + `/mnt/backup` NFS (backup-offsite reads/writes `/mnt/backup`) |
| Needs | [[kdk-dkr-01]] | Komodo Core (periphery inbound), backup-collect pull, source of the offsite `rclone.conf` |
| Needs | [[kdk-log-01]] | log shipping (Alloy → Loki, rsyslog) |
| Needed by | `nightly-backups` | runs the `offsite` stage (migration B1); `backup-verify` on dkr-01 reads its `.offsite-status` from shared `/mnt/backup` |

## Observability

- `node_exporter` on `10.1.20.22:9100` (node-exporter-dkr04 stack), scraped by
  Prometheus on [[kdk-mon-01]] (`node-external` job).
- cAdvisor on `10.1.20.22:9280` (observability-agent-dkr04), scraped as
  `host="kdk-dkr-04"`.
- Alloy ships container logs to Loki on `10.1.20.21:3100`; rsyslog forwards host
  syslog to `10.1.20.21:514`. `LokiShippingStalled{host="kdk-dkr-04"}` alerts on
  30 min without a Docker container log line (`{job="docker"}`; syslog does
  not count) (`stacks/loki/rules/shipping.yml`).
- `blackbox-icmp` pings `10.1.20.22`.

## Standards compliance

| Standard | Required | This host | Note |
|---|---|---|---|
| Hostname | `{site}-{role}-{nn}` | ✅ `kdk-dkr-04` | |
| Admin account | `kdkadmin`, key-only, NOPASSWD, not in `docker` | ✅ at build | |
| SSH hardening | `98-kdk-admin.conf` + kdkadmin key `from=` admin sources | ✅ at build | `hosts/_common/sshd_config.d` |
| Kernel sysctl | `90-kdk-hardening.conf` | ✅ at build | |
| Kernel panic | `92-kdk-panic.conf` (`panic_on_oops=1`, `panic=10`; softlockup/hung-task panic stay off) | ⏳ pending install (PR 2026-11-08; in cloud-init for a rebuild) | [host-kernel-crash](../runbooks/host-kernel-crash.md#panic-baseline) |
| Patching | unattended-upgrades: Debian + Docker CE origins | ✅ at build | |
| Docker daemon | `daemon.json`: log rotation, `live-restore`, `no-new-privileges`, `userland-proxy: false`, `icc: false`, pool 10.214 | ✅ at build | [[docker-daemon]] |
| Host firewall | storage-net fence (`inet kdk-storage`) + DOCKER-USER unit `MODE=enforce` | ✅ at build | [[host-firewall]] |
| rpcbind / LLMNR | masked / off | ✅ at build | NFS is v4.1 only |
| Timezone | America/Chicago | ✅ | |
| Syslog | `syslog.kmkdp.com:514` | ✅ at build | rsyslog seeded by cloud-init |

## Architecture

VLAN 20 (`/27`). NIC 1 `br20` → `10.1.20.22/27`, gw `10.1.20.1`, DNS
`10.1.1.53`/`10.1.1.54`. NIC 2 `br0` → `172.16.30.52/24` (storage net, no
gateway), fenced to NFS-to-NAS only. Periphery on `8120` (inbound; Komodo Core
on kdk-dkr-01 connects). No PCI passthrough.

### Storage map

| Mount | Source | FS | Options | Consumed by | Backup |
|---|---|---|---|---|---|
| `/mnt/media` | `172.16.30.2:/mnt/tankz3/media` | NFSv4.1 | `nfsvers=4.1,noatime,_netdev` | (Phase B workloads) | tankz3 snapshots |
| `/mnt/backup` | `172.16.30.2:/mnt/tankz3/backup` | NFSv4.1 | `nfsvers=4.1,noatime,_netdev` | `backup-offsite` | tankz3 snapshots |
| `/mnt/linux-tools` | `172.16.30.2:/mnt/vmpool/linux-tools` | NFSv4.1 | `nfsvers=4.1,noatime,_netdev` | thud build kit ([[linux-tools-share]]) | none (re-seedable; secrets in 1Password) |
| `/mnt/3d-prints` | `172.16.30.2:/mnt/tankz3/3d-prints` | NFSv4.1 | `nfsvers=4.1,ro,noatime,_netdev` | `backup-offsite` pack, CAD library ([[cad-library]]) | tankz3 snapshots + nightly `3d-prints-*.tar.zst` offsite |
| `/mnt/insta360-upload` | `172.16.30.2:/mnt/tankz3/insta360-upload` | NFSv4.1 | `nfsvers=4.1,ro,noatime,_netdev` | `insta360-flat` (raw captures, [[imaging]]) | tankz3 daily snapshots (2 weeks) |
| `/mnt/insta360-flat` | `172.16.30.2:/mnt/tankz3/insta360-flat` | NFSv4.1 | `nfsvers=4.1,noatime,_netdev` | `insta360-flat` (finished stills, [[insta360-flat]]) | tankz3 daily snapshots (2 weeks) |
| `/mnt/immich` | `172.16.30.2:/mnt/tankz3/appdata/immich` | NFSv4.1 | `nfsvers=4.1,ro,noatime,_netdev` | `backup-photos` (Immich originals, [[photo-offsite]]) | tankz3 snapshots + nightly file-by-file sync to Proton and B2 |
| `/opt/kdk-lab` | root zvol | zfs | — | all stack config | SSH-pulled nightly by `backup-collect` on dkr-01, except `backup/` (the Proton `rclone.conf`: never copied to the NAS; restore it from 1Password, `stacks/backup-offsite/README.md`). The VM disk `vmpool/vm-kdk-dkr-04-os` has daily ZFS snapshots kept 2 weeks on the same NAS pool; no PBS |

All seven NFS mounts are in `storage-health-dkr04` `NFS_MOUNTS` (hourly; a missing or hung
mount pages `kdk-lab storage FAILED`).

The NAS exports `tankz3/media` and `tankz3/backup` to `172.16.30.52` (RW,
`maproot=root`) since 2026-10-30. The mount units are `/etc/systemd/system/mnt-{media,backup}.mount`,
tracked in `hosts/kdk-dkr-04/systemd/` and the cloud-init rebuild copy (same
style and options as kdk-dkr-01); a single `/mnt/media` mount keeps the media
hardlink rule. `/mnt/media` is unused until a media workload moves in a later
phase. App state on `/opt/kdk-lab` is SSH-pulled by `backup-collect` on dkr-01
and packed as `offsite/kdk-dkr-04-<date>.tar.zst`; with `backup/` never copied and
`stacks/` dropped, that archive holds only the marker (about 120 bytes): see
`docs/backups.md`.

## Secret Rotation

Host holds no credential of its own beyond the periphery key pair
(`/etc/komodo/keys/periphery.key`, made by periphery itself; Core pins its
public key) and, once the agents deploy, `/etc/kdk/pushover.env` (copied 0600 from kdk-dkr-01). Both follow the lab-wide
rotation in [[komodo]] and [[observability]]. Since the B2 photo copy also
`/etc/kdk/backup-photos-b2/b2.env` (root 600 in a root 700 dir: the B2 key and the B2
crypt password + salt for `backup-photos`, written from 1Password `kdk-ops/b2-photos-app-key`
+ `b2-photos-crypt` over ssh stdin; no `op` CLI on this host). Rotation and the full hand
steps: [[photo-offsite]] § B2. A rebuild needs step B4 again.

## Provisioning

Built by `scripts/create-vm-kdk-dkr-04.sh` + `cloud-init/kdk-dkr-04-user-data.yaml`
(NoCloud seed ISO, MAC-matched netplan). The script (run from the admin
workstation) creates the `vmpool/vm-kdk-dkr-04-os` zvol, writes the Debian 13
genericcloud image onto it with `qemu-img`, creates VM `kdkdkr04` (12 vCPU, 32
GiB, `cpu_mode HOST-MODEL`, UEFI, autostart, RTC `UTC`) with a DISK, two VIRTIO NICs
(`br20` MAC `00:a0:98:dd:04:20`, `br0` MAC `00:a0:98:dd:04:52`) and the seed
CDROM, then starts it.

Periphery needs no auth hand step. cloud-init writes Core's pin exactly as on
the seven live hosts: `core_public_keys = "file:/etc/komodo/keys/core.pub"` in
the config, plus `/etc/komodo/keys/core.pub` and `core.pq` (Core's public key
and its post-quantum fingerprint; public, byte-identical to the live files,
0600 root). With the explicit line, a missing or empty `core.pub` stops
periphery instead of trusting the first caller. It then runs the pinned
v2.4.0 `setup-periphery.py` (sha256 checked) **without** `--core-public-keys`,
which leaves the config and both files alone, and enables the unit. If any of
that fails, runcmd stops and disables periphery, logs
`kdk-cloud-init periphery v2.4.0 install FAILED` (journal tag
`kdk-cloud-init`), exits 1, and never touches `/var/lib/cloud/kdk-dkr-04-ready`;
`cloud-init status` then reports an error. If Core's key ever changes, update
`core.pub`/`core.pq` in both cloud-init files ([[komodo]] § Secret Rotation).

Hand steps after the VM is up:

1. Check the pin and the version:
   ```sh
   ssh kdkadmin@10.1.20.22 'cloud-init status; ls /var/lib/cloud/kdk-dkr-04-ready'   # status: done; the marker exists
   ssh kdkadmin@10.1.20.22 '/usr/local/bin/periphery --version; systemctl is-enabled periphery; systemctl is-active periphery'   # periphery 2.4.0, enabled, active
   ssh kdkadmin@10.1.20.22 'sudo sed -n 2p /etc/komodo/keys/core.pub; sudo grep -c "^core_public_keys = " /etc/komodo/periphery.config.toml'   # MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E= and 1
   ssh kdkadmin@10.1.20.22 'sudo stat -c "%a %U %n" /etc/komodo/periphery.config.toml /etc/komodo/keys/core.pub /etc/komodo/keys/core.pq'   # 600 root x3
   ```
2. Stage Pushover creds for `docker-event-watch` before the agents deploy:
   ```sh
   op read 'op://kdk-cluster/pushover-komodo/...' | ssh kdkadmin@10.1.20.22 \
     'sudo install -m 600 -o root -g root /dev/stdin /etc/kdk/pushover.env'
   ```
   (or copy kdk-dkr-01's `/etc/kdk/pushover.env` 1:1).
3. Accept the new periphery key. A rebuild makes a new `periphery.key`, and
   Core 2.4 has the old one pinned for the Server `kdk-dkr-04`, so the Server
   shows **Invalid Pubkey**. The dialog shows `<key>.<fingerprint>`, so
   compare it, in full, with the startup line of the running periphery (not
   `periphery.pub`, which holds the key without the fingerprint):
   ```sh
   ssh kdkadmin@10.1.20.22 'I=$(systemctl show -p InvocationID --value periphery); sudo journalctl -u periphery _SYSTEMD_INVOCATION_ID=$I -o cat | sed "s/\x1b\[[0-9;]*m//g" | grep -m1 "PeripheryStartup: Public Key:" | sed "s/.*Public Key: //"'
   ```
   Then accept it. Accepting lets deploys start, so do step 2 first. The
   Server then turns green.

RTC: the VM was built with `"time": "LOCAL"`; it was switched to `UTC` on 2026-12-12
(`vm.update 24 '{"time": "UTC"}'`) and takes effect at its next start from TrueNAS
(see [[kdk-nas-01]] § VM clock). The script now creates it with `UTC`.

Rebuild: replay the script; Phase A carries no durable state (agents are
stateless). Rollback: `vm.stop` / `vm.delete` `kdkdkr04`, then
`zfs destroy vmpool/vm-kdk-dkr-04-os`, and revert the PR.
