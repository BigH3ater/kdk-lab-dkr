---
title: kdk-exit-01
host: kdk-exit-01
fqdn: none
ip: tailnet only (assigned at join)
role: exit-node
tier: cloud
status: planned
provisioner: oci-cloud-init
hypervisor: oracle-cloud
vmid: none
console: none usable (OCI serial console has no login; rebuild instead)
standards: baseline-at-build
secrets: []
updated: 2026-12-27
tags: [homelab/host, role/exit-node, status/planned, tier/cloud]
---

# kdk-exit-01 — Oracle Cloud Tailscale exit node

A small Always Free VM in Oracle Cloud (OCI) that tailnet members can pick as their internet exit. It gives a phone or laptop a non-home public IP and a trusted path off hotel Wi-Fi. Lab access stays on `kdk-subnet-router` ([network](../network.md#remote-access-tailscale)). The VM is outside the lab, accepts no subnet routes and is never a grant source, so it cannot open connections into the lab.

**Related:** [[network]] · [[kdk-dkr-01]] (subnet router + tailnet DNS)

## At a glance

| Field | Value |
|---|---|
| Purpose | Tailscale exit node (`0.0.0.0/0`, `::/0`) for two named tailnet accounts (`<owner-account>`, `<second-account>`) |
| Status | ⚪ Planned, VM not built. Tailscale policy (step b) and DNS setting (step c) applied and read back 2026-12-27 |
| Host | OCI Always Free compute, home region. `VM.Standard.A1.Flex` 1 OCPU / 2 GB (arm64). If Oracle says "out of host capacity", use `VM.Standard.E2.1.Micro` instead (amd64, 1 GB, capped at 50 Mbps to the internet) |
| Network | VCN `10.240.0.0/24` (clear of the lab and Docker ranges), one public IPv4 address, IPv6 optional |
| OS | Canonical Ubuntu 24.04 LTS platform image, the full image, not Minimal. 26.04 passes the same container tests but is untested on OCI (its preloaded firewall is unknown). Oracle's free images include no Debian |
| Managed by | `cloud-init/kdk-exit-01-user-data.yaml` at build; afterwards unattended-upgrades only. No Docker, Komodo or lab agents |
| Runs | `tailscaled` (native package from pkgs.tailscale.com) |
| Blast radius | Clients using it as their exit node lose internet until they pick another exit or none. Nothing in the lab depends on it |

## Access

| Path | How | Use when |
|---|---|---|
| SSH (tailnet) | `ssh kdkadmin@kdk-exit-01` (MagicDNS), from a device logged in as `<owner-account>` | normal access once hand step f is done |
| SSH (public) | `ssh kdkadmin@<public-ip>` | only during the build, while the TCP 22 rule from `<admin-public-ipv4>/32` exists (the machine you SSH from, wherever it is) |
| Console | none | kdkadmin has no password and there is no `ubuntu` user, so the OCI serial console cannot log in. Recovery is a rebuild (see Rollback) |

Admin: `kdkadmin`, key-only, `NOPASSWD:ALL`, the lab `kdkadmin-ssh-key`. After hand step f the key only works from `100.64.0.0/10`.

## Hand steps (build)

The owner does these in order. The coordinating session may do b, c and d through the Tailscale API and the OCI console for the owner. The steps also work fully by hand. Never put the public IP, OCIDs, tenancy name, region or account names in the repo or a PR: `<owner-account>` is the owner's everyday tailnet login (Member role), `<second-account>` the other household login.

### a. Oracle account

1. Sign up at <https://signup.cloud.oracle.com/> for a free account. The **home region** is permanent and is the only region with free compute, so choose the closest one. Oracle asks for a payment card during signup.
2. Create the 1Password item first, with a generated password, so the password never goes through shell history. Then paste the password into the signup form from the 1Password app:

   ```sh
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --category Login --vault kdk-ops \
     --title oracle-cloud --url https://cloud.oracle.com \
     --generate-password='letters,digits,symbols,32' 'username=<signup email>'
   # after signup: the cloud account (tenancy) name is needed at every login
   env -u OP_SERVICE_ACCOUNT_TOKEN op item edit oracle-cloud --vault kdk-ops 'cloud account[text]=<tenancy name>'
   ```

3. Turn on MFA (2-step verification with an authenticator app) for the console user. Oracle offers it at first sign-in, and later from the user's profile in the console. Store any bypass/recovery codes in the same 1Password item through the app, not on a command line.

### b. Tailscale policy (admin console → Access controls)

**Applied and read back on 2026-12-27.** By hand, merge the entries below into the existing sections; do not replace the sections. Before any later edit, check that no grant, `acls` or `ssh` entry has a `src` of `*`, `autogroup:tagged`, `tag:exit-node`, or a CIDR covering `100.64.0.0/10`. As of 2026-12-27 the live policy has none. The exit node's tag must never reach the lab.

```jsonc
// "grants": append both
// Internet egress through an exit node: only the listed accounts. A user added to
// the tailnet later gets no egress until they are listed here.
{
	"src": ["<owner-account>", "<second-account>"],
	"dst": ["autogroup:internet"],
	"ip":  ["*"],
},
// SSH to the exit node: the owner's everyday account only. tag:exit-node is never a src.
{
	"src": ["<owner-account>"],
	"dst": ["tag:exit-node"],
	"ip":  ["tcp:22"],
},

// "tagOwners": add
"tag:exit-node": ["autogroup:admin", "<owner-account>"],

// "autoApprovers": add next to "routes"
"exitNode": ["tag:exit-node"],

// "tests": add all three (Save fails if one no longer holds)
{
	"src":    "<owner-account>",
	"accept": ["tag:exit-node:22", "1.1.1.1:443"],
},
{
	"src":    "<second-account>",
	"accept": ["1.1.1.1:443"],
	"deny":   ["tag:exit-node:22"],
},
{
	"src":  "tag:exit-node",
	"deny": ["10.1.1.100:22", "10.1.3.5:22", "10.1.20.20:22", "10.1.30.21:22", "192.168.191.20:443", "tag:subnet-router:53"],
},
```

Why named accounts and not autogroups: `autogroup:admin` matches only users with the Admin role, not the Owner or Member roles. `<owner-account>` has the Member role, so an `autogroup:admin` SSH rule matched nobody. Our policy is custom, so an account not in the `autogroup:internet` grant cannot use any exit node.

### c. Tailscale DNS (admin console → DNS)

**On since 2026-12-27 (read back).** By hand: Nameservers → the global nameserver `100.66.29.117` → ⋯ → **Use with exit node** → on → Save (API: `nameservers[].useWithExitNode: true` on the DNS configuration; clients need 1.88.1 or later). Without it, a client with an exit node selected resolves DNS through the exit node. It then loses AdGuard ad-blocking and every internal `*.kmkdp.com` name ([exit node DNS](https://tailscale.com/docs/features/exit-nodes/use)).

The catch: with it on there is no fallback to the VM's resolver. The tailnet overrides local DNS with this one nameserver, so if `tailscale-dns` on kdk-dkr-01 or the lab is down, DNS fails on every tailnet client, exit node selected or not. Deselecting the exit node does not help then; turning Tailscale off on the client does (the device goes back to the local network's DNS).

### d. OCI network and instance (OCI console, home region)

1. **VCN:** Networking → Virtual cloud networks → Create VCN `kdk-exit-vcn`, IPv4 CIDR `10.240.0.0/24`. For IPv6, also tick the Oracle-allocated IPv6 prefix. IPv6 is optional: skip it if it causes trouble, and clients fall back to IPv4.
2. **Internet gateway:** in the VCN, create one, and in the default route table add `0.0.0.0/0` (and `::/0` with IPv6) → that gateway.
3. **Subnet:** one public regional subnet `10.240.0.0/24` (with IPv6, assign a /64 from the VCN prefix), default route table, default security list.
4. **Default security list.** Oracle's default list allows TCP 22 from `0.0.0.0/0`, and on an IPv6-enabled VCN also TCP 22 from `::/0` ([security lists](https://docs.oracle.com/en-us/iaas/Content/Network/Concepts/securitylists.htm)). **Edit the IPv4 rule and delete the `::/0` rule now; do not just add a narrower one.**
   - Ingress TCP 22: source `<admin-public-ipv4>/32` only, the public IPv4 of the machine you SSH from (the owner may be remote, so not necessarily home). If that network changes during the build, update the rule. Build period only; step f deletes it.
   - Ingress UDP 41641: **stateless**, source `0.0.0.0/0` (and `::/0` with IPv6). Direct connections need it ([Tailscale on Oracle Cloud](https://tailscale.com/docs/install/cloud/oracle-cloud)).
   - Keep the default ICMP rules and the egress allow-all.
5. **Instance:** Compute → Instances → Create.
   - Name `kdk-exit-01`.
   - Image: Canonical Ubuntu 24.04 (not Minimal), the aarch64 build for A1 and the plain build for E2.1.Micro.
   - Shape: A1.Flex 1 OCPU / 2 GB, or E2.1.Micro as the fallback.
   - Subnet: the one above. Assign a public IPv4 address, and an IPv6 address if the subnet has a prefix.
   - SSH keys: choose **No SSH keys**. The key comes from the user-data.
   - Advanced options → Management → cloud-init script: paste `cloud-init/kdk-exit-01-user-data.yaml` unchanged. It contains no secret, and OCI keeps it readable in instance metadata.
6. Wait for cloud-init to finish, then check the firewall. **Do not go on to step e unless both checks pass.**

   ```sh
   ssh kdkadmin@<public-ip> 'cloud-init status --wait; test -f /var/lib/cloud/kdk-exit-01-ready && echo READY'
   ssh kdkadmin@<public-ip> 'sudo iptables -S INPUT; sysctl net.ipv4.ip_forward net.ipv6.conf.all.forwarding'
   ssh kdkadmin@<public-ip> 'sudo cat /etc/iptables/rules.v6; sudo ip6tables -S INPUT'   # record what Oracle ships for IPv6 (not verified from docs)
   ```

   - `READY` is written only when Tailscale is installed **and** the UDP 41641 rule is live. If it is missing, read `sudo cloud-init status --long` and `sudo tail -n 80 /var/log/cloud-init-output.log`. A transient failure (apt mirror, network) can be retried with `sudo cloud-init single --name scripts_user --frequency always`, which re-runs the runcmd steps; every step is safe to repeat. Otherwise terminate the instance and create it again.
   - `iptables -S INPUT` must show `-A INPUT -p udp -m udp --dport 41641 -j ACCEPT` directly above `-A INPUT -j REJECT --reject-with icmp-host-prohibited`. If there is no 41641 rule or no INPUT REJECT, stop: the image no longer ships the firewall this page assumes (the helper prints `missing or no INPUT REJECT line; left as is`), so the host is not default-deny. Review the image's rules before going on.

### e. Join the tailnet (no auth key)

On the VM, over the public SSH session:

```sh
sudo tailscale up --advertise-exit-node --advertise-tags=tag:exit-node --accept-dns=false
```

It prints a login URL. Open it on the laptop and approve it as `<owner-account>` (a tag owner). Leave `--accept-routes` off: Linux does not accept routes by default, so the VM never learns the lab subnets. `--accept-dns=false` keeps the VM on Oracle's resolver. Flags checked against the [CLI reference](https://tailscale.com/docs/reference/tailscale-cli) and [exit node setup](https://tailscale.com/docs/features/exit-nodes/configure).

Then, in the admin console → Machines, check `kdk-exit-01`. It should show `tag:exit-node` and "Exit node" approved by `autoApprovers`, and key expiry disabled (the default for tagged devices). On the VM:

```sh
tailscale debug prefs | grep -E '"(RouteAll|CorpDNS)"'   # both false (no routes, no tailnet DNS)
tailscale debug prefs | grep -A3 '"AdvertiseRoutes"'    # 0.0.0.0/0 and ::/0
```

### f. Close public SSH

1. From the laptop on the tailnet, in a **second terminal**: `ssh kdkadmin@kdk-exit-01 true` succeeds.
2. OCI console → the security list → delete every ingress TCP 22 rule, IPv4 and IPv6 (the `<admin-public-ipv4>/32` rule, and the `::/0` rule if step d.4 missed it). The public session may drop now; that is expected.
3. Restrict the key to the tailnet. Keep the **tailnet** VS Code window below open until a login from a new terminal succeeds, because there is no console to fall back on. Do not put the `from=` in cloud-init, or it would block the first login over the public IP. Open the file in VS Code and prefix the key line with `from="100.64.0.0/10" `:

   ```sh
   code --remote ssh-remote+kdkadmin@kdk-exit-01 /home/kdkadmin/.ssh/authorized_keys
   ssh kdkadmin@kdk-exit-01 "grep -c '^from=\"100.64.0.0/10\" ssh-ed25519 ' ~/.ssh/authorized_keys"   # -> 1, from a NEW terminal
   ```

### g. Validation (done when all pass)

| Check | How | Expect |
|---|---|---|
| Egress IP, phone | cellular, Tailscale app → Exit node → kdk-exit-01, open any what-is-my-IP page | an Oracle address, not the carrier's |
| Egress IP, laptop off the LAN | `sudo tailscale set --exit-node=kdk-exit-01`; `curl -4 -s https://ifconfig.me` | the VM's public IP (compare by eye, do not paste it anywhere) |
| Direct path | `tailscale ping kdk-exit-01` | `pong ... via <ip>:41641`, not `via DERP` |
| Internal name | `curl -sI https://komodo.kmkdp.com \| head -1` with the exit node on | HTTP status line (lab DNS + subnet route still win) |
| DMZ service | `curl -sI https://jellyfin.kmkdp.com \| head -1` | HTTP status line |
| Ad-blocking | `nslookup doubleclick.net` | a blocked answer (`0.0.0.0` or NXDOMAIN), not a real address |
| IPv6 | `curl -6 -s --max-time 5 https://ifconfig.me` | the VM's IPv6 address if step d gave it one. Otherwise a failure, while `curl -4` and normal browsing still work (clean fallback) |
| Public SSH closed | from a device **off the tailnet** (Tailscale off, or a phone hotspot): `nc -4 -zvw5 <public-ipv4> 22`; with IPv6 on the VM and the network, `nc -6 -zvw5 <public-ipv6> 22` | both time out. OCI console: no TCP 22 ingress rule for either family |
| No lab reach from the VM | on the VM: `ping -c2 -W2 10.1.20.20`; `nc -zvw3 192.168.191.20 443`; `nc -zvw3 10.1.1.53 53`; `nc -zvw3 100.66.29.117 53` | all fail (no route / timed out) |
| No routes accepted | on the VM: `ip route get 10.1.20.20` | via the OCI gateway on the VCN NIC, not `tailscale0` |
| Updates | `sudo unattended-upgrades --dry-run --debug 2>&1 \| grep 'Allowed origins'` | Ubuntu `-security`/`-updates` and `origin=Tailscale` |
| Reboot | `sudo reboot`, wait 2 min, repeat the first three rows. On the VM: `sudo iptables -S FORWARD \| head -2`; `ip -6 route show default` (with IPv6) | exit node works again; FORWARD starts with `-j ts-forward` (ahead of Oracle's REJECT); a v6 default route exists |

Then deselect the exit node on the laptop (`sudo tailscale set --exit-node=`).

### h. Rollback

1. Clients: deselect the exit node (`sudo tailscale set --exit-node=`; phone app → Exit node → None).
2. Tailscale console: remove the device, then remove the two grants, the `tag:exit-node` tag owner, `autoApprovers.exitNode` and the three tests. Turn **Use with exit node** off.
3. OCI: terminate the instance (also delete its boot volume), then delete the VCN.
4. Revert this page's PR if the host is dropped for good.

**Recovery:** there is no console login (no password anywhere), so a broken VM is rebuilt, never repaired. Remove the old device from the Tailscale console, terminate the instance, then repeat d–g with the same user-data. Deleting the old device first keeps the name `kdk-exit-01`. The OCI security list and VCN stay.

**Idle reclaim:** Oracle may reclaim an idle Always Free instance. It counts as idle when, over 7 days, p95 CPU is under 20 %, network is under 20 %, and (A1 shapes only) memory is under 20 % ([Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm)). An exit node used now and then will often meet all three. The plan is to treat the VM as disposable and rebuild it, never to generate fake load. Whether a Pay As You Go account avoids reclaim is **not verified**: Oracle's page does not say.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Exit node selected, no internet at all | VM down, rebooting (unattended-upgrades reboots at 04:30 when needed) or reclaimed | wait 2 min; else deselect the exit node, check the OCI console, rebuild |
| Exit node on: `*.kmkdp.com` names fail, ads not blocked | **Use with exit node** is off for `100.66.29.117`, or the client is older than 1.88.1 | hand step c; update the client |
| Exit node not offered in the client | the account is not in the `autogroup:internet` grant (only the two listed accounts are), or the exit route is not approved | add the account in step b; Machines → kdk-exit-01 → Edit route settings |
| DNS fails on every tailnet client, exit node on or off | `tailscale-dns` on kdk-dkr-01 or the lab is down; with **Use with exit node** on there is no fallback to the VM's resolver | turn Tailscale off on the client until the lab DNS is back (deselecting the exit node does not help) |
| Everything via DERP | UDP 41641 not open (OCI security list or the host rule) | security list row in d.4; `sudo iptables -S INPUT \| grep 41641` |
| Exit node stopped forwarding; `iptables -S FORWARD` has no `ts-forward` | something loaded the rules without restarting tailscaled: a bare `iptables-restore < rules.v4` or `netfilter-persistent reload` (the CLI, outside systemd), or the `netfilter-persistent.service.d/kdk-tailscaled.conf` drop-in is missing. Loading a rules file replaces the filter table and drops tailscaled's chains. `systemctl restart netfilter-persistent` (also run by its package on upgrade) restarts tailscaled through that drop-in | `sudo systemctl restart tailscaled` (re-creates them); `systemctl show netfilter-persistent -p ExecStartPost` must show the `try-restart --no-block tailscaled.service` line. Never `netfilter-persistent save` (it would write the ts-* chains into `rules.v4`) |
| No IPv6 default route after a reboot | not the forwarding sysctl: systemd-networkd handles router advertisements itself and decides from its own config, not from `net.ipv6.conf.all.forwarding` (checked in the systemd v255 and v258 source). More likely the VNIC has no IPv6 address assigned, the route table lacks `::/0`, or the netplan config does not enable IPv6 on the NIC | check the OCI side first (VNIC IPv6 address, `::/0` route). Then `networkctl status <nic>`. To enable RA/DHCPv6 explicitly: `code --remote ssh-remote+kdkadmin@kdk-exit-01 /home/kdkadmin/90-kdk-ipv6.yaml` with `network: {version: 2, ethernets: {<nic>: {dhcp6: true, accept-ra: true}}}`, then `sudo install -m 600 -o root -g root ~/90-kdk-ipv6.yaml /etc/netplan/` and `sudo netplan try` (it rolls back unless confirmed). Or drop IPv6 |
| `tailscale status` warns about UDP GRO forwarding | performance hint for exit nodes | harmless; optional tuning, not part of this build |
| SSH over the tailnet refused | you are not logged in as `<owner-account>` (the only SSH grant `src`), or the `from=` line has a typo | use that account; if the key line is broken, rebuild (no console login) |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | Oracle Cloud account (`kdk-ops/oracle-cloud`) | the VM |
| Needs | Tailscale policy entries (step b) and the DNS setting (step c) | exit node use / lab DNS while using it |
| Needs | [[kdk-dkr-01]] `tailscale-dns` (`100.66.29.117`) | DNS fails on tailnet clients, exit node on or off (no fallback to the VM's resolver); turn Tailscale off on the client |
| Needed by | tailnet members who pick it | nothing in the lab |

## Observability

None at first, by design: a probe from the lab would need a grant between the lab and the tag, which weakens the isolation. The Tailscale console's last-seen time is the health signal. A Tailscale API check from the lab can follow later.

## Standards compliance

| Standard | Required | This host | Note |
|---|---|---|---|
| Hostname | `{site}-{role}-{nn}` | ✅ `kdk-exit-01` | |
| Admin account | `kdkadmin`, key-only, NOPASSWD | ✅ cloud-init | key `from="100.64.0.0/10"` after step f (tailnet only, not the lab list) |
| Timezone | America/Chicago | ✅ cloud-init | the 04:30 reboot is lab time |
| sshd hardening | `98-kdk-admin.conf` | ✅ | |
| Kernel sysctl | `90-kdk-hardening.conf`, `92-kdk-panic.conf` | ✅ | plus `95-kdk-exit-node.conf` (forwarding). No `91-kdk-nonlocal-bind.conf` (no keepalived/Docker) |
| Updates | unattended-upgrades | ✅ `52kdk-unattended-upgrades-ubuntu`, auto reboot 04:30 | |
| Syslog / metrics | `syslog.kmkdp.com`, node_exporter | ❌ by design | outside the lab |
| Host firewall | default-deny inbound | ✅ once step d.6 shows the 41641 rule above Oracle's INPUT REJECT | Oracle's `rules.v4` + one UDP 41641 accept; the OCI security list is the outer layer |

## Architecture

```
tailnet client (exit node on) ─► WireGuard (direct, UDP 41641) ─► kdk-exit-01 tailscale0
   ─► ts-forward ACCEPT + MASQUERADE ─► VCN NIC ─► OCI internet gateway ─► internet
client DNS (Use with exit node) ─► 100.66.29.117 on kdk-subnet-router (not via the VM)
client lab traffic (10.1.x, 192.168.191.x) ─► kdk-subnet-router (more specific routes)
```

Host firewall: Oracle's Ubuntu image loads `/etc/iptables/rules.v4` with `netfilter-persistent` (`Before=network-pre.target`; `tailscaled.service` is `After=network-pre.target`). INPUT and FORWARD end in `REJECT --reject-with icmp-host-prohibited`. The `InstanceServices` chain lets only root reach the boot volume's iSCSI target `169.254.0.2:3260`, and Oracle says to keep it. Oracle also says never to use ufw on its Ubuntu images ([Oracle-provided images](https://docs.oracle.com/en-us/iaas/Content/Compute/References/images.htm)). The build makes one change: `kdk-oci-fw-tailscale` inserts `-A INPUT -p udp -m udp --dport 41641 -j ACCEPT` above the INPUT REJECT. It does the same in `rules.v6` if that file has one, and keeps the original as `rules.v4.kdk-orig`.

tailscaled (iptables mode, the default) inserts `-j ts-input` and `-j ts-forward` at position 1 of INPUT and FORWARD, so Oracle's REJECTs never see tailnet traffic. Its ts-input also accepts the magicsock UDP port, so the static rule is a backstop. Both follow from Tailscale's `util/linuxfw` source; check them live in step g. Loading `rules.v4` again (a `netfilter-persistent` restart, which its package also runs on upgrade) replaces the filter table and drops those chains; two drop-ins bring them back. `netfilter-persistent.service.d/kdk-tailscaled.conf` runs `systemctl try-restart --no-block tailscaled.service` after each successful load (only if tailscaled is running; never blocks). `tailscaled.service.d/kdk-netfilter.conf` orders tailscaled `After=netfilter-persistent.service` and sets `StartLimitIntervalSec=0` with `RestartSec=5`, so a burst of reloads can never leave it at its start limit. There is deliberately no `PartOf=`: it would pass a stop on to tailscaled and never start it again, and tailscaled is the only way into the VM. Tested in an Ubuntu 24.04 systemd container (stand-in for tailscaled's process under the real unit): boot gives one tailscaled start, `ts-forward` on top and no ordering cycle. A restart of netfilter-persistent, stop then start, and a package reinstall (with Docker's `policy-rc.d` removed, so the postinst `restart` really ran) each restarted tailscaled once with `ts-forward` back on top. A stop leaves tailscaled running. A rules file that fails netfilter-persistent's test load is not loaded (the old table and tailscaled's chains stay); netfilter-persistent still reports success, so tailscaled is restarted once, harmlessly. Ten quick restarts made netfilter-persistent hit its own start limit while tailscaled stayed active; without `StartLimitIntervalSec=0`, eight quick tailscaled restarts left it `failed` (`start-limit-hit`).

## Configuration

| Path | What it is |
|---|---|
| `/etc/ssh/sshd_config.d/98-kdk-admin.conf` | sshd baseline (`hosts/_common/`) |
| `/etc/sysctl.d/90-kdk-hardening.conf`, `92-kdk-panic.conf` | kernel baseline (`hosts/_common/sysctl.d/`) |
| `/etc/sysctl.d/95-kdk-exit-node.conf` | IPv4 + IPv6 forwarding (`hosts/kdk-exit-01/sysctl.d/`) |
| `/etc/apt/apt.conf.d/20auto-upgrades`, `52kdk-unattended-upgrades` | daily apt + origin list (`hosts/_common/apt/…-ubuntu`) |
| `/usr/local/sbin/kdk-oci-fw-tailscale` | the one-rule firewall edit (`hosts/kdk-exit-01/sbin/`) |
| `/etc/systemd/system/tailscaled.service.d/kdk-netfilter.conf` | `After=netfilter-persistent.service`, no start limit, `RestartSec=5` (`hosts/kdk-exit-01/systemd/`) |
| `/etc/systemd/system/netfilter-persistent.service.d/kdk-tailscaled.conf` | after each rules load: `try-restart --no-block tailscaled.service` (`hosts/kdk-exit-01/systemd/`) |
| `/etc/iptables/rules.v4` (+ `.kdk-orig`) | Oracle's rules + the UDP 41641 line |
| `/etc/apt/sources.list.d/tailscale.list`, `/usr/share/keyrings/tailscale-archive-keyring.gpg` | Tailscale repo; the keyring must hold exactly one primary key with fingerprint `2596A99EAAB33821893C0A79458CA832957F5868` (pinned from the key pkgs.tailscale.com served on 2026-12-27) |
| `/var/lib/tailscale/tailscaled.state` | node identity; lost on rebuild (re-join in step e) |

## Secret Rotation

The VM holds no secret of ours: no auth key (interactive join) and nothing in user-data. The Oracle console login lives in 1Password `kdk-ops/oracle-cloud`. To rotate it, generate the new password in 1Password first (`env -u OP_SERVICE_ACCOUNT_TOKEN op item edit oracle-cloud --vault kdk-ops --generate-password='letters,digits,symbols,32'`; the old value stays in the item's history), then set that value in the Oracle console's change-password form in the same sitting. The kdkadmin key is the lab-wide one (`hosts/_common/authorized_keys.README.md`).

## Out-of-band changes

Everything outside the VM is console state, not git: the Oracle account, the VCN and security list, the Tailscale policy entries and the DNS setting (steps a–d). On the VM, the only hand edit is the `from=` key prefix (step f).

## Provisioning

`cloud-init/kdk-exit-01-user-data.yaml`, pasted at instance creation (step d). Its marked block is generated from `hosts/` by `scripts/check-host-files-sync.py --write`. Rebuild = Recovery above.
