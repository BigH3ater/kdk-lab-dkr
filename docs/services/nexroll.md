---
title: NeXroll
host: kdk-dkr-dmz-01
stack: nexroll
tier: dmz
status: new
storage: yes
secrets: [nexroll-stream-secret, nexroll-api-key, nexroll-admin]
updated: 2026-12-12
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
| Image | `ghcr.io/jflxcloud/nexroll:2.6.0` (digest-pinned) |
| Jellyfin plugin | NeXroll Intros 1.15.2.0 (Jellyfin 12 build), installed by hand; server URL `http://nexroll:9393` |
| Storage | `/opt/kdk-lab/nexroll/data` → `/data` on local disk: `nexroll.db` (SQLite), `logs/`, `prerolls/` (clips + thumbnails). Covered by backup-dmz (`/opt/kdk-lab`) |
| Deploy | Komodo stack `nexroll` (`deploy = true`, after dmz-proxy + jellyfin), webhook |
| Blast radius | No pre-rolls; movies still play (the plugin gives up after 5 s and returns nothing) |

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
- **Neptune does not talk to NeXroll.** NeXroll's only playback routes are
  `/plugin/*`, which only media-server plugins call; Neptune's docs have no
  NeXroll URL or key setting. Neptune 1.5.0's "Pre-Rolls with native NeXroll
  integration" is read here as playing the intros Jellyfin returns. Not yet
  confirmed on the Apple TV: see Verify.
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

Neptune check (open until done once): start a movie from the beginning on the
Apple TV. The pre-roll plays with sound, then the movie. The DMZ Traefik access
log shows no request for `nexroll.kmkdp.com` from the Apple TV, and NeXroll's
Connect page lists the Jellyfin plugin as the only client.

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| No pre-roll, log says `NeXroll returned no intros` | no active category / filler / schedule, or NeXroll has no Jellyfin URL | NeXroll UI: Dashboard shows the active category; Settings > Jellyfin shows `http://jellyfin:8096`. Restart NeXroll if the URL is empty |
| `Failed to reach NeXroll server` in the Jellyfin log | NeXroll down, or the plugin URL is not `http://nexroll:9393` | `sudo docker exec jellyfin curl -fsS http://nexroll:9393/health` |
| Plugin URL set to `https://nexroll.kmkdp.com` | that name is behind Authelia: the plugin gets a 302 and plays nothing | set it back to `http://nexroll:9393` |
| `Invalid or expired API key` (401) | the key in the plugin was deleted in NeXroll | make a new read key (Secret Rotation) |
| Pre-roll plays before episodes | plugin **Enable for Episodes** on | untick it in the plugin settings |
| Two pre-rolls, or an old clip | Local Intros plugin still enabled with clips | Dashboard > Plugins: Local Intros disabled |
| Pre-roll silent on the Apple TV | audio track starts at a negative time | `make-preroll.sh --check <file>`; every stream must say `start_time=0.000000` |
| Pre-roll transcodes (Jellyfin dashboard shows a transcode) | clip outside the target spec | re-render to the spec below |
| No pre-roll in Jellyfin web | Cinema mode off for that user (web Settings > Playback), or the movie was resumed (intros play only from the start) | start from the beginning with Cinema mode on |
| No pre-roll on the Apple TV, Jellyfin web plays it | Neptune's own pre-roll / intro setting is off, or Neptune does not ask Jellyfin for intros | Neptune Settings > Playback; then the Jellyfin log for `Intros` on that play |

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
with no `cap_add`, `no-new-privileges`, `init`, 1 GiB / 256 pids.

Two logins on the UI: Authelia ForwardAuth on the router, and NeXroll's own
login. The second one matters because every container on `proxy-dmz` can reach
`nexroll:9393` without Traefik; with NeXroll's login off, any of them could
change NeXroll. What stays open on `proxy-dmz` even with login on: `/plugin/*`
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
| `stacks/nexroll/.env.tpl` | `NEXROLL_STREAM_SECRET` (signs `/plugin/stream` links) |
| `stacks/nexroll/tools/make-preroll.sh` | renders and checks a title-card pre-roll |
| `stacks/identity/authelia/configuration.yml` | `nexroll.kmkdp.com` two_factor rule |
| Komodo stack `nexroll` | pre_deploy creates `/opt/kdk-lab/nexroll/data` (1000:1000), then `op inject` |
| Jellyfin plugin NeXroll Intros | URL `http://nexroll:9393`, API key, Movies on, Episodes off, Max Intros 0, Timeout 5, path prefixes empty |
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
| `kdk-ops/nexroll-admin` | NeXroll's own admin login | 🟢 self-service | change it in NeXroll (Settings > Users), then in 1P |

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
