---
title: Satisfactory
host: kdk-dkr-dmz-01
stack: satisfactory
tier: dmz
status: new
storage: yes
secrets: [satisfactory-admin, satisfactory-join]
updated: 2026-12-12
tags: [homelab/service, tier/dmz, status/new, games]
---

# Satisfactory dedicated server

A Satisfactory game server on the DMZ host, public through a UniFi WAN port
forward so friends outside the house can join. Players add it in the in-game
**Server Manager** by address. It has no web UI, no Traefik route and no
`*.kmkdp.com` name. Game traffic is UDP, so the Cloudflare tunnel cannot carry it.

**Related:** [[kdk-dkr-dmz-01]] · [[backups]] · [[network]]

## At a glance

| Field | Value |
|---|---|
| Connect (LAN) | Server Manager → Add Server → `192.168.191.20`, port `7777` |
| Connect (internet) | the home public address, port `7777` (never written in this repo) |
| Host | [[kdk-dkr-dmz-01]] |
| Stack | `stacks/satisfactory`, image `robtme/satisfactory-server` (pinned, Renovate) |
| Ports | `7777/udp` game, `7777/tcp` HTTPS API, `8888/tcp` messaging, on `192.168.191.20` only |
| WAN forward | UniFi: udp+tcp `7777`, tcp `8888` → `192.168.191.20` (network checklist row 7) |
| Saves | `/opt/kdk-lab/satisfactory/saved/server/`: in the nightly `backup-dmz` copy, so saves go offsite |
| Game files | `/mnt/appdata/satisfactory-gamefiles` (appdata NFS, ~2 GB, re-downloadable, not in backup-dmz; kept off the 59 GB root disk). The appdata snapshots keep the blocks each game patch replaces; if that grows, give it a child dataset with no snapshots |
| Passwords | `kdk-cluster/satisfactory-admin` (admin), `kdk-cluster/satisfactory-join` (players); rendered into `.env` so the image claims the server itself on first start |
| Updates | every container start runs steamcmd, so a restart updates the game |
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
   done in a PR. Friends connect to the home public address, port `7777`, with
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
file. A **modded** save needs the same mods on the server
([modding docs](https://docs.ficsit.app/satisfactory-modding/latest/ForUsers/DedicatedServerSetup.html)).

## Verify

```bash
ssh kdkadmin@192.168.191.20 'sudo docker ps --filter name=satisfactory --format "{{.Names}} {{.Status}}"'
# satisfactory Up ... (healthy)
```

From a player PC (PowerShell: `curl.exe`). Use `192.168.191.20` in the house; a
friend outside uses the public address, which proves the forward:

```bash
curl -k -s -X POST https://192.168.191.20:7777/api/v1 -H 'Content-Type: application/json' \
  -d '{"function":"HealthCheck","data":{"clientCustomData":""}}'
# {"data":{"health":"healthy",...}}
```

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| LAN PC: Server Manager times out, container healthy | gateway blocks the PC's network → DMZ | UniFi allow: that network → `192.168.191.20` udp+tcp 7777, tcp 8888; record it in [network](../network.md) |
| Friends cannot connect, LAN works | WAN forward missing or wrong | check the three forwards in UniFi; the `curl` above from outside must answer |
| `health: starting` for a long time | first start / update still downloading | `sudo docker logs -f satisfactory` |
| Exits at start: "CPU model ... will cause Satisfactory to crash" | VM CPU shows as generic QEMU | dmz-01 reports `Intel Core Processor (Broadwell)`, which passes; check the VM's CPU mode was not changed |
| Exit 137, world lost since last autosave | OOM at `mem_limit` (late-game save) | check host memory first (`free -g`; Jellyfin and Immich share it), then raise `mem_limit` |
| Save will not load, version error | save is from a newer or Experimental build | `STEAMBETA: "true"`, or wait for the stable update |
| Bad save loaded | — | each start copies `saved/server` to `/opt/kdk-lab/satisfactory/backups/<date>/` (10 kept); the game keeps 5 rotating autosaves |
| Server must go private again | — | delete the three UniFi forwards; the stack keeps running for the LAN |
| Players get "version mismatch" after a game patch | the server updates only on container start | `sudo docker restart satisfactory` (steamcmd updates, then the game starts) |
| Deploy fails at `pre_deploy: /mnt/appdata is not mounted` | appdata NFS down; the guard stops steamcmd filling the root disk | `findmnt /mnt/appdata`; see [[kdk-dkr-dmz-01]] storage map |
| Pushover "kdk container down: kdk-dkr-dmz-01" / "satisfactory exited (code 130) on … and did not restart within 90s" | a clean SIGINT stop (exit 130) that stayed down; a recreate does not page | if the server should be up: `sudo docker logs --tail 50 satisfactory`, then start it. A page without "did not restart" is a crash |
