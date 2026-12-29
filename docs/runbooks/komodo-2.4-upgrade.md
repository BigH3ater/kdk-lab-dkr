---
title: Komodo 2.3.4 → 2.4 upgrade (keys, encryption, passkey removal)
updated: 2026-12-28
tags: [homelab/process, komodo]
---

# Komodo 2.3.4 → 2.4 upgrade

Komodo 2.4 removes **passkey** auth between Core and Periphery, adds a
post-quantum key to every key file, and **encrypts secrets on the database with
`/config/keys/encryption.key`**. Renovate PR #711 bumps only the Core image. This
runbook is the full order. Each step has its own validation and rollback. Do
**not** merge #711 before step 5.

Sources: the [v2.4.0 release notes](https://docs.mogh.tech/komodo/docs/releases/v2.4.0),
and the upstream source at `v2.3.4` / `v2.4.0` (periphery `connection/server.rs`,
`state.rs`; core `encryption.rs`; `scripts/setup-periphery.py`).

## Why the order matters

| Fact (checked 2026-12-28) | Consequence |
|---|---|
| Core's `/config/keys` (`core.key`, `core.pub`) was not mounted before step 1. The files were made at container creation (2026-10-31 05:52Z) | Every **recreate** (image bump, compose change) made a **new Core key pair**. A restart kept it |
| All 7 peripheries are 2.3.4 with `passkeys` only, no `core_public_keys`, and no `keys/core.pub` | Nothing pins Core's key today, so a new key was harmless until now |
| Periphery 2.3.4: once `core_public_keys` is set, the key login is used and `passkeys` is ignored | Key auth can be tested on 2.3.4, and rolled back by removing one line |
| Core 2.4 has no passkey login. A 2.3.4 periphery with only `passkeys` **cannot be reached**. With `core_public_keys` it works (without the post-quantum part) | Step 2 must be done on all 7 before Core goes to 2.4 |
| Core 2.4 loads an existing `encryption.key`. If the file is missing and the DB already holds encrypted values, Core **refuses to start**. It does not make a new key over encrypted data | Create the key in 1Password and write the file **before** the first 2.4 start (step 4) |
| A downgrade of Core needs the **pre-upgrade DB backup** and a key file without the post-quantum part | Step 3 sets both aside |
| 2.3 Core with a 2.4 Periphery: not documented upstream | Not used. Peripheries are upgraded only after Core |

Losing Komodo control (a server shows red) never stops running containers, and
SSH to every host keeps working. Each lockout below is fixed over SSH.

Current Core public key (public, safe to compare against):
`MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=`

Hosts (periphery `systemd` unit `periphery`, binary `/usr/local/bin/periphery`,
config `/etc/komodo/periphery.config.toml`, keys `/etc/komodo/keys/`):
kdk-dkr-01 `10.1.20.20`, kdk-dkr-04 `10.1.20.22`, kdk-dkr-dmz-01 `192.168.191.20`,
kdk-log-01 `10.1.20.21`, kdk-mon-01 `10.1.20.30`, kdk-dkr-02 `10.1.30.21`,
kdk-dkr-03 `10.1.30.22`. Installed with upstream `setup-periphery.py`. The repo
pins the periphery version only in the cloud-init of kdk-dkr-04 and kdk-log-01.

Run every Core step on kdk-dkr-01 more than 2 minutes away from a
:00/:15/:30/:45 `gitops-sync` tick, with no deploy running (Komodo → Updates).
Recreating Core ends a procedure that is running. Hold `resources.toml` merges
for the window.

## Step 1 — persist Core's keys (this PR, Core stays 2.3.4)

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

**1b. Gate: all four must pass before 1c.**

```bash
sudo docker exec komodo-core-1 cat /config/keys/core.key | sudo cmp - /opt/kdk-lab/komodo/keys/core.key && echo key-same
sudo docker exec komodo-core-1 cat /config/keys/core.pub | sudo cmp - /opt/kdk-lab/komodo/keys/core.pub && echo pub-same
sudo openssl pkey -in /opt/kdk-lab/komodo/keys/core.key -pubout | sudo cmp - /opt/kdk-lab/komodo/keys/core.pub && echo pair-ok
sudo ls -la /opt/kdk-lab/komodo/keys   # drwx------ root root; core.key + core.pub, -rw------- root root
```

**1c. Move Komodo's clone of the repo to main, then recreate only `core`.**
The clone at `/opt/kdk-lab/stacks/komodo` is at an old commit that is no
longer on main (history rewrite), so `git pull` fails and a bare `up -d`
redeploys the old file.

```bash
cd /opt/kdk-lab/stacks/komodo
sudo git fetch -q origin main && sudo git reset -q --hard origin/main
grep -nE 'komodo-core:|/config/keys' stacks/komodo/compose.yaml   # komodo-core:2.3.4 + target: /config/keys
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

UI: Servers lists all 7 servers green. After the next nightly backup run:
`ssh kdkadmin@10.1.20.20 'sudo ls /mnt/backup/dkr/kdk-dkr-01/komodo/'` has no
`keys`.

**Rollback:** revert the PR and repeat 1c. Core then makes a new key pair. That
is harmless **only while no periphery has `core_public_keys`** (before step 2).
After step 2, never roll back this way. Fix forward instead.

## Step 2 — pin Core's key on all 7 peripheries (everything still 2.3.4)

One host at a time. Order: kdk-log-01, kdk-mon-01, kdk-dkr-04, kdk-dkr-03,
kdk-dkr-02, kdk-dkr-dmz-01, then kdk-dkr-01. Replace `<ip>`.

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

Periphery 2.3.4 **skips a config it cannot parse, with a warning only**. That
would drop `bind_ip`, `allowed_ips` and the auth settings together. Parse the
file before the restart. The check prints key names only:

```bash
ssh kdkadmin@<ip> 'sudo python3 -c "import tomllib; c = tomllib.load(open(\"/etc/komodo/periphery.config.toml\", \"rb\")); print(sorted(c), c[\"core_public_keys\"])"'
# expect bind_ip, core_public_keys, passkeys, port, ssl_enabled, stack_dir (+ allowed_ips, root_directory on dkr-04/log-01)
ssh kdkadmin@<ip> 'sudo systemctl restart periphery; sleep 5; systemctl is-active periphery; sudo ss -lntp | grep ":8120 "'   # active; listening on <ip>:8120 only
ssh kdkadmin@<ip> 'sudo journalctl -u periphery --since "-3min" --no-pager | grep -iE "logged in|passkey|invalid|error" | tail -5'
```

Pass when the server is green in the UI and the journal shows `Logged in to
Komodo Core` with **no** `Authenticating using Passkeys` warning.

**Lockout points:**

- Periphery side: if `core.pub` is missing, periphery 2.3.4 exits at start. If
  it holds the wrong key, periphery rejects Core. Either way the server shows red.
- Core side: the passkey login never checks the Server's stored periphery key
  (`info.public_key`). The key login does. If a value is stored and differs, Core
  logs `Core failed to validate Periphery public key`, and the server shows
  **Invalid Pubkey**. Fix: confirm the key in the UI after checking it against
  `sudo sed -n 2p /etc/komodo/keys/periphery.pub` on the host. On 2026-12-28 the
  value was empty for all 7 servers (from the nightly `Server.gz`), so Core
  accepts the key and pins it.

**Rollback:** in VS Code, delete the `core_public_keys` line, then
`sudo systemctl restart periphery`. The passkey login returns.

## Step 3 — the day of the upgrade: checks and backups

```bash
ssh kdkadmin@10.1.20.20
# 2.4 refuses a jwt_secret under 32 bytes and ignores the example webhook secret (2026-12-28: both 64)
for v in KOMODO_JWT_SECRET KOMODO_WEBHOOK_SECRET; do sudo docker exec komodo-core-1 sh -c "x=\$(printenv $v); echo $v \${#x}"; done
```

1. Komodo UI → Procedures → **Backup Core Database** → Run. Wait for success.
2. Copy that dated folder out of the pruned `backups/` folder, and copy the
   pre-2.4 key files (which 2.3 can still read) out of `/opt/kdk-lab`. That keeps
   them out of the NAS rsync:

   ```bash
   D=$(sudo ls -1 /opt/kdk-lab/komodo/backups | grep -E '^[0-9]{4}-' | tail -1); echo "$D"
   sudo install -d -o root -g root -m 0700 /opt/kdk-lab/komodo/pre-2.4 /root/komodo-pre-2.4-keys
   sudo cp -a "/opt/kdk-lab/komodo/backups/$D" /opt/kdk-lab/komodo/backups/Stats.gz /opt/kdk-lab/komodo/pre-2.4/
   sudo cp -a /opt/kdk-lab/komodo/keys/. /root/komodo-pre-2.4-keys/
   ```

3. On every periphery host: `ssh kdkadmin@<ip> 'sudo cp -a /etc/komodo/keys /root/periphery-keys.pre-2.4 && sudo cp -a /etc/komodo/periphery.config.toml /root/periphery.config.toml.pre-2.4'`.
4. Confirm step 2 is done everywhere: on each host, `sudo grep -c '^core_public_keys' /etc/komodo/periphery.config.toml` returns `1`.
5. The step 5 rollback uses the 2.3.4 `km`. Checked on 2026-12-28 against
   `km database restore --help` and the v2.3.4 source, but never run:
   `-y`, `--restore-folder <dated folder>`, a backups folder of `/backups`, the
   `KOMODO_CLI_DATABASE_TARGET_{ADDRESS,USERNAME,PASSWORD,DB_NAME}` variables, and
   a top-level `Stats.gz` that is restored too (hence the copy above).

## Step 4 — create the encryption key in 1Password, then write it to the host

This is a Password item (`{service}-{credential-type}`, field `password`), not an
API Credential. Run it on the laptop. The write lane needs the user session.

```bash
env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
  --title komodo-encryption-key password="$(openssl rand -base64 32)"
op read -n "op://kdk-cluster/komodo-encryption-key/password" \
  | ssh kdkadmin@10.1.20.20 'sudo install -m 600 -o root -g root /dev/stdin /opt/kdk-lab/komodo/keys/encryption.key'
ssh kdkadmin@10.1.20.20 'sudo wc -c < /opt/kdk-lab/komodo/keys/encryption.key'   # 44
[ "$(op read -n 'op://kdk-cluster/komodo-encryption-key/password' | sha256sum)" = \
  "$(ssh kdkadmin@10.1.20.20 'sudo cat /opt/kdk-lab/komodo/keys/encryption.key' | sha256sum)" ] && echo match
```

Core 2.3.4 ignores the file. **Rollback:** delete the file. Nothing has used the
key yet.

## Step 5 — merge #711 and hand deploy Core 2.4

The merge deploys nothing: `komodo` is `deploy = false` and is skipped by
`deploy-changed`. Then, on kdk-dkr-01:

```bash
cd /opt/kdk-lab/stacks/komodo
sudo git fetch -q origin main && sudo git reset -q --hard origin/main
grep -n 'komodo-core:' stacks/komodo/compose.yaml   # 2.4.0
cd stacks/komodo
sudo docker compose pull core && sudo docker compose up -d --no-deps core
sudo docker logs -f komodo-core-1 2>&1 | grep -iE 'public key|encryption key|generated a new|encrypt|error'
```

Validate:

- The log shows `Public Key: MCowBQYDK2VuAyEAJbYLCywY6awc9Rcq3kguzuN6TY2nmDXICPvelDp/O2E=.<fingerprint>`
  (the same key, now with a fingerprint) and `Encryption key id: <id>`. It must
  **not** show `Generated a new encryption key`.
- `sudo wc -c < /opt/kdk-lab/komodo/keys/encryption.key` is still `44`.
  `core.key` grew: the post-quantum key was added.
- Record the non-secret id: `env -u OP_SERVICE_ACCOUNT_TOKEN op item edit komodo-encryption-key --vault kdk-cluster 'key-id[text]=<id>'`.
- `/version` returns `2.4.0`. `sudo docker ps --filter name=komodo-core-1 --format '{{.Status}}'` shows `(healthy)`.
- All 7 servers are green while still on Periphery 2.3.4. Everyone logs in once
  more (the token format changed).
- The log reports when the background encryption of the Update history is done.
- Optional (owner decision), a backup of the new `core.key`:
  `ssh kdkadmin@10.1.20.20 'sudo cat /opt/kdk-lab/komodo/keys/core.key' | env -u OP_SERVICE_ACCOUNT_TOKEN op document create - --vault kdk-cluster --title komodo-core-key --file-name core.key`.

**Lockout points:**

- A periphery without `core_public_keys` turns red. Do step 2 on it.
- Core does not start. Read the log: a short `jwt_secret`, an empty or invalid
  key file, or a config it cannot parse.

**Rollback, only while every periphery is still 2.3.4:**

Run this in a root shell (`sudo -i` on kdk-dkr-01). The DB credentials go to
the containers through the environment (`-e NAME`), never on a command line:

```bash
cd /opt/kdk-lab/stacks/komodo/stacks/komodo
docker compose stop core   # no-sudo-ok (root shell)
set -a; . ./.env; set +a
export U="$KOMODO_DB_USERNAME" P="$KOMODO_DB_PASSWORD"
# 1. drop the encrypted DB (a restore does not clear it)
docker run --rm --network komodo_default -e U -e P mongo:8 mongosh --quiet --nodb --eval 'db = connect("mongodb://" + encodeURIComponent(process.env.U) + ":" + encodeURIComponent(process.env.P) + "@ferretdb:27017/komodo?authSource=admin"); printjson(db.dropDatabase())'   # no-sudo-ok (root shell)
# 2. restore the step 3 copy with the 2.3.4 km
export KOMODO_CLI_DATABASE_TARGET_USERNAME="$U" KOMODO_CLI_DATABASE_TARGET_PASSWORD="$P"
docker run --rm --network komodo_default -v /opt/kdk-lab/komodo/pre-2.4:/backups:ro -e KOMODO_CLI_DATABASE_TARGET_ADDRESS=ferretdb:27017 -e KOMODO_CLI_DATABASE_TARGET_DB_NAME=komodo -e KOMODO_CLI_DATABASE_TARGET_USERNAME -e KOMODO_CLI_DATABASE_TARGET_PASSWORD --entrypoint km ghcr.io/moghtech/komodo-core:2.3.4 database restore -y --restore-folder '<dated folder>'   # no-sudo-ok (root shell)
# 3. the pre-2.4 core.key (same public key, no post-quantum part)
install -m 600 -o root -g root /root/komodo-pre-2.4-keys/core.key /opt/kdk-lab/komodo/keys/core.key
unset U P KOMODO_CLI_DATABASE_TARGET_USERNAME KOMODO_CLI_DATABASE_TARGET_PASSWORD; exit
```

Then revert #711 on main, repeat the fetch/reset, and run
`sudo docker compose up -d --no-deps core`. Keep `encryption.key`: 2.3 ignores
it, and a second 2.4 attempt can reuse it.

## Step 6 — upgrade the peripheries, one at a time

Wait until Core 2.4 has run cleanly, for example over one nightly backup. Use
the same host order as step 2.

```bash
ssh kdkadmin@<ip> 'curl -fsSL https://raw.githubusercontent.com/moghtech/komodo/v2.4.0/scripts/setup-periphery.py | sudo HOME=/root python3 - --version v2.4.0'
```

The installer keeps the existing config and unit file. It sets the config to
`0600` on dkr-04 and log-01 (they are `0640` today), installs the binary, and
restarts periphery.

Validate: `ssh kdkadmin@<ip> '/usr/local/bin/periphery --version; sudo ls /etc/komodo/keys'`
shows `2.4.0` and a new `core.pq`. The server is green, and its version in the
UI is 2.4.0. On 2.4, `cancel deploy` and the healthcheck-aware state also work.

**Lockout points:** periphery 2.4 does not start on an empty `core.pub`, a
config it cannot parse, or an invalid `core_public_keys`. Read
`journalctl -u periphery`.

- `Core proved the public key ..., but not the post-quantum key`: remove that
  line from `/etc/komodo/keys/core.pq` and restart.
- Server **Invalid Pubkey**: check that the key in the dialog matches the
  periphery's startup log, then confirm it.

**Rollback (one host).** Swap the whole keys directory back. A copy over the
top would leave the 2.4 `core.pq` and post-quantum `periphery.key` in place:

```bash
ssh kdkadmin@<ip> 'sudo systemctl stop periphery && sudo mv /etc/komodo/keys /root/periphery-keys.2.4-failed && sudo cp -a /root/periphery-keys.pre-2.4 /etc/komodo/keys && sudo ls -la /etc/komodo/keys'   # periphery.key/.pub + core.pub, no core.pq
ssh kdkadmin@<ip> 'curl -fsSL https://raw.githubusercontent.com/moghtech/komodo/v2.3.4/scripts/setup-periphery.py | sudo HOME=/root python3 - --version v2.3.4'
```

Then, in the UI, accept the Server's key. The dialog drops the post-quantum key
that Core keeps for it.

After the last host, open a follow-up PR:

- Bump both cloud-init installs (`kdk-dkr-04-user-data.yaml`,
  `kdk-log-01-vendor-data.yaml`) to `v2.4.0`, with
  `--core-public-keys=<Core key>` in place of the passkeys hand step
  (`docs/hosts/kdk-dkr-04.md` "Provisioning").
- Set the "pin both" line in `docs/services/komodo.md` to 2.4.

## Step 7 — remove passkeys (last)

All 7 peripheries are on 2.4, and step 2's `core_public_keys` is in place. On 2.4
`passkeys` is ignored.

1. On each host, in VS Code, delete the `passkeys` line. Run the parse check
   from step 2, restart, and check that the server is green.
2. In a PR, drop `KOMODO_PASSKEY` from `stacks/komodo/compose.yaml` and
   `.env.tpl`. In `docs/services/komodo.md`, remove `komodo-passkey` from the
   secrets and add `komodo-encryption-key`. Hand deploy as in step 5. Then check
   that `sudo docker exec komodo-core-1 env | grep -c '^KOMODO_PASSKEY='` returns `0`.
3. Archive the item: `env -u OP_SERVICE_ACCOUNT_TOKEN op item delete komodo-passkey --vault kdk-cluster --archive`.
4. Old DB backups still hold plaintext copies of the secrets Komodo stores, such
   as git and registry tokens and secret Variables. Rotate them if that matters
   ([rotate a secret](rotate-a-secret.md)).

5. A few days after the last step, delete the rollback copies. They hold
   plaintext secrets, and `pre-2.4/` also goes to the NAS and offsite every night:
   on kdk-dkr-01, `sudo rm -r /opt/kdk-lab/komodo/pre-2.4 /root/komodo-pre-2.4-keys`;
   on every host, `sudo rm -r /root/periphery-keys.pre-2.4 /root/periphery-keys.2.4-failed /root/periphery.config.toml.pre-2.4`.

**Rollback:** put the `passkeys` line back. It is unused on 2.4, so there is
nothing to restore.

## Other 2.4 changes that touch this lab

- **Core drops idle connections after 30 s.** Traefik reuses idle upstream
  connections for longer, so an occasional `502` is possible. If seen, set
  `KOMODO_HTTP_HEADER_READ_TIMEOUT_SECONDS` above Traefik's idle timeout.
- **Unhealthy containers report `Unhealthy`**, and `StackUnhealthy` alerts are on
  by default. `deploy-changed` only tests `state === "stopped"`, so it is
  unaffected.
- **Stacks with no error-free deploy** lose their recorded project name once.
  Core logs the count. Such a stack shows as not deployed until its next clean
  deploy.
- **DB backup files become `0600` root.** `backup-dkr-01`'s rsync runs as root,
  and the NAS keeps uid 0, so the copy still works.
- 2.4 refuses to deploy a Stack into a compose project that another Stack
  deployed on the same server. No clash today: the only `project_name` is
  `monitoring-ext` → `monitoring` on kdk-mon-01, and the compose `name:` values
  are unique.
- The dashboard's `ListUpdates` query filters on `start_ts` only. That is still
  allowed: text queries are what 2.4 rejects.
