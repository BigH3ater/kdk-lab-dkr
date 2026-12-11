---
title: Satisfactory
host: kdk-dkr-dmz-01
stack: satisfactory
tier: dmz
status: new
storage: yes
secrets: [satisfactory-admin, satisfactory-join]
updated: 2026-12-11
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
| Game files | `/var/cache/kdk-lab/satisfactory-gamefiles` (~9 GB, re-downloadable, not backed up) |
| Passwords | `kdk-ops/satisfactory-admin` (admin), `kdk-ops/satisfactory-join` (players) |
| Updates | every container start runs steamcmd, so a restart updates the game |
| Containment | runs as uid 1000, no capabilities; DOCKER-USER drops anything it opens toward private addresses, so it reaches only the internet |
| Blast radius | the game only |

## First start, claim, then open the port

Order matters: an unclaimed server can be claimed by **anyone who reaches it**.
Claim it from the LAN first; open the WAN forward last.

1. After the merge, wait for the deploy. The first start downloads the game
   (~9 GB, several minutes) and the container shows `health: starting` until the
   server answers.
2. Create both password items (owner, laptop):

   ```bash
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-ops --category password \
     --title satisfactory-admin --generate-password='letters,digits,24'
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-ops --category password \
     --title satisfactory-join --generate-password='letters,digits,16'
   ```

3. In the game, from a PC in the house: **Server Manager → Add Server**,
   `192.168.191.20`, port `7777`. Accept the self-signed certificate. Claim it with
   a server name and the `satisfactory-admin` password.
4. Server Settings → set the player (join) password to `satisfactory-join`. Do
   not skip this: the server is public.
5. Restore the save (next section) and check the world loads.
6. UniFi → Port Forwarding: forward WAN udp+tcp `7777` and tcp `8888` to
   `192.168.191.20`. Then mark row 7 of the [network checklist](../network.md)
   done in a PR. Friends connect to the home public address, port `7777`, with
   the join password.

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
