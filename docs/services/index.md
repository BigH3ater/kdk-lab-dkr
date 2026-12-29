---
title: Services
---
# Services

Stack definitions live in `stacks/` in the repo; Komodo deploys them from git. One page per stack.

| Service | Host | URL | Stack |
|---|---|---|---|
| [Komodo](komodo.md) | kdk-dkr-01 | https://komodo.kmkdp.com | komodo |
| [Traefik internal](traefik.md) | kdk-dkr-01 | — | proxy |
| [Docs](docs.md) | kdk-dkr-01 | https://docs.kmkdp.com | docs |
| [1Password Connect](op-connect.md) | kdk-dkr-01 | 10.1.20.20:8080 (token) | op-connect |
| [Media stack](media.md) | kdk-dkr-01 | per-app | media |
| [LazyLibrarian](lazylibrarian.md) | kdk-dkr-01 | https://lazylibrarian.kmkdp.com | media |
| [Apps](apps.md) | kdk-dkr-01 | various | apps |
| [Trailarr](trailarr.md) | kdk-dkr-01 | https://trailarr.kmkdp.com | trailarr |
| [Home dashboard](dashboard.md) | kdk-dkr-01 | https://home.kmkdp.com (household page; kitchen.kmkdp.com, admin.kmkdp.com) | dashboard |
| [Actual Budget](actual.md) | kdk-dkr-01 | https://budget.kmkdp.com (LAN + tailnet) | actual |
| [wger](wger.md) | kdk-dkr-01 | https://wger.kmkdp.com (LAN + tailnet; pilot) | wger |
| [SearXNG](searxng.md) | kdk-dkr-01 | https://search.kmkdp.com (LAN + tailnet) | searxng |
| [House planner](house-planner.md) | kdk-dkr-01 | https://house.kmkdp.com (LAN + tailnet) | house-planner |
| [OpenCode agent](opencode-agent.md) | kdk-dkr-01 | https://opencode.kmkdp.com (LAN + tailnet; OpenCode password, no Authelia) | opencode-agent |
| [Hermes Agent](hermes.md) | kdk-dkr-01 | https://hermes.kmkdp.com (LAN + tailnet; Hermes sign-in via Authelia OIDC, owner only) | hermes |
| [Jellystat](jellystat.md) | kdk-dkr-01 | https://jellystat.kmkdp.com | jellystat |
| [net-exporters](net-exporters.md) | kdk-dkr-01 | — (scraped by kdk-mon-01) | net-exporters |
| [insta360-flat](insta360-flat.md) | kdk-dkr-04 | — (nightly one-shot; Insta360 raws → flat stills for Immich) | insta360-flat |
| [Satisfactory](satisfactory.md) | kdk-dkr-dmz-01 | `satisfactory.kmkdp.com:7777` (game Server Manager; LAN `192.168.191.20`; public via UniFi port forward, DNS-only record) | satisfactory |
| [grocery-planner](grocery-planner.md) | kdk-dkr-01 | home.kmkdp.com/meal/groceries (one-shots: weekly/poll) | grocery-planner |
| [Traefik DMZ + tunnel](dmz-proxy.md) | kdk-dkr-dmz-01 | — | dmz-proxy |
| [Identity](identity.md) | kdk-dkr-dmz-01 | https://sso.kmkdp.com | identity |
| [Jellyfin](jellyfin.md) | kdk-dkr-dmz-01 | https://jellyfin.kmkdp.com (LAN + tailnet) | jellyfin |
| [Silo (trial)](silo.md) | kdk-dkr-dmz-01 | https://silo.kmkdp.com, https://silo-jf.kmkdp.com (LAN + tailnet) | silo |
| [Audiobookshelf](audiobookshelf.md) | kdk-dkr-dmz-01 | https://audiobookshelf.kmkdp.com | audiobookshelf |
| [Reading sync](reading-sync.md) | kdk-dkr-dmz-01 | https://opds.kmkdp.com/opds, https://kosync.kmkdp.com (LAN + tailnet) | reading-sync |
| [Immich](immich.md) | kdk-dkr-dmz-01 | https://immich.kmkdp.com | immich |
| [Tandoor](tandoor.md) | kdk-dkr-dmz-01 | https://recipes.kmkdp.com | tandoor |
| [Seerr + Libreseerr](seerr.md) | kdk-dkr-dmz-01 | https://seerr.kmkdp.com, https://libreseerr.kmkdp.com | dmz-apps |
| [Wizarr](wizarr.md) | kdk-dkr-dmz-01 | https://wizarr.kmkdp.com | wizarr |
| [NeXroll](nexroll.md) | kdk-dkr-dmz-01 | https://nexroll.kmkdp.com (LAN + tailnet; pre-rolls for Jellyfin) | nexroll |
| [Backups](backups.md) | both VMs | — | backup-* |
| [Observability](observability.md) | kdk-mon-01 + kdk-log-01 | https://grafana.kmkdp.com (fallback http://10.1.20.30:3000) | monitoring, loki, observability-agent |
| [advisory-watch](advisory-watch.md) | kdk-log-01 | — (weekly, Grafana → Security) | advisory-watch |
| [cloudflare-watch](cloudflare-watch.md) | kdk-log-01 | — (hourly + weekly, Grafana → Loki) | cloudflare-watch |
| [trivy-scan](trivy-scan.md) | all compose hosts | — (weekly, Grafana → Security) | trivy-scan |
| [vault-lint](vault-lint.md) | kdk-dkr-01 | — (daily counts, Grafana → Loki) | vault-lint |
| [NUT (UPS)](nut.md) | kdk-dkr-03 | 10.1.30.22:3493 (NUT; 10.1.3.62 on the UPS L2) | nut |
| [Home Assistant](home-assistant.md) | kdk-dkr-02 | http://10.1.30.21:8123 | home-assistant |
| [scale-bridge](scale-bridge.md) | kdk-dkr-02 | — (Body Pod 2 BLE → wger; live writes) | scale-bridge |

Formerly adopted (files-on-host) stacks, now git-linked Komodo stacks deployed from the repo (`repo` + `run_directory` in `komodo/resources.toml`): [Home Assistant](home-assistant.md) on [kdk-dkr-02](../hosts/kdk-dkr-02.md), Scrypted on [kdk-dkr-03](../hosts/kdk-dkr-03.md), monitoring (`monitoring-ext`) on [kdk-mon-01](../hosts/kdk-mon-01.md). Only host-managed secrets and a little host-rendered config still live on those boards.

Every doc follows the kdk-lab template: **At a glance · Verify · Troubleshooting · Dependencies · Observability · Architecture · Configuration · Secret Rotation · User Guide**.
