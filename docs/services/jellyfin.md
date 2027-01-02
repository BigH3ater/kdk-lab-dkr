---
title: Jellyfin
host: kdk-dkr-dmz-01
stack: jellyfin
tier: dmz
status: live
storage: yes
secrets: [jellyfin-oidc]
updated: 2027-01-01
tags: [homelab/stack, tier/dmz, status/live]
---

# Jellyfin

Media server on the DMZ node with Intel Arc A380 QSV transcode; **public again since 2026-11-07** through the Cloudflare tunnel (off it 2026-10-31 → 2026-11-07 during the Komodo-leak rotation), with its own login (LDAP plugin, plus Authelia SSO on the web UI via the SSO Authentication plugin). No Authelia ForwardAuth; the only ForwardAuth is the [stream gate](#stream-gate), which asks Jellyfin itself whether a media request carries a valid token.

**Related:** [[kdk-dkr-dmz-01]] · [[dmz-proxy]] · [[media]] · [[seerr]] · [[identity]] · [[jellyfin-sso]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Streaming server for the TV/movie library |
| Status | 🟢 Live — login + playback work; plugins Active |
| Host | [[kdk-dkr-dmz-01]], `/dev/dri` mapped (i915) |
| Endpoint | `https://jellyfin.kmkdp.com` (public via the Cloudflare tunnel since 2026-11-07; LAN and Tailscale resolve straight to the DMZ Traefik) |
| Edge | Published 2026-11-07: tunnel public hostname `jellyfin.kmkdp.com` → `https://traefik:8443`, Origin Server Name `jellyfin.kmkdp.com`. The five-rule WAF (admin-API block, anonymous-stream block, OIDC skip, bots, non-US) plus the credential-path rate limit gate it; `scripts/edge-probe.sh` passed 63/0 after publishing (admin paths 403 at the edge, client paths 200). Readiness review: vault note `jellyfin-public-readiness-2026-11-07` (10.Homelab/Security). Rollback = delete the public hostname (edge answers 530 again). The edge rule only checks that a credential is *present*; the origin [stream gate](#stream-gate) checks that it is *valid*, on both entrypoints |
| Image | `ghcr.io/linuxserver/jellyfin:12.4ubu2604-ls58` — 12.x line, pinned; server and plugins move together. Stream gate shim: `nginxinc/nginx-unprivileged:1.31.7-alpine` |
| Hardening | compose baseline: `cap_drop: [ALL]` + `cap_add` CHOWN/SETUID/SETGID/DAC_OVERRIDE/FOWNER/KILL (s6 init), `no-new-privileges`, `mem_limit 10g` (includes the 6G transcode tmpfs), `pids_limit 2048`, `/health` healthcheck; exceptions `devices` (/dev/dri) and skip `read_only` (s6) |
| Deploy | Komodo stack `jellyfin` (git-linked) |
| Storage | `/opt/kdk-lab/jellyfin/config` on local disk (DB, cache, plugins; byte-for-byte from k3s); images/metadata on NFS `/mnt/appdata/jellyfin/metadata` → `/config/data/metadata`; library RO from `/mnt/media` (`tv`, `movies`, and since 2026-11-14 `exercise-days` → `/data/media/exercise-days`; the download folder `exercise` is not mounted) |
| Blast radius | No streaming; requests via Seerr still queue |

## Verify

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://jellyfin.kmkdp.com/health   # 200 (LAN or tailnet)
dig +short jellyfin.kmkdp.com @1.1.1.1                                       # two Cloudflare IPs
curl -s -o /dev/null -w '%{http_code}\n' --resolve jellyfin.kmkdp.com:443:104.21.93.54 https://jellyfin.kmkdp.com/health   # 200 through the edge
ssh kdkadmin@192.168.191.20 'sudo docker exec jellyfin ls /dev/dri'                       # renderD128 present
```
In the dashboard, an active transcode shows `(hw)`, watched state is present, all plugins read Active.

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| No `/dev/dri` in container | host on the cloud kernel (no i915) | host runs `linux-image-amd64`, not the cloud kernel |
| SSO: Authelia shows `access_denied` | user not in `jellyfin-users` (or `lldap_admin`) | `users.kmkdp.com` → the user's groups; Authelia log `jellyfin_access` |
| SSO: "Error. Check permissions." from Jellyfin after Authelia | the plugin's **Roles** list does not match a value of the `groups` claim (exact, case-sensitive) | Jellyfin log line `has one or more incorrect role claims` lists the claims it saw |
| SSO: Authelia `invalid_request` / redirect URI mismatch | provider name in the plugin is not `authelia`, or Jellyfin built an `http://` redirect | plugin Scheme Override = `https`; redirect must be exactly `https://jellyfin.kmkdp.com/sso/OID/redirect/authelia` |
| SSO: "Error preparing login" / discovery error | Jellyfin cannot fetch `https://sso.kmkdp.com/.well-known/openid-configuration` (the DMZ resolves via public DNS, so this goes out through Cloudflare) or PAR not disabled | `docker exec jellyfin curl -s -o /dev/null -w '%{http_code}\n' https://sso.kmkdp.com/.well-known/openid-configuration` → 200; **Disable Pushed Authorization** ticked |
| SSO: `invalid_client` in the Authelia log | plugin secret ≠ the digest in `jellyfin_client_secret`, or the file is missing/unreadable | re-run the hash step in [[jellyfin-sso]]; `sudo stat -c '%a %U' …/jellyfin_client_secret` → `400 8091` |
| Playback fails with 401 (all clients, or one) | stream gate refused the token: no `Authorization: MediaBrowser … Token=` header and no `?ApiKey=`/`?api_key=`, a revoked token, or a client that sends no credential on stream URLs (some third-party players, "open in external player") | `sudo docker logs --since 10m jellyfin-stream-auth \| grep '"deny"'` → `cred` (`none`/`query`/`header`), `ua`, `path`, `cf_ip` |
| Playback fails with 403 for one user, other users fine | Jellyfin refused that user on `/System/Endpoint`: the user has *Allow remote connections* off and the request came from outside the LAN networks (tunnel, Tailscale), or is outside an access schedule. At home too: the shim's `10.211.2.4/32` is missing from *Known proxies*, so Jellyfin judges the shim's address (not LAN) instead of the client | `sudo docker logs --since 10m jellyfin-stream-auth \| grep deny-policy` → `client` (the address Jellyfin judged). `deny-peer` lines are different: the shim refused a caller other than Traefik `10.211.2.3` (`peer`) and Jellyfin was not asked, so a container on proxy-dmz is calling the shim directly, or Traefik is no longer at `.3`; `sudo docker exec jellyfin grep -A4 KnownProxies /config/network.xml` lists `10.211.2.4/32`; if it was added after Jellyfin last started, restart Jellyfin (read at start only) |
| Playback fails with 500 for everyone, images and browsing fine | stream gate shim down or cannot reach Jellyfin (fails closed) | `sudo docker ps --filter name=jellyfin-stream-auth`; `sudo docker logs --since 10m jellyfin-stream-auth 2>&1 \| grep -v notice` |
| Direct play 404 for everyone, nothing in the shim log | Traefik could not load the `jellyfin-stream` router (bad rule or middleware option after an edit); the `jellyfin` router's complement rule then matches no media path (fails closed) | `sudo docker logs --since 10m traefik 2>&1 \| grep -i jellyfin-stream`; `python3 scripts/check-jellyfin-stream-gate.py` |
| Plugins read "Restart"/broken after an image bump | plugin build targets an older ABI | reinstall the matching build from its repository (`stacks/jellyfin/plugins.yaml`) |
| Trickplay: "Error creating trickplay images" / Read-only file system | library option *Save trickplay images next to media* on a RO mount | keep `SaveTrickplayWithMedia=false` in both library options |
| Episode metadata: "Error in The Open Movie Database" JSON errors | OMDb episode endpoint returns malformed JSON | OMDb removed from the Shows library fetchers (movies keep it) |
| Intro Skipper: "ffmpeg did not exit within 60000ms" | two 4K software decodes in parallel on the DMZ VM | `MaxParallelism=1` in IntroSkipper.xml |
| Watched/resume state lost | config not copied byte-for-byte | restore `/opt/kdk-lab/jellyfin/config` from the migration tar |
| Playback buffers off-LAN | remote clients come over Tailscale and hit the Internet streaming bitrate limit (Networking) | test on LAN to isolate; raise the remote bitrate limit |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[dmz-proxy]] (websecure entrypoint) | LAN/tailnet ingress |
| Needs | `jellyfin-stream-auth` (same stack) | direct play, remux and legacy HLS answer 500; browsing, images, HLS transcodes unaffected |
| Needs | A380 `/dev/dri` | hardware transcode (falls back to CPU) |
| Needs | `/mnt/media` (NFS, RO) | no library content |
| Needed by | [[wger]] (`Video:` lines → exercise day-library items) | exercise video links in wger open nothing |
| Needed by | [[seerr]] | request fulfilment + user auth |

## Observability

No dashboard. `jellyfin.kmkdp.com` probed by [[kdk-mon-01]]; alerts → Pushover.

## Architecture

Listens on `8096`, joins `proxy-dmz`. `/dev/dri` gives QSV. Library mounted read-only; transcode scratch is a 6G tmpfs at `/config/cache/transcodes` (Jellyfin's real transcode path), never backed up. In-container library paths match k3s (`/data/media/...`) so item ids stay attached. Ramdisk + Arc QSV tuning: see [[jellyfin-transcoding]].

## Stream gate

Jellyfin 12.4 serves the original file with **no authentication** on the direct-play routes (upstream [jellyfin#13984](https://github.com/jellyfin/jellyfin/issues/13984); opt-in fix still open in [#16664](https://github.com/jellyfin/jellyfin/pull/16664)): anyone with an item id could download it, and `?api_key=bogus` was enough to pass the edge rule. Since 2026-12 the DMZ Traefik checks those paths at the origin, on `websecure` and `tunnel` alike.

| Piece | What it does |
|---|---|
| Router `jellyfin-stream` (labels on the `jellyfin` service) | priority 1000 (above the `jellyfin` router's default, its ~250-char rule length), same service; matches only `/(Videos\|Audio)/{id}/stream[.ext]`, `/(Videos\|Audio)/{id}/hls/…` (legacy HLS) and `/LiveTv/(LiveRecordings\|LiveStreamFiles)/…`, case-insensitive, any prefix, every method but `OPTIONS`. Everything else stays on the `jellyfin` router, whose rule is the exact complement (`Method(OPTIONS) \|\| !(<same paths>)`): if the gate router fails to load, media paths match nothing and get 404 instead of the file. `scripts/check-jellyfin-stream-gate.py` (CI) keeps the two copies identical |
| Middleware `jellyfin-stream-auth` (ForwardAuth) | `http://jellyfin-stream-auth.:8080/auth`; sends only `Authorization`, `User-Agent`, `Cf-Connecting-Ip`; `trustForwardHeader=false`: Traefik drops every client `X-Forwarded-*` and sets `X-Forwarded-For` to the TCP peer only (the LAN/tailnet client on `websecure`, cloudflared `10.211.2.2` on `tunnel`), so no client can forge the URI or its address |
| Service `jellyfin-stream-auth` (`stacks/jellyfin/stream-auth/stream-auth.conf`) | config-only nginx. Token = the `MediaBrowser … Token=` header as sent, else `ApiKey`/`api_key` (any case, alphanumerics only) from the original query. Asks `http://jellyfin:8096/System/Endpoint` (plain `[Authorize]`: 200 for user tokens and API keys) with that one client address as `X-Forwarded-For` → 2xx forward, 401/403 refuse, anything else 500. Pinned at `10.211.2.4` (in Jellyfin's *Known proxies*, so Jellyfin applies its LAN/remote rule to the real client); `/auth` answers only Traefik's `10.211.2.3`. 200s cached 60 s per client address + token, so a LAN 200 is never reused for the tunnel. No credential of its own, but validated tokens sit in the cache (cache keys on the RAM tmpfs, ~70 s) |

- **Left open on purpose:** images, subtitles (`…/Subtitles/…/Stream.*`), attachments (fonts; the server hands them out with no token), `/web`, login, public info. HLS (`master.m3u8`, `hls1/`), Trickplay, `/Items/{id}/Download` and `/Audio/{id}/universal` are not on the gate router: Jellyfin answers 401 there itself.
- **Clients:** jellyfin-web (`?api_key=`), Neptune (`?ApiKey=`), Roku (`Authorization` header) and API-key tools all carry a valid credential. A client that sends none on stream URLs gets 401.
- **Effects:** a revoked token keeps streaming for up to 60 s (cache). A user with *Allow remote connections* off still direct-plays at home (LAN client address) and gets 403 from outside: the same rule Jellyfin applies to the rest of its API, now also on the stream routes. Requests relayed through the internal Traefiks (`10.1.20.20`, `10.1.30.21`) would be judged by that relay's (LAN) address; none of the 30-day stream traffic took that path. Live TV is unused here, so gating its stream files costs nothing.
- **Decision log:** one JSON line per request on the shim's stdout (Loki `{container="jellyfin-stream-auth"}`): `decision` (`allow`; `deny`/`deny-policy` = Jellyfin's 401/403; `deny-peer` = the caller was not Traefik, Jellyfin not asked; `error`), `cred`, `method`, `path` (no query), `ua`, `client` (the address passed to Jellyfin), `peer` (who called the shim; always `10.211.2.3`), `cf_ip`, `jellyfin`, `cache`. It never holds a token or a query string.
- **Editing the shim config:** nginx reads it at start only. The `kdk.config-rev` label is a hash of `stacks/jellyfin/stream-auth/`; run `python3 scripts/check-jellyfin-stream-gate.py --write` after an edit (CI fails on a stale label). The changed label is what makes the deploy recreate the shim.
- **The Cloudflare rule stays:** "Block anonymous Jellyfin streams" still stops credential-less requests at the edge, so the gate is the second layer on the tunnel and the only one on the LAN.

```bash
# LAN (websecure): anonymous and bogus -> 401 from the gate
curl -s -o /dev/null -w '%{http_code}\n' -I https://jellyfin.kmkdp.com/Videos/00000000000000000000000000000000/stream             # 401
curl -s -o /dev/null -w '%{http_code}\n' -I 'https://jellyfin.kmkdp.com/Videos/00000000000000000000000000000000/stream?api_key=bogus'   # 401 (too short: refused without asking Jellyfin)
curl -s -o /dev/null -w '%{http_code}\n' -I 'https://jellyfin.kmkdp.com/Videos/00000000000000000000000000000000/stream?ApiKey=00000000000000000000000000000000'   # 401 (Jellyfin rejected it)
curl -s -o /dev/null -w '%{http_code}\n' -I 'https://jellyfin.kmkdp.com/Videos/00000000000000000000000000000000/stream?api_key=00000000000000000000000000000000'  # 401
ssh kdkadmin@192.168.191.20 'sudo docker logs --since 5m jellyfin-stream-auth | tail -n 3'                                      # decision lines
```

## Configuration
| LDAP-Auth plugin (dashboard, host-managed) | Server `lldap.kmkdp.com`, port 6360, SSL on, **SkipSslVerify off** (LE wildcard via lldap's certs-dumper, 2026-10-27); the name resolves through the `lldap.kmkdp.com` alias on the internal `identity_ldap` network, which the jellyfin service joins (lldap left `proxy-dmz` on 2026-10-28; the network is created by [[identity]], so deploy identity first); base `ou=people,dc=kmkdp,dc=com`; filter `(memberof=cn=jellyfin-users,ou=groups,dc=kmkdp,dc=com)`; create users from LDAP on |
| SSO Authentication plugin (dashboard, host-managed) | K0lin fork 5.1.1, provider `authelia` → `https://sso.kmkdp.com`, client `jellyfin` (secret `op://kdk-cluster/jellyfin-oidc/password`), scopes `groups`+`email`, role claim `groups`, roles `jellyfin-users`/`lldap_admin`, admin role `lldap_admin`, default provider = the LDAP plugin; full field list in [[jellyfin-sso]] |
| Networking (dashboard, host-managed) | Known proxies `10.211.2.3/32` and `10.211.2.4/32` (`.4` = the stream gate shim, added by the owner in Dashboard → Networking → Known proxies **before** the stream-gate deploy, whose Jellyfin recreate loads it (Jellyfin reads Known proxies at start only; added later, it needs a Jellyfin restart). Without it a user with *Allow remote connections* off gets 403 on direct play even at home; nothing fails open; `.3` = the DMZ Traefik, pinned on proxy-dmz since 2026-10-28; was `10.211.2.0/24`, which let any proxy-dmz container forge `X-Forwarded-For` — set by the owner in Dashboard → Networking in the same window as the dmz-proxy redeploy; cloudflared `10.211.2.2` is not needed: the tunnel entrypoint passes Cloudflare's `X-Forwarded-For` through without appending its own hop); LAN networks `10.1.1.0/24, 10.1.3.0/24, 10.1.20.0/24, 10.1.30.0/24, 192.168.191.0/24, 192.168.2.0/24` (live network.xml, 2026-12-27; proxy-dmz `10.211.2.0/24` is not LAN, so a tunnel request, judged by cloudflared's `10.211.2.2`, is always remote) (Tailscale clients arrive un-masqueraded as 100.64.0.0/10 since 2026-10-26 and are therefore remote; before that 10.1.20.0/24 had to be left out); auto discovery off; Internet streaming bitrate limit applies to remote clients (set 2026-10-26, raise for more remote viewers) |

| Path / setting | What it is |
|---|---|
| `/opt/kdk-lab/jellyfin/config` | jellyfin.db (users, watched), plugins, config |
| `/mnt/appdata/jellyfin/metadata` → `/config/data/metadata` | posters/images/NFO metadata (8+ GB) on the rw appdata NFS since 2026-10-28, off the 59 GB root disk. Same in-container path, so no dashboard change. `1000:1000` (PUID/PGID). Regenerable: excluded from backup-dmz, tankz3 snapshots only. The DB (`/config/data/data`) stays local — never on NFS |
| `stacks/jellyfin/plugins.yaml` | plugin GUIDs + pinned versions |
| `tmpfs /config/cache/transcodes` | 6G RAM-disk scratch (`mode=1777`), excluded from backup — see [[jellyfin-transcoding]] |
| `/opt/kdk-lab/jellyfin/config/encoding.xml` | Arc QSV/HDR encoding settings (host state, not in git) |

## Exercise day libraries

Since 2026-11-14 the exercise-plan videos are shown as **one Home videos library per person and training day**, e.g. `Jacob · 1 Mon Lower A`, `Rachel · 2 Tue-Fri Cardio`: 8 libraries on `/data/media/exercise-days/<name>`. They are the only exercise libraries. Each folder holds hardlinks `01 Dumbbell Goblet Squat.mp4`, … to the downloads in `/mnt/media/exercise` on the share (same NFS filesystem, no extra space; Jellyfin does not mount the download folder). Why libraries: the Apple TV client (Neptune 1.4.3) cannot play a playlist (it asks PlaybackInfo for the playlist item itself, and the server answers "has no media sources") and does not show folders (it flattens a library into one name-sorted grid). The libraries have metadata/image fetchers off, *Prefer embedded titles* **off** (the item name is the file name, so the name sort is the workout order), and no trickplay.

The wger `Video:` lines link to day-library items: one link per exercise, to its item in the first day library that has it and that everyone who does it can see (jmack's before rach's, then weekday order; if none is visible to all, the first one and a `WARN`). jmack and rach each also have one playlist per training day, built from their own day library, private: owned by that person, not public, no shares. Access is left as it is (jmack and the admin have *all libraries*; rach has her four ticked), so the one exercise both do (`db-rdl`) links into Rachel's library, which both can open. A link that moves library after an access change is printed as a `NOTE`.

Everything is made by `stacks/home-assistant/tools/exercise_videos.py`: `download` (yt-dlp on kdk-dkr-01, plus the hardlinks) and `jellyfin` (libraries, item ids, playlists, `wger_videos.json`), with its own API key `kdk-cluster/jellyfin-api-exercise-videos` (`credential`). After each playlist write it checks, as every other account, that it cannot see the playlist (an API key cannot read or update a playlist directly, so a wrong playlist is deleted and created again).

The old flat **Exercise** library (`/data/media/exercise`, id `3c29806b1097f5e2b21f4cec073309f1`) is retired: its mount is gone from `compose.yaml`, and `exercise_videos.py jellyfin --apply --remove-main-library` deletes it once (the library only; Jellyfin removes `/config/data/root/default/Exercise`, never the media). Setup, the after-merge steps, the third-account check and rollback: [exercise-videos runbook](../runbooks/exercise-videos.md).

## SSO

Added in batch 5b (2026-10-28). Install and settings: [[jellyfin-sso]].

- **Web login page.** The normal username/password form stays. Under it, the Branding *login disclaimer* holds a **Sign in with SSO** button that opens `https://jellyfin.kmkdp.com/sso/OID/start/authelia`. The plugin has no auto-redirect option. For a one-click login, bookmark that URL or use a dashboard tile: with a live Authelia session it goes straight back into Jellyfin without a prompt.
- **What Authelia asks for.** `jellyfin_access` is `two_factor`. A passkey alone counts as one factor in Authelia 4.39, so after a passkey Authelia also asks for the password (or the reverse: password, then passkey or TOTP). An existing 2FA session on `sso.kmkdp.com` skips the prompt.
- **Who may sign in.** Members of `jellyfin-users` or `lldap_admin`. Authelia gates this first, and the plugin's **Roles** list checks it again. The account is matched **by username** (`preferred_username` = the LLDAP uid), so existing LDAP and Wizarr users keep their watch history. The plugin re-sets the login provider to the LDAP plugin, so the user's LDAP password keeps working everywhere.
- **Admin mapping.** Members of `lldap_admin` become Jellyfin administrators at SSO login. *Preserve existing admin permissions* is on, so SSO never demotes anyone. `kdkadmin` is local and never logs in through SSO.
- **TVs and phones (Neptune, Swiftfin, Android TV).** Native apps cannot run the SSO flow. Use **Quick Connect**: the device shows a 6-character code, and you approve it in a signed-in web session under *Settings → Quick Connect*. SSO does not change Quick Connect. Never approve a code you did not request.
- **Apps and API clients.** Seerr, Wizarr, `wizarr-sync` and Jellystat use API keys or the user's LDAP password. They do not go through SSO and are unaffected.
- **Logout.** Signing out of Jellyfin does not sign you out of Authelia (the plugin has no logout callback).

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `kdk-cluster/jellyfin-api-exercise-videos` (`credential`) | `exercise_videos.py jellyfin` (day libraries, playlists, removing the old Exercise library), read only when run by hand | 🟢 self-service | yes: new key in Dashboard → API Keys, `op item edit`, delete the old key |
| `kdk-cluster/jellyfin-oidc` (`password`) | SSO plugin client secret (plaintext in the plugin config; pbkdf2 digest in Authelia's `jellyfin_client_secret`) | 🟡 SSO breaks until both sides match | yes: regenerate in 1P, re-run the hash step in [[jellyfin-sso]], `RestartStack identity services=[authelia]`, paste the new plaintext into the plugin. Password and Quick Connect logins are unaffected meanwhile |

User passwords are LLDAP's (LDAP plugin).

## Backup and restore

Jellyfin's state lives on local disk at `/opt/kdk-lab/jellyfin/config` (bind-mounted to `/config`); only the artwork/metadata tree is on NFS (`/mnt/appdata/jellyfin/metadata` → `/config/data/metadata`). The config dir is captured by the DMZ backup chain, so a restore can rebuild users, API keys, plugin settings and the library without touching the metadata cache.

**The database.** On this 12.x line the library is **not** a separate `library.db` — it is consolidated into `config/data/data/jellyfin.db` (~110 MB), which holds **users, API keys, devices, activity and the full library/metadata index**. `playback_reporting.db` sits beside it. There is no standalone `library.db` to back up.

### What is backed up

- **Nightly (on-site):** the `backup-dmz` stack's `rsync` service mirrors `/opt/kdk-lab/` → `/mnt/backup/dkr/kdk-dkr-dmz-01/state/` on the NAS (NFS), run at 03:20 by the `nightly-backups` procedure and gated so the deploy blocks until it finishes. A `.last-backup` marker is touched on success; `backup-verify` is the single Pushover alert source.
- **Off-site:** `backup-offsite` (on [[kdk-dkr-04]] since 2026-10-30) packs each host's NAS tree into one `tar.zst`, split into 512 MiB parts (`pack.sh`), and `rclone`s it to the Proton Drive crypt remote.
- **In scope for Jellyfin (verified present and current in both the on-site tree and the off-site pack):** `config/data/data/jellyfin.db` (+ `-wal`/`-shm`), `playback_reporting.db`, every `config/data/plugins/configurations/*.xml` **including `LDAP-Auth.xml` and `SSO-Auth.xml`** (these embed auth secrets — treat the backup as sensitive), and `config/system.xml`, `network.xml`, `encoding.xml`, `branding.xml`.

### Excluded on purpose (regenerable)

| Path | Why |
|---|---|
| `config/data/metadata` | Downloaded artwork/metadata, re-fetchable (~6.5 G); also lives on NFS, not local disk. Dropped by the rsync *and* the off-site `pack.sh`. |
| `config/data/transcodes` | Transient transcode scratch. |
| `config/cache` | Regenerable cache. |

### Consistency caveat (live SQLite copy)

The rsync runs while Jellyfin is up, so `jellyfin.db` is copied in WAL mode. The `-wal` and `-shm` files are copied alongside it, but the three files are read non-atomically, so a copy taken across a WAL checkpoint could in theory be torn. Two consequences:

- A **strict read-only** open of the raw backup fails (`unable to open database file`, SQLite error 14): read-only mode cannot build the WAL index without write access. A real restore does not hit this — Jellyfin opens the DB read-write on start and replays the WAL cleanly.
- Jellyfin's own scheduled database backup (which would write a consistent archive to `config/data/data/SQLiteBackups/`) is **not enabled** — that directory is empty.

**Mitigation, if a stronger guarantee is ever needed:** enable Jellyfin's scheduled *Back up* task, or add an atomic snapshot step before the rsync (`sqlite3 jellyfin.db "VACUUM INTO '/…/jellyfin-snapshot.db'"`) and back up the snapshot instead of the live file. Not currently required — the latest copy verified clean (below).

### Restore procedure

On [[kdk-dkr-dmz-01]] (`sudo docker` for every command):

```bash
# 1. Quiesce the DB (never copy over a running instance)
sudo docker stop jellyfin

# 2. Restore from the on-site NAS copy. Bring -wal/-shm from the SAME snapshot
#    so the WAL replays; preserve ownership.
S=/mnt/backup/dkr/kdk-dkr-dmz-01/state/jellyfin/config/data/data
D=/opt/kdk-lab/jellyfin/config/data/data
sudo cp -p "$S"/jellyfin.db "$S"/jellyfin.db-wal "$S"/jellyfin.db-shm "$D"/

# 3. Start — Jellyfin opens the DB read-write and replays the WAL
sudo docker start jellyfin
```

From the off-site archive instead, extract first (on [[kdk-dkr-01]], which has `zstd`):
`sudo sh -c 'cat /mnt/backup/dkr/offsite/kdk-dkr-dmz-01-<DATE>.tar.zst.part-*' | zstd -dc | tar -xf - <member-path>`
(`offsite/` is mode 0700, so the glob needs root; a night before 2027-01-02 is one file:
`sudo zstd -dc /mnt/backup/dkr/offsite/kdk-dkr-dmz-01-<DATE>.tar.zst | tar -xf - <member-path>`).

To restore plugin or server settings only, copy the relevant `*.xml` back the same way (stop/copy/start).

### Restore test (2026-10-30)

The 03:00 on-site copy of `jellyfin.db` (plus `-wal`/`-shm`) was copied to a throwaway dir and opened with `sqlite3` in a pinned `alpine` container (the live backup was never modified):

- `PRAGMA integrity_check` → **ok** (WAL replayed on open).
- Counts: **3 users (1 administrator), 3 API keys, 15 devices.**
- Compared against the live server (`GET /Users`, `GET /Auth/Keys`): the user list and admin flag **match exactly**; all 3 backed-up API keys are present live. The live server had 2 additional API keys created after the 03:00 snapshot — expected, since the backup RPO is nightly (~24 h).

Takeaway: the backup opens, is internally consistent, and reproduces production users and keys. Changes made during the day (new users, API keys, watch state) are only captured at the next 03:20 run.

## User Guide

Users log in at `jellyfin.kmkdp.com` (at home, or away over Tailscale) with their directory account (Wizarr issues invites). In a browser, use the username/password form or **Sign in with SSO**. On a TV or phone, use Quick Connect (approve the code from a signed-in browser) or the directory password. Playback, resume, and favourites carry over from the k3s instance.
