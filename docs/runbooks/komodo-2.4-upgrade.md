---
title: Komodo 2.3.4 → 2.4 upgrade (keys, encryption, passkey removal)
updated: 2026-12-29
tags: [homelab/process, komodo]
---

# Komodo 2.3.4 → 2.4 upgrade

> **Progress (2026-12-29).** Steps 1–6 and 7.1 are done: Core 2.4.0, all 7
> peripheries on 2.4.0 with `core_public_keys = "file:/etc/komodo/keys/core.pub"`
> and no `passkeys` line. The step 6 follow-up PR and step 7.2 are PR #720;
> 7.2 needs the step 5 hand deploy after merge
> (`komodo` is `deploy = false`). Still open, owner steps: 7.3 (archive
> `komodo-passkey`, only after the 7.2 deploy shows the count `0`), 7.4, and
> 7.5 a few days later (rollback copies and the hold containers).
>
> The rest of this page is the procedure as planned on 2026-12-28. Its
> "Fact" table describes the state before step 1.

Komodo 2.4 removes **passkey** auth between Core and Periphery, adds a
post-quantum key to every key file, and **encrypts secrets on the database with
`/config/keys/encryption.key`**. #711 bumps only the Core image. This runbook is
the full order. Each step has its own validation and rollback.

Sources:

- the [v2.4.0 release notes](https://docs.mogh.tech/komodo/docs/releases/v2.4.0)
- the upstream source at `v2.3.4` (commit `3e2c675d43ff`) and `v2.4.0` (commit
  `92fd75dedf35`): periphery `config.rs`, `connection/server.rs`, `state.rs`;
  core `connection/mod.rs`, `resource/server.rs`, `encryption.rs`; the CLI
  `database restore`; `scripts/setup-periphery.py`
- `mogh_config` 1.4.2, the config loader in 2.3.4

## Why the order matters

| Fact (checked 2026-12-28) | Consequence |
|---|---|
| Core's `/config/keys` (`core.key`, `core.pub`) was not mounted before step 1. The files were made when the container was created (2026-10-31 05:52Z) | Every **recreate** (image bump, compose change) made a **new Core key pair**. A restart kept it |
| All 7 peripheries are 2.3.4 with `passkeys` only, no `core_public_keys`, and no `keys/core.pub` | Nothing pins Core's key today |
| Periphery 2.3.4: once `core_public_keys` is set, the key login is used and `passkeys` is ignored | Key auth can be tested on 2.3.4, and rolled back by removing one line |
| Periphery 2.3.4 **skips a config file it cannot parse** (it prints `WARN: Failed to parse toml file ...` and uses the defaults). With no `passkeys` and no `core_public_keys`, it accepts **any** Core on `[::]:8120` | Every periphery restart in this runbook checks the journal of that start (step 2) |
| Core 2.3.4 accepts any periphery key on a Core → Periphery login when the Server's `info.public_key` is empty, and **does not store it**. It is empty for all 7 servers. Pinning at the first connection starts in 2.4 | No Core-side mismatch in step 2. 2.4 pins each periphery's key at its first login |
| Core 2.4 has no passkey login. A 2.3.4 periphery with only `passkeys` **cannot be reached**. With `core_public_keys` it works, without the post-quantum part | Step 2 must be done on all 7 before Core goes to 2.4 |
| Core 2.4 loads an existing `encryption.key`. If the file is missing and the DB already holds encrypted values, Core **refuses to start**. It never makes a new key over encrypted data | Create the key in 1Password and write the file **before** the first 2.4 start (step 4) |
| A downgrade of Core needs the **pre-upgrade DB backup** and a key file without the post-quantum part | Step 3 sets both aside and rehearses the rollback |
| 2.3 Core with a 2.4 Periphery: not documented upstream | Not used. Peripheries are upgraded only after Core |

Losing Komodo control (a server shows red) never stops running containers, and
SSH to every host keeps working. Each lockout below is fixed over SSH.

Current Core public key (public, safe to compare against):
`MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=`. Since the 2.4
start, Core logs it followed by `.wsSmvUYDK8NAWWmnoHrxggnSD7HM/c4uB0DVu5MXVRM=`,
the fingerprint of its post-quantum key.

**Hosts.** Every periphery runs the systemd unit `periphery`, with the binary
`/usr/local/bin/periphery`, the config `/etc/komodo/periphery.config.toml` and
the keys in `/etc/komodo/keys/`:

| Host | IP |
|---|---|
| kdk-dkr-01 | `10.1.20.20` |
| kdk-dkr-04 | `10.1.20.22` |
| kdk-dkr-dmz-01 | `192.168.191.20` |
| kdk-log-01 | `10.1.20.21` |
| kdk-mon-01 | `10.1.20.30` |
| kdk-dkr-02 | `10.1.30.21` |
| kdk-dkr-03 | `10.1.30.22` |

All were installed with the upstream `setup-periphery.py`. The repo pins the
periphery version only in the cloud-init of kdk-dkr-04 and kdk-log-01 (v2.4.0
since the step 6 follow-up).

**Timing rule.** Do every Core recreate **and every periphery restart** (steps
1, 2, 5, 6 and 7) more than 2 minutes away from a :00/:15/:30/:45 `gitops-sync`
tick, with no deploy running (Komodo → Updates).

- A Core recreate ends the procedure that is running.
- A periphery restart fails the deploys that are in flight on that host.

Hold `resources.toml` merges for the window.

**Image pins used below.** These match `stacks/komodo/compose.yaml` and #711.
Runbooks are not updated by Renovate.

| Name | Image |
|---|---|
| Core 2.3.4 | `ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9` |
| Core 2.4.0 | `ghcr.io/moghtech/komodo-core:2.4.0@sha256:696ccc8a657c7ebb1020ef3adfd4c02e360f11bd9f58867b01adc36c6bd871aa` |
| Mongo shell | `docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c` |
| DB, as in the stack | `ghcr.io/ferretdb/postgres-documentdb:17-0.107.0-ferretdb-2.7.0@sha256:2386795ec2aa7ae559304361979f1dc5708d383ee9020ae63dadc2940dfe58f7` |
| FerretDB, as in the stack | `ghcr.io/ferretdb/ferretdb:2.7.0@sha256:5706414241eb84f0515512c37b46db0f1b1eac9e5ceb7e4c2523211c184b1985` |

**Installer pins:**

| Installer | URL | sha256 |
|---|---|---|
| v2.4.0 | `https://raw.githubusercontent.com/moghtech/komodo/92fd75dedf355ed0f92bfcdcb8e3fa32ce869451/scripts/setup-periphery.py` | `789c0edb10815449230d50b3a3a32ad06d752f4edf511c4b6501a857420b8144` |
| v2.3.4 | `https://raw.githubusercontent.com/moghtech/komodo/3e2c675d43ffd80f9d4eaab3da3887cc7dab5a05/scripts/setup-periphery.py` | `f7e81889d7bda62f627d4b87cf6ac3ecb943db7bcbf40a22faec4c660d8b80f1` |

The installer downloads the binary of the `--version` it is given from the
GitHub release.

## Step 1 — persist Core's keys (PR #716, Core stays 2.3.4)

The compose file bind-mounts `/opt/kdk-lab/komodo/keys` on `/config/keys` with
`create_host_path: false`. If the directory is missing, compose fails before it
touches the running container (tested). The old container, which holds the only
copy of the key, keeps running. The nightly `backup-dkr-01` rsync now excludes
`komodo/keys`.

**1a. Copy the keys out of the running container** (before the recreate):

```bash
ssh kdkadmin@10.1.20.20
sudo install -d -o root -g root -m 0700 /opt/kdk-lab/komodo/keys
sudo docker cp komodo-core-1:/config/keys/. /opt/kdk-lab/komodo/keys/
sudo chown root:root /opt/kdk-lab/komodo/keys/core.key /opt/kdk-lab/komodo/keys/core.pub
sudo chmod 0600 /opt/kdk-lab/komodo/keys/core.key /opt/kdk-lab/komodo/keys/core.pub
```

**1b. Gate: every line must print its word before 1c.**

```bash
sudo docker exec komodo-core-1 cat /config/keys/core.key | sudo cmp - /opt/kdk-lab/komodo/keys/core.key && echo key-same
sudo docker exec komodo-core-1 cat /config/keys/core.pub | sudo cmp - /opt/kdk-lab/komodo/keys/core.pub && echo pub-same
sudo openssl pkey -in /opt/kdk-lab/komodo/keys/core.key -pubout | sudo cmp - /opt/kdk-lab/komodo/keys/core.pub && echo pair-ok
[ "$(sudo sed -n 2p /opt/kdk-lab/komodo/keys/core.pub)" = "$(sudo docker logs komodo-core-1 2>&1 | grep 'Public Key:' | tail -1 | sed 's/\x1b\[[0-9;]*m//g; s/.*Public Key: //')" ] && echo log-same
sudo ls -la /opt/kdk-lab/komodo/keys   # drwx------ root root; core.key + core.pub, -rw------- root root
```

**1c. Move Komodo's clone of the repo to main, then recreate only `core`.**
The clone at `/opt/kdk-lab/stacks/komodo` is at an old commit that is no longer
on main (history rewrite). `git pull` fails, and a bare `up -d` redeploys the
old file.

```bash
cd /opt/kdk-lab/stacks/komodo
sudo git fetch -q origin main && sudo git reset -q --hard origin/main
grep -nE 'komodo-core:|/config/keys' stacks/komodo/compose.yaml   # MUST show komodo-core:2.3.4 + target: /config/keys; 2.4.x here = STOP
cd stacks/komodo
sudo docker compose config -q && echo config-ok
sudo docker compose up -d --no-deps core
```

`.env` (rendered by the stack's `pre_deploy`) is gitignored and stays in place.
`--no-deps` leaves `postgres` and `ferretdb` alone.

**1d. Validate:**

```bash
sudo docker inspect komodo-core-1 --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'   # includes /opt/kdk-lab/komodo/keys -> /config/keys
sudo docker logs komodo-core-1 2>&1 | grep 'Public Key:' | tail -1   # MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=
sudo ls -la --time-style=full-iso /opt/kdk-lab/komodo/keys            # same two files, mtimes from 1a (no new key)
sudo docker run --rm --network container:komodo-core-1 curlimages/curl:8.10.1 -s http://127.0.0.1:9120/version   # 2.3.4
```

In the UI, Servers lists all 7 green. After the next nightly backup,
`ssh kdkadmin@10.1.20.20 'sudo ls /mnt/backup/dkr/kdk-dkr-01/komodo/'` shows no
`keys`.

**Rollback:** revert the PR and repeat 1c.

- Core then makes a new key pair. That is harmless **only while no periphery has
  `core_public_keys`**, that is, before step 2. After step 2, never roll back
  this way. Fix forward instead.
- Reverting the PR also removes the `komodo/keys` exclude from `backup-dkr-01`.
  The next nightly then copies the key dir to the NAS and offsite. Keep that
  line, or delete `/mnt/backup/dkr/kdk-dkr-01/komodo/keys` after the next run.

---

**STOP. Before step 2:** step 1 is merged and validated, and the startup log
shows the public key above. #711 is still unmerged. Steps 2–5 are one planned
window or several evenings. Step 5 needs step 2 done on **all 7** hosts.

---

## Step 2 — pin Core's key on all 7 peripheries (everything still 2.3.4)

Do one host at a time, in this order: kdk-log-01, kdk-mon-01, kdk-dkr-04,
kdk-dkr-03, kdk-dkr-02, kdk-dkr-dmz-01, then kdk-dkr-01. Follow the timing rule
for each restart. Replace `<ip>`.

```bash
# copy the public key (not a secret) from Core's host
ssh kdkadmin@10.1.20.20 'sudo cat /opt/kdk-lab/komodo/keys/core.pub' \
  | ssh kdkadmin@<ip> 'sudo install -m 600 -o root -g root /dev/stdin /etc/komodo/keys/core.pub'
ssh kdkadmin@<ip> 'sudo sed -n 2p /etc/komodo/keys/core.pub'   # MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=
```

In VS Code Remote-SSH, open `/etc/komodo/periphery.config.toml` on the host and
add this line above `passkeys`. Keep `passkeys` for now: it is the rollback.

```toml
core_public_keys = "file:/etc/komodo/keys/core.pub"
```

Parse the file before the restart. The check prints key names only:

```bash
ssh kdkadmin@<ip> 'sudo python3 -c "import tomllib; c = tomllib.load(open(\"/etc/komodo/periphery.config.toml\", \"rb\")); print(sorted(c), c[\"core_public_keys\"])"'
# expect bind_ip, core_public_keys, passkeys, port, ssl_enabled, stack_dir (+ allowed_ips, root_directory on dkr-04/log-01)
ssh kdkadmin@<ip> 'sudo systemctl restart periphery; sleep 5; systemctl is-active periphery; sudo ss -lntp | grep ":8120 "'   # active; listening on <ip>:8120 only
```

**Pass test (all three must hold).** They read only the journal of the start
just made. On 2026-12-28 they printed `core_public_keys: None` and `0` on
kdk-log-01.

```bash
ssh kdkadmin@<ip> 'I=$(systemctl show -p InvocationID --value periphery); sudo journalctl -u periphery _SYSTEMD_INVOCATION_ID=$I -o cat | sed "s/\x1b\[[0-9;]*m//g" | grep -m1 PeripheryConfig | grep -o "core_public_keys: [^,]*"'   # core_public_keys: Some(["file:/etc/komodo/keys/core.pub"])
ssh kdkadmin@<ip> 'I=$(systemctl show -p InvocationID --value periphery); sudo journalctl -u periphery _SYSTEMD_INVOCATION_ID=$I -o cat | sed "s/\x1b\[[0-9;]*m//g" | grep -c "^WARN"'   # 0 (config-loader warnings, e.g. "WARN: Failed to parse toml file")
ssh kdkadmin@<ip> 'I=$(systemctl show -p InvocationID --value periphery); sudo journalctl -u periphery _SYSTEMD_INVOCATION_ID=$I -o cat | grep -ciE "Authenticating using Passkeys"'   # 0, once Core has reconnected
```

Also, the server is green in the UI.

If the first command shows `None`, or the second is not `0`, the config was
skipped. On 2.3.4 periphery then accepts **any** Core: fix the file, or roll
back, at once. On 2.4 a config it cannot parse stops periphery instead, and
`None` means the line is missing: periphery then uses the 2.4 default pin
`keys/core.pub`, which trusts the first caller whenever that file is missing.
Every host in this lab, the cloud-init rebuilds included, sets the line, so
`None` there is still a fault: put the line back.

**Lockout points:**

- Periphery side: if `core.pub` is missing, periphery 2.3.4 exits at start. If
  it holds the wrong key, periphery rejects Core. Either way the server shows red.
- Core side: none expected. Core 2.3.4 checks a periphery key only when the
  Server has one stored, and none is (see the table above). If the server ever
  shows **Invalid Pubkey**, confirm the key in the UI after checking it against
  `sudo sed -n 2p /etc/komodo/keys/periphery.pub` on the host.

**Rollback:** in VS Code, delete the `core_public_keys` line, then
`sudo systemctl restart periphery` (timing rule). The passkey login returns.

## Step 3 — before the upgrade: checks, backups, pre-pull, rehearsal

**3a. Secrets that 2.4 checks.** On kdk-dkr-01:

```bash
# 2.4 refuses a jwt_secret under 32 bytes and ignores the example webhook secret (2026-12-28: both 64)
for v in KOMODO_JWT_SECRET KOMODO_WEBHOOK_SECRET; do sudo docker exec komodo-core-1 sh -c "x=\$(printenv $v); echo $v \${#x}"; done
```

**3b. Fresh backup, copied out of the pruned folder.** Komodo UI → Procedures →
**Backup Core Database** → Run, and wait for success. Then, on kdk-dkr-01:

```bash
D=$(sudo ls -1 /opt/kdk-lab/komodo/backups | grep -E '^[0-9]{4}-' | tail -1); echo "$D"
sudo install -d -o root -g root -m 0700 /opt/kdk-lab/komodo/pre-2.4 /root/komodo-pre-2.4-keys
sudo cp -a "/opt/kdk-lab/komodo/backups/$D" /opt/kdk-lab/komodo/backups/Stats.gz /opt/kdk-lab/komodo/pre-2.4/
sudo cp -a /opt/kdk-lab/komodo/keys/. /root/komodo-pre-2.4-keys/   # pre-2.4 core.key, which 2.3 can still read
# documents per collection in the dump (one JSON document per line); the rollback compares against this
# (the glob runs as root: the folder is 0700 root)
sudo bash -c 'for f in /opt/kdk-lab/komodo/pre-2.4/"$1"/*.gz /opt/kdk-lab/komodo/pre-2.4/Stats.gz; do printf "%s %s\n" "$(basename "$f" .gz)" "$(zcat "$f" | grep -c .)"; done | awk "\$2 > 0" | sort > /opt/kdk-lab/komodo/pre-2.4/expected-counts.txt; cat /opt/kdk-lab/komodo/pre-2.4/expected-counts.txt' _ "$D"   # one line per non-empty collection, Stats included
```

**3c. Periphery copies.** On every host, run
`ssh kdkadmin@<ip> 'sudo cp -a /etc/komodo/keys /root/periphery-keys.pre-2.4 && sudo cp -a /etc/komodo/periphery.config.toml /root/periphery.config.toml.pre-2.4'`.

Then confirm step 2 is done everywhere: on each host,
`sudo grep -c '^core_public_keys' /etc/komodo/periphery.config.toml` returns `1`.

**3d. Pull everything the upgrade and the rollback need, on the same day.**
Every server has `auto_prune = true`, read from the 2026-12-28 dump for all 7.
Core 2.3.4 then runs `docker image prune -a -f` on each one once a day at the
UTC day boundary (`helpers/prune.rs`, periphery `api/docker.rs`). Any image
that no container uses is deleted.

So pull right before the rehearsal (on kdk-dkr-04, adding the two DB images)
and again right before step 5 (on kdk-dkr-01). Step 5 then keeps the rollback
images alive with stopped hold containers.

```bash
for i in ghcr.io/moghtech/komodo-core:2.4.0@sha256:696ccc8a657c7ebb1020ef3adfd4c02e360f11bd9f58867b01adc36c6bd871aa \
         ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9 \
         docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c; do sudo docker pull -q "$i"; done
```

**3e. Rehearse the upgrade and the full rollback.** Run this on **kdk-dkr-04**
(`10.1.20.22`, a spare 30 GB of RAM and 100 GB of disk) with a throwaway copy:

- a throwaway DB on a Docker network created with `--internal`, which has no
  route off the host, so the rehearsal Core cannot reach the real peripheries,
  GitHub or any alerter, and its schedules fail harmlessly
- a throwaway Core key pair and encryption key, both generated by the
  rehearsal Core, so even a reachable periphery would refuse it
- no Traefik labels, and no published ports

Copy the dump across (it holds plaintext secrets, so keep it root-only):

```bash
ssh kdkadmin@10.1.20.20 'sudo tar -C /opt/kdk-lab/komodo/pre-2.4 -cf - .' \
  | ssh kdkadmin@10.1.20.22 'sudo install -d -o root -g root -m 0700 /root/komodo-rehearsal /root/komodo-rehearsal/dump && sudo tar -C /root/komodo-rehearsal/dump -xf -'
```

Then run the rest in a root shell on kdk-dkr-04 (`sudo -i`), right after
pulling the 3d images and the two DB images there.

**Throwaway secrets (owner to confirm).** These are deliberately **not** saved
to 1Password, as an exception to the same-step rule:

- the rehearsal DB password
- the JWT secret
- the Core key pair and encryption key the rehearsal Core generates

They exist only in this root shell and in `/root/komodo-rehearsal`, guard
nothing real, and are deleted in the cleanup below.

```bash
R=/root/komodo-rehearsal; cd $R; D=$(ls -1 dump | grep -E '^[0-9]{4}-' | tail -1); echo "$D"
C234=ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9
C240=ghcr.io/moghtech/komodo-core:2.4.0@sha256:696ccc8a657c7ebb1020ef3adfd4c02e360f11bd9f58867b01adc36c6bd871aa
MONGO=docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c
PG=ghcr.io/ferretdb/postgres-documentdb:17-0.107.0-ferretdb-2.7.0@sha256:2386795ec2aa7ae559304361979f1dc5708d383ee9020ae63dadc2940dfe58f7
FDB=ghcr.io/ferretdb/ferretdb:2.7.0@sha256:5706414241eb84f0515512c37b46db0f1b1eac9e5ceb7e4c2523211c184b1985
umask 077; export U=rh P=$(openssl rand -hex 24)
export POSTGRES_USER=$U POSTGRES_PASSWORD=$P FERRETDB_POSTGRESQL_URL="postgres://$U:$P@kdk-rh-postgres:5432/postgres"
export KOMODO_CLI_DATABASE_TARGET_USERNAME=$U KOMODO_CLI_DATABASE_TARGET_PASSWORD=$P
export KOMODO_DATABASE_URI="mongodb://$U:$P@kdk-rh-ferretdb:27017/komodo?authSource=admin" KOMODO_JWT_SECRET=$(openssl rand -hex 32)
mkdir -p pg keys
docker network create --internal kdk-rehearsal   # no-sudo-ok (root shell)
docker run -d --name kdk-rh-postgres --label komodo.skip= --network kdk-rehearsal -e POSTGRES_USER -e POSTGRES_PASSWORD -e POSTGRES_DB=postgres -v $R/pg:/var/lib/postgresql/data $PG   # no-sudo-ok (root shell)
docker run -d --name kdk-rh-ferretdb --label komodo.skip= --network kdk-rehearsal -e FERRETDB_POSTGRESQL_URL $FDB   # no-sudo-ok (root shell)
sleep 20
# helpers: restore with the 2.3.4 km, count documents, drop the DB (credentials only through -e NAME)
rh_restore() { docker run --rm --network kdk-rehearsal -v $R/dump:/backups:ro -e KOMODO_CLI_DATABASE_TARGET_ADDRESS=kdk-rh-ferretdb:27017 -e KOMODO_CLI_DATABASE_TARGET_DB_NAME=komodo -e KOMODO_CLI_DATABASE_TARGET_USERNAME -e KOMODO_CLI_DATABASE_TARGET_PASSWORD --entrypoint km $C234 database restore -y --restore-folder "$D" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' > "$1"; grep -inE 'fail|error' "$1" && echo "RESTORE PROBLEM in $1" || echo "restore clean ($1)"; }   # no-sudo-ok (root shell)
rh_mongo() { docker run --rm --network kdk-rehearsal -e U -e P $MONGO mongosh --quiet --nodb --eval "db = connect('mongodb://' + process.env.U + ':' + process.env.P + '@kdk-rh-ferretdb:27017/komodo?authSource=admin'); $1"; }   # no-sudo-ok (root shell)
rh_counts() { rh_mongo 'db.getCollectionNames().sort().forEach(c => { const n = db.getCollection(c).countDocuments({}); if (n > 0) print(c + " " + n) })' | sort > "$1"; diff dump/expected-counts.txt "$1" && echo "counts match ($1)"; }
# 1. restore the dump, as production is today
rh_restore restore-1.log; rh_counts counts-1.txt
# 2. a 2.3.4 start first makes the pre-2.4 key pair, as production has; save it like step 3b does
docker run -d --name kdk-rh-core --label komodo.skip= --network kdk-rehearsal -v $R/keys:/config/keys -e KOMODO_DATABASE_URI -e KOMODO_JWT_SECRET -e KOMODO_HOST=https://komodo-rehearsal.invalid $C234   # no-sudo-ok (root shell)
sleep 20; docker logs kdk-rh-core 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'Public Key:' | tail -1   # no-sudo-ok (root shell); note this key
docker stop kdk-rh-core && docker rm kdk-rh-core && cp -a keys keys-pre-2.4   # no-sudo-ok (root shell)
# 3. first start of Core 2.4 on the same keys (adds the post-quantum key, makes the throwaway encryption key, encrypts the data)
docker run -d --name kdk-rh-core --label komodo.skip= --network kdk-rehearsal -v $R/keys:/config/keys -e KOMODO_DATABASE_URI -e KOMODO_JWT_SECRET -e KOMODO_HOST=https://komodo-rehearsal.invalid $C240   # no-sudo-ok (root shell)
sleep 60; docker logs kdk-rh-core 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | grep -iE 'version|public key|encryption key|encrypt|error|panic' | tail -20   # no-sudo-ok (root shell)
docker run --rm --network container:kdk-rh-core curlimages/curl:8.10.1 -s http://127.0.0.1:9120/version; echo   # no-sudo-ok (root shell); 2.4.0
# 4. the full rollback, as in step 5: stop 2.4, drop, restore, compare, put back the saved pre-2.4 core.key, start 2.3.4
docker stop kdk-rh-core && docker rm kdk-rh-core   # no-sudo-ok (root shell)
rh_mongo 'printjson(db.dropDatabase())'
rh_restore restore-2.log; rh_counts counts-2.txt
install -m 600 -o root -g root keys-pre-2.4/core.key keys/core.key
docker run -d --name kdk-rh-core --label komodo.skip= --network kdk-rehearsal -v $R/keys:/config/keys -e KOMODO_DATABASE_URI -e KOMODO_JWT_SECRET -e KOMODO_HOST=https://komodo-rehearsal.invalid $C234   # no-sudo-ok (root shell)
sleep 30; docker logs kdk-rh-core 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | grep -iE 'version|public key|error|panic' | tail -10   # no-sudo-ok (root shell)
docker run --rm --network container:kdk-rh-core curlimages/curl:8.10.1 -s http://127.0.0.1:9120/version; echo   # no-sudo-ok (root shell); 2.3.4
```

**Rehearsal pass criteria:**

- `restore clean` and `counts match` for both runs.
- Core 2.4 serves `2.4.0`, logs an `Encryption key id` and a public key with a
  `.<fingerprint>`, and logs no `panic`.
- Core 2.4 logs the **same** public key as the first 2.3.4 start, plus the
  `.<fingerprint>`.
- After the rollback, Core 2.3.4 serves `2.3.4`. It logs that same public key
  without the fingerprint, and no error about reading the DB.
- Errors about unreachable servers, git fetches and alerters are expected: the
  network has no egress.

The whole sequence, as written here, was dry-run twice on 2026-12-28 on a
workstation, with a synthetic two-document dump and the same images. The second
run included the saved-key rollback and the `rm -f -v` cleanup, which also
removed FerretDB's anonymous `/state` volume. All of these held:

- the same public key across the 2.3.4 start, the 2.4 start (with the
  fingerprint) and the 2.3.4 start after the rollback

- restore, counts, the 2.4 first start (`Generated a new encryption key`, a
  44-byte key, a fingerprinted public key), the drop and the second restore
- the `openssl pkey` fallback (step 5) took `core.key` from 189 to 119 bytes,
  and 2.3.4 then started with the same public key
- `curl https://github.com` from the Core's network namespace failed (`000`)
- Without the key rewrite, 2.3.4 panics at start with `Private key must be 32
  characters or less, or pkcs8 encoded`

The restore log of a clean run ends with `Finished restoring database` and has
no `fail` or `error`. The real dump was rehearsed on 2026-12-29 on kdk-dkr-04,
against the pre-2.4 dump from 3b: both restores were clean with matching counts
(173 s and 190 s), 2.4.0 started and encrypted with 0 errors, and 2.3.4 came
back with the same public key.

Note the counts and the time each phase took. Then clean up only what the
rehearsal made, and exit the root shell:

```bash
docker rm -f -v kdk-rh-core kdk-rh-ferretdb kdk-rh-postgres; docker network rm kdk-rehearsal   # no-sudo-ok (root shell); -v: FerretDB declares VOLUME /state
cd / && rm -r /root/komodo-rehearsal; unset U P POSTGRES_PASSWORD FERRETDB_POSTGRESQL_URL KOMODO_CLI_DATABASE_TARGET_PASSWORD KOMODO_DATABASE_URI KOMODO_JWT_SECRET; exit
```

The pulled images can stay. The daily prune removes them unless something uses
them.

**Optional canary.** The rehearsal cannot prove that 2.4 Core logs in to a
2.3.4 periphery, because it has no egress. After step 5, kdk-log-01 (the first
host of step 2) is the server to watch first. If it turns red, roll back before
the other servers matter.

## Step 4 — create the encryption key in 1Password, then write it to the host

This is a Password item (`{service}-{credential-type}`, field `password`), not an
API Credential. Run it on the laptop. The write lane needs the user session.

The key is generated into a pipe and passed to `op` as a JSON item on stdin
(`op item create ... -`). It never appears on any command line. A dry run of
this form was checked on 2026-12-28.

```bash
openssl rand -base64 32 | tr -d '\n' \
  | jq -Rs '{title: "komodo-encryption-key", category: "PASSWORD", fields: [{id: "password", type: "CONCEALED", purpose: "PASSWORD", label: "password", value: .}]}' \
  | env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --format json - | jq -r .id   # prints only the item id
op read -n "op://kdk-cluster/komodo-encryption-key/password" \
  | ssh kdkadmin@10.1.20.20 'sudo install -m 600 -o root -g root /dev/stdin /opt/kdk-lab/komodo/keys/encryption.key'
ssh kdkadmin@10.1.20.20 'sudo stat -c %s /opt/kdk-lab/komodo/keys/encryption.key'   # 44
[ "$(op read -n 'op://kdk-cluster/komodo-encryption-key/password' | sha256sum | cut -d' ' -f1)" = \
  "$(ssh kdkadmin@10.1.20.20 'sudo sha256sum /opt/kdk-lab/komodo/keys/encryption.key' | cut -d' ' -f1)" ] && echo key-matches-1p
```

Core 2.3.4 ignores the file. **Rollback:** delete the file. Nothing has used the
key yet.

## Step 5 — merge #711 and hand deploy Core 2.4

Before you start, confirm that:

- the step 3e rehearsal passed
- step 2 is on all 7 hosts
- `/opt/kdk-lab/komodo/pre-2.4` holds the backup from 3b

The merge deploys nothing: `komodo` is `deploy = false` and is skipped by
`deploy-changed`. Then, from the laptop and on kdk-dkr-01:

```bash
# laptop: key on the host == 1Password, immediately before the start
ssh kdkadmin@10.1.20.20 'sudo stat -c %s /opt/kdk-lab/komodo/keys/encryption.key'   # 44
[ "$(op read -n 'op://kdk-cluster/komodo-encryption-key/password' | sha256sum | cut -d' ' -f1)" = \
  "$(ssh kdkadmin@10.1.20.20 'sudo sha256sum /opt/kdk-lab/komodo/keys/encryption.key' | cut -d' ' -f1)" ] && echo key-matches-1p
# kdk-dkr-01: same-day pull of the 3d images (the daily prune removes unused ones)
for i in ghcr.io/moghtech/komodo-core:2.4.0@sha256:696ccc8a657c7ebb1020ef3adfd4c02e360f11bd9f58867b01adc36c6bd871aa \
         ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9 \
         docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c; do sudo docker pull -q "$i"; done
cd /opt/kdk-lab/stacks/komodo
sudo git fetch -q origin main && sudo git reset -q --hard origin/main
grep -n 'komodo-core:' stacks/komodo/compose.yaml   # 2.4.0@sha256:696ccc8a...
cd stacks/komodo
sudo docker compose up -d --no-deps core
sudo docker logs -f komodo-core-1 2>&1 | grep -iE 'public key|encryption key|generated a new|encrypt|error'
```

Right after the start, keep the rollback images from the daily prune with
stopped hold containers. A stopped container keeps its image, and these
containers never run. They are removed in step 7:

```bash
sudo docker create --name komodo-core-234-hold --label komodo.skip= ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9 >/dev/null
sudo docker create --name komodo-mongo-hold --label komodo.skip= docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c >/dev/null
sudo docker ps -a --filter name=-hold --format '{{.Names}} {{.Status}}'   # both Created
```

**Validate:**

- The log shows `Public Key: MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=.<fingerprint>`
  (the same key, now with a fingerprint) and `Encryption key id: <id>`.
- Repeat the size and hash compare against 1Password (the laptop lines above)
  **after** the start. They must still print `44` and `key-matches-1p`.
- **If `Generated a new encryption key` is ever logged,** Core is now encrypting
  with a key that is not in 1Password. In the same step, before anything else,
  save that file into the item. It is piped and never on a command line, and the
  old value stays in the item's history:

  ```bash
  env -u OP_SERVICE_ACCOUNT_TOKEN op item get komodo-encryption-key --vault kdk-cluster --format json \
    | jq --rawfile k <(ssh kdkadmin@10.1.20.20 'sudo cat /opt/kdk-lab/komodo/keys/encryption.key') '(.fields[] | select(.id == "password") | .value) = $k' \
    | env -u OP_SERVICE_ACCOUNT_TOKEN op item edit komodo-encryption-key --vault kdk-cluster --format json | jq -r .id
  ```

  Then rerun the hash compare.
- Record the non-secret id:
  `env -u OP_SERVICE_ACCOUNT_TOKEN op item edit komodo-encryption-key --vault kdk-cluster 'key-id[text]=<id>' --format json | jq -r .id`.
- **Required, in the same step:** save the new `core.key` to 1Password. 2.4
  added a post-quantum secret to it in place, and from step 6 every periphery
  pins that secret:

  ```bash
  ssh kdkadmin@10.1.20.20 'sudo cat /opt/kdk-lab/komodo/keys/core.key' \
    | env -u OP_SERVICE_ACCOUNT_TOKEN op document create - --vault kdk-cluster --title komodo-core-key --file-name core.key > /dev/null && echo stored
  [ "$(env -u OP_SERVICE_ACCOUNT_TOKEN op document get komodo-core-key --vault kdk-cluster | sha256sum | cut -d' ' -f1)" = \
    "$(ssh kdkadmin@10.1.20.20 'sudo sha256sum /opt/kdk-lab/komodo/keys/core.key' | cut -d' ' -f1)" ] && echo core-key-in-1p
  ```

- `/version` returns `2.4.0`.
  `sudo docker ps --filter name=komodo-core-1 --format '{{.Status}}'` shows
  `(healthy)`.
- All 7 servers are green while still on Periphery 2.3.4, kdk-log-01 first.
  Everyone logs in once more (the token format changed).
- The log reports when the background encryption of the Update history is done.

**Later key changes:**

- After any `RotateEncryptionKey` (Komodo writes a new `encryption.key`), re-save
  it with the `op item get | jq | op item edit` pipe above, in the same step.
- After a `core.key` change, use
  `ssh … 'sudo cat /opt/kdk-lab/komodo/keys/core.key' | env -u OP_SERVICE_ACCOUNT_TOKEN op document edit komodo-core-key --vault kdk-cluster - > /dev/null && echo stored`.

**Lockout points:**

- A periphery without `core_public_keys` turns red. Do step 2 on it.
- Core does not start. Read the log: a short `jwt_secret`, an empty or invalid
  key file, or a config it cannot parse.

**Rollback, only while every periphery is still 2.3.4.** This is the same
sequence as the 3e rehearsal. Run it in a root shell (`sudo -i` on kdk-dkr-01).
The DB credentials reach the containers through the environment (`-e NAME`),
never on a command line:

```bash
cd /opt/kdk-lab/stacks/komodo/stacks/komodo
C234=ghcr.io/moghtech/komodo-core:2.3.4@sha256:91b2afd7b3bb2abea0ebd3046d65ec457eb1f3d505868d1d60cb0f8562490ef9
MONGO=docker.io/library/mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c
D=$(ls -1 /opt/kdk-lab/komodo/pre-2.4 | grep -E '^[0-9]{4}-' | tail -1); echo "$D"
docker compose stop core   # no-sudo-ok (root shell)
set -a; . ./.env; set +a; umask 077
export U="$KOMODO_DB_USERNAME" P="$KOMODO_DB_PASSWORD" KOMODO_CLI_DATABASE_TARGET_USERNAME="$KOMODO_DB_USERNAME" KOMODO_CLI_DATABASE_TARGET_PASSWORD="$KOMODO_DB_PASSWORD"
# 1. drop the encrypted DB first (a restore upserts and does not clear it)
docker run --rm --network komodo_default -e U -e P $MONGO mongosh --quiet --nodb --eval 'db = connect("mongodb://" + encodeURIComponent(process.env.U) + ":" + encodeURIComponent(process.env.P) + "@ferretdb:27017/komodo?authSource=admin"); printjson(db.dropDatabase())'   # no-sudo-ok (root shell)
# 2. restore with the 2.3.4 km; it can log a failed collection and still print "Finished", so grep its output
docker run --rm --network komodo_default -v /opt/kdk-lab/komodo/pre-2.4:/backups:ro -e KOMODO_CLI_DATABASE_TARGET_ADDRESS=ferretdb:27017 -e KOMODO_CLI_DATABASE_TARGET_DB_NAME=komodo -e KOMODO_CLI_DATABASE_TARGET_USERNAME -e KOMODO_CLI_DATABASE_TARGET_PASSWORD --entrypoint km $C234 database restore -y --restore-folder "$D" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' > /root/komodo-restore.log   # no-sudo-ok (root shell)
grep -inE 'fail|error' /root/komodo-restore.log && echo "RESTORE PROBLEM: do not start 2.3.4" || echo restore-clean
# 3. per-collection counts must equal the dump's (3b)
docker run --rm --network komodo_default -e U -e P $MONGO mongosh --quiet --nodb --eval 'db = connect("mongodb://" + encodeURIComponent(process.env.U) + ":" + encodeURIComponent(process.env.P) + "@ferretdb:27017/komodo?authSource=admin"); db.getCollectionNames().sort().forEach(c => { const n = db.getCollection(c).countDocuments({}); if (n > 0) print(c + " " + n) })' | sort > /root/komodo-restore-counts.txt   # no-sudo-ok (root shell)
diff /opt/kdk-lab/komodo/pre-2.4/expected-counts.txt /root/komodo-restore-counts.txt && echo counts-match
# 4. the pre-2.4 core.key (same public key, no post-quantum part; 2.3.4 panics on the 2.4 file)
install -m 600 -o root -g root /root/komodo-pre-2.4-keys/core.key /opt/kdk-lab/komodo/keys/core.key
#    fallback ONLY if that saved copy is missing: strip the post-quantum key in place (upstream "Downgrading private key files")
#    K=/opt/kdk-lab/komodo/keys/core.key; openssl pkey -in $K -out $K.plain && cp $K.plain $K && rm $K.plain
openssl pkey -in /opt/kdk-lab/komodo/keys/core.key -pubout | cmp - /opt/kdk-lab/komodo/keys/core.pub && echo pair-ok
unset U P KOMODO_CLI_DATABASE_TARGET_USERNAME KOMODO_CLI_DATABASE_TARGET_PASSWORD; exit
```

Go on only with `restore-clean` and `counts-match`. Then revert #711 on main,
repeat the fetch and reset, check that `grep komodo-core: compose.yaml` shows
2.3.4, and run `sudo docker compose up -d --no-deps core`.

Keep `encryption.key`: 2.3 ignores it, and a second 2.4 attempt can reuse it.
Delete `/root/komodo-restore.log` and `/root/komodo-restore-counts.txt` when
done.

## Step 6 — upgrade the peripheries, one at a time

Wait until Core 2.4 has run cleanly, for example over one nightly backup. Use
the same host order as step 2, and follow the timing rule. The installer is
pinned to the v2.4.0 commit, and its hash is checked before it runs:

```bash
ssh kdkadmin@<ip> 'curl -fsSL -o /tmp/setup-periphery.py https://raw.githubusercontent.com/moghtech/komodo/92fd75dedf355ed0f92bfcdcb8e3fa32ce869451/scripts/setup-periphery.py && echo "789c0edb10815449230d50b3a3a32ad06d752f4edf511c4b6501a857420b8144  /tmp/setup-periphery.py" | sha256sum -c - && sudo HOME=/root python3 /tmp/setup-periphery.py --version v2.4.0; rm -f /tmp/setup-periphery.py'
```

The installer keeps the existing config and unit file. It sets the config to
`0600` on dkr-04 and log-01 (they are `0640` today), installs the binary, and
restarts periphery.

**Validate:**

- `ssh kdkadmin@<ip> '/usr/local/bin/periphery --version; sudo ls /etc/komodo/keys'`
  shows `2.4.0` and a new `core.pq`.
- The step 2 journal checks hold for the new start. On 2.4, a config it cannot
  parse stops periphery instead.
- The server is green, and its version in the UI is 2.4.0.

**Lockout points:** periphery 2.4 does not start on an empty `core.pub`, a
config it cannot parse, or an invalid `core_public_keys`. Read
`journalctl -u periphery`.

- `Core proved the public key ..., but not the post-quantum key`: remove that
  line from `/etc/komodo/keys/core.pq` and restart.
- Server **Invalid Pubkey**: check that the key in the dialog (`<key>.<fingerprint>`)
  equals, in full, the `PeripheryStartup: Public Key:` line of the current start
  (journal filtered by `InvocationID`, as in step 2; an unfiltered `grep -m1`
  returns the oldest start, a 2.3.4 key without the fingerprint), then confirm it.

**Rollback (one host).** Swap the whole keys directory back. A copy over the
top would leave the 2.4 `core.pq` and the post-quantum `periphery.key` in place:

```bash
ssh kdkadmin@<ip> 'sudo systemctl stop periphery && sudo mv /etc/komodo/keys /root/periphery-keys.2.4-failed && sudo cp -a /root/periphery-keys.pre-2.4 /etc/komodo/keys && sudo ls -la /etc/komodo/keys'   # periphery.key/.pub + core.pub, no core.pq
ssh kdkadmin@<ip> 'curl -fsSL -o /tmp/setup-periphery.py https://raw.githubusercontent.com/moghtech/komodo/3e2c675d43ffd80f9d4eaab3da3887cc7dab5a05/scripts/setup-periphery.py && echo "f7e81889d7bda62f627d4b87cf6ac3ecb943db7bcbf40a22faec4c660d8b80f1  /tmp/setup-periphery.py" | sha256sum -c - && sudo HOME=/root python3 /tmp/setup-periphery.py --version v2.3.4; rm -f /tmp/setup-periphery.py'
```

Then, in the UI, accept the Server's key. The dialog drops the post-quantum key
that Core keeps for it.

After the last host, open a follow-up PR (done: #720, with step 7.2):

- Bump both cloud-init installs (`kdk-dkr-04-user-data.yaml`,
  `kdk-log-01-vendor-data.yaml`) to `v2.4.0` at the pinned commit, with
  Core's key pinned in place of the passkeys hand step
  (`docs/hosts/kdk-dkr-04.md` "Provisioning").
  Done as `write_files` of `core_public_keys = "file:/etc/komodo/keys/core.pub"`,
  `core.pub` and `core.pq` (byte-identical to the live hosts), with the
  installer run **without** `--core-public-keys`. With one key and v2.4.0 that
  flag writes `keys/core.pub` but comments out an explicit `core_public_keys`
  line (the 2.4 default pin), so a rebuild would not fail closed like the
  live hosts.
- Set the "pin both" line in `docs/services/komodo.md` to 2.4.

## Step 7 — remove passkeys (last)

All 7 peripheries are on 2.4, and step 2's `core_public_keys` is in place. On
2.4, `passkeys` is ignored.

Status 2026-12-29: 1 done; 2 is PR #720, deploy pending; 3–5 open.

1. On each host, in VS Code, delete the `passkeys` line. Run the parse check
   from step 2, restart (timing rule), and run the step 2 journal checks. Check
   that the server is green.
2. In a PR, drop `KOMODO_PASSKEY` from `stacks/komodo/compose.yaml` and
   `.env.tpl`. In `docs/services/komodo.md`, remove `komodo-passkey` from the
   secrets, and add `komodo-encryption-key` and `komodo-core-key`. Hand deploy
   as in step 5 (fetch and reset the clone, check the `komodo-core:` tag reads
   `2.4.0`, `sudo docker compose up -d --no-deps core`). Then check that
   `sudo docker exec komodo-core-1 env | grep -c '^KOMODO_PASSKEY='` returns `0`.
   The rendered `.env` on the host keeps the old line until the next
   `pre_deploy` render; compose no longer reads it, so that is harmless.
   Upstream check: the v2.4.0 source (commit `92fd75dedf35`) has no
   `KOMODO_PASSKEY` and no Core `passkey` setting, and the release notes say
   `passkey` / `passkeys` "are now ignored".
3. Only after the step 7.2 check prints `0` (until the host clone has the new
   `.env.tpl`, its `op inject` still reads the item), archive it: `env -u OP_SERVICE_ACCOUNT_TOKEN op item delete komodo-passkey --vault kdk-cluster --archive`.
4. Old DB backups still hold plaintext copies of the secrets Komodo stores, such
   as git and registry tokens and secret Variables. Rotate them if that matters
   ([rotate a secret](rotate-a-secret.md)).
5. A few days after the last step, delete the rollback copies. They hold
   plaintext secrets, and `pre-2.4/` also goes to the NAS and offsite every
   night:
   - on kdk-dkr-01: `sudo rm -r /opt/kdk-lab/komodo/pre-2.4 /root/komodo-pre-2.4-keys`
   - on every host: `sudo rm -r /root/periphery-keys.pre-2.4 /root/periphery-keys.2.4-failed /root/periphery.config.toml.pre-2.4`
   - the image hold containers from step 5, on kdk-dkr-01: `sudo docker rm komodo-core-234-hold komodo-mongo-hold`

**Rollback:** put the `passkeys` line back. It is unused on 2.4, so there is
nothing to restore.

## Other 2.4 changes that touch this lab

- **Core drops idle connections after 30 s.** Traefik reuses idle upstream
  connections for longer, so an occasional `502` is possible. If you see one,
  set `KOMODO_HTTP_HEADER_READ_TIMEOUT_SECONDS` above Traefik's idle timeout.
- **Unhealthy containers report `Unhealthy`**, and `StackUnhealthy` alerts are
  on by default. `deploy-changed` only tests `state === "stopped"`, so it is
  unaffected.
- **Stacks with no error-free deploy** lose their recorded project name once.
  Core logs the count. Such a stack shows as not deployed until its next clean
  deploy.
- **DB backup files become `0600` root.** `backup-dkr-01`'s rsync runs as root,
  and the NAS keeps uid 0, so the copy still works.
- **Compose projects are exclusive.** 2.4 refuses to deploy a Stack into a
  compose project that another Stack deployed on the same server. There is no
  clash today: the only `project_name` is `monitoring-ext` → `monitoring` on
  kdk-mon-01, and the compose `name:` values are unique.
- **`ListUpdates` text queries are rejected.** The dashboard's query filters on
  `start_ts` only, which is still allowed.
