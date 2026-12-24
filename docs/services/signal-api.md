---
title: Signal relay (signal-api)
host: kdk-dkr-01
stack: signal-api
tier: internal
status: new
storage: yes
secrets: [signal-api-account]
updated: 2026-12-23
tags: [homelab/stack, tier/internal, status/new]
---

# Signal relay (signal-api)

A Signal messaging relay for lab agents: the lab SRE agent first, local-model agents
(Hermes Agent) later. Agents use it to message the owner and read the replies. It runs
plain [signal-cli](https://github.com/AsamK/signal-cli) as a daemon with its HTTP
JSON-RPC interface, which is the API that Hermes Agent's Signal adapter speaks.

Testing stage (owner decision 2026-12-24: Signal instead of Telegram, because Telegram
bot chats are not end-to-end encrypted). No client is connected yet and no account is
registered by the deploy.

**Related:** [[opencode-agent]] · [[backups]] · [[kdk-dkr-01]]

## What it is and is not

- **Is:** a two-way chat channel for status messages and replies, on a dedicated Signal
  number. Messages are end-to-end encrypted between signal-cli and the owner's phone.
- **Is not** the pager (Pushover stays) or an approval channel (approvals are planned
  on a 2FA web page). Signal has no bot API: signal-cli is an unofficial client that
  acts as a normal Signal device.
- **Is not** encrypted or authenticated between an agent and signal-cli: that hop is
  plain HTTP on an internal Docker network. The network is the boundary.

## At a glance

| Field | Value |
|---|---|
| Endpoint | `http://signal-api:8080` on the Docker network `signal-api` only. No published port, no Traefik route, no DNS name |
| API | `POST /api/v1/rpc` (JSON-RPC), `GET /api/v1/events?account=...` (Server-Sent Events), `GET /api/v1/check` (200, empty body) |
| Auth | **none**. Whoever reaches the API controls every account in the daemon |
| Host | [[kdk-dkr-01]] (48 GB, ~39 GB available on 2026-12-23; the container uses ~300 MB) |
| Stack | `stacks/signal-api`: one service `signal-cli` (container `signal-cli`, network alias `signal-api`) |
| Image | `ghcr.io/asamk/signal-cli:0.14.11` |
| Data | `/opt/kdk-lab/signal-api/data` → `/var/lib/signal-cli`: the account keys and message database. **Treat as a secret.** uid/gid 999 (the image's `signal-cli` user), mode 700 |
| Secrets | `kdk-cluster/signal-api-account` (`password` = registration-lock PIN, `number` = the dedicated number), created in the hand steps. Nothing is rendered into the stack: no `.env` |
| Backup | nightly with the rest of `/opt/kdk-lab`; caveats and a proposal under "Backup" |
| Deploy | Komodo stack `signal-api` (webhook + poll); pre_deploy creates the data dir |
| Blast radius | Signal chat for agents only; nothing depends on it yet |

## Why this image

- **Official image, JVM build.** `ghcr.io/asamk/signal-cli` is built by the signal-cli
  project from its own `Containerfile`. Tags: `x.y.z` (JVM), `x.y.z-native` (GraalVM),
  `x.y.z-client`, and commit SHAs. Renovate is held to plain `x.y.z` (`renovate.json`).
- **Not `-native`.** The native binary requires x86-64-v3 (AVX2). kdk-dkr-01 has a
  Xeon E5-2643 v2 (Ivy Bridge, no AVX2), and the binary failed under an emulated Ivy
  Bridge CPU with `CPU ISA level is lower than required`. The JVM build started, loaded
  libsignal and answered JSON-RPC under the same emulation. kdk-dkr-04 has AVX2 and
  could run `-native`, but the client network is a host-local bridge, so the relay has
  to sit on the same host as its clients (the agent stacks on kdk-dkr-01). The native
  build would save only about 70 MB, because it also unpacks libsignal to `/tmp`.
- **Not `bbernhard/signal-cli-rest-api`.** Its REST API (`/v1/about`, `/v2/send`) is a
  different API from signal-cli's own HTTP daemon, and Hermes Agent speaks the latter.

## Exposure and networks

The daemon has no authentication. A caller can send as the account, read every
incoming message, register a number or link a device. So:

- No `ports:`, no Traefik labels, never on `proxy`.
- **Client network `signal-api`** (fixed name, `internal: true`, bridge gateway mode
  `isolated`): no route out and no host address. A client stack gets access by joining
  it. **Joining it is a security decision**, reviewed like any other stack change.
- **`egress`**: signal-cli's way out to Signal's servers (`chat.signal.org`,
  `storage.signal.org`, the CDNs, port 443). DOCKER-USER on kdk-dkr-01 drops RFC1918
  destinations, so it reaches the internet but not the lab.
- The daemon binds to `signal-api:8080`. That alias exists only on the client network,
  so the socket listens on the client-network address only. Nothing listens on the
  egress side, and the host can't reach the client network (laptop test: from the host,
  the egress address refused and the client address timed out).
- **Host header check.** When bound to a name, signal-cli accepts only
  `Host: signal-api[:8080]` or `localhost`, and answers `421` to anything else. Clients
  must use exactly `http://signal-api:8080`, not the container name or an IP.
- Logs: `--scrub-log` removes phone numbers and UUIDs from the log, and
  `--no-receive-stdout` keeps received messages out of the container log (Alloy ships
  it to Loki).
- `dns_search: "."`, as in opencode-agent: kdk-dkr-01 searches `kmkdp.com` and the
  AdGuard wildcard points at Traefik. **Every client must set it too.** Without it, if
  the `signal-api` name doesn't resolve (client not on the network, relay stopped),
  `signal-api` becomes `signal-api.kmkdp.com`, and the client sends its JSON-RPC body
  (numbers, message text) to Traefik. This was seen in the laptop test: a container
  without `dns_search` got a Traefik 404.

### Connecting a client (later PRs)

```yaml
services:
  agent:
    dns_search: ["."]
    networks: [signal-api]          # plus whatever else the agent needs
networks:
  signal-api:
    external: true
```

- The client's Komodo `[[stack]]` gets `after = ["signal-api"]`, because the external
  network must exist first.
- Hermes: `SIGNAL_HTTP_URL=http://signal-api:8080`, `SIGNAL_ACCOUNT` from
  `kdk-cluster/signal-api-account` (`number` field) through the client's `.env.tpl`, and
  `SIGNAL_ALLOWED_USERS` set (the owner's number from 1Password). op-inject landmine:
  `op inject` resolves every bare `op://` URI and every `{{ }}` anywhere in the file,
  comments included.
- **Open, Hermes attachments:** Hermes sends outgoing attachments as file paths
  (`"attachments": ["/path"]`), and signal-cli opens that path in its own container.
  Across two containers that fails unless both mount a shared directory at the same
  path, or the client sends `data:` URIs. Text and incoming attachments are not
  affected. Decide this when Hermes is added.

## sigrpc helper

The image has no curl or wget. `stacks/signal-api/tools/sigrpc` (mounted read-only at
`/opt/kdk/sigrpc`) sends HTTP over bash's `/dev/tcp`. It is also the healthcheck.
Numbers, captcha, PIN and message text are read from **stdin**, never from argv:

```bash
ssh kdkadmin@10.1.20.20 'sudo docker exec signal-cli bash /opt/kdk/sigrpc check'      # HTTP/1.1 200 OK
printf '%s' '{"jsonrpc":"2.0","id":1,"method":"listAccounts"}' \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'  # {"jsonrpc":"2.0","result":[],"id":1}
```

`sigrpc events SECONDS` reads an account from stdin and prints the SSE stream for that
many seconds. Always `docker exec`, never `docker run` or `compose run` on a lab host
(docker-event-watch pages on unexpected exits). Don't run a second `signal-cli` process
in the container either. It would unpack libsignal again (~205 MB into the 512 MB
`/tmp`) and compete with the daemon for the account's lock. Everything goes through
the daemon's JSON-RPC.

## Hand steps (owner)

The daemon runs in **multi-account mode** (no `--account`), so registration and linking
are JSON-RPC calls to the running daemon. Every account-specific call carries
`"account": "<number>"`. In the v0.14.11 source, a verified or linked account is added
to the running daemon and starts receiving at once, with no restart. This is not tested
yet. If `listAccounts` doesn't show the account after `verify`, run
`ssh kdkadmin@10.1.20.20 'sudo docker restart signal-cli'`. Run the steps on the
laptop, after the deploy, and run the egress check under "Verify" first.

### (a) Register a dedicated number (recommended)

Use a number that belongs to the relay only: a prepaid SIM or a VoIP number that can
receive SMS or a voice call. **Never the owner's own number.** Registering a number
unregisters every other Signal client on it, so the owner's phone would be logged out.

```bash
# 1. The number (E.164, e.g. +1XXXXXXXXXX). Typed, not pasted into a file.
read -r SIGNAL_NUM
# 2. Captcha: open https://signalcaptchas.org/registration/generate.html, solve it,
#    right-click "Open Signal" and copy the link (signalcaptcha://...). Paste it here.
read -rs CAPTCHA
printf '{"jsonrpc":"2.0","id":1,"method":"register","params":{"account":"%s","captcha":"%s"}}' "$SIGNAL_NUM" "$CAPTCHA" \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # "result":{}
unset CAPTCHA
# No SMS (landline/VoIP)? Wait 60 s after the SMS attempt, then repeat the call with
# "voice":true added to params (voice works only after an SMS attempt).
# 3. The code from the SMS or call
read -r CODE
printf '{"jsonrpc":"2.0","id":2,"method":"verify","params":{"account":"%s","verificationCode":"%s"}}' "$SIGNAL_NUM" "$CODE" \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # "result":{}
unset CODE
```

Set the registration lock in the same step as the 1Password item, so the PIN exists
only in 1Password and in Signal:

```bash
# 4. Registration-lock PIN + the number in one kdk-cluster item, then set the PIN
env -u OP_SERVICE_ACCOUNT_TOKEN op item create --vault kdk-cluster --category password \
  --title signal-api-account --generate-password=20,letters,digits "number[text]=$SIGNAL_NUM"
op read op://kdk-cluster/signal-api-account/password | wc -c                        # 21
printf '{"jsonrpc":"2.0","id":3,"method":"setPin","params":{"account":"%s","pin":"%s"}}' \
  "$SIGNAL_NUM" "$(op read op://kdk-cluster/signal-api-account/password)" \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # "result":{}
# 5. Profile name the owner sees
printf '{"jsonrpc":"2.0","id":4,"method":"updateProfile","params":{"account":"%s","givenName":"kdk-lab"}}' "$SIGNAL_NUM" \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'
```

The registration lock means nobody can re-register the number without the PIN, which
matters once the number is recycled or a SIM is lost. Signal drops the lock after 7
days without activity; the daemon receives continuously, so it stays active. To
re-register later (lost data dir), pass `"pin"` in the `verify` params.

Test send and receive:

```bash
read -r OWNER_NUM                                   # the owner's own number, +1XXXXXXXXXX
printf '{"jsonrpc":"2.0","id":5,"method":"send","params":{"account":"%s","recipient":["%s"],"message":"signal-api test"}}' \
  "$SIGNAL_NUM" "$OWNER_NUM" \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # "results":[{"type":"SUCCESS",...}]
# Accept the message request on the phone, reply, and watch it arrive (120 s).
# This prints the message text to this terminal only, never to the container log.
printf '%s\n' "$SIGNAL_NUM" | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc events 120'
unset SIGNAL_NUM OWNER_NUM
```

### (b) Link as a secondary device of the owner's account (works, not recommended)

Linking needs no second number, but **the relay then holds the owner's whole Signal
account**: every contact, every group, every incoming message, and it can send as the
owner. Anything that can reach the API gets all of that. Use it only for a short test.

```bash
printf '%s' '{"jsonrpc":"2.0","id":1,"method":"startLink"}' \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # "deviceLinkUri":"sgnl://linkdevice?..."
# Show the URI as a QR code on the laptop (qrencode -t ansiutf8 '<uri>'), then at once:
printf '{"jsonrpc":"2.0","id":2,"method":"finishLink","params":{"deviceLinkUri":"%s","deviceName":"kdk-lab"}}' '<uri>' \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'   # waits for the scan
# Phone: Settings > Linked devices > Link new device > scan. The URI expires quickly.
```

The linked account has no number of its own: clients use the owner's number, and Hermes
replies through "Note to Self". Undo it by removing the device on the phone (Settings >
Linked devices), then delete the local copy with the `deleteLocalAccountData` method.

## Verify (after the deploy)

```bash
ssh kdkadmin@10.1.20.20 "sudo docker ps --filter name=signal-cli --format '{{.Names}} {{.Status}}'"   # Up (healthy)
ssh kdkadmin@10.1.20.20 'sudo docker exec signal-cli bash /opt/kdk/sigrpc check'                      # HTTP/1.1 200 OK
printf '%s' '{"jsonrpc":"2.0","id":1,"method":"version"}' \
  | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'                 # "version":"0.14.11"
ssh kdkadmin@10.1.20.20 'sudo docker port signal-cli; echo "ports done"'                              # nothing before "ports done"
ssh kdkadmin@10.1.20.20 'sudo stat -c "%a %u:%g" /opt/kdk-lab/signal-api /opt/kdk-lab/signal-api/data' # 700 999:999 (both)
ssh kdkadmin@10.1.20.20 'sudo docker network inspect signal-api --format "{{.Internal}} {{json .Options}} {{range .Containers}}{{.Name}} {{end}}"'   # true, isolated, signal-cli only
ssh kdkadmin@10.1.20.20 'sudo docker logs signal-cli 2>&1 | tail -3'   # "Started HTTP server on signal-api/...", Host header pinned
```

Egress (before registering: the health check stays green even with no route to
Signal). A TCP connect to Signal's servers from inside the container:

```bash
ssh kdkadmin@10.1.20.20 'sudo docker exec signal-cli bash -c "for h in chat.signal.org storage.signal.org cdn.signal.org; do timeout 5 bash -c \"exec 3<>/dev/tcp/\$h/443\" && echo \$h ok || echo \$h FAIL; done"'   # three "ok"
```

Isolation (nothing outside the client network reaches it):

```bash
# From a container that is not on signal-api (searxng): every address of signal-cli
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect signal-cli --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do sudo docker exec searxng wget -q -T 5 -O /dev/null http://$ip:8080/api/v1/check; echo "$ip rc=$?"; done'   # all fail
# From the host itself
ssh kdkadmin@10.1.20.20 'for ip in $(sudo docker inspect signal-cli --format "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"); do curl -s -m 5 -o /dev/null http://$ip:8080/api/v1/check; echo "$ip rc=$?"; done'   # 28 (client net), 7 (egress)
```

## Upkeep

signal-cli has to keep up with Signal's servers. Official Signal clients expire after
three months, the server can then make incompatible changes, and signal-cli releases
older than about three months may stop working (signal-cli README). An outdated relay
fails quietly: sends error out and messages stop arriving.

- Renovate opens the bumps (patch and digest in the weekend internal patch group, a
  minor as its own PR). **Merge them within a few weeks.** Don't hold them like other
  low-risk images.
- signal-cli has had a release roughly every month (0.14.7 to 0.14.11, August to
  December 2026).
- **Proposed follow-up (not in this PR):** a Loki rule in `stacks/loki/rules/` on
  `{container="signal-cli"}` for errors that mean the server rejects the client (the
  exact log text, e.g. a deprecated-version or HTTP 499 response, has to be confirmed on
  a registered account first), plus a staleness warning when the pinned signal-cli
  release is older than 60 days. A weekly synthetic send to the owner could prove the
  whole path, but it adds a Signal message every week.

## Backup

Backup code is unchanged in this PR.

- **Included in the nightly backup.** No `backup-dkr-01` rsync exclude matches
  `signal-api/`, so the data dir goes to the NAS backup tree (owner and mode kept) and
  into the kdk-dkr-01 archive that `backup-offsite` builds (no pack exclude matches it).
- **NAS copies: no application-level encryption.** The mirror and the archives are
  plain files.
- **Proton copy: encrypted.** `offsite.sh` syncs the archives to the rclone **crypt**
  remote `proton-crypt:`, so the copy is encrypted before it leaves the lab.
- **What a copy allows.** The data dir holds the account's identity and device keys.
  Whoever has a copy can act as the relay's number until it is re-registered.
- **Restore caveats.** The account database is a live SQLite file copied raw, so a copy
  can be torn. Signal sessions also ratchet forward, so a restored older state can fail
  to decrypt new messages until the sessions reset. Never run a restored copy while the
  live relay runs (two instances of one device).

**Proposal (owner decision, separate PR):** exclude `signal-api/data` from the
`backup-dkr-01` rsync, which also keeps it out of the archive and Proton. For a
dedicated number the real backup is `kdk-cluster/signal-api-account`: after a loss,
register again (steps (a) 2-3, with `"pin"` in `verify`) and accept the new safety
number on the phone. If the copy should stay, take a consistent `sqlite3 .backup` copy
before 03:20 and exclude the live files, as for the other SQLite stacks.

## Not done yet

- No client joins `signal-api` yet: the lab SRE agent and Hermes come in their own PRs
  (Hermes attachments: see "Connecting a client").
- No account registered: the owner's hand steps above.
- The upkeep alert and the backup proposal above.

## Rollback

1. If an account was registered and the relay is being retired: unregister it so
   Signal stops routing messages to a dead device.
   `printf '{"jsonrpc":"2.0","id":1,"method":"unregister","params":{"account":"%s"}}' "$SIGNAL_NUM" | ssh kdkadmin@10.1.20.20 'sudo docker exec -i signal-cli bash /opt/kdk/sigrpc rpc'`
   For a linked device, remove it on the phone instead.
2. Komodo → DestroyStack `signal-api` (removes the container and both networks; a
   removed `[[stack]]` is not torn down by itself). Destroy any client stack first: the
   `signal-api` network can't be removed while a client is attached.
3. `git revert` the merge commit (removes the stack, the `[[stack]]` entry, the catalog
   entry and the Renovate rule). Merge it right after the DestroyStack, because until
   then the 15-minute gitops sync can deploy the stack again.
4. Optional: delete the keys with
   `ssh kdkadmin@10.1.20.20 'sudo rm -rf /opt/kdk-lab/signal-api'` (the NAS mirror drops
   it on the next nightly rsync, the archives age out after 3 nights), and the
   `kdk-cluster/signal-api-account` item once the number is given up.
