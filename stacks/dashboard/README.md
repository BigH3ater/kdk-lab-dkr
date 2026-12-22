# dashboard

Mack family home dashboard on **kdk-dkr-01**, **LAN / Tailscale only** (no Cloudflare
tunnel). Auth = Authelia ForwardAuth (two_factor, group `dashboard-users`); tiles open
services that carry their own login (most now Authelia OIDC, incl. Home Assistant).

| Service | URL | What it is |
|---|---|---|
| `guides` (nginx) | `https://home.kmkdp.com/guides/` | Plain-language family how-to pages |
| `guides` (nginx) | `https://home.kmkdp.com/guides/satisfactory/` | Satisfactory station planner: host-managed file `/opt/kdk-lab/dashboard/satisfactory/index.html` on kdk-dkr-01, **not in git**; update by `scp` (docs/services/dashboard.md) |
| `vikunja` | `https://tasks.kmkdp.com` | Checkable household tasks (own auth, SQLite) |
| `mealplan` (root) | `https://home.kmkdp.com/` | Traefik 302 to the household page `/meal/home` (Homepage retired 2026-11-10) |
| `mealplan` (P2) | `https://home.kmkdp.com/meal/` | Tandoor weekly plan + star-rating write-back |
| `mealplan` (kitchen) | `https://home.kmkdp.com/meal/kitchen`, `/meal/home` | Kitchen board for the iPad + household phone page (native, no iframes; see docs/services/dashboard.md) |
| `mealplan` (kitchen host) | `https://kitchen.kmkdp.com/` | The same kitchen views for the paired kitchen screen: no Authelia, a signed 1-year device cookie instead; pair and revoke at `home.kmkdp.com/meal/kitchen/devices` (jmack) |
| `mealplan` (admin host) | `https://admin.kmkdp.com/` | Lab admin page, jmack only (Authelia `user:jmack` + `ADMIN_USERS`): live status strip, firing alerts, sign-ins, syslog search, sparklines, admin service tiles; read-only (`mealplan/admin.py`, docs/services/dashboard.md) |

## Config (all git-tracked, except the planner page)
- `guides/` — static HTML guides. Served under `/guides` via Traefik StripPrefix; each page sets `<base href="/guides/">` so relative links/assets resolve under the prefix even without a trailing slash.
- `guides/shared-nav.css` + `guides/shared-nav.js` — the **one** Kodiak sidebar, shared by the guides and the `/meal` pages (week grid, groceries, tasks, weather): same link set/order/labels, active-link state, and a <960px top-bar + hamburger overlay. `shared-nav.js` injects the markup, marks the current surface with `aria-current="page"`, and skips drawing inside an iframe. **Home** and the brand link go to `/meal/home`. The household and kitchen pages have their own header. Served same-origin from `/guides`, behind Authelia — no CDN.
- `guides/satisfactory/.gitkeep` — mountpoint for the host-managed planner bind (`./guides` is read-only, so Docker cannot create it); the rest of that folder is git-ignored.
- `guides.nginx.conf` — mounted read-only over the container's `default.conf`; sends `Cache-Control: no-cache` for HTML and a short `max-age` + `must-revalidate` for css/js so guide edits show up without a hard refresh. Single-file bind mount → conf edits need a container recreate to apply.
- `mealplan/` — the sidecar (`Dockerfile` + `app.py`, Python pins in `requirements.txt`; runs as uid 1000 on a read-only rootfs); `kitchen.py`, `homecal.py`, `vacuum.py` and `static/` (css, js, self-hosted fonts with their OFL licences, bear icons) make the kitchen board and the household page; `devices.py` is the kitchen.kmkdp.com device pairing (signed cookie, registry on `/opt/kdk-lab/dashboard/kitchen-state`). Tests: `mealplan/tests/` (run command in docs/services/dashboard.md).
- `.env.tpl` — op refs, injected at deploy (`pre_deploy`).

## Secrets (create in 1Password **before** the first deploy)
`op inject` fails if any ref is missing. Stack-read items live in **kdk-cluster** (the only vault templates reference); **kdk-ops** is for management logins containers never read.
- `op://kdk-cluster/vikunja-app/jwt_secret` — random 64+ chars (Vikunja session secret).
- `op://kdk-cluster/vikunja-api-rw/credential` — jmack's Vikunja token (chores board + ticks).
- `op://kdk-cluster/homepage-ha-token/credential` — HA long-lived token for the vacuum line
  (`HOMEPAGE_VAR_HA_TOKEN`; Homepage-era name, rename is a follow-up).
- `op://kdk-cluster/dashboard-kitchen-device-key/password` — kitchen device cookie key.
- `op://kdk-cluster/dashboard-tandoor-rw/{username,password}` — dedicated Tandoor account
  for the meal-plan sidecar (**P2**); must be **added to the "Mack House" space** in Tandoor.
- `op://kdk-cluster/proton-calendar-ics/url` — household calendar (`HOMEPAGE_VAR_ICS_URL`, Homepage-era name).


## Notes
- `guides` and `mealplan` are routed at subpaths of `home.kmkdp.com` (StripPrefix `/guides`,
  `/meal`, priority 10); every other path, `/` included, is the `home-root` catch-all
  (priority 2) that redirects to `/meal/home`.
- Tandoor REST tokens are disabled, so the sidecar uses **session login**; ratings post as
  CookLog entries under the shared account with the rater's name in the comment (per-user
  ratings still available by opening the recipe page). See `mealplan/app.py` header.
- Deploy is standard GitOps: register in `komodo/resources.toml`, push, run `gitops-sync`.
# Cache busting

The HTML references `style.css?v=<ver>`, `shared-nav.css?v=<ver>` and `shared-nav.js?v=<ver>` (and the `/meal` heads in `mealplan/app.py` reference the same `shared-nav.*?v=<ver>`); bump the value (any new string) everywhere whenever a shared file changes so browsers that still hold an old copy fetch the new one on their next page load. The nginx headers (`guides.nginx.conf`) keep HTML at no-cache and css/js at five minutes, but a copy cached before 2026-10-30 had no headers at all and lived on heuristics, which is why the first sidebar fix did not show without a hard refresh.
