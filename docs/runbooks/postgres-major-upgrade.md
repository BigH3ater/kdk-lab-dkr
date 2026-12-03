---
title: PostgreSQL major upgrade (current major → next)
tags: [homelab/process, postgres, komodo, backups]
updated: 2026-12-02
---

# PostgreSQL major upgrade (current major → next)

A PostgreSQL **major** bump is never an in-place tag change: the on-disk cluster
format changes between majors, so starting a `<NEXT>` server on a `<CUR>` data
directory fails with `database files are incompatible with server` and the
container **crash-loops**. Because a merge to `main` deploys within 15 minutes
through `gitops-sync` and **any image-string change recreates the container**
([[komodo-gitops]]), a bare tag bump on a DB server is a planned outage waiting
to happen. This runbook does the migration as a **logical dump → fresh init →
restore**, per stack, in an attended window, driven by
[`scripts/pg-major-migrate.sh`](../../scripts/pg-major-migrate.sh).

Version-generic: `<CUR>` is the major the servers run now, `<NEXT>` the target.
History: 16 → 18 (2026-10/11); 18 → 19 on 2026-12-02, all four stacks in one
attended window with this script, row counts identical on every table. All four
DB servers run **19** today.

**Scope.** Four stacks own a PostgreSQL *server* that this runbook migrates:

| Stack | Host | DB container / compose service | db / user | Data dir (host) | Stack network | pgdump dir (host) |
|---|---|---|---|---|---|---|
| [[jellystat]] | kdk-dkr-01 `10.1.20.20` | `jellystat-db` / `jellystat-db` | `jfstat` / `jellystat` | `/opt/kdk-lab/jellystat/postgres` | `jellystat_default` | `/mnt/backup/dkr/kdk-dkr-01/pgdump/` |
| [[tandoor]] | kdk-dkr-dmz-01 `192.168.191.20` | `tandoor-db` / `db` | `tandoor` / `tandoor` | `/opt/kdk-lab/tandoor/postgres` | `tandoor_default` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump/` |
| [[wger]] | kdk-dkr-01 `10.1.20.20` | `wger-db` / `db` | `wger` / `wger` | `/opt/kdk-lab/wger/postgres` | `wger_backend` | `/mnt/backup/dkr/kdk-dkr-01/pgdump/` |
| [[identity]] | kdk-dkr-dmz-01 `192.168.191.20` | `authelia-postgres` / `postgres` | `authelia` / `authelia` | `/opt/kdk-lab/identity/postgres` | `identity_default` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump/` |

App services (stopped before the dump, started only after the counts match):
jellystat `jellystat`; tandoor `web`; wger `web celery_worker celery_beat
powersync`; identity `authelia`. Password `.env` keys: `POSTGRES_PASSWORD`
(jellystat, tandoor), `WGER_POSTGRES_PASSWORD`, `AUTHELIA_POSTGRES_PASSWORD`.
Clone (compose project dir) on each host: `/opt/kdk-lab/stacks/<stack>/stacks/<stack>`.
All of this is in the script's `case` block; change it there if a stack moves.

**Order (low blast radius first):** `jellystat` → `tandoor` → `wger` →
`identity`. Finish and verify each stack before the next; identity always last.

> **Immich is out of scope.** `stacks/immich` runs
> `ghcr.io/immich-app/postgres:14-vectorchord…`, pinned to Immich's own release
> compose with Renovate bumps disabled ([[komodo-gitops]] §Dependency updates).
> It tracks Immich's upstream DB, not the community postgres major.

**Why logical dump/restore (not `pg_upgrade`).** A dump → restore rebuilds every
index on the new server, so a glibc/ICU **collation-version** change between
alpine base images cannot silently corrupt text indexes. It is also the only
method that works cleanly across the container recreate that GitOps forces.

---

## 0. Before the window

- **Read the target major's release notes** ("Migration to Version N") and check
  each stack's compose for anything they touch (`command:` GUCs, auth, extensions).
  For 19: MD5 auth warns (the images use scram-sha-256), RADIUS removed (unused),
  `max_locks_per_transaction` default 64 → 128 (nobody sets it), and pre-19 dumps
  with `standard_conforming_strings=off` don't load, hence **dump with the
  target-major client** (the script does). wger is the only stack with a
  `command:`.
- **Stack PRs.** One small PR per stack (one `compose.yaml`): db image →
  `<NEXT>` alpine, digest-pinned (tandoor keeps `docker.io/`), **keep
  `PGDATA: /var/lib/postgresql/data`**. PG18+ images default `PGDATA` to
  `/var/lib/postgresql/<major>/docker` with `VOLUME /var/lib/postgresql`;
  without the pin the server `initdb`s an empty cluster in an anonymous volume
  and the app comes up on a blank DB — silent data loss. Check the new image's
  `Env` with `docker buildx imagetools inspect postgres:<tag>` on the laptop.
- **Follow-up PR** (merge after all stacks verify, **before the 03:20 nightly
  dumps**): backup-* pg_dump sidecars → the same `<NEXT>` image, Renovate hold
  lifted ([Renovate rules](#renovate-rules)), this page + service pages.
- **Hold every `komodo/resources.toml` merge during the window.** A
  resources.toml change makes `deploy-changed` redeploy every stack that is not
  at HEAD — which would start a parked stack on the old image against its empty
  data dir.
- **Komodo API key reachable on kdk-dkr-01.** Identity's Authelia is stopped
  during its window and `komodo.kmkdp.com`'s UI sits behind Authelia, so all
  deploys go through the API on dkr-01 (step 3). Rehearse it once with the
  read-only `GetStack` variant before the first stack (expect `HTTP 200`). The
  rehearsal also **pre-pulls `curlimages/curl:8.10.1`**: identity's window must
  not depend on Docker Hub.
- **Get the script onto each host** (laptop → host):
  `scp scripts/pg-major-migrate.sh kdkadmin@<host>:` (both hosts).
- **A recent nightly dump exists** for each stack (independent fallback if the
  window's own dump goes wrong). Names follow the sidecar: `jellystat-*`,
  `tandoor-*`, `wger-*`, `authelia-*`.
  ```bash
  ssh kdkadmin@<host> 'sudo -n ls -lt <dumpdir>/<name>-*.sql.gz | head -1'   # today's or last night's, not tiny
  ```
- **Rehearse read-only (phase T)** on each stack while everything is up: the new
  client connects with the de-quoted password and counts rows per table (written
  to `/root/pg<NEXT>-<stack>/test-<date>.txt`).
  ```bash
  ssh kdkadmin@<host> 'sudo -n sh pg-major-migrate.sh <stack> T <YYYY-MM-DD> <image@digest>'   # PART-T-OK
  ```
- **Announce.** For identity, tell the household SSO is down (it was ~2 min on
  2026-12-02).

Timings on 2026-12-02: phase A well under a minute per stack (tiny DBs); about
2–3 minutes per stack from the PR merge to `PART-B-OK`.

---

## The per-stack sequence

Use the **same date argument** for A and B (it names the dump
`<db>-pre<NEXT>-<date>.dump` and the parked dir `<datadir>.pg<CUR>-<date>`). It
is literal on purpose: the hosts may be on UTC, where `date +%F` rolls over at
18:00 CT. Work files (row counts) land in `/root/pg<NEXT>-<stack>/` on the host.

### 1. Phase A — freeze, count, dump, park (on the stack's host)

```bash
ssh kdkadmin@<host> 'sudo -n sh pg-major-migrate.sh <stack> A <YYYY-MM-DD> <image@digest>'
```

What it does, in order:

1. Reads the running major (`<CUR>`). Refuses with **exit 3, nothing touched**,
   if the server is already on `<NEXT>` or the parked dir already exists.
2. **Stops the app services first** (the db stays up), so nothing is written
   after the snapshot.
3. **Row-count snapshot**: an exact `count(*)` per base table (via
   `query_to_xml`/`xpath`), schema `powersync` excluded → `before.txt`.
4. **Dumps with the `<NEXT>` client** (`pg_dump -Fc`, wger with
   `--exclude-schema=powersync`) into the pgdump dir.
5. **Checks the dump**: `pg_restore --list` must have at least as many
   ` TABLE DATA ` entries as there are tables. If not, it restarts the apps,
   parks nothing, and exits 4.
6. Stops the db service, `mv`s the data dir to `<datadir>.pg<CUR>-<date>` (never
   deleted — it is the rollback), creates an empty dir, and `chown 70:70` for
   tandoor and identity (their db runs `user: "70:70"`; jellystat and wger run the
   root entrypoint, which chowns the fresh dir itself).

Ends with `PART-A-OK <stack>` and writes the marker
`/root/pg<NEXT>-<stack>/phase-a-done` (the date), which phase B requires.
The stack is down; for identity, SSO is down.

**If A exits non-zero after stopping the apps** it prints `PHASE A ABORTED`:
- exit 4 (dump check failed): it already restarted the apps; nothing is parked.
- any other failure **before** `== stop db + park` was printed: nothing is
  parked, the db is up, the apps are stopped. Restart them:
  `cd <clone> && sudo docker compose up -d <apps>`, then investigate.
- a failure **after** `== stop db + park`: use [Rollback](#rollback), before the merge.

### 2. Owner merges the stack PR

Nothing else. Do **not** use the Komodo UI Deploy button: a full-stack deploy
would start the app on an empty DB.

### 3. Deploy only the db service, through the Komodo API (on kdk-dkr-01)

Komodo Core runs on kdk-dkr-01; calling it on `127.0.0.1:9120` inside the
`komodo-core-1` network namespace bypasses Traefik and Authelia, so it works
while identity is down. The key pair comes from `op://kdk-ops/komodo-api-rw`
(fields `key` / `secret`), read on the host with the Connect token in
`/etc/komodo/op.env`, and goes to curl on stdin (`-H @-`), never on a command
line or the screen.

**On kdk-dkr-01 as kdkadmin (`ssh kdkadmin@10.1.20.20`)**

```bash
S=<stack>; SVC=<db compose service>     # jellystat-db | db (tandoor) | db (wger) | postgres (identity)
EP=execute; BODY='{"type":"DeployStack","params":{"stack":"'"$S"'","services":["'"$SVC"'"]}}'
# full-stack deploy (rollback, or the final HEAD deploy):
#   EP=execute; BODY='{"type":"DeployStack","params":{"stack":"'"$S"'"}}'
# read-only rehearsal (§0):
#   EP=read;    BODY='{"type":"GetStack","params":{"stack":"'"$S"'"}}'
sudo env EP="$EP" BODY="$BODY" sh -c '. /etc/komodo/op.env &&
  K=$(op read op://kdk-ops/komodo-api-rw/key) && X=$(op read op://kdk-ops/komodo-api-rw/secret) &&
  [ -n "$K" ] && [ -n "$X" ] || { echo "op read failed: no Komodo API key; STOP"; exit 1; }
  printf "X-Api-Key: %s\nX-Api-Secret: %s\n" "$K" "$X" |
  docker run --rm -i --network container:komodo-core-1 curlimages/curl:8.10.1 -sS -o /dev/null -w "HTTP %{http_code}\n" -H @- -H "Content-Type: application/json" "http://127.0.0.1:9120/$EP" -d "$BODY"'   # no-sudo-ok: runs as root inside sudo sh -c
```

Expect **`HTTP 200`**. Anything else (401: key; 500: Komodo) means nothing was
deployed: fix and rerun before phase B. The response body is discarded (a
`GetStack` body carries the stack config). Komodo pulls HEAD into the clone,
re-renders `.env`, and deploys the db service only. The `<NEXT>` server
`initdb`s into the empty dir; **the app never starts on the empty DB**.

### 4. Phase B — restore, recount, start (on the stack's host)

```bash
ssh kdkadmin@<host> 'sudo -n sh pg-major-migrate.sh <stack> B <YYYY-MM-DD> <image@digest>'
```

0. **Guard, before any docker call:** refuses (exit 3) unless phase A's marker
   holds the same date, the `pre<NEXT>-<date>` dump exists, and the parked
   `<datadir>.pg<CUR>-<date>` exists. B DROPs the database, so a stray or
   repeated B must stop here; the marker is renamed to `phase-b-done-<date>` when
   B finishes. Tested offline by `scripts/tests/test_pg_major_migrate.sh`.
1. Keeps the apps stopped and waits (up to ~2 min) for a `<NEXT>.x` server, then
   refuses (exit 3, nothing dropped) if `<db>` already has tables — a fresh
   initdb has none.
2. **wger:** drops every replication slot on db `wger` in the fresh cluster
   (else `DROP DATABASE` fails).
3. `DROP DATABASE … WITH (FORCE)` + `CREATE DATABASE … OWNER <user>`, then
   `pg_restore --no-owner --no-acl --exit-on-error`.
4. **Recounts** and `diff`s against `before.txt`: must be identical. On any
   difference it exits 6 **with the apps still stopped** → roll back.
5. Starts the apps. **wger:** then `manage.py setup-powersync-storage` (recreates
   the `powersync_storage` role + schema) and restarts `wger-powersync`, which
   re-replicates from scratch; the apps resync. If that step fails (e.g.
   `wger-web` not up yet) B exits 7 **after** the data is restored and the apps
   started; when `wger-web` is healthy, run by hand on 10.1.20.20:
   `sudo docker exec wger-web python3 manage.py setup-powersync-storage && sudo docker restart wger-powersync`.

Ends with `COUNTS MATCH (<n> tables)` and `PART-B-OK <stack>`.

### 5. Verify

```bash
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> postgres --version'          # <NEXT>.x
ssh kdkadmin@<host> 'sudo -n docker ps --filter name=<dbc> --format "{{.Names}} {{.Image}} {{.Status}}"'

# jellystat
curl -s -o /dev/null -w '%{http_code}\n' https://jellystat.kmkdp.com/   # 302→sso; dashboard shows history after login
# tandoor
curl -s -o /dev/null -w '%{http_code}\n' https://recipes.kmkdp.com/     # 200/302; recipes + meal plan present
# wger
ssh kdkadmin@10.1.20.20 'sudo -n docker ps --filter name=wger- --format "{{.Names}} {{.Status}}"'   # all healthy
ssh kdkadmin@10.1.20.20 'sudo -n docker logs wger-powersync --since 5m 2>&1 | grep -iE "error|replicat" | tail -5'
# identity
curl -s https://sso.kmkdp.com/api/health                                # {"status":"OK"}
# log in at sso.kmkdp.com with an existing user + TOTP, then load one gated app
# (e.g. https://radarr.kmkdp.com/) to confirm ForwardAuth.
```

Then run a full-stack **Deploy** (UI, or the step-3 call with the full-stack
`BODY` while SSO is down) so Komodo records the stack at HEAD; it is a no-op for
the already-running services.

### 6. Clean up (after a retention window)

Keep `<datadir>.pg<CUR>-<date>` and the `pre<NEXT>` dump until the service has
run clean for a few days. The parked dirs don't match the backup rsync's
`--exclude '<stack>/postgres'`, so the cold cluster is copied to the NAS nightly
until removed (harmless). No `rm -f`:

```bash
ssh kdkadmin@<host> 'sudo -n du -sh <datadir>.pg<CUR>-<date>'   # confirm it is the old one
ssh kdkadmin@<host> 'sudo rm -r <datadir>.pg<CUR>-<date>'
```

---

## Rollback

The old cluster is untouched at `<datadir>.pg<CUR>-<date>` until cleanup.

**Phase A failed before parking** (no `== stop db + park` line): only the apps
are stopped. `cd /opt/kdk-lab/stacks/<stack>/stacks/<stack> && sudo docker compose up -d <apps>`.

**Before the stack PR is merged** (phase A done, or A failed after parking):

**On `<host>` as kdkadmin (`ssh kdkadmin@<host>`)**

```bash
cd /opt/kdk-lab/stacks/<stack>/stacks/<stack>
sudo rmdir <datadir>                         # the new, still-empty dir
sudo mv <datadir>.pg<CUR>-<date> <datadir>
sudo docker compose up -d                    # old image: <CUR> starts on its own cluster
```

**After the merge** (phase B failed, counts differ, or the app misbehaves):

**On `<host>` as kdkadmin (`ssh kdkadmin@<host>`)**

```bash
cd /opt/kdk-lab/stacks/<stack>/stacks/<stack>
sudo docker compose stop <apps> <dbsvc>
sudo mv <datadir> <datadir>.pg<NEXT>-failed-<date>
sudo mv <datadir>.pg<CUR>-<date> <datadir>
```

Then the owner merges a revert of the stack PR, and you deploy the **whole
stack** with the step-3 call and
`EP=execute; BODY='{"type":"DeployStack","params":{"stack":"'"$S"'"}}'`
(identity included — SSO is still down). Before a later retry, remove
`/root/pg<NEXT>-<stack>/phase-a-done` so a stale B can't run. Until the revert deploys, a `<NEXT>` server pointed at the old dir
refuses to start ("incompatible"), so nothing is damaged. For identity, the
storage key still matches the original DB; for wger, the old cluster still holds
PowerSync's slot + storage.

---

## Renovate rules

- The **DB-server rule** (`stacks/{identity,jellystat,tandoor,wger}/**`,
  `matchUpdateTypes: [major]`, `enabled: true`) keeps postgres majors behind the
  global majors rule (`dependencyDashboardApproval: true`). Update its
  description after each window.
- The **backup-* pg_dump client** rule lets client majors through without
  approval. While the servers are on `<CUR>` and `<NEXT>` is out, hold the client
  with an `allowedVersions: "<<NEXT>"` rule (as PR #595 did for 19), and lift it
  in the follow-up PR. A `<CUR>` client cannot dump a `<NEXT>` server, so the
  follow-up must merge before the 03:20 nightly run.
- Leave Immich's `ghcr.io/immich-app/postgres` rule as-is.

---

## Gotchas recap

- **PGDATA pin** on every db service, every major.
- **Never start a new major on the old dir**, and never let the app start on the
  empty new cluster: park in phase A, deploy **only the db service** in step 3.
- **Hold `komodo/resources.toml` merges** during the window (deploy-changed would
  start parked stacks on the old image with an empty dir).
- **Komodo UI is behind Authelia**: deploy through the API on dkr-01.
- **Dump with the target-major client** (mandatory for 19+).
- **Quoted `.env` values**: op inject writes `KEY="value"` and
  `docker run --env-file` keeps the quotes (the nightly sidecars are fine because
  compose interpolation strips them). The script's client strips them.
- **`user: "70:70"` db services need the fresh dir chowned 70:70** (tandoor,
  identity).
- **wger / PowerSync:** exclude schema `powersync`, drop the slots before
  `DROP DATABASE`, then `setup-powersync-storage` + restart.
- **Authelia key↔DB pairing.** Do not rotate the storage key in the window.
- **jellystat logs `database "jellystat" does not exist`** at every start. It
  predates the migration and is harmless (something connects with the user name as
  the db name); don't chase it during a window.
- **Nightly dumps at 03:20** use the backup sidecars' client. Merge the follow-up
  PR before then and check the next morning's dump sizes: `pg_dump | gzip` has no
  pipefail, so a failed dump still writes a small, valid `.sql.gz`.
