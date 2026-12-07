---
title: House planner
host: kdk-dkr-01
stack: house-planner
tier: internal
status: new
storage: yes
secrets: []
updated: 2026-12-06
tags: [homelab/stack, tier/internal, status/new]
---

# House planner (house.kmkdp.com)

A furniture-layout planner for the house: place sofas, beds, tables and rugs on the
floor plan, check the gaps to the walls, then look at it in 3D or walk through it.
A **layout** is a whole-house option ("Option A"); duplicate it to try "Option B".
Every save keeps a revision, so an older version can be restored. The Shopping tab
lists every piece with its price, status (considering / bought / owned) and link.

**Related:** [[dashboard]] · [[identity]] · [[traefik]] · [[backups]]

## At a glance

| Field | Value |
|---|---|
| URL | https://house.kmkdp.com (internal Traefik, `forwardauth@file`). Off the LAN: Tailscale |
| Who | Authelia two_factor, group `dashboard-users` (both adults). No login of its own |
| Host | [[kdk-dkr-01]] |
| Stack | `stacks/house-planner`: `web` = `nginx:1.31.10-alpine` (static files + `/api/` proxy), `api` = local build on `python:3.12.16-slim` (stdlib + SQLite) |
| Image | `nginx:1.31.10-alpine`, `python:3.12.16-slim` |
| Data | `/opt/kdk-lab/house-planner/data` (uid 1000, mode 750): `plan.json` (the house, copied in by hand, read-only to the app) and `layouts.db` (layouts, revisions, custom catalog) |
| Backup | nightly with the rest of `/opt/kdk-lab` (`backup-dkr-01` rsync → tankz3 → Proton) |
| Secrets | none |
| Deploy | Komodo stack `house-planner` (`run_build`, webhook + poll) |
| Blast radius | the planner only; nothing depends on it |

The api trusts the `Remote-User` / `Remote-Name` headers that Authelia sets. That is
safe only because the api has no port, no Traefik router and is not on the `proxy`
network: the one way in is Traefik → forwardauth → nginx → api. Keep it that way.

The house plan is private and never goes in this public repo; the repo has only a
made-up sample (`stacks/house-planner/sample/plan.json`).

## Update the plan

When the house model changes (laptop, in the CAD repo):

```bash
cd ~/cad/house-model && uv run --with pyyaml export_web.py      # writes web/plan.json
scp web/plan.json kdkadmin@10.1.20.20:/tmp/plan.json
ssh kdkadmin@10.1.20.20 'sudo install -o 1000 -g 1000 -m 640 /tmp/plan.json /opt/kdk-lab/house-planner/data/plan.json && rm /tmp/plan.json'
```

No restart: the api reads the file on every page load. Furniture is stored in plan
inches per level, not per wall, so layouts survive a re-export (move a piece if a
wall moved).

## Verify

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://house.kmkdp.com/      # 302 to sso.kmkdp.com
ssh kdkadmin@10.1.20.20 "sudo docker ps --filter label=com.docker.compose.project=house-planner --format '{{.Names}} {{.Status}}'"
# house-planner-web Up (healthy), house-planner-api Up (healthy)
```

In a browser: the plan draws, **3D → Walk** moves with WASD (phone: left-thumb stick).
"plan.json not found" on the page = the data file is missing.

Tests (repo root): `python3 -m unittest discover -s stacks/house-planner/api/tests`.

## Rollback

Remove the `house-planner` `[[stack]]` from `komodo/resources.toml` (or Destroy the
stack in Komodo; on the host `sudo docker compose -p house-planner down`). The data
dir is left alone; delete `/opt/kdk-lab/house-planner` only when the layouts are no
longer wanted.
