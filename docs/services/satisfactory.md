---
title: Satisfactory
host: kdk-dkr-04
stack: satisfactory
tier: internal
status: new
storage: yes
secrets: [satisfactory-admin]
updated: 2026-12-11
tags: [homelab/service, tier/internal, status/new, games]
---

# Satisfactory dedicated server

A Satisfactory game server for the household, LAN only. Players add it in the
in-game **Server Manager** by address. It has no web UI, no Traefik route and no
`*.kmkdp.com` name.

**Related:** [[kdk-dkr-04]] · [[backups]]

## At a glance

| Field | Value |
|---|---|
| Connect | Server Manager → Add Server → `10.1.20.22`, port `7777` |
| Host | [[kdk-dkr-04]] |
| Stack | `stacks/satisfactory`, image `robtme/satisfactory-server` (pinned, Renovate) |
| Ports | `7777/udp` game, `7777/tcp` HTTPS API, `8888/tcp` messaging, on `10.1.20.22` only |
| Saves | `/opt/kdk-lab/satisfactory/saved/server/`: in the nightly `backup-collect` pull, so saves go offsite |
| Game files | `/var/cache/kdk-lab/satisfactory-gamefiles` (~9 GB, re-downloadable, not backed up) |
| Admin | admin password in `kdk-ops/satisfactory-admin`, set when the server is claimed in-game |
| Updates | every container start runs steamcmd, so a restart updates the game |
| Blast radius | the game only |

## First start and claim

The first start downloads the game (~9 GB, several minutes); the container is
`health: starting` until the server answers. Then claim it straight away (an
unclaimed server can be claimed by anyone on the LAN).

1. Create the admin password item (owner, laptop):

   ```bash
   env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-ops --category password \
     --title satisfactory-admin --generate-password='letters,digits,24'
   ```

   If players should need a join password, also create
   `satisfactory-join` the same way.
2. In the game: **Server Manager → Add Server**, address `10.1.20.22`, port
   `7777`. Accept the self-signed certificate.
3. Claim: enter a server name and the admin password from
   `kdk-ops/satisfactory-admin` (and the join password, if any, under Server
   Settings).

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
scp MyFactory.sav kdkadmin@10.1.20.22:/tmp/
ssh kdkadmin@10.1.20.22 'sudo install -o 1000 -g 1000 -m 640 /tmp/MyFactory.sav \
  /opt/kdk-lab/satisfactory/saved/server/ && rm /tmp/MyFactory.sav'
```

Then Server Manager → Manage Saves → pick it → **Load**. If it is not listed,
`sudo docker restart satisfactory` and look again.

A save from the **Experimental** branch needs `STEAMBETA: "true"` in the compose
file. A **modded** save needs the same mods on the server
([modding docs](https://docs.ficsit.app/satisfactory-modding/latest/ForUsers/DedicatedServerSetup.html)).

## Verify

```bash
ssh kdkadmin@10.1.20.22 'sudo docker ps --filter name=satisfactory --format "{{.Names}} {{.Status}}"'
# satisfactory Up ... (healthy)
```

From a player PC (PowerShell: `curl.exe`), proving the path through the gateway:

```bash
curl -k -s -X POST https://10.1.20.22:7777/api/v1 -H 'Content-Type: application/json' \
  -d '{"function":"HealthCheck","data":{"clientCustomData":""}}'
# {"data":{"health":"healthy",...}}
```

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| Server Manager times out, container healthy | gateway blocks the player's VLAN → VLAN 20 | UniFi allow: player network → `10.1.20.22` udp+tcp 7777, tcp 8888; record it in [network](../network.md) |
| `health: starting` for a long time | first start / update still downloading | `sudo docker logs -f satisfactory` |
| Exits at start: "CPU model ... will cause Satisfactory to crash" | VM CPU shows as generic QEMU | dkr-04 is `HOST-MODEL` (`Intel Core Processor (Broadwell)`), which passes; check the VM's CPU mode was not changed |
| Exit 137, world lost since last autosave | OOM at `mem_limit` (late-game save) | raise `mem_limit` in the compose file (host has 32 GiB) |
| Save will not load, version error | save is from a newer or Experimental build | `STEAMBETA: "true"`, or wait for the stable update |
| Bad save loaded | — | each start copies `saved/server` to `/opt/kdk-lab/satisfactory/backups/<date>/` (10 kept); the game keeps 5 rotating autosaves |
