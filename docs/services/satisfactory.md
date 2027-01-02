---
title: Satisfactory
host: kdk-dkr-dmz-01
stack: satisfactory
tier: dmz
status: live
storage: yes
secrets: [satisfactory-admin, satisfactory-join]
updated: 2027-01-01
tags: [homelab/service, tier/dmz, status/live, games]
---

# Satisfactory dedicated server

A Satisfactory game server on the DMZ host, public through a UniFi WAN port
forward so friends outside the house can join. Players add it in the in-game
**Server Manager** as `satisfactory.kmkdp.com`. It has no web UI and no Traefik
route: the name points straight at the game ports. Game traffic is UDP, so the
Cloudflare tunnel cannot carry it.

The base planner page is at `https://home.kmkdp.com/guides/satisfactory/` (host-managed
file, not in git; see [[dashboard]]).

**Related:** [[kdk-dkr-dmz-01]] · [[backups]] · [[network]] · [[dashboard]]

## At a glance

| Field | Value |
|---|---|
| Connect | Server Manager → Add Server → `satisfactory.kmkdp.com`, port `7777` (LAN, tailnet and internet; `192.168.191.20` also works on the LAN) |
| DNS | lab AdGuard: `satisfactory.kmkdp.com` → `192.168.191.20` (dns-reconcile `EXTRA`, beats the `*.kmkdp.com` wildcard). Public Cloudflare: `satisfactory` is a **DNS-only (grey cloud)** CNAME to the home's dynamic-DNS name, which UniFi's Cloudflare DDNS keeps on the current WAN address; never proxied, because the proxy cannot carry UDP. Anyone can resolve it to the home address (the address is never written in this repo) |
| Host | [[kdk-dkr-dmz-01]] |
| Stack | `stacks/satisfactory`, image `robtme/satisfactory-server` (pinned, Renovate) |
| Ports | `7777/udp` game, `7777/tcp` HTTPS API, `8888/tcp` messaging, on `192.168.191.20` only |
| WAN forward | UniFi: "Allow 7777 tcp udp satisfactory" (tcp+udp `7777`) and "Satisfactory 8888 tcp" (tcp `8888`) → `192.168.191.20`, any source; live 2026-12-16, verified from outside (network checklist row 7) |
| Saves | `/opt/kdk-lab/satisfactory/saved/server/`: in the nightly `backup-dmz` copy, so saves go offsite. The image's own startup copies in `backups/` are capped at 3 (see [Backups](#backups)) |
| Game files | `/mnt/appdata/satisfactory-gamefiles` (appdata NFS, ~3 GB, re-downloadable, not in backup-dmz except `FactoryGame/Mods/`, below; kept off the 59 GB root disk). The appdata snapshots keep the blocks each game patch replaces; if that grows, give it a child dataset with no snapshots |
| Players and limits | up to 8 players (`MAXPLAYERS`, since 2026-12-16); container capped at 12 GiB and 4 CPUs. Measured 2026-12-16 with one player: 2.6 GiB steady (3.6 GiB peak while loading), ~1.3 cores average, 2.1 peak, tick rate 29.9 of 30 |
| Passwords | `kdk-cluster/satisfactory-admin` (admin), `kdk-cluster/satisfactory-join` (players); rendered into `.env` so the image claims the server itself on first start |
| Updates | every container start runs steamcmd, so a restart updates the game. With mods installed, check SML first (see [Mods](#mods)) |
| Mods | SML 3.12.1, InfiniteNudge 3.1.0, SkyUI 1.0.18, InfiniteZoop 1.11.3 and Quick Blueprint 1.10.0 in `FactoryGame/Mods/` on the game-files share, installed by hand. Players need SML, SkyUI, InfiniteZoop and Quick Blueprint to join, and InfiniteNudge to use it (Satisfactory Mod Manager); see [Mods](#mods) |
| Containment | runs as uid 1000, no capabilities; DOCKER-USER and the storage fence drop new connections it opens toward private networks and the DMZ segment. It can still reach the internet and this host's own published ports (Traefik 443, LDAPS 6360) |
| Blast radius | the game; it shares dmz-01's kernel with identity, Jellyfin and the tunnel, which is why it runs with no privileges |

## Before the merge: the passwords

The image claims the server on its first start with the admin and join passwords
from `.env`, so it is never unclaimed (an unclaimed server goes to **whoever
reaches it first**). The deploy's `op inject` fails, and nothing starts, until
both items exist. Create them first (owner, laptop):

```bash
env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
  --title satisfactory-admin --generate-password='letters,digits,24'
env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
  --title satisfactory-join --generate-password='letters,digits,16'
```

Once claimed, the server ignores these variables. To change a password, change it
in-game (Server Settings) **and** in the 1Password item. Both values stay readable in
the container's environment (`docker inspect`, Komodo's container view), which only
root on dmz-01 and Komodo admins can open.

## First start, then open the port

1. After the merge, wait for the deploy. The first start downloads the game
   (~3 GB download, a few minutes) and the container shows `health: starting` until
   the server answers. The log then says `Claimed the server as kdk-lab` and
   `Set the server password`.
2. In the game, from a PC in the house: **Server Manager → Add Server**,
   `192.168.191.20`, port `7777`. Accept the self-signed certificate and log in
   with the `satisfactory-admin` password.
3. Restore the save (next section) and check the world loads.
4. Only once the log shows **both** `Claimed the server` and `Set the server
   password` (a failed password set is only a warning upstream; set it in-game
   then): UniFi → Port Forwarding, forward WAN udp+tcp `7777` and tcp `8888` to
   `192.168.191.20`. Then mark row 7 of the [network checklist](../network.md)
   done in a PR. Friends connect to `satisfactory.kmkdp.com`, port `7777`, with
   the `satisfactory-join` password.

A fresh install later (host rebuild, `saved/` lost) claims itself again the same
way; restore `saved/` from backup-dmz to keep the old world and settings.

## Restore a save

You need the `.sav` file: the newest autosave or a manual save from the old
server's `SaveGames/server/` folder. Only an admin of the old server can download
it (Server Manager → Manage Saves). A save from a friend-hosted game is in the
host's `%LOCALAPPDATA%\FactoryGame\Saved\SaveGames\<id>\`. Never commit a save to
this repo.

**From the game (preferred):** Server Manager → the server → **Manage Saves →
Upload Save**, choose the `.sav`, tick to load it, upload. The server loads the
world; everyone joins and gets their own character back.

**From the host (fallback, large saves):**

```bash
scp MyFactory.sav kdkadmin@192.168.191.20:/tmp/
ssh kdkadmin@192.168.191.20 'sudo install -o 1000 -g 1000 -m 640 /tmp/MyFactory.sav \
  /opt/kdk-lab/satisfactory/saved/server/ && rm /tmp/MyFactory.sav'
```

Then Server Manager → Manage Saves → pick it → **Load**. If it is not listed,
`sudo docker restart satisfactory` and look again.

Copy only the world `.sav`. Never restore another server's `ServerSettings.*.sav`:
it carries that server's admin password and claim, which would no longer match the
1Password items.

A save from the **Experimental** branch needs `STEAMBETA: "true"` in the compose
file. A **modded** save needs the same mods on the server (see [Mods](#mods)).

## Backups

**The real backups** are the lab's, not the image's:

- `backup-dmz` copies all of `/opt/kdk-lab` every night (rsync `--delete`, so one
  generation) to `/mnt/backup/dkr/kdk-dkr-dmz-01/state/` on the NAS. That includes
  `satisfactory/saved/`: every save, the blueprints and `ServerSettings.7777.sav`.
- `backup-offsite` packs that copy into `kdk-dkr-dmz-01-<date>.tar.zst` (3 nights
  kept) and sends it to Proton. `saved/` is in the archive. A separate change drops
  `satisfactory/backups/` from it; until that is merged, the archive also carries
  the startup copies below.
- The tankz3 ZFS snapshots also cover the backup share ([[backups]]).
- In the game: 5 rotating autosaves (`AUTOSAVENUM`), plus the saves players make.

**The image's startup copies** (`/opt/kdk-lab/satisfactory/backups/<UTC date>_<time>/`):
on each container start (deploy, recreate, `docker restart`, a host reboot, and the
automatic restart after a crash or exit, `restart: unless-stopped`), after the steamcmd
update and before the game launches, `run.sh` copies `saved/server` into a new
dated folder if it differs from the newest copy. It then deletes all but the newest
`BACKUPLIMIT` dated folders. It never touches `saved/`, nor files or folders in
`backups/` that are not named like a date. Nothing prunes between starts. The image
default is 10; the compose file sets `BACKUPLIMIT: "3"` (owner, 2027-01-01), because
`saved/server` had grown to ~1.4 GB and ten copies would take ~14 GB of the 59 GB
root disk. The autosaves change every few minutes, so three copies are in practice
the worlds as they were at the last three starts. The cap limits the number of
copies, not their size: old `.sav` files in `saved/server` make every copy bigger.
`BACKUPLIMIT: "0"` would stop both the copy and the prune. Several crash restarts in a
row, with autosaves in between, can rotate out all three copies; the nightly copy is
the safety net then.

The copies hold only `saved/server` (the world `.sav` files): not the blueprints
(`saved/blueprints/`) and not `saved/ServerSettings.7777.sav`; those two are only in the
nightly copy. To use one, with the server running: copy the wanted world `.sav` from the
dated folder into `saved/server/` **under a new, unused file name** (the copies hold the
same names as the live autosaves, which the game keeps overwriting), owner `1000:1000`
as in [Restore a save](#restore-a-save). Then Server Manager → Manage Saves → **Load**. Avoid a restart while you need the copies:
each start adds a copy and drops the oldest, so first put the dated folder you want to
keep somewhere outside `backups/`.

## Mods

Installed by hand (SML and InfiniteNudge 2026-12-16, SkyUI 2026-12-28, InfiniteZoop and
Quick Blueprint 2026-12-30), not by the deploy. They live with the game files on
the appdata share. Since 2027-01 the nightly `backup-dmz` copies `FactoryGame/Mods/`
(about 21 MB) to the NAS mirror (`kdk-dkr-dmz-01/appdata/satisfactory-mods/`) and
offsite; the rest of the game files is not backed up (steamcmd re-downloads the game
but not the mods). Restore the folder from there, or reinstall from this table. With
the mods switched off (`Mods` renamed to `Mods.disabled`) the backup keeps the last
copy and logs it; that is not a failure.

| Mod | Version | LinuxServer zip sha256 | Folder |
|---|---|---|---|
| [SML](https://ficsit.app/mod/SML) (mod loader) | 3.12.1 | `57dafd3997c969cb073f09f3b0248dfa9c392b09c1a65b09221680d1093e3cdc` | `FactoryGame/Mods/SML/` |
| [InfiniteNudge](https://ficsit.app/mod/InfiniteNudge) | 3.1.0 | `e00d0a4e8a8753764582dd5cb70f3a82fb3dfbc2e2cfe09a168405a119bbcc41` | `FactoryGame/Mods/InfiniteNudge/` |
| [SkyUI](https://ficsit.app/mod/SkyUI) (time and weather) | 1.0.18 | `9f3bd9230d6425e3f213c36c8a5c8f1fa0ee7f9d240d2d49251d992e80beac37` | `FactoryGame/Mods/SkyUI/` |
| [InfiniteZoop](https://ficsit.app/mod/InfiniteZoop) | 1.11.3 | `3a3108d3cc74752e30b87084fe368752959cb605116f133323be1054da220b6f` | `FactoryGame/Mods/InfiniteZoop/` |
| [Quick Blueprint](https://ficsit.app/mod/BlueprintHighlighted) | 1.10.0 | `f8cce0a0aee233388ee5a18598f40069fb6397b5f73813b98b91a05d91401a61` | `FactoryGame/Mods/BlueprintHighlighted/` |

The full path is `/mnt/appdata/satisfactory-gamefiles/FactoryGame/Mods/`. SML, SkyUI,
InfiniteZoop and Quick Blueprint are marked "required on remote", so **every player
needs those four** in their own game (Satisfactory Mod Manager), and InfiniteNudge too
to use it. InfiniteNudge itself is not required on remote. steamcmd's `validate` on
each start leaves `Mods/` alone (checked 2026-12-16). On 2027-01-01 the installed files
of SkyUI, InfiniteZoop and Quick Blueprint matched their LinuxServer zips file for file,
and the mod loader listed all five.

**SkyUI: use only the time controls.** Its weather buttons crash the game since game
update 1.2.4 (owner report).

**Add or update a mod.** Make a save and have everyone leave first. The ficsit docs
recommend Satisfactory Mod Manager or ficsit-cli for servers; these steps are the
by-hand version used here, so nothing on the host needs an SFTP server.

1. On ficsit.app, find the version that supports the server's game build. Download
   its **LinuxServer** zip and compare its sha256 with the one ficsit.app lists.
2. The zip holds the mod's files without a top folder. Unzip it into a folder named
   after the mod reference, copy that to `FactoryGame/Mods/`, and set the owner to
   `1000:1000`.
3. Run `sudo docker restart satisfactory`, then check the log:
   `sudo docker logs --since 10m satisfactory 2>&1 | grep -a LogSatisfactoryModLoader`.
   It shows `Version check passed successfully! Game Changelist: <build>`, then
   `List of loaded mods:` with each mod and its version.
4. Update this table in the same PR as anything else you change.

**Before a game-patch restart.** Check on ficsit.app that all five mods (SML,
InfiniteNudge, SkyUI, InfiniteZoop, Quick Blueprint) have a version that supports the
new game build. A restart pulls the patch whether or not the mods support it. The
version checks only enforce a minimum game build (SML's own check, and each mod's
`GameVersion`: SkyUI `>=491125`, InfiniteZoop and Quick Blueprint `>=520140`), so a mod
that is too old still passes and may crash after it. If SML itself moves to a new minor
version, the other four need releases that accept it (today they ask for `^3.12.0` or
`^3.12.1`). Players need the same versions of the four required-on-remote mods. If a
mod is not ready, wait, or disable the mods for a while. None of this has been tried
on a game patch yet (untested).

**Disable or remove.** Renaming the `Mods` folder disables all five at once; to drop
one, move only its folder (for example `Mods/SkyUI`) out of `Mods/` instead. Then
restart:

```bash
ssh kdkadmin@192.168.191.20 'sudo mv /mnt/appdata/satisfactory-gamefiles/FactoryGame/Mods \
  /mnt/appdata/satisfactory-gamefiles/FactoryGame/Mods.disabled && sudo docker restart satisfactory'
```

A world saved with a mod that adds buildings will not load without that mod.
InfiniteNudge adds none: it changes how pieces are placed, rotated and scaled.
Whether scaled pieces keep their size with the mod removed is not tested. Whether
SkyUI, InfiniteZoop or Quick Blueprint add anything a save depends on is not checked:
loading the save without them, and players joining a server that has them removed,
are **untested**.
Make a save first and keep the renamed folder, so putting it back is a rename and a
restart.

## Verify

```bash
ssh kdkadmin@192.168.191.20 'sudo docker ps --filter name=satisfactory --format "{{.Names}} {{.Status}}"'
# satisfactory Up ... (healthy)
```

From a player PC (PowerShell: `curl.exe`). The name answers `192.168.191.20` in the
house and the home public address outside, so the same command run by a friend
outside proves the forward:

```bash
curl -k -s -X POST https://satisfactory.kmkdp.com:7777/api/v1 -H 'Content-Type: application/json' \
  -d '{"function":"HealthCheck","data":{"clientCustomData":""}}'
# {"data":{"health":"healthy",...}}
```

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| LAN PC: Server Manager times out, container healthy | gateway blocks the PC's network → DMZ | UniFi allow: that network → `192.168.191.20` udp+tcp 7777, tcp 8888; record it in [network](../network.md) |
| Friends cannot connect, LAN works | WAN forward missing or wrong, or the public name no longer resolves | check the two UniFi forwards, that the Cloudflare `satisfactory` CNAME (DNS only) still exists, and that UniFi's DDNS entry is updating; the `curl` above from outside must answer |
| `health: starting` for a long time | first start / update still downloading | `sudo docker logs -f satisfactory` |
| Exits at start: "CPU model ... will cause Satisfactory to crash" | VM CPU shows as generic QEMU | dmz-01 reports `Intel Core Processor (Broadwell)`, which passes; check the VM's CPU mode was not changed |
| Exit 137, world lost since last autosave | OOM at `mem_limit` (late-game save) | check host memory first (`free -g`; Jellyfin and Immich share it), then raise `mem_limit` |
| Save will not load, version error | save is from a newer or Experimental build | `STEAMBETA: "true"`, or wait for the stable update |
| Bad save loaded | — | each start copies `saved/server` to `/opt/kdk-lab/satisfactory/backups/<date>/` if it changed (3 kept, [Backups](#backups)); the game keeps 5 rotating autosaves; older worlds are in the nightly `backup-dmz` copy and offsite |
| Server must go private again | — | delete the two UniFi forwards and the Cloudflare `satisfactory` CNAME (never the dynamic-DNS name it points to, which other remote access may use); the stack keeps running for the LAN |
| Players get "version mismatch" after a game patch | the server updates only on container start | check SML supports the new build ([Mods](#mods)), then `sudo docker restart satisfactory` (steamcmd updates, then the game starts) |
| A player without mods cannot join | SML, SkyUI, InfiniteZoop and Quick Blueprint are required on both sides | the player installs them with Satisfactory Mod Manager, same versions as the [Mods](#mods) table (and InfiniteNudge to use it) |
| Server crashes or exits after the `LogSatisfactoryModLoader` lines following a patch | SML does not support the new game build (its version check only enforces a minimum) | disable the mods ([Mods](#mods)), restart, and wait for an SML update |
| Deploy fails at `pre_deploy: /mnt/appdata is not mounted` | appdata NFS down; the guard stops steamcmd filling the root disk | `findmnt /mnt/appdata`; see [[kdk-dkr-dmz-01]] storage map |
| Pushover "kdk container down: kdk-dkr-dmz-01" / "satisfactory exited (code 130) on … and did not restart within 90s" | a clean SIGINT stop (exit 130) that stayed down; a recreate does not page | if the server should be up: `sudo docker logs --tail 50 satisfactory`, then start it. A page without "did not restart" is a crash |
