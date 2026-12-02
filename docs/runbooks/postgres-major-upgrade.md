---
title: PostgreSQL major upgrade (current major → next)
tags: [homelab/process, postgres, komodo, backups]
updated: 2026-12-02
---

# PostgreSQL major upgrade (current major → next)

A PostgreSQL **major** bump is never an in-place tag change: the on-disk cluster
format changes between majors, so starting an `<NEXT>` server on a `<CUR>` data
directory fails with `database files are incompatible with server` and the
container **crash-loops**. Because a merge to `main` deploys within 15 minutes
through `gitops-sync` and **any image-string change recreates the container**
([[komodo-gitops]]), a bare tag bump on a DB server is a planned outage waiting
to happen. This runbook does the migration as a **logical dump → fresh init →
restore**, per stack, in an attended window.

Version-generic: `<CUR>` is the major the servers run now, `<NEXT>` the target.
History: 16 → 18 (2026-10/11), 18 → 19 (2026-12-02, all four stacks in one
attended window). All four DB servers run **19** today.

**Scope.** Four stacks own a PostgreSQL *server* that this runbook migrates:

| Stack | Host | DB container | db / user | Data dir (host) | Stack network | pgdump dir (host) |
|---|---|---|---|---|---|---|
| [[jellystat]] | kdk-dkr-01 `10.1.20.20` | `jellystat-db` | `jfstat` / `jellystat` | `/opt/kdk-lab/jellystat/postgres` | `jellystat_default` | `/mnt/backup/dkr/kdk-dkr-01/pgdump/` |
| [[tandoor]] | kdk-dkr-dmz-01 `192.168.191.20` | `tandoor-db` | `tandoor` / `tandoor` | `/opt/kdk-lab/tandoor/postgres` | `tandoor_default` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump/` |
| [[wger]] | kdk-dkr-01 `10.1.20.20` | `wger-db` | `wger` / `wger` | `/opt/kdk-lab/wger/postgres` | `wger_backend` | `/mnt/backup/dkr/kdk-dkr-01/pgdump/` |
| [[identity]] | kdk-dkr-dmz-01 `192.168.191.20` | `authelia-postgres` | `authelia` / `authelia` | `/opt/kdk-lab/identity/postgres` | `identity_default` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump/` |

**Order (low blast radius first):** `jellystat` → `tandoor` → `wger` →
`identity`. Verify each stack fully before the next; several stacks can share
one attended window, but identity always goes last.

> **Immich is out of scope.** `stacks/immich` runs
> `ghcr.io/immich-app/postgres:14-vectorchord…` (VectorChord / pgvecto.rs on
> PG14), pinned to Immich's own release compose with Renovate bumps disabled
> ([[komodo-gitops]] §Dependency updates). It is **not** a stock `postgres`
> image and must track Immich's upstream DB, not the community postgres major.
> Do not touch it here.

**Why logical dump/restore (not `pg_upgrade`).** A dump → restore rebuilds every
index on the new server, so a glibc/ICU **collation-version** change between
alpine base images cannot silently corrupt text indexes — the failure mode of a
binary `pg_upgrade` or an OS libc bump. It is also the only method that works
cleanly across the container recreate that GitOps forces.

---

## 0. One-time facts and prerequisites

- **Read the target major's release notes** ("Migration to Version N") and check
  each stack's compose for anything they touch: a `command:` that sets a removed
  or renamed GUC, pg_hba / auth settings, extensions. For 19: MD5 auth now warns
  (the images use scram-sha-256), RADIUS is gone (unused),
  `max_locks_per_transaction` default 64 → 128 (nobody sets it), and pre-19
  dumps taken with `standard_conforming_strings=off` do not load (so dump with
  the 19 client, below). wger is the only stack with a `command:` (wal_level,
  memory, `max_connections`).
- **Dump with the target-major client.** The dump in step 2 is made by the
  `<NEXT>` `pg_dump` against the running `<CUR>` server (a newer client dumping
  an older server is supported). PG19 requires this. Use the exact image +
  digest the PRs pin, so client and new server are the same build.
- **The nightly backup client is held at the server major** (the backup-*
  pg_dump sidecars in `stacks/backup-dkr-01` and `stacks/backup-dmz`). It moves
  to `<NEXT>` in the follow-up PR after all four servers are verified, together
  with the Renovate rule edits ([Renovate rules](#renovate-rules)).
- **PGDATA default moved in PG18+ images — the critical gotcha.** The official
  image defaults `PGDATA` to `/var/lib/postgresql/<major>/docker` and declares
  `VOLUME /var/lib/postgresql` (16 used `/var/lib/postgresql/data`). All four
  stacks bind-mount the host dir at **`/var/lib/postgresql/data`** and pin
  **`PGDATA: /var/lib/postgresql/data`** on the db service. Never drop that pin:
  without it the server `initdb`s a *new empty* cluster inside an anonymous
  volume, the bind mount stays empty, and the app comes up on a blank database —
  silent data loss, not a crash. Re-check the new image's `PGDATA` with
  `docker buildx imagetools inspect postgres:<tag>` on the laptop (image config `Env`).
- **These DB roles are superusers.** The official image makes `POSTGRES_USER` a
  superuser and creates the role + `POSTGRES_DB` on first init, so a
  single-database `pg_dump`/`pg_restore` (no globals) is enough — except wger's
  PowerSync role, which `setup-powersync-storage` recreates (step 5).
- **Keep locale/encoding identical.** None of the stacks set
  `POSTGRES_INITDB_ARGS`; do **not** add initdb args during the migration.
- **`.env` values are double-quoted.** Every `.env.tpl` writes
  `KEY="{{ op://… }}"`, and `docker run --env-file` keeps the quotes as part of
  the value (checked with Docker 29). The one-off client containers below strip
  them before use: `PGPASSWORD=${<PWVAR>#\"}; PGPASSWORD=${PGPASSWORD%\"}`.
  The password never reaches your screen. `op` runs on the laptop only
  ([rotate-a-secret](rotate-a-secret.md)).

**Clone paths** (Komodo periphery `stack_dir` = `/opt/kdk-lab/stacks` on both
hosts, + the stack's `run_directory`; see [[komodo-gitops]]):

- kdk-dkr-01: jellystat → `/opt/kdk-lab/stacks/jellystat/stacks/jellystat/`,
  wger → `/opt/kdk-lab/stacks/wger/stacks/wger/`
- kdk-dkr-dmz-01: tandoor → `/opt/kdk-lab/stacks/tandoor/stacks/tandoor/`,
  identity → `/opt/kdk-lab/stacks/identity/stacks/identity/`

Confirm the exact path on the host before you lean on it:
`ssh kdkadmin@<host> 'sudo -n ls -d /opt/kdk-lab/stacks/<stack>/stacks/<stack>'`.

**Window.** The databases are tiny (nightly gzipped dumps ≈ 0.1–1.1 MB); dump
and restore take seconds. Budget for the attended deploy + verify: **~20–30
min** each for jellystat, tandoor and wger, **~45 min (attended, announced)**
for identity because SSO is down for the whole lab while it runs.

---

## The per-stack sequence

The steps are identical for all four stacks (wger adds the PowerSync steps
marked below); the table at the bottom fills in the names. Placeholders:
`<host>`, `<net>` (stack network), `<dbc>` (db container), `<db>`, `<user>`,
`<datadir>`, `<dumpdir>`, `<clone>` (clone dir), `<dbsvc>` (db compose service),
`<appsvc>` (app compose service(s)), `<PWVAR>` (the `.env` key holding the DB
password), `<IMG>` (the `<NEXT>` image + digest from the PRs), `<CUR>`/`<NEXT>`.

### 1. Pre-checks (nothing changes yet)

```bash
ssh kdkadmin@<host> 'sudo -n docker ps --filter name=<dbc> --format "{{.Names}} {{.Image}} {{.Status}}"'   # <CUR>.x-alpine
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> pg_isready -U <user> -d <db>'
ssh kdkadmin@<host> 'sudo -n ls -t <dumpdir>/<dumpname>-*.sql.gz 2>/dev/null | head -1'   # recent nightly
```

Nightly dump names follow the sidecar, not always the db: `jellystat-*`,
`tandoor-*`, `wger-*`, `authelia-*`. All four db services have a
healthcheck, so all four should show `(healthy)`.

Announce the window. For **identity**, tell the household SSO is down.

### 2. Fresh pre-migration dump with the `<NEXT>` client

Taken live against the running `<CUR>` server, custom format (`-Fc`) so
`pg_restore --list` proves it is complete before the live DB goes down.

```bash
ssh kdkadmin@<host> 'F=<db>-pre<NEXT>-$(date +%F).dump; \
  sudo -n docker run --rm --network <net> --env-file <clone>/.env -v <dumpdir>:/dest <IMG> \
    sh -c "PGPASSWORD=\${<PWVAR>#\\\"}; PGPASSWORD=\${PGPASSWORD%\\\"}; export PGPASSWORD; \
           pg_dump -h <dbc> -U <user> -Fc -f /dest/$F <db>" && \
  sudo -n docker run --rm -v <dumpdir>:/dest <IMG> pg_restore --list /dest/$F | head'
```

**wger:** add `--exclude-schema=powersync` to `pg_dump` (PowerSync's bucket
storage is derived; the nightly dump excludes it too).

### 3. Stop the stack and park the `<CUR>` data dir

**On `<host>` as kdkadmin (`ssh kdkadmin@<host>`)**

```bash
cd <clone>
sudo docker compose stop <appsvc> <dbsvc>   # writers first, then db
# retire the old cluster (NEVER delete it — this is the rollback)
sudo mv <datadir> <datadir>.pg<CUR>-$(date +%F)
sudo mkdir <datadir>
sudo chown 70:70 <datadir>      # tandoor + identity only (db runs user: "70:70")
```

The chown is needed where the db service runs `user: "70:70"` (tandoor since
2026-11-08, identity): a non-root entrypoint cannot chown, so initdb would fail
and crash-loop. jellystat and wger run the root entrypoint, which chowns the
fresh dir itself (their parked dirs are uid 70, mode 700, as expected).

### 4. Merge the per-stack tag-bump PR, then deploy by hand (attended)

Each stack gets its **own small PR** (one `compose.yaml`) that changes the db
image to `<IMG>` (digest-pinned; tandoor keeps its `docker.io/` prefix) and
keeps `PGDATA: /var/lib/postgresql/data`. Merge it, then **do not wait for the
15-minute loop**: Komodo UI → **Stacks → `<stack>` → Deploy**.

The new server `initdb`s into the empty bind mount, creates `<user>` + `<db>`
from the stack `.env`, and the app starts against a **blank** database. That is
expected; step 5 replaces it.

```bash
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> postgres --version'     # <NEXT>.x
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> pg_isready -U <user> -d <db>'
```

### 5. Restore into the fresh `<NEXT>` server (writers stopped)

**On `<host>` as kdkadmin (`ssh kdkadmin@<host>`)**

```bash
cd <clone>
sudo docker compose stop <appsvc>
F=<db>-pre<NEXT>-<date>.dump      # the file from step 2
sudo docker run --rm --network <net> --env-file <clone>/.env -v <dumpdir>:/dest <IMG> sh -c '
    PGPASSWORD=${<PWVAR>#\"}; PGPASSWORD=${PGPASSWORD%\"}; export PGPASSWORD
    psql -h <dbc> -U <user> -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS <db>;" &&
    psql -h <dbc> -U <user> -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE <db> OWNER <user>;" &&
    pg_restore -h <dbc> -U <user> --no-owner --no-acl --exit-on-error -d <db> /dest/'"$F"'
  '
sudo docker compose up -d <appsvc>
```

- **wger:** before the `DROP DATABASE`, drop any logical replication slot
  PowerSync made on the blank DB in step 4, or the drop fails:
  `psql … -d postgres -c "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE database = 'wger';"`.
  After `up -d`, rebuild PowerSync storage and restart it (it re-replicates
  from scratch; the apps resync):
  `sudo docker exec wger-web python3 manage.py setup-powersync-storage && sudo docker restart wger-powersync`.
- **identity:** Authelia's storage migrations are a no-op on the restored
  schema. The storage encryption key is unchanged (same data), so TOTP/WebAuthn
  stay valid. Do not rotate it during the window ([[identity]]).
- **tandoor / wger:** Django `migrate` on start is a no-op on the restored schema.
- **jellystat:** the node backend checks its schema on start → no-op.

### 6. Verify

```bash
# every stack
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> postgres --version'   # <NEXT>.x
ssh kdkadmin@<host> 'sudo -n docker exec <dbc> psql -U <user> -d <db> -c "\dt" | head'

# jellystat
curl -s -o /dev/null -w '%{http_code}\n' https://jellystat.kmkdp.com/   # 302→sso; dashboard shows history after login

# tandoor
curl -s -o /dev/null -w '%{http_code}\n' https://recipes.kmkdp.com/     # 200/302; recipes + meal plan present

# wger
ssh kdkadmin@10.1.20.20 'sudo -n docker ps --filter name=wger- --format "{{.Names}} {{.Status}}"'   # all healthy
ssh kdkadmin@10.1.20.20 'sudo -n docker logs wger-powersync --since 5m 2>&1 | grep -iE "error|replicat" | tail -5'
curl -s -o /dev/null -w '%{http_code}\n' https://wger.kmkdp.com/        # 302→sso; routines + logs present; app syncs

# identity (carefully)
curl -s https://sso.kmkdp.com/api/health                                # {"status":"OK"}
ssh kdkadmin@192.168.191.20 'sudo -n docker exec authelia-postgres pg_isready -U authelia'
# log in at sso.kmkdp.com with an existing user + TOTP, then load one gated app
# (e.g. https://radarr.kmkdp.com/) to confirm ForwardAuth.
```

Confirm Komodo shows the stack **Deployed at HEAD**.

### 7. Clean up (after a retention window)

Keep `<datadir>.pg<CUR>-<date>` and the `pre<NEXT>` dump until the service has
run clean for a few days, then remove the old dir. No `rm -f`:

```bash
ssh kdkadmin@<host> 'sudo -n du -sh <datadir>.pg<CUR>-<date>'   # confirm it is the old one
ssh kdkadmin@<host> 'sudo rm -r <datadir>.pg<CUR>-<date>'
```

---

## Rollback (any step, before cleanup)

The old data dir is untouched at `<datadir>.pg<CUR>-<date>`:

**On `<host>` as kdkadmin (`ssh kdkadmin@<host>`)**

```bash
cd <clone>
sudo docker compose stop <appsvc> <dbsvc>
sudo mv <datadir> <datadir>.pg<NEXT>-failed-$(date +%F)
sudo mv <datadir>.pg<CUR>-<date> <datadir>
```

Then **revert the tag-bump PR** and Deploy the stack in Komodo. The old server
starts on its original cluster; the restore only ever wrote to the fresh dir.
For identity, the storage key still matches the original DB. For wger, the old
cluster still holds PowerSync's slot + storage.

---

## Per-stack placeholder values

| Placeholder | jellystat | tandoor | wger | identity |
|---|---|---|---|---|
| `<host>` | `kdkadmin@10.1.20.20` | `kdkadmin@192.168.191.20` | `kdkadmin@10.1.20.20` | `kdkadmin@192.168.191.20` |
| `<net>` | `jellystat_default` | `tandoor_default` | `wger_backend` | `identity_default` |
| `<dbc>` | `jellystat-db` | `tandoor-db` | `wger-db` | `authelia-postgres` |
| `<db>` / `<user>` | `jfstat` / `jellystat` | `tandoor` / `tandoor` | `wger` / `wger` | `authelia` / `authelia` |
| `<datadir>` | `/opt/kdk-lab/jellystat/postgres` | `/opt/kdk-lab/tandoor/postgres` | `/opt/kdk-lab/wger/postgres` | `/opt/kdk-lab/identity/postgres` |
| `<dumpdir>` | `/mnt/backup/dkr/kdk-dkr-01/pgdump` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump` | `/mnt/backup/dkr/kdk-dkr-01/pgdump` | `/mnt/backup/dkr/kdk-dkr-dmz-01/pgdump` |
| `<clone>` | `/opt/kdk-lab/stacks/jellystat/stacks/jellystat` | `/opt/kdk-lab/stacks/tandoor/stacks/tandoor` | `/opt/kdk-lab/stacks/wger/stacks/wger` | `/opt/kdk-lab/stacks/identity/stacks/identity` |
| `<appsvc>` | `jellystat` | `web` | `web celery_worker celery_beat powersync` | `authelia` |
| `<dbsvc>` | `jellystat-db` | `db` | `db` | `postgres` |
| `<PWVAR>` (`.env` key) | `POSTGRES_PASSWORD` | `POSTGRES_PASSWORD` | `WGER_POSTGRES_PASSWORD` | `AUTHELIA_POSTGRES_PASSWORD` |
| nightly dump name | `jellystat-*` | `tandoor-*` | `wger-*` | `authelia-*` |
| fresh-dir chown | — (root entrypoint) | `chown 70:70` | — (root entrypoint) | `chown 70:70` |
| extra care | internal only | own auth, DMZ | PowerSync: exclude schema, drop slot, re-run storage setup | **SSO — lab-wide outage; go last, announce** |

---

## Renovate rules

- The **DB-server rule** (`stacks/{identity,jellystat,tandoor,wger}/**`,
  `matchUpdateTypes: [major]`, `enabled: true`) leaves postgres majors under the
  global majors rule (`dependencyDashboardApproval: true`): the next major waits
  for a Dependency Dashboard tick **and** this runbook. Update its description
  with the new major after each window.
- The **backup-* pg_dump client** rule lets client majors through without
  approval. While the servers are on `<CUR>` and `<NEXT>` is out, hold the
  client with an `allowedVersions: "<<NEXT>"` rule (as PR #595 did for 19), and
  lift it in the follow-up PR that moves the client to `<NEXT>`.
- Leave Immich's `ghcr.io/immich-app/postgres` rule as-is.

---

## Gotchas recap

- **PGDATA pin** on every db service, every major (PG18+ images default to
  `/var/lib/postgresql/<major>/docker`).
- **Never start a new major on the old dir.** Park it, let the new server
  `initdb` fresh, then restore.
- **Dump with the target-major client** (mandatory for 19+).
- **Quoted `.env` values** with `docker run --env-file`: strip the quotes.
- **`user: "70:70"` db services need the fresh dir chowned 70:70** (tandoor,
  identity).
- **wger / PowerSync:** exclude schema `powersync`, drop its slot before
  `DROP DATABASE`, then `setup-powersync-storage` + restart.
- **Authelia key↔DB pairing.** Do not rotate the storage key in the window.
- **One PR per stack**, merged one at a time mid-window; the backup-client +
  Renovate + docs follow-up merges after all four are verified.
