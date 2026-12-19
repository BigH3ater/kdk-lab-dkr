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
Saves keep revisions (see "Saves and restore points" below), so an older version can
be restored. The Shopping tab
lists every piece with its price, status (considering / bought / owned) and link.

**Related:** [[dashboard]] · [[identity]] · [[traefik]] · [[backups]]

## At a glance

| Field | Value |
|---|---|
| URL | https://house.kmkdp.com (internal Traefik, `forwardauth@file`). Off the LAN: Tailscale |
| Who | Authelia two_factor, group `dashboard-users` (both adults). No login of its own |
| Host | [[kdk-dkr-01]] |
| Stack | `stacks/house-planner`: `web` = `nginx:1.31.10-alpine` (static files + `/api/` proxy), `api` = local build on `python:3.12.16-slim` (stdlib + SQLite) |
| Image | `nginx:1.31.11-alpine`, `python:3.12.16-slim` |
| Data | `/opt/kdk-lab/house-planner/data` (uid 1000, mode 750): `plan.json` (the house, copied in by hand, read-only to the app) and `layouts.db` (layouts, revisions, custom catalog) |
| Backup | nightly with the rest of `/opt/kdk-lab` (`backup-dkr-01` rsync → tankz3 → Proton) |
| Secrets | none |
| Deploy | Komodo stack `house-planner` (`run_build`, webhook + poll) |
| Blast radius | the planner only; nothing depends on it |

The api trusts the `Remote-User` / `Remote-Name` headers that Authelia sets. That is
safe only because the api has no port, no Traefik router and is not on the `proxy`
network: the one way in is Traefik → forwardauth → nginx → api. Keep it that way.
One known gap, accepted: any other container on the shared `proxy` network could call
`house-planner-web:80/api/` directly with a forged `Remote-User`. That is the same
posture as the dashboard sidecars.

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
"plan.json not found" on the page = the data file is missing; "plan.json is not a
valid house-planner plan" = the file is there but broken (re-export and copy again).

## Saves and restore points

Edits autosave after 2 s. One person's autosaves share one History entry for at most
10 minutes from its first save, then a new entry starts. **Save** (or Ctrl+S) always
keeps a restore point, even when the autosave already wrote the changes: the api then
marks the newest autosave entry as a save (status "Saved (restore point)") and later
autosaves never fold into it. History → Restore appends a new entry; nothing is
rewritten.

Schema note: `revisions.started_at` (the fold window's start) was added after the
first deploy. The api adds the column on start if it is missing and fills it from
`at`; no rows change otherwise. The older code still runs against the new table.

## 3D needs WebGL 2

The 3D tab needs WebGL 2 (graphics acceleration). Without it the 3D tab shows "!"
and a help panel; Plan, layouts, saving and Shopping keep working. The panel's steps:

- Chrome / Edge: Settings → System → "Use graphics acceleration when available",
  restart; `chrome://gpu` shows WebGL 2 status.
- Firefox: `about:config` → `webgl.disabled` = false; `about:support` → Graphics.
- Safari / iOS: iOS or macOS 15+; Lockdown Mode blocks WebGL.
- Remote desktop or a VM: open it on the device itself.
- Test page: https://get.webgl.org/webgl2/ . "Try again" rebuilds the 3D view (also
  after a GPU reset, which shows the same panel).

Tests (repo root): `python3 -m unittest discover -s stacks/house-planner/api/tests`.

## Rollback

1. `git revert` the merge commit (removes the `[[stack]]`, the Authelia rule and the
   stack files).
2. Komodo → DestroyStack `house-planner` (a removed `[[stack]]` is not torn down by
   itself).
3. Komodo → RestartStack `identity` with services `[authelia]`, so the reverted access
   rule is loaded.

The data dir `/opt/kdk-lab/house-planner/data` is left in place; delete it only when
the layouts are no longer wanted.
