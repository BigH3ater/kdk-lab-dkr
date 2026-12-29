---
title: NeXroll
host: kdk-dkr-dmz-01
stack: nexroll
tier: dmz
status: new
storage: yes
secrets: [nexroll-stream-secret, nexroll-api-key, nexroll-admin]
updated: 2026-12-29
tags: [homelab/stack, tier/dmz, status/new, media]
---

# NeXroll (nexroll.kmkdp.com)

Pre-roll manager for [[jellyfin]]: a short clip (a "KDK Cinema" title card, a
holiday bumper) plays before each movie. NeXroll keeps the clips, categories and
schedules; Jellyfin's **NeXroll Intros** plugin asks it what to play when a movie
starts. Upstream: [JFLXCLOUD/NeXroll](https://github.com/JFLXCLOUD/NeXroll) (MIT).

**Related:** [[kdk-dkr-dmz-01]] · [[jellyfin]] · [[dmz-proxy]] · [[identity]] · [[trailarr]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Pick and serve the pre-roll Jellyfin plays before a movie |
| URL | https://nexroll.kmkdp.com (DMZ Traefik `websecure` only: LAN + tailnet, never the tunnel; Authelia two_factor `internal-users`, then NeXroll's own login) |
| Host | [[kdk-dkr-dmz-01]] |
| Stack | `stacks/nexroll` |
| Image | `ghcr.io/jflxcloud/nexroll:2.6.1` (digest-pinned) |
| Jellyfin plugin | NeXroll Intros 1.15.2.0 (Jellyfin 12 build), installed by hand; server URL `http://nexroll:9393` |
| Storage | `/opt/kdk-lab/nexroll/data` → `/data` on local disk: `nexroll.db` (SQLite), `logs/`, `prerolls/` (clips + thumbnails). Covered by backup-dmz (`/opt/kdk-lab`) |
| Deploy | Komodo stack `nexroll` (`deploy = true`, after dmz-proxy + jellyfin), webhook |
| Blast radius | No pre-rolls; movies still play. NeXroll stopped or removed: the name `nexroll` no longer resolves and the plugin fails at once. NeXroll hung: the movie start waits up to 5 s (the `/plugin/intros` timeout) |

## How a pre-roll reaches the TV

```mermaid
sequenceDiagram
    participant TV as Neptune / Jellyfin web
    participant JF as Jellyfin
    participant NX as NeXroll
    TV->>JF: play movie, GET /Items/{id}/Intros
    JF->>NX: GET http://nexroll:9393/plugin/intros (X-Api-Key)
    NX-->>JF: clip list with a signed StreamUrl, valid 24 h
    JF->>NX: GET StreamUrl (first play of each clip version only)
    JF-->>TV: intro item, then the movie
```

- The plugin first tries the clip's path inside Jellyfin (`/data/prerolls/...`).
  Jellyfin has no such mount, so it downloads the clip from the signed
  `StreamUrl` into `intro_cache` under its plugin data folder in
  `/opt/kdk-lab/jellyfin/config` and registers it as an item. No Jellyfin mount
  is needed; a changed clip gets a new `Version` and is fetched again.
- The 5 s plugin timeout covers only the `/plugin/intros` call. The **first
  play of each clip version** also waits for that download, with a 60 s limit
  (a 3 MB clip on the same host takes well under a second). After that the
  cached copy plays.
- **Neptune (Apple TV) plays the intros Jellyfin returns.** Neptune 1.5 added a
  Pre-Rolls group to its settings. The Neptune MDM plugin's schema
  (`/opt/kdk-lab/jellyfin/config/data/plugins/Neptune.MDM/settingsSchema.json`,
  schema 88/89) has these keys:

  | Key | Default | Set here |
  |---|---|---|
  | `preRollsEnabled` | off | **on** |
  | `preRollsScope` | moviesOnly | moviesOnly |
  | `preRollsSkipOnResume` | on | on |
  | `preRollsMaxCount` | 3 | 1 |
  | `preRollsFromServer` ("intro plugin, Plex, Emby") | on | **on**: this is the Jellyfin path above |
  | `preRollsFromNeXroll` ("the device's connected NeXroll server") | on | **off** |

  Never connect a NeXroll server inside Neptune. `nexroll.kmkdp.com` is behind
  Authelia (Neptune would get a 302), and a second, direct source would play
  pre-rolls twice. The keys are per-user settings in the Neptune MDM dashboard
  (Jellyfin Dashboard > Neptune MDM), which can push them to every device.
  Neptune 1.5 needs tvOS 26; devices on Neptune 1.4.x (schema 66, the living-room
  Apple TV 4K on tvOS 18.6 as of 2026-12-12) have no pre-roll support at all.
- NeXroll only answers with clips once it has a Jellyfin URL.
  `NEXROLL_JELLYFIN_URL=http://jellyfin:8096` sets it at start (it calls only
  Jellyfin's public `/System/Info/Public`). If Jellyfin was down when NeXroll
  started, restart NeXroll once Jellyfin is up.

## Verify

```bash
ssh kdkadmin@192.168.191.20 'sudo docker ps --filter name=nexroll --format "{{.Names}} {{.Status}}"'   # nexroll Up (healthy)
curl -s -o /dev/null -w '%{http_code}\n' https://nexroll.kmkdp.com/   # 302 to sso.kmkdp.com (Authelia)
# From Jellyfin's side of proxy-dmz: NeXroll answers and has a Jellyfin URL
ssh kdkadmin@192.168.191.20 'sudo docker exec jellyfin curl -fsS http://nexroll:9393/health'   # {"status":"healthy"}
# A movie start in the Jellyfin log
ssh kdkadmin@192.168.191.20 'sudo docker logs --since 10m jellyfin 2>&1 | grep -E "NeXroll|Intros"'
```

Expected log lines on a movie start: `NeXroll: Injecting 1 intro(s) before Movie '<title>'`,
and on the first play of a clip `NeXroll: Cached intro ...` and `Registered intro ... in Jellyfin DB`.

Neptune check (open until done once): with the Apple TV on Neptune 1.5.x and
the Pre-Rolls keys above, start a movie from the beginning. The pre-roll plays
once, with sound, then the movie. The Jellyfin log shows `Injecting 1 intro(s)`
for that play; the DMZ Traefik access log shows no request for
`nexroll.kmkdp.com` from the Apple TV.

NeXroll's own login is on, registration is closed and the only admin is the
one post_deploy registered. Komodo post_deploy runs `tools/ensure-admin.py`
after every deploy and fails the deploy otherwise, but **nothing alerts on a
failed deploy**: after each deploy, open Komodo > Stacks > nexroll > Updates,
open the latest Deploy and check that post_deploy printed
`ensure-admin: ok, auth_enabled=true, registration closed, sole admin 'admin' registered from 127.0.0.1`.

```bash
ssh kdkadmin@192.168.191.20 'sudo docker exec nexroll curl -s http://127.0.0.1:9393/auth/status'   # "auth_enabled":true, "users_exist":true, "allow_registration":false
# who registered the admin, and from where (expect 127.0.0.1 = ensure-admin inside the container)
ssh kdkadmin@192.168.191.20 'sudo docker exec nexroll python3 -c "import sqlite3; c=sqlite3.connect(\"file:/data/nexroll.db?mode=ro\", uri=True); print(c.execute(\"select timestamp, event_type, username, ip_address from auth_audit_logs where event_type=\x27user_registered\x27\").fetchall())"'
```

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| No pre-roll, log says `NeXroll returned no intros` | no active category / filler / schedule, or NeXroll has no Jellyfin URL | NeXroll UI: Dashboard shows the active category; Settings > Jellyfin shows `http://jellyfin:8096`. Restart NeXroll if the URL is empty |
| `Failed to reach NeXroll server` in the Jellyfin log | NeXroll down (fails at once when the container is gone, after 5 s when it hangs), or the plugin URL is not `http://nexroll:9393` | `sudo docker exec jellyfin curl -fsS http://nexroll:9393/health` |
| Plugin URL set to `https://nexroll.kmkdp.com` | that name is behind Authelia: the plugin gets a 302 and plays nothing | set it back to `http://nexroll:9393` |
| `Invalid or expired API key` (401) | the key in the plugin was deleted in NeXroll | make a new read key (Secret Rotation) |
| Pre-roll plays before episodes | plugin **Enable for Episodes** on | untick it in the plugin settings |
| Two pre-rolls, or an old clip | Local Intros plugin still enabled with clips | Dashboard > Plugins: Local Intros disabled |
| Deploy failed: `ensure-admin: FAIL ... not 127.0.0.1` or `admin-role accounts are [...]` | a second account holds admin, or `admin` was (re)created outside post_deploy: by you in the UI (deleted and re-made from the browser, or another user given the admin role), or by something on `proxy-dmz` that registered before post_deploy | run the audit one-liner above first. Known account or your own change: set the other account back to role user (only `admin` may be admin). If `admin` was re-made in the browser, or the registrant is unknown, treat NeXroll's data as untrusted: stop the stack, move `/opt/kdk-lab/nexroll/data/nexroll.db` aside (keep it), deploy again (post_deploy registers `admin` on the empty DB; categories, schedules and the API key are set up again) |
| Deploy failed: `ensure-admin: FAIL open registration is ON` or `login is OFF` | changed in NeXroll's settings | turn registration off / login on in NeXroll, then deploy again; the audit one-liner above shows any accounts made meanwhile |
| Pre-roll silent on the Apple TV | audio track starts at a negative time | `make-preroll.sh --check <file>`; every stream must say `start_time=0.000000` |
| Pre-roll transcodes (Jellyfin dashboard shows a transcode) | clip outside the target spec | re-render to the spec below |
| No pre-roll in Jellyfin web | Cinema mode off for that user (web Settings > Playback), or the movie was resumed (intros play only from the start) | start from the beginning with Cinema mode on |
| No pre-roll on the Apple TV, Jellyfin web plays it | Neptune older than 1.5 (no pre-roll support), or Pre-Rolls off (`preRollsEnabled` defaults to off), or From Server off | Neptune MDM dashboard: the device's app version and the user's Pre-Rolls keys; Neptune Settings > Playback > Pre-Rolls on the TV |
| Two pre-rolls on the Apple TV | a NeXroll server connected inside Neptune as well as the Jellyfin path | disconnect it in Neptune; `preRollsFromNeXroll` off in the MDM dashboard |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[dmz-proxy]] (`proxy-dmz` network, DMZ Traefik) | no UI; Jellyfin cannot reach `nexroll:9393` |
| Needs | [[identity]] (Authelia, rule `nexroll.kmkdp.com`) | UI returns 403 (default deny) |
| Needs | [[jellyfin]] (`http://jellyfin:8096/System/Info/Public` at start) | NeXroll serves no clips |
| Feeds | [[jellyfin]] NeXroll Intros plugin | pre-rolls before movies |

## Observability

No dashboard. Container health via Komodo / `docker ps`; logs ship to Loki
(`{container="nexroll"}`) through the observability agent. NeXroll's own log
page (UI > Logs) records every `/plugin/intros` call.

## Architecture

One container `nexroll` (uvicorn on `:9393`, ffmpeg for thumbnails and loudness
levelling) on `proxy-dmz`. Hardened: `user 1000:1000`, `read_only`, `cap_drop ALL`
with no `cap_add`, `no-new-privileges`, `init`, 1 GiB / 2 CPUs / 256 pids.

Two logins on the UI: Authelia ForwardAuth on the router, and NeXroll's own
login. The second one matters because every container on `proxy-dmz` can reach
`nexroll:9393` without Traefik; with NeXroll's login off, any of them could
change NeXroll. NeXroll's first registered account becomes admin and turns the
login on, and `/auth/register` is open until then. Komodo's post_deploy closes
that window a few seconds after the container starts: it pipes the
`kdk-cluster/nexroll-admin` password from `op inject -i admin.tpl` into
`docker exec -i nexroll python3 /tools/ensure-admin.py`, which registers `admin`
from 127.0.0.1 if no account exists. On every deploy it then reads
`nexroll.db` read-only and fails the deploy unless login is on, open
registration is off, the admin-role accounts are exactly `admin`, and `admin`'s
registration came from 127.0.0.1. Something that raced post_deploy to
`/auth/register` fails that check. So only `admin` may hold the admin role, and
deleting and re-creating `admin` in the UI makes every later deploy fail. It never logs in to test the password
(NeXroll locks an account after 5 failed logins). A failed deploy pages since
2026-12-29: `KomodoDeployFailed` when deploy-changed (or a hand deploy) ran it, `KomodoRunFailed`
(gitops-sync, from its second failed tick) when RunSync deployed it; the reason
is in the stack's Update ([Komodo alerts](../runbooks/pushover-alerts.md#komodo-alerts)).
The admin item lives in kdk-cluster (not kdk-ops like other UI logins) because
the host's op (1Password Connect) only reads kdk-cluster. What stays open on `proxy-dmz` even with login on: `/plugin/*`
(the intro list with signed links, the connected-plugin list) and `/health`.
`/plugin/intros` still answers without an API key in 2.6.0 (upstream says a
later version can require it); the key makes the plugin show as linked and
will be needed then.

### Internet use

The DMZ containers have outbound internet, so these are switched off in
NeXroll's settings rather than blocked:

| Feature | Reaches | Default | Here |
|---|---|---|---|
| Update check | api.github.com | daily, while the UI is open | **Never** (Settings > Updates) |
| Community Prerolls | prerolls.uk / typicalnerds.uk | only when the page is used, after accepting its Fair Use Policy; weekly index refresh is opt-in | not accepted, not used |
| NeX-Up trailers | YouTube (yt-dlp + PO-token server), TMDB, TVmaze, Radarr/Sonarr | off | **off** (trailers come from [[trailarr]]) |
| Holiday dates | date.nager.at | only for holiday schedules; built-in dates as fallback | allowed if a holiday schedule is made |

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/nexroll/compose.yaml` | service, Traefik router + Authelia middleware |
| `stacks/nexroll/.env.tpl` | `NEXROLL_STREAM_SECRET` (signs `/plugin/stream` links). Optional upstream (NeXroll otherwise writes a random key to `/data/stream_secret.key`); kept in 1Password per lab policy |
| `stacks/nexroll/admin.tpl` | the admin password reference that post_deploy renders to stdout for `tools/ensure-admin.py` |
| `stacks/nexroll/tools/make-preroll.sh` | renders and checks a title-card pre-roll |
| `stacks/identity/authelia/configuration.yml` | `nexroll.kmkdp.com` two_factor rule |
| Komodo stack `nexroll` | pre_deploy creates `/opt/kdk-lab/nexroll/data` (1000:1000), then `op inject` |
| Jellyfin plugin NeXroll Intros | 1.15.2.0 from the NeXroll v2.6.0 release zip `NeXroll.Jellyfin12-1.15.2.0.zip` (sha256 `d41dc1704fd78547e0598f53a8541c72e8ce5d5eb7b995f95aa9529f2d6a1cf2`, GitHub's published asset digest), unpacked into `/opt/kdk-lab/jellyfin/config/data/plugins/NeXroll Intros/`. URL `http://nexroll:9393`, API key, Movies on, Episodes off, Max Intros 0, Timeout 5, path prefixes empty |
| Neptune MDM (per user) | Pre-Rolls: enabled, Movies Only, Skip When Resuming, Max 1, From Server on, From NeXroll off |
| NeXroll settings | login on (one admin), Updates Never, filler = category "KDK Cinema" (or a schedule) |

## Making a pre-roll

Target spec (direct play on the Apple TV and in Jellyfin web, no transcode):

| | |
|---|---|
| Container | MP4 with `+faststart` (moov first), audio and video interleaved per frame |
| Video | H.264 High@4.1 (or HEVC Main/Main10), yuv420p, SDR tagged BT.709, 1920x1080 at 24000/1001 fps (the film rate, so Match Frame Rate does not re-sync the TV between clip and movie). 2160p HEVC is fine for a 4K-only library |
| Audio | AAC-LC 48 kHz stereo (AC-3 / E-AC-3 5.1 also direct-play) |
| Loudness | about -24 LUFS integrated, true peak at or below -1 dBTP, so it is not louder than the film |
| Timestamps | `start_time` 0 on every stream: AVPlayer mutes a track that starts negative |
| Length | 8–15 s |

`make-preroll.sh` renders an animated title card to that spec with ffmpeg only
and then checks it (codecs, `start_time`, faststart, interleave, loudness):

```bash
# On a laptop with ffmpeg (DejaVu fonts by default):
stacks/nexroll/tools/make-preroll.sh --title "KDK Cinema" --subtitle "kmkdp.com presents" --out kdk-cinema.mp4
# Optional: --logo logo.png  --music track.flac (only music you have the rights to)
#           --duration 12  --font /path/Font.ttf  --fps 24000/1001  --size 1920x1080
# Same script with the NeXroll image's ffmpeg and its fonts (Cinzel title, Oswald subtitle):
IMG=$(grep -oE 'ghcr.io/jflxcloud/nexroll:[^ ]+' stacks/nexroll/compose.yaml)
ARGS=(--title "KDK Cinema" --subtitle "kmkdp.com presents" --out /out/kdk-cinema.mp4)
docker run --rm --entrypoint bash -u "$(id -u):$(id -g)" -v "$PWD/stacks/nexroll/tools:/tools:ro" -v "$PWD:/out" "$IMG" /tools/make-preroll.sh "${ARGS[@]}"   # no-sudo-ok (laptop)
# Check any clip before uploading it:
stacks/nexroll/tools/make-preroll.sh --check some-clip.mp4
```

Without `--music` the audio is a generated synth swell. Rendered clips are never
committed; upload them in the NeXroll UI (Library > Upload) into a category.

Other sources:

- **NeXroll Community Prerolls** (prerolls.uk, Typical Nerds): fan-made, hosted by
  a third party, with a Fair Use Policy and no stated licence per clip. Household
  use only; check each clip with `--check` and level it.
- **Holiday and seasonal sequences**: NeXroll schedules (Christmas, Halloween,
  "every Friday") pick a category by date; make one clip per season with the script.
- **Trailers from [[trailarr]]**: the local `trailers/*.mp4` already in the movie
  folders. NeXroll cannot see `/mnt/media`; upload chosen trailers by hand, or add a
  read-only mount in a follow-up. NeX-Up (NeXroll's own trailer downloader) stays off.
- **A video editor** (DaVinci Resolve, Shotcut): export to the spec above, then run `--check`.

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `kdk-cluster/nexroll-stream-secret` (`password`) | signs `/plugin/stream` links (`NEXROLL_STREAM_SECRET`) | 🟢 self-healing | yes: regenerate in 1P, redeploy the stack. Old links fail with 403; the plugin asks again on the next play and keeps its cached copy meanwhile |
| `kdk-cluster/nexroll-api-key` (API Credential, `credential`) | Jellyfin plugin → NeXroll (`X-Api-Key`, read-only key minted by NeXroll) | 🟢 self-service | yes: NeXroll Settings > API Keys > new read key, store it in 1P, paste it into the plugin, then delete the old key |
| `kdk-cluster/nexroll-admin` (`password`) | NeXroll's own admin login; post_deploy registers it on a fresh install | 🟢 self-service | change it in NeXroll first, then in 1P (post_deploy only registers when no account exists, so a mismatch does not break deploys) |

## Rollback

1. Jellyfin: Dashboard > Plugins > NeXroll Intros > Uninstall; restart Jellyfin
   (`RestartStack jellyfin` in Komodo). Re-enable Local Intros only if it had clips.
2. Komodo: `DestroyStack nexroll` (stops and removes the container) before the revert;
   do not count on the sync to remove it.
3. Revert the PR (stack, Authelia rule, resources.toml entry, docs). The identity
   stack redeploys with the old Authelia rules; dns-reconcile prunes
   `nexroll.kmkdp.com` on its next run.
4. `/opt/kdk-lab/nexroll` stays on the host with the clips and the DB; delete it
   by hand once nothing needs it. Jellyfin's `intro_cache` copies go with the plugin
   folder.

## User Guide

Admin tool, not on the family dashboard. Open `https://nexroll.kmkdp.com` on the
LAN or over Tailscale, pass Authelia, then sign in to NeXroll. Upload clips into a
category, then either set that category as the filler (plays whenever no schedule
is active) or add a schedule. The next movie started in Jellyfin or Neptune plays
one clip from it first. Episodes never get a pre-roll.

Everyone sees it: the plugin does not look at the user, so every Jellyfin
account (family, Wizarr invitees, remote users over the tunnel) gets the
pre-roll before a movie started from the beginning, on every client that plays
intros.
