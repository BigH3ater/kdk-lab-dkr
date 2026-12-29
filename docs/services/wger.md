---
title: wger
host: kdk-dkr-01
stack: wger
tier: internal
status: live
storage: yes
secrets: [wger-secret-key, wger-postgres, wger-powersync-storage, wger-jwt-keys, wger-admin, wger-api-jmack, wger-api-rach]
updated: 2026-12-03
tags: [homelab/stack, tier/internal, status/live]
---

# wger (wger.kmkdp.com)

Self-hosted [wger](https://wger.de) workout manager: routines pinned to weekdays,
per-set logs (weight, reps, seconds, minutes, lengths), history and stats, for both
people. Used from the **wger iOS app** (App Store, "Self-hosted" server) with offline
logging through **PowerSync**, and from the web UI. It won the exercise-tracking pilot
early (owner decision 2026-11-06) and is the household's only exercise tracker: the
in-house `/workout/` Today page, the published Workout guide and the HA per-exercise
helpers were retired ([workout-tracking-update runbook](../runbooks/workout-tracking-update.md)).

LAN + Tailscale only on **kdk-dkr-01**: no DMZ, no Cloudflare tunnel. Health content
(pain notes, history, the reasons for a plan) stays in the vault; the repo holds only
exercise names, sets, reps, start weights, rest and movement cues (owner, 2026-11-14).

**The plan** (since 2026-11-14) is one file for both people,
`stacks/home-assistant/tools/wger_plan.json`, loaded by `tools/gen_wger.py`
([runbook step 9](../runbooks/wger.md#9-load-the-plan-built-in-exercises--weekday-routines),
[plan update](../runbooks/workout-tracking-update.md)). It uses **wger's built-in exercises
only**, each named by uuid. The generator replaces each used built-in's English description
with How / Safety cues and a `Video:` line (plain address: wger has no link field). The
address is the video's page in a Jellyfin **day library** (one per person and training day; one link per
exercise, to the first day library that has it and that everyone who does it can see: jmack's
before rach's, then weekday order)
(`https://jellyfin.kmkdp.com/web/#/details?id=<item id>`, from the committed
`tools/wger_videos.json`); the plan keeps the YouTube address (a physical therapist or
certified coach channel) as the download source ([exercise-videos runbook](../runbooks/exercise-videos.md)).
`gen_wger.py --apply` stops while an exercise has no item id. The generator also adds the
Treadmill / Resistance band equipment rows. The old 71 custom `kdk-lab` exercises, their
generated images, the custom muscles and the old routines and templates are removed once
with `gen_wger.py --purge-kdk` (step 9b).

| Person | Routines, as the app lists them |
|---|---|
| jmack | Mon · Lower A, Wed · Upper A, Fri · Lower B, Sat · Upper B (nothing on Tue/Thu/Sun). Each: 30-min treadmill walk, then about nine exercises at three sets with planned weights, 60-90 s rest (30-45 s between sides on one-side moves; alternating core moves are plain sets), core last; about 49-57 min after the walk |
| rach | Mon · Strength A, Tue · Cardio, Wed · Daily parts, Thu · Strength B, Fri · Cardio, Sat · Daily parts, Sun · Daily parts (desk breaks + the day's session + evening mobility) |

Each routine has one day and the weekly schedule **off**: wger then repeats that day on
every date, so the app always shows it and its play button opens Gym mode on it (every
routine shows the calendar icon every day: go by the name). The starts are staggered one
day apart with one shared end, so the list (newest start first) reads Mon..Sun. Each
description ends with `[kdk:mon]` .. `[kdk:sun]`: the generator finds its routines by it.
jmack's descriptions carry the progression rule (all sets at the top of the range, then one
dumbbell step up, back to the bottom of the range). No templates any more.

How a day logs in gym mode (app 2.1.2): per slot one overview page, then per set a record
page (weight and reps pre-filled from the plan) followed by a rest-timer page that counts
the planned rest down. Per-side slots are doubled sets, one side per logged set (odd =
left, even = right). Seconds/Minutes items log the time in the reps field (the app has no
hold timer yet, wger-project/flutter#1134). Weights are lb; rach's profile is kg (set it to
lb in the app's settings if her logs should be in lb). A description is shared by everyone
using that exercise, so person-specific notes (Rachel's "water walking", her elevated RDL
depth) are slot comments.

**Related:** [[dashboard]] · [[identity]] · [[traefik]] · [[backups]] · runbook [wger](../runbooks/wger.md)

## At a glance

| Field | Value |
|---|---|
| Purpose | Workout routines + per-set logs + history for jmack and rach, iOS app with offline sync. jmack's four and rach's seven weekday routines from `wger_plan.json` (see above) |
| Host | [[kdk-dkr-01]] |
| Endpoint | `https://wger.kmkdp.com` (internal Traefik). Off the LAN: Tailscale (subnet router advertises 10.1.20.0/24; tailnet DNS resolves `*.kmkdp.com` split-horizon) |
| Images | `docker.io/wger/server:2.7.0` (web, celery_worker, celery_beat), `nginx:1.31.11-alpine`, `postgres:19.0-alpine`, `redis:8.12.2-alpine`, `docker.io/journeyapps/powersync-service:1.32.4`; all digest-pinned, Renovate-tracked |
| Upstream | `wger-project/docker` production compose at commit `bd7851e2` (2026-10-24), adapted to the [compose baseline](../reference/compose-baseline.md) |
| Deploy | Komodo stack `wger` (`deploy = true`, webhook; `pre_deploy` creates the bind dirs, `op inject`s `.env`, appends the nginx/PowerSync config SHAs) |
| Storage | `/opt/kdk-lab/wger/postgres` (Postgres 19), `/opt/kdk-lab/wger/media` (exercise images, uploads), `/opt/kdk-lab/wger/static` (collectstatic output, regenerable), `/opt/kdk-lab/wger/beat` (Celery beat schedule) |
| Backup | `pgdump-wger` in `backup-dkr-01`: nightly `wger-YYYY-MM-DD.sql.gz` (keeps 15) in `/mnt/backup/dkr/kdk-dkr-01/pgdump/`, PowerSync's `powersync` schema excluded (derived). `wger/postgres` and `wger/static` are excluded from the rsync; `media` and `beat` ride it. `backup-verify` pages if today's dump is missing or corrupt |
| Blast radius | No exercise logging at all (wger is the only tracker since 2026-11-06); treadmill walks too since 2026-11-08 (the HA treadmill integration is retired) |

## Auth model

```
phone / browser ──https──▶ Traefik (10.1.20.20:443)
   router wger       Host(wger.kmkdp.com)                → wger-strip-remote → forwardauth@file (Authelia two_factor, group dashboard-users) → nginx
   router wger-open  … && PathPrefix /api/ /static/ /media/ /ps/ /allauth/app/ → wger-strip-remote (no forward-auth)               → nginx
nginx (10.208.200.10) ── Remote-User/-Email/-Name only if the request came from the proxy network ──▶ gunicorn (wger-web:8000)
wger: AUTH_PROXY_HEADER=HTTP_REMOTE_USER, trusted IP = nginx; acts ONLY on /user/login → logs in (creates) the Authelia user
```

- **Web**: open `https://wger.kmkdp.com` → Authelia (password + 2FA) → wger logs you in
  as your Authelia username (`jmack`, `rach`); the account is created on first visit.
  Registration and guest users are off, mail is off.
- **iOS app**: the login opens the system browser on `/user/app-auth/`, which is behind
  Authelia, so 2FA applies; wger then hands the app a long-lived *refresh* token
  (`wger://app-auth#token=…`). The app exchanges it at
  `POST /allauth/app/v1/tokens/refresh` (allauth headless, app client) for the access
  token it then uses on `/api/` and `/ps/` (PowerSync). All three paths are outside
  forward-auth: with `/allauth/app/` behind Authelia the exchange got Authelia's 401
  and the app reported a failed login (2026-11-06). Registration is off, so the
  headless signup/login endpoints there have nothing to offer without a wger password.
- **`/api/` is not behind Authelia.** It needs a wger token, a JWT or a wger password.
  Header-created users have no usable wger password; the only password account is the
  break-glass `admin` (1Password `wger-admin`, set in runbook step 4).
- **Header spoofing**: Traefik deletes client-sent `Remote-User`, `Remote-Email`,
  `Remote-Name`, `Remote-Groups` on both routers (`wger-strip-remote`) before
  forward-auth sets them from Authelia. nginx forwards them only for requests from the
  Traefik `proxy` network (`geo` 10.208.15.0/24, checked 2026-11-06; never the rest of
  the host's 10.208.0.0/16 pool or the stack's own 10.208.200.0/24), and wger only
  trusts them from nginx's fixed address. **The trust boundary is the `proxy`
  network**: a container attached to it could talk to nginx directly and set
  `Remote-User`. That is the same exposure class as the other header-auth apps behind
  this Traefik, and no wider: containers of other stacks that are not on `proxy`
  cannot forge it.

## Treadmill auto-log (retired)

Retired 2026-11-08; walks are logged in the app (the Home Assistant auto-log
double-counted a walk the owner also logged by hand).

Scale weigh-ins (body weight, `Heart rate (scale)` and 16 engine `… (scale)` body-composition categories, five derived `… (scale est.)` ones (0.3.1), all custom except the weight) come from [scale-bridge](scale-bridge.md), with each person's API key. The ten raw `Impedance … kHz …` categories were written until 0.3.1 and no longer are (scale-bridge `SCALE_BRIDGE_WRITE_IMPEDANCE: "false"`).

## Verify

**Laptop (LAN or tailnet)**

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://wger.kmkdp.com/                       # 302 (to sso.kmkdp.com)
curl -s https://wger.kmkdp.com/api/v2/version/                                          # "2.7.0" (no Authelia on /api/)
curl -s -o /dev/null -w '%{http_code}\n' https://wger.kmkdp.com/static/                  # 403/404 from nginx (no index), not a 302 to sso
curl -s -o /dev/null -w '%{http_code}\n' -H 'Remote-User: jmack' https://wger.kmkdp.com/en/user/login   # 302 to sso (header stripped, not a login)
```

**kdk-dkr-01 (`ssh kdkadmin@10.1.20.20`)**

```bash
sudo docker ps --filter label=com.docker.compose.project=wger --format '{{.Names}}\t{{.Status}}'   # 7 x "Up ... (healthy)"
sudo docker network inspect wger_backend --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'       # 10.208.200.0/24
ls -t /mnt/backup/dkr/kdk-dkr-01/pgdump/wger-*.sql.gz | head -3                                    # dated dumps after the first night
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| A wger container restart-loops with `Read-only file system` | the image writes a path the compose file does not mount as tmpfs (read_only was not runtime-tested before the first deploy) | add the path to that service's `tmpfs:`; if it is the app tree itself, `kdk.baseline.skip: "read_only"` with the error in a comment. Same PR, regenerate nothing else |
| Web login loops back to the wger login form | wger did not accept the header: `AUTH_PROXY_TRUSTED_IPS` ≠ nginx's address, or nginx did not forward `Remote-User` | `sudo docker logs wger-web 2>&1 \| grep -i AuthProxy` (warns on an untrusted IP); `sudo docker inspect wger-nginx --format '{{(index .NetworkSettings.Networks "wger_backend").IPAddress}}'` must be `10.208.200.10`; Traefik's `proxy` subnet must equal the `geo` line in `nginx.conf` (10.208.15.0/24): `sudo docker network inspect proxy --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'`. If the proxy network was recreated on another /24, update `nginx.conf` (fails closed until then) |
| 403 from Authelia after login | the person is not in `dashboard-users`, or Authelia has not reloaded the new rule | LLDAP group; `docker inspect authelia --format '{{index .Config.Labels "kdk.config-sha"}}'` on the DMZ, else `RestartStack identity services=[authelia]` |
| CSRF failure on a form | origin not trusted | `CSRF_TRUSTED_ORIGINS=https://wger.kmkdp.com` and `X_FORWARDED_PROTO_HEADER_SET=True` (compose) |
| App: offline mode / sync never finishes | PowerSync storage not bootstrapped, or `/ps/` not reachable | runbook step 5 (`setup-powersync-storage`); `sudo docker logs wger-powersync --since 10m`; `curl -s -o /dev/null -w '%{http_code}\n' https://wger.kmkdp.com/ps/probes/liveness` (PowerSync's probe path; expect 200) |
| App shows "Not connected"; `/ps/probes/liveness` gives 502 right after a redeploy | nginx still used PowerSync's old backend address (powersync recreated, nginx not; incident 2026-11-14) | fixed in `nginx.conf` (names re-resolved every 10 s); quick fix `sudo docker exec wger-nginx nginx -s reload`. [Runbook step 15](../runbooks/wger.md#15-app-shows-not-connected-after-a-redeploy-powersync-502) |
| Exercise list empty | the upstream exercises were never loaded (the weekly sync is off) | runbook step 6 (one manual `sync-exercises`), then step 12 again |
| Barbell, Kettlebell etc. back in the equipment filter | someone ran `sync-exercises` (or turned `SYNC_EXERCISES_CELERY` back on); its equipment step re-creates every wger.de row | runbook step 12 again (idempotent) |
| `gen_wger.py` warns `wger has no equipment 'Resistance band'` | step 12 (Treadmill + Resistance band rows) not run yet | runbook step 12, then step 9 `--apply` |
| `gen_wger.py` stops: `named '…' in wger, the plan says '…'` or `no wger exercise with uuid` | a uuid in `wger_plan.json` is wrong, or someone renamed the built-in | fix the uuid/name in the plan (exerciseinfo/<id>/ shows both) |
| `gen_wger.py`: HTTP 403 on `exercise-translation/` or `exercise/` | jmack is not a wger superuser (built-in edits need a trusted account) | runbook step 7 |
| An exercise shows wger's upstream text again | someone ran `sync-exercises` (it overwrites built-in translations from wger.de) | runbook step 9 `--apply` (and step 12: the sync also restores equipment rows) |
| `gen_wger.py --check` exits 1 | the plan changed since the last load, someone edited the routine in the app, or the 17-week window ends within 28 days | run it without `--check` to read the differences, then `--apply` (runbook step 9) |
| `gen_wger.py` prints an ADMIN STEP | a repetition unit it needs (`10-ft lengths`) does not exist; REST cannot create units | run the printed `manage.py shell` one-liner on kdk-dkr-01, then re-run |
| Deploy fails `Pool overlaps with other one on this address space` | another network already took 10.208.200.0/24 | pick a free /24 in 10.208.0.0/16, change it in `compose.yaml` (network + nginx `ipv4_address` + `AUTH_PROXY_TRUSTED_IPS`) and `nginx.conf` (`geo`), one PR |
| Nightly `backup-dkr-01` fails with `network wger_backend not found` | the wger stack is down or was destroyed | deploy `wger` again; until then the whole dkr-01 stage is blocked (the pgdump job joins the network) |
| Lockout after failed logins (django-axes) | 10 failures from one client IP | wait 30 min, or `sudo docker exec wger-web python3 manage.py axes_reset` |

## Dependencies

| Needs | Why |
|---|---|
| [[traefik]] (`proxy` stack, `forwardauth@file`) | ingress + Authelia hand-off |
| [[identity]] (Authelia rule `wger.kmkdp.com`, group `dashboard-users`) | web + app login |
| [[op-connect]] | `op inject` in the pre_deploy |
| `wger.de` (internet egress from web + celery_worker) | the one-off exercise load (runbook step 6) and the weekly image sync (optional; the app works without it). The weekly exercise sync is off |
| [[backups]] (`backup-dkr-01` joins `wger_backend`) | nightly dump |

## Observability

Container logs go to Loki through Alloy (`{container="wger-web"}`, `wger-nginx`,
`wger-powersync`, `wger-celery-worker`). Traefik's access log covers the requests.
No Prometheus scrape (wger metrics and PowerSync's `:9090` are not exposed).

## Architecture

Seven containers on two stack networks plus `proxy`:

| Service | Image | Networks | Writes | read_only |
|---|---|---|---|---|
| `web` (gunicorn) | wger/server | backend, egress | `/home/wger/static`, `/home/wger/media` (binds), `/tmp` | yes + tmpfs `/tmp`, `/home/wger/.cache` (not runtime-tested) |
| `nginx` | nginx alpine | backend (10.208.200.10), proxy | `/var/cache/nginx`, `/run`, `/tmp` | yes + tmpfs (not runtime-tested) |
| `db` | postgres 19 alpine | backend | PGDATA bind | yes + tmpfs `/tmp`, `/var/run/postgresql` (baseline recipe) |
| `cache` | redis 8 alpine | backend | nothing (no persistence) | yes |
| `celery_worker` | wger/server | backend, egress | `/home/wger/media` | yes (not runtime-tested) |
| `celery_beat` | wger/server | backend | `/home/wger/beat` | yes (not runtime-tested) |
| `powersync` | journeyapps/powersync-service | backend | its storage lives in Postgres | yes (not runtime-tested) |

`wger_backend` is `internal: true` (no route out) and pinned to 10.208.200.0/24 so
nginx has a fixed address for the header trust. `egress` is pool-assigned and only web
+ celery_worker join it. PowerSync replicates from Postgres (`wal_level=logical`,
publication `powersync` from the wger migrations) into the `powersync` schema owned by
the `powersync_storage` role, and checks the app's JWT against wger's JWKS on the
backend network.

Not taken from upstream: the published port 80 (Traefik reaches nginx on `proxy`),
the redis.conf file (command-line flags instead, no persistence), the JSON nginx access
log, video sync/upload and the ingredient dump (nutrition is a later phase).

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/wger/compose.yaml` | services, env (non-secret settings in the `x-wger-env` anchor), Traefik labels |
| `stacks/wger/nginx.conf` | upstream nginx config + the Remote-* gate + `/nginx-health`; `web` and `powersync` re-resolved through Docker DNS every 10 s (`resolve`), so a recreated upstream needs no nginx reload; recreated on change via `kdk.config-sha` |
| `stacks/wger/powersync/` | `powersync.yaml` (adapted) + `sync_rules.yaml` (vendored verbatim, re-copy on a wger minor bump) |
| `stacks/wger/.env.tpl` | op refs for the six secrets below |
| `AUTH_PROXY_TRUSTED_IPS=10.208.200.10` | nginx's pinned address; keep in sync with `ipv4_address` and the `geo` block |
| `MIN_ACCOUNT_AGE_TO_TRUST=0` | lets new accounts add custom exercises at once (upstream 21 days) |
| `SYNC_INGREDIENTS_CELERY=False`, `DOWNLOAD_INGREDIENTS_FROM=None` | no ingredient dump until the nutrition phase |
| `SYNC_EXERCISES_CELERY=False` | no weekly wger.de exercise sync: its `sync_equipment` would re-create the equipment rows removed in runbook step 12 (and can rename local ones by id) |
| `stacks/home-assistant/tools/wger_plan.json` | the plan: built-ins by uuid with How / Safety / video, both people's routines (`gen_wger.py`) |
| `stacks/home-assistant/tools/wger_videos.json` | plan key → Jellyfin day-library item id (+ which library) for the `Video:` line; written by `exercise_videos.py jellyfin --apply`, committed ([exercise-videos](../runbooks/exercise-videos.md)) |

## Secret Rotation

All items in `kdk-cluster`, field `password` unless named.

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `wger-secret-key` | Django `SECRET_KEY` (sessions) | 🟢 self-service | new value, Deploy `wger`; everyone logs in again |
| `wger-postgres` | DB owner `wger`, Django + PowerSync source URI, `pg_dump` | 🟡 attended | `ALTER USER wger PASSWORD` from stdin inside `wger-db`, then Deploy `wger` and `backup-dkr-01`. Letters+digits only (URI) |
| `wger-powersync-storage` | PowerSync bucket-storage role | 🟢 self-service | new value, Deploy `wger`, re-run `setup-powersync-storage` (it updates the role password) |
| `wger-jwt-keys` (`public_key`, `private_key`) | signs API JWTs + PowerSync tokens | 🟡 attended | regenerate (runbook step 1), Deploy `wger`; both apps must log in again |
| `wger-admin` | break-glass Django `admin` | 🟢 self-service | new value, Deploy `wger`, re-run runbook step 4 |
| `wger-api-jmack`, `wger-api-rach` | per-person REST API keys (`gen_wger.py`, A4 cards) | 🟢 self-service | regenerate on the person's API-key page, `op item edit` from stdin ([runbook step 8](../runbooks/wger.md#8-api-key-per-person--1password)) |

## User Guide

- **Web**: `https://wger.kmkdp.com` on the LAN or with Tailscale on. Log in with your
  usual Authelia account; there is no separate wger password.
- **iPhone (wger app)**: on the login screen choose the self-hosted server option, enter
  `https://wger.kmkdp.com`, tap the browser login, sign in through Authelia (password +
  second factor), and the app opens logged in. Away from home turn Tailscale on first.
- **Offline**: logging works without a connection; the app syncs through PowerSync when
  it is back on the LAN or the tailnet.
