---
title: Home Assistant — dashboards & integrations
host: kdk-dkr-02
stack: home-assistant
tier: apps
status: live
storage: yes
secrets: [home-assistant-nodered-token, home-assistant-roborock-map-token, node-red-admin, node-red-credential-secret, zigbee2mqtt-frontend-token, kdk-ups-01-nut-upsd, scrypted-admin, homeassistant-oidc-client, vikunja-api-ro, vikunja-api-approvals]
updated: 2026-12-23
tags: [homelab/stack, tier/apps, status/live]
---

# Home Assistant — dashboards & integrations

Home Assistant runs on [[kdk-dkr-02]] (network_mode host) with Node-RED
alongside it. **Dashboards, themes, and packages are GitOps-owned** since
2026-09-21: `stacks/home-assistant/config/{dashboards,themes,packages}` is
copied into `/opt/kdk-lab/home-assistant/config/` by the stack's Komodo
`pre_deploy`. So is Node-RED's `settings.js` (`stacks/home-assistant/node-red/`).
The Node-RED flow is in git too (`stacks/home-assistant/node-red/flows.json`, the
repo being the source of truth); it is synced to the live Node-RED with
`scripts/nodered-flow-sync.sh` (`import`/`export`/`diff`), not copied by
`pre_deploy`. The rest of the HA config (`configuration.yaml`, `.storage`,
`secrets.yaml`, `custom_components`) stays host-side under
`/opt/kdk-lab/home-assistant/`.

**2026-10-28 hardening:** Node-RED editor/admin API behind `adminAuth` with
encrypted credentials and audit logging; Node-RED talks to HA as a dedicated
local-only `node-red` user (admin, required by the websocket nodes) instead of the owner's token; Zigbee2MQTT frontend behind an auth token, log level
`info`; Scrypted 0.123 → 0.147 (GHSA-fgj8-7r76-h852); Homebridge removed. HA 2026.8.3 → **2026.10.4** the same day (PR #77): the Map panel's CARTO tiles showed "API KEY REQUIRED"; 2026.9+ serves OpenStreetMap tiles through core's tile proxy.

**Related:** [[kdk-dkr-02]] · [[nut]] · [[observability]] · [[dashboard]]

## At a glance

| Field | Value |
|---|---|
| Host | [[kdk-dkr-02]] (10.1.30.21, VLAN 30), HA + Node-RED, HomeKit bridge |
| Images | `ghcr.io/home-assistant/home-assistant:2026.11.3`, `eclipse-mosquitto:2.0.23`, `ghcr.io/koenkk/zigbee2mqtt:2.14.4`, `nodered/node-red:5.0.10`, `traefik:v3.8.0`, `kdk/roborock-map:local` (built on the host); registry images digest-pinned in `stacks/home-assistant/compose.yaml`, Renovate proposes updates |
| Login | **Authelia OIDC** (`hass-oidc-auth` custom component, client `homeassistant`, Authelia policy `ha_access` = LLDAP group **`ha-users`** with 2FA; `ha-admins` → HA admin role); local login kept as fallback (usernames `jmack`/`rach`) |
| Theme | **Kodiak** (INK GROUND dark, `config/themes/kodiak.yaml`), a dark-only `modes:` theme set as backend default on start; carries the MD3 / `ha-color-*` tokens the 2026.4+ frontend uses (see [Theme tokens after 2026.4](#theme-tokens-after-20264)) |
| Dashboards | **Home** (`/home-controls`: Main · Basement · Systems · Vacuums · Printer · Phone tabs, vacuum map subview), the only dashboard — YAML-mode, registered in `config/packages/lovelace.yaml` (the only registration; Roborock, Homelab and the Dashboard Demo were retired 2026-12-08, redesign step 7; both Bambu dashboards in the 2026-12 printer rework). Resources stay in `.storage` (`resource_mode: storage`, so the Marketplace can register card JS); any storage-mode dashboard made in the UI also stays in `.storage` |
| 3D printer | P1S heater watchdog (R1–R7) on the Panda Breath + EIBOS plugs, print/heater/dryer hour counters, maintenance due sensors (`config/packages/printer.yaml`); built 2026-11-29, printer wired 2026-11-30 (plugs, smoke alarm, Panda not yet) — see [3D printer](#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29) |
| Home controls | per-room sections: shades (Zigbee covers), theater lights (+group), thermostat, ceiling fan, outlets, dishwasher, speakers/TVs; names, areas and floors follow [Areas, floors and naming](#areas-floors-and-naming-2026-12) |
| Homelab telemetry | REST sensors pulling [[observability]] Prometheus (`10.1.20.30:9090`): iDRAC fans/temps/power + per-host CPU/mem/uptime, plus the [[nut]] UPS |
| Roborock | fully local vacuum — live map (tap-to-clean), per-room buttons, routines, per-room last-cleaned stamps, next-run; automation in Node-RED; carpet rooms on Max + Deep+, the rest Balanced + Standard; HA keeps both robots vacuum only (`rr_force_vacuum_only`) |
| Maintenance chores | **Vikunja is the single source of truth** (tasks.kmkdp.com project 6); HA shows them via a command_line sensor; Node-RED bridges completions both ways |
| Other integrations | Apple TV ×several, Lutron Caséta, Zigbee2MQTT (Sonoff dongle), HomeKit bridge/controller, [[nut]] UPS |
| Node-RED | `nodered.kmkdp.com`; editor + admin API need a login (`adminAuth`, user `jmack`, bcrypt hash in host `node-red.env`); `flows_cred.json` encrypted with `credentialSecret`; admin API audit events in the container log; HA access through the dedicated, local-only HA user `node-red` (Administrator **on**: the websocket nodes refused a non-admin user on 2026-10-28, "User required to have admin privileges") |
| Zigbee2MQTT | `zigbee.kmkdp.com`; the frontend asks for the auth token once per browser (`ZIGBEE2MQTT_CONFIG_FRONTEND_AUTH_TOKEN` from host `zigbee2mqtt.env`); `advanced.log_level: info` set by env override in compose |
| Scrypted | on [[kdk-dkr-03]], v0.148.14 (`-noble-full`); UI ports 10443/11080 are reachable from VLAN 30 (the planned UniFi rule was dropped 2026-10-28: dkr-02 and dkr-03 share VLAN 30, so the gateway cannot filter that path; the 0.147 upgrade is the fix). Cameras reach HA only via HomeKit today (no video); the `koush/ha_scrypted` HACS integration was never configured and was removed 2026-11-07 |

## Dashboards

Every dashboard PR follows the [dashboard standard](../reference/ha-dashboards.md)
(tab order, room order, section anatomy, naming, reviewer checklist).

- **Home** (`/home-controls`, `dashboards/home.yaml` + `dashboards/home/`, rebuilt
  to the standard 2026-12) — tabs Main · Basement · Systems · Vacuums · Printer, then an
  icon-only Phone tab (room buttons, Bubble pop-ups, bottom nav; one tap in the
  Companion app). One section per room in standard order (Mushroom cards, Bernese
  theme), Systems = Water/Air/Energy label sections, Vacuums = the vacuum page (since
  redesign step 6, 2026-12-07: Miss Slave + compact Mr Slave, 11 rooms in run order,
  one Alerts block, Maintenance) with the live map as the hidden `vacuum-map` subview,
  and a `#vacuum` pop-up on the Phone tab. See
  [Vacuums tab](#vacuums-tab-roborock-2026-11-04-miss-slave-since-2026-12-06). The wall-tablet kiosk view is
  deferred until the tablets are deployed. Apple TV / HomePod players are off it until
  the voice pilot.
  The family reaches it same-tab from the home.kmkdp.com Kodiak sidebar.
- **Printer** (`/home-controls/printer`, the Printer tab of Home,
  `dashboards/home/printer.yaml`, reworked to the standard 2026-12) — the one P1S
  page: Now printing (camera, ha-bambulab print status card in the minimal style,
  which has no print controls; do not switch it to `simple`; job, progress, time left,
  temperatures, filament; a latched-trip alert on top), AMS (AMS 1 + AMS HT, HT drying),
  Watchdog (alerts, latches, **Enable / Disable watchdog** and **Reset trips**, each
  asking first; heaters and plugs as state only, never toggled from the dashboard) and
  Maintenance (run time, due tasks: tap = mark done). The Phone tab has a read-only
  `#printer` pop-up. Layout and safety rules:
  [dashboard standard §6](../reference/ha-dashboards.md#6-vacuums-and-the-printer); see
  [3D printer](#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29). The
  ha-bambulab cards load from the storage-mode resource
  `/bambu_lab/ha-bambulab-cards.js` (bundle 0.8.5); YAML dashboards use it too
  because `resource_mode` is `storage`.
- **Bambu** — retired in the 2026-12 printer rework (owner decisions 2026-12-11): the
  YAML dashboard `/printer-bambu` (`bambu.yaml`, since 2026-11-30) moved into the
  Printer tab and was removed from `lovelace.yaml`; its UI-made storage duplicate
  `/dashboard-bambu` is deleted by hand after that PR (heading, tile, one navigate
  button to the Printer tab and ha-bambulab cards, all on `p1s_*` entities; its error
  card and `hide_controls` / `show_end_time` / `show_percentage` options do not exist
  in bundle 0.8.5).
- **Retired 2026-12-08** (redesign step 7): the old **Roborock** dashboard (its
  vacuum page and map moved to Home's Vacuums tab in step 6; its notes live in
  [Vacuums tab](#vacuums-tab-roborock-2026-11-04-miss-slave-since-2026-12-06) and
  `dashboards/home/vacuums.yaml`), **Homelab** (iDRAC / UPS / host gauges; Grafana's
  Hardware and Hosts folders cover them, the `packages/homelab.yaml` sensors stay),
  the **Dashboard Demo** (style demo, step 1; Home and the
  [dashboard standard](../reference/ha-dashboards.md) carry the examples) and the
  empty storage-mode **Map** dashboard (`map`, HA's auto-created map strategy).
  button-card was used only by the demo; it was uninstalled through the Marketplace on
  2026-12-11 (files, loader resource and Marketplace entry removed; no dashboard used
  it). Kodiak stays the backend default theme (and the vacuum map image's
  palette); Bernese is set per Home view.
- **Treadmill** — retired 2026-11-08 with the whole treadmill integration (see
  below). Exercise, walks included, is logged in [[wger]].

### Theme tokens after 2026.4

Since the 2026.2/2026.4 Material-Design-3 frontend migration, dialogs, text
fields (`ha-input`), selects/menus, list items and the sidebar popups read
new tokens (`--ha-color-*`, `--md-sys-color-*`, `--md-list-*`,
`--md-ripple-*`, `--wa-color-*`), not the old `mdc-text-field-*` / `input-*`
ones. Two things keep them dark:

- **Dark-only modes.** `kodiak.yaml` is `Kodiak: modes: dark: {...}` with no
  `light` mode. The frontend forces dark mode for such a theme
  (`src/state/themes-mixin.ts`) and lays its own dark defaults under every
  token Kodiak does not set. A flat theme is forced to light mode and lands on
  the light defaults: white fields, orange accent ink.
- **MD3 block.** A delimited block in the theme ("MD3 / 2026.4+ tokens")
  sets form backgrounds, list/menu colours, ripple, selected-item tint and
  dialog/tooltip surfaces in Kodiak colours. Verified against HA 2026.10.4
  (frontend 20260930.5). HA does not support theme variables, so after a
  frontend upgrade grep the bundle (`hass_frontend/frontend_latest/*.js`) for
  each name and fix any that changed.

Secondary text on MD3 surfaces uses **ash-lift `#a2988b`** (5.16:1 on
ink-surface). Plain ash only reaches 3.94:1 there. Links use light-ember
`#d98a58`. After editing the theme, reload it with Developer Tools → YAML →
*Themes* or `frontend.reload_themes`.

## Vacuums tab (Roborock; 2026-11-04, Miss Slave since 2026-12-06)

Since redesign step 6 (2026-12-07) the vacuum page is Home's **Vacuums tab**
(`config/dashboards/home/vacuums.yaml`, layout in the
[dashboard standard §6](../reference/ha-dashboards.md#6-vacuums-and-the-printer));
helpers in `config/packages/roborock.yaml`. The old standalone Roborock dashboard
was retired in step 7 (2026-12-08); the package's notifications open the Vacuums tab
(`url: /home-controls/vacuums`).
The main floor is **Miss Slave** (`vacuum.miss_slave`, Qrevo Edge 3 Pro) since
2026-12-06, **vacuum only**. Mr Slave (`vacuum.mr_slave`, Qrevo Curv) is no
longer driven by any schedule; only his stuck/error alert and his Vikunja
consumable resets remain, plus a compact hand-run section (status, battery, error,
Start with confirmation, Dock) on the Vacuums tab. See
[Main floor run](#main-floor-run-miss-slave-2026-12-06).

| Section | Shows | Source |
|---|---|---|
| Miss Slave | chips (battery, next clean, "Schedules paused" while on), vacuum card (start/pause, stop, dock, locate), Run card (state + since, battery + charging, room, run phase + time, dock + bin emptying, last finished job; the old Mode line is dropped), battery, progress while a job runs / dock otherwise, Daily clean + Return to dock (ask first), Pause schedules, Live map link; then Mr Slave | `input_text.rr_run_phase/near`, `binary_sensor.rr_job_active`, dock sensors |
| Rooms | banner for rooms not cleaned in 2+ days, then 11 cards in run order: "cleaned today / yesterday / N d ago" (calendar days), tap = vacuum that room now (asks first), hold = more-info (exact time in `at`) | `sensor.rr_room_<room>_cleaned` (timestamp view of the Node-RED stamps) |
| Alerts | one block for every active condition (offline, error in words with the fix, off charger, recharge pause, dock error, Mr Slave error, unfinished run, parts under 10 h), then a 24 h logbook of the error sensors and the `rr_*` automations | live states |
| Maintenance | Vikunja chores, one list per robot (`Miss Slave: ` / `Mr Slave: ` title prefix; unprefixed under Other), Miss Slave's parts left in hours | `sensor.rr_vikunja_chores`, consumable sensors |

The Phone tab's `#vacuum` pop-up repeats the quick controls (vacuum card, battery and
next clean, Daily clean, Return to dock, the 2+ days list, a link to the tab).

Rules the page follows:

- **Times** come from the stamps, never from a helper's `last_changed` (every HA
  restart resets it). A stamp means the room's stage *finished*.
- **Room names.** `sensor.miss_slave_current_room` and `rr_run_near` carry the
  robot's own room names ("Room 12"), not the helper names.
- **Units.** Miss Slave's `*_time_left` consumable sensors are hours (Mr
  Slave's were seconds).
- **`water_empty` is not a problem.** Vacuum only: the dock's clean tank is not
  used, so `sensor.miss_slave_dock_dock_error = water_empty` reads as OK on the
  page, in `f_pre` and in `rr_dock_error_alert`.
- **Alerts.** `rr_stuck_alert` pages for **both** robots: Miss Slave titled by
  error kind (stuck, jam, can't charge, dock wash tray, dock water, dirty
  sensor; tag `rr_stuck`), Mr Slave with his raw error in words at normal
  priority (not time-sensitive; tag `rr_stuck_mr_slave`, so neither replaces
  the other). `rr_dock_error_alert`,
  `rr_off_charger_alert` and `rr_dnd_unfinished_alert` watch Miss Slave only.
  The off-charger alert stays quiet while the robot reports an error (the
  error alert has already paged). Follow-up, not built: the 1-3 s
  `clean_carousel_*` blips (six on 11-03, Mr Slave) never page; a repeat
  counter would catch a failing wash tray.

### Map view: numbered rooms, key, path colour

The map (`/home-controls/vacuum-map`, `config/dashboards/home/vacuum-map.yaml`) is a
hidden panel subview of the Vacuums tab (back arrow to the tab, opened from its
*Live map* card), holding a `vertical-stack`: the `xiaomi-vacuum-map-card` on top, a
markdown **Key** below.

- **Numbers.** Each of the 11 `predefined_selections` has `label.text` = its
  segment id on Miss Slave's map (1-5, 7-12; no 6), at the room's deepest
  interior point. The Bernese theme carries the card's `map-card-room-*`
  variables (glyph hidden, ground bubble, 20 px cream number, rust when
  selected; ported from Kodiak in step 6) and the view sets `theme: Bernese`.
  Tapping a number selects the room;
  the card's start does **not** set vacuum mode (the room buttons do).
- **Key.** The table `# | Dashboard name | Run order | Notes` under the map is
  the only place the number → name mapping is written for the map.
- **Calibration** (3 points, mm → px on the 1204 × 1308 image) comes from the
  map parser's own calibration for `image.miss_slave_map_0`:
  `px = 1164 + (x − 25500) × 0.08`, `py = 356 − (y − 25500) × 0.08` (scale 4).
  Re-derive only if the robot re-maps (the parser's calibration points move).
- **Path colour.** HA's Roborock integration draws the path light blue (147,
  194, 238), the same as rooms 2 and 12; the map renderer below repaints it.
  Without the renderer, **Show rooms** off (Settings → Devices & services →
  Roborock → ⚙ Configure) leaves walls, dock, robot and path on the dark card.

### Map renderer (roborock-map sidecar, 2026-11)

`stacks/home-assistant/roborock-map/` — a small Flask service in this stack
that recolours HA's own map PNG into the Kodiak palette. No robot protocol, no
python-roborock: it fetches `image.miss_slave_map_0` (Mr Slave's
main-floor map before 2026-12-06) through `/api/image_proxy`
and pixel-remaps it (the parser palette is fixed and not anti-aliased, so
every pixel is an exact palette colour).

- **What it draws.** 11 muted Kodiak room fills (distinct per room), carpet
  stipple as a lighter tint of its room, walls ash `#8d8377`, path paper
  `#ece2d0`, dock ember, robot paper. Rooms 2/12 (closet / laundry on this
  map), 8/13 and 10/15 share a parser colour, so rooms are told apart by a
  seed pixel each and a flood fill, not by colour alone.
- **Mask.** The glass deck-door spill below the kitchen (LiDAR through the
  glass): the kitchen fill leaked through a gap in the bottom wall. A polygon
  in `roborock-map/config.json` (`mask`, image px x 884-964, y 912-968) is
  cleared to transparent and a `seal` line in wall colour (y 908, x 880-936,
  8 px) closes the kitchen outline. Image pixels on the 1204 × 1308 render;
  checked with a render of the 2026-12-06 map. (Mr Slave's own glass-door
  polygon went with his map.)
- **Geometry** is untouched (same size and pixels), so the card's calibration
  points are the parser's. The map view reads the template image
  `image.mr_slave_map_kodiak` (unique_id `rr_map_kodiak`; the registered id
  kept its old name, the friendly name is now "Main Floor Map Kodiak").
- **Wiring.** Container `roborock-map`, bridge network, published on
  `127.0.0.1:8125` only; it reaches HA through `host.docker.internal`
  (host-gateway). HA reads it back through a template image in
  `config/packages/roborock.yaml` whose URL carries the source entity's state,
  so it re-fetches exactly when the vacuum's map updates. Not a generic
  camera: generic has no YAML platform.
- **Secret.** `HA_TOKEN` in `/opt/kdk-lab/home-assistant/roborock-map.env`
  (root 600, host-managed; a missing file fails the stack deploy). Source of
  truth: 1Password `kdk-cluster/home-assistant-roborock-map-token`
  (field `credential`), a long-lived token of its own (not the Node-RED one).
- **Needs Show rooms ON** for Miss Slave's integration entry. With it off the
  sidecar still works but has no room fills to recolour.
- **Change colours / mask / seeds:** edit `roborock-map/config.json`, PR,
  deploy (Komodo rebuilds the image: `run_build = true`). Preview locally:
  `python render.py in.png out.png --bg '#1b1a18'` with a saved HA map. If
  the robot re-segments the map (new room ids or moved rooms), re-pick the
  seeds (a pixel on a full 4 × 4 cell of the room's own parser colour).
- **Check:** `ssh kdkadmin@10.1.30.21 'curl -s 127.0.0.1:8125/healthz'`
  (`last_error` null, `rendered_at` recent once the tab was viewed).
- **Roll back:** point the map view at `image.miss_slave_map_0` (the original
  entity is untouched).

### Job state and recharge pauses (2026-11-04)

The page reads the job from the robot through two package helpers:

| Helper | On when | Why |
|---|---|---|
| `binary_sensor.rr_job_active` | `binary_sensor.miss_slave_cleaning` on, or status is a cleaning or dock-visit status (emptying, returning); 2 min `delay_off` | the cleaning sensor drops off for ~40-70 s at every dock visit; tiles keyed on it flickered |
| `binary_sensor.rr_recharge_pause` | status `charging`/`charging_complete` with cleaning still on and progress > 0, for 1 min | pauses at ≤ 20 %, resumes by itself at 80 %; shown as "Paused to recharge · X % · resumes at 80 %", never as idle or finished |

- Node-RED (`f_track`): when the robot starts cleaning outside a daily run,
  the phase becomes "Robot job started outside the daily run", so an old
  "Stopped by hand" no longer sits on the page. `error → idle` (an error being
  cleared) is not logged as a manual stop.
- `rr_off_charger_alert` only runs on docking when an off-charger alert is out
  (`input_boolean.rr_off_charger_alerted`), so dock visits and the recharge
  pause do not show as triggers in the logbook.
- **Removed 2026-12-06** with the mop day: `rr_mopping_now`, `rr_job_washes`,
  the weekly water-tank swap log (`rr_tank_swap_*`, `rr_last_tank_swap`,
  `rr_clean/dirty_tank_back`, `script.rr_tank_swap_log`, Tanks swapped button)
  and `rr_water_empty_alert`.

## Main floor run (Miss Slave, 2026-12-06)

Node-RED drives Miss Slave on the main floor, vacuum only. Schedule:
**weekdays 08:00** (`i_31`, `0 8 * * 1-5`) and **weekends 09:00** (`i_32`,
`0 9 * * 0,6`), both through the pause gate `f_pause`
(`input_boolean.rr_schedules_paused`; while it is on no scheduled run fires).
The Daily clean button (`t_33`) bypasses the pause. The dashboard's "Next
clean" badge (`rr_next_run`) ignores the pause: it shows the next slot either
way. Do-not-disturb is a **robot-side setting** on Miss Slave: 22:00-07:55
(`time.miss_slave_do_not_disturb_begin` / `_end`, set 2026-12-06 so the 08:00
weekday start is outside it). Mr Slave's DND is unchanged.

### Vacuum only, both robots (2026-12-06)

Owner decision: neither robot ever mops, no water goes into either unit and
the docks stay dry. No firmware setting removes the mop modes, and both
robots change the mode on their own. Miss Slave ends each job on a custom
preset with medium water. Her mode select has no `custom` option, so HA shows
it as `unknown`, and her intensity also reads `unknown` for water codes
outside her list. Mr Slave goes to `vac_and_mop` / low while returning and is
back at vacuum 2-4 min later. The LocalRock app, map-card room/zone cleans
(they send no mode) and the robot buttons use whatever is set.

So the HA automation `rr_force_vacuum_only` (`config/packages/roborock.yaml`)
sets `select.*_cleaning_mode` back to `vacuum` and `select.*_mop_intensity*`
back to `off` on both robots. It runs when a select holds another value for
5 s, 30 s after HA starts, and when `vacuum.miss_slave` / `vacuum.mr_slave`
come back from unavailable. **`unknown` counts as off-target** whenever the
robot's vacuum entity is available; only `unavailable` is skipped. Writing
`vacuum` sends fan Balanced, water off and mop route Standard, which clears a
custom preset. Mode and intensity are one robot setting, so intensity drops
to `off` within the HA refresh; the 5 s intensity re-read is a safety net.
The automation writes only off-target selects and only the target value, and
it logs to the logbook (no phone alert), so it cannot retrigger itself.

Three words that are easy to mix up: **water** = `select.*_mop_intensity`
(`off` is the only value anything here writes); **mop route** =
`select.miss_slave_mop_mode` (`standard` / `deep_plus`: the path the robot
drives, no water); **cleaning mode** = HA's summary of fan + water + route.

**Carpet on Max + Deep+ (2026-12-07).** HA derives the cleaning mode from fan,
water and route together (python-roborock 7.12 `get_current_cleaning_mode`):
water off with no `custom` / `smart_mode` code reads `vacuum`, so fan `max` +
route `deep_plus` reads `vacuum` and the guard leaves it alone (recorder,
2026-12-07 14:35-15:53: fan max, route deep_plus, mode vacuum throughout).
`unknown` is only the robot's own preset at the end of every job (fan, route
and water all `custom`). It shows twice per job end: at `returning_home`, and
again at the re-dock ~30 s after it reaches the dock (after the mop attach). For Miss Slave the guard is
narrower now: `vac_and_mop` (water on, a normal fan) gets a **water-only**
write (`mop_intensity: off`, one robot parameter) that keeps fan and route;
every other off-vacuum value (`unknown`, `smart_mode`, `mop`) still gets the
full `vacuum` write, because that is the only call that leaves those presets.
Mr Slave keeps the full write. It cannot add water: every water-on state
reads a mode other than `vacuum` or an intensity other than `off`, and the
guard only writes `off` / `vacuum`. Side effect left: the full write after
each job-end preset puts Miss Slave on Balanced / Standard, so Node-RED sets
the profile again before every job (below).

**Suction per room (Node-RED, owner 2026-12-07).** Carpet: master bedroom
(both zones), master closet, Rachel's office = fan `max` + route `deep_plus`.
Hard floor: the 6-room sweep and the two baths = `balanced` + `standard`.
Every job first writes cleaning mode `vacuum` (water off; it also resets fan
and route to Balanced / Standard), then the carpet jobs set
`vacuum.set_fan_speed: max` and `select.miss_slave_mop_mode: deep_plus`. The
baths job and the room buttons set fan and route explicitly too; the sweep
relies on the `vacuum` write (Balanced / Standard). After a 5 s settle the
stage check (`f_mv_*`) needs mode `vacuum`, the `fan_speed` attribute and the
route select on the stage's values; otherwise the retry path sends all three
again and comes back through the same 5 s settle and check, at most twice
(so a late guard write after the re-dock is caught too), then starts the job
anyway with a warning. No flow node writes the water select or a raw water /
motor command (asserted in `node-red/tests/flow-logic.test.js`, M2, M10, M11).

| Seg | Room (HA area) | `input_button` / stamp key | Run order |
|--:|---|---|--:|
| 12 | Laundry Room (`laundry_room`), dock | `rr_clean_laundry_room` | 1 |
| 10 | Garage Entry (area `garage`) | `rr_clean_garage` | 2 |
| 11 | Half Bath (`half_bath`) | `rr_clean_half_bath` | 3 |
| 3 | Kitchen (`kitchen`) | `rr_clean_kitchen` | 4 |
| 7 | Living Room (`living_room`), includes the front door entry | `rr_clean_living_room` | 5 |
| 5 | Hallway (`hallway`) | `rr_clean_hallway` | 6 |
| 4 | Master Bedroom (`master_bedroom`), two zones | `rr_clean_master_bedroom` | 7 |
| 2 | Master Closet (`master_closet`) | `rr_clean_master_closet` | 8 |
| 1 | Master Bathroom (`master_bathroom`) | `rr_clean_master_bathroom` | 9 |
| 9 | Full Bath (`full_bath`) | `rr_clean_full_bath` | 10 |
| 8 | Rachel's Office (`rachels_office`) | `rr_clean_rachels_office` | 11 |

The helper keys are the HA area ids since the 2026-12-11 rename (see
[Vacuum id rename](#vacuum-id-rename-2026-12-11)). Spare Bedroom 1 is not on Miss Slave's map: its
button, stamp and tile are gone. The Front Door Entry button is gone too:
segment 7 (Living Room) covers the entry. "Garage Entry" is the owner's
name for segment 10; it maps to the HA area `garage` (#640), whose name is
just "Garage".

**Stages** (each its own robot job; the flow waits for the dock,
`sensor.miss_slave_status` = `charging`, before the next):

| # | Phase (`input_text.rr_run_phase`) | Robot job | Dock wait | Stamps |
|---|---|---|---|---|
| 1 | Main floor sweep (6 rooms) | vacuum mode, then `app_segment_clean` [12, 10, 11, 3, 7, 5], ordered | 150 min (+ recharge watcher) | the 6 rooms |
| 2 | Master bedroom — zone A | battery gate ≥ 75 % (120 min, then continue anyway), vacuum mode, max + deep_plus, `app_zoned_clean` [11100, 18760, 13170, 23250] (west half) | 75 min | — |
| 3 | Master bedroom — zone B | bin emptied at the dock, vacuum mode, max + deep_plus, `app_zoned_clean` [13170, 18760, 15240, 23250] (east half) | 75 min | master bedroom |
| 4a | Closet and baths — master closet (carpet) | vacuum mode, max + deep_plus, `app_segment_clean` [2] | 60 min | closet |
| 4b | Closet and baths — master bath and full bath | bin emptied at the dock, vacuum mode, balanced + standard, `app_segment_clean` [1, 9], ordered | 60 min | master bath, full bath |
| 5 | Rachel's office (last) | battery gate ≥ 45 % (120 min, skip on timeout), vacuum mode, max + deep_plus, `app_segment_clean` [8] | 75 min | Rachel's office, if ≥ 5 m² cleaned |

Stage 1 (sweep) is balanced + standard. 4a and 4b are one Node-RED stage run
twice (`f_r2part`, flow `rr_r2_part`): the same wait `w_R2`, dock watcher and
HA-reconnect recovery serve both, and `f_r2done` sends the closet on to its
bin empty and then the baths, the baths on to the office. The closet is a
plain single-room clean (a failure goes straight to `f_fail`, no ordered
retry ladder); the baths keep the ordered clean and its fallback. A missing
part is never guessed: `s_R2`, `s_fan_C` and `s_rt_C` raise a JSONata
`$error`, so the run alerts and cancels instead of running the baths twice.
The robot's per-room customised clean (one job, a setting per room) was not
used: it runs from the app's own room settings, which HA cannot read or set,
and it is the same `custom` preset the guard has to clear.

Between stages the dock empties the bin (8 s settle, best-effort
`app_start_collect_dust`, 50 s) and the run checks `rr_cancel`.

- **Stage caps (dock waits, 2026-12-07).** At Balanced zone A took 15.2 min,
  zone B 9 min, the office 15 min. Deep+ covered ~0.47 m² per min against
  ~1.0 on Balanced (2.1×), so zone A / the office are ~32 min of cleaning,
  plus the return and a mid-job empty ≈ 37 min. Zone A, zone B and the
  office waits are **75 min** (was 40; a 2× margin), closet / baths keep 60,
  the sweep 150. A wait that runs out is still a stall (alert + cancel).
- **Mid-job recharge (2026-12-07).** On Max + Deep+ any job can run the
  battery down to 20 %: the robot docks, charges to ~80 % and resumes the
  same job. The sweep has handled this since 2026-10 (`f_rc` → `f_rcpoll`).
  Now the zone, closet / baths and office dock handlers (`f_short_A`,
  `f_short_B`, `f_r2done`, office done?) apply the same test: docked at
  ≤ 20 % with progress between 0 and 95 = recharging, at most twice per
  stage. They hand the stage to `f_srcpoll` (every 2 min, `d_srcpoll`):
  cleaning again → re-arm that stage's dock wait (no short-job check on the
  tail; `f_hareconn` may recover the phase once more); docked with progress
  0, the status changed since the last poll, `sensor.miss_slave_last_clean_end`
  later than the hand-off and battery < 90 % → she resumed and finished
  between two polls: that stage's done handler, stamped;
  progress reset to 0 otherwise, ≥ 85 % and not cleaning for 5 polls
  (~10 min; she resumes at 80 %, and 20 → 80 % takes 174-276 min) or the
  330-min backstop → no resume: urgent `rr_no_resume` note, the run moves on
  and that stage is not stamped. A hand stop / cancel followed by a new start
  during the recharge drops the old poll (`rr_startgen` stamped at hand-off);
  the sweep's `f_rcpoll` got the same generation check and drop rule (its
  old 150-min cap dropped normal recharges). The closet and the baths count
  their recharges separately. The phase reads "<stage> — recharging, resumes at 80%".
  `binary_sensor.rr_recharge_pause` is not used there (delay_on 1 min). The
  end-of-run `vacuum` write (`s_67`) is skipped if the robot is cleaning
  again (`f_endmode`).
- **Battery gates (2026-12-07, carpet on Max + Deep+).** Two gates (owner).
  Measured on 2026-12-07: the sweep used ~0.42 % per m² on Balanced /
  Standard and ~1.5 % per m² once it was on Max / Deep+ (3.5×); at Balanced
  the master bedroom took 15 %, closet + baths 13 %, the office 7 %;
  charging ran ~2.9 min per 1 % (35 → 50 %) and ~4.6 min per 1 % (22 →
  30 %). On Max / Deep+ the master bedroom is ~32 % (2×) to ~53 % (3.5×),
  the closet ~12-21 %, the office ~15-25 %. A mid-job recharge now costs
  time only (about 3 h to 80 %), so each gate is the next job's upper bound
  plus the 20 % recharge floor, to make a recharge pause unlikely.
  **Master bedroom ≥ 75 %** (≤ 53 % + 20; 120 min, then **continues** with
  zone A anyway, `f_Abat_to`; never a stall). The Balanced sweep should dock
  near 70 %, a short wait; from today's 35 % it would need 40 % × 2.9-4.6 ≈
  116-184 min, so it may run out and continue. **Office ≥ 45 %** (≤ 25 % +
  20), timeout 90 → 120 min: she arrives at ~20-24 % after the closet and
  baths (lower and she recharges mid-job to ~80 %), so 21-25 % to gain is
  61-115 min across the measured rates; it still skips the office on
  timeout. The closet and baths have no gate: from ~22-43 % after the zones
  they may dip to 20 % and recharge mid-job. One sample at Max / Deep+, on
  hard floor: re-check after the first full run.
- **Zones.** Room 4 spans x 11100-15240, y 18662-23250 mm on the map. The
  zones cover 99.5 % of segment 4 and also take in about 1.3 m² of the master
  closet and about 1.5 m² of the master bathroom where those rooms meet the
  bedroom: harmless, both are vacuumed in the next job.
- **Office cleaned = area, not time (2026-12-18).** The office door is often
  closed; such a job reports `sensor.miss_slave_cleaning_area` 0.0 m² after
  ~1.4 min, goes home and docks ~3 min after the start. That passed the old
  "home in under 2 min" check, so the office was stamped. Full office jobs end
  at 8.5-9.0 m² (14-21 min); part-cleans (a robot error, a hand stop) reached
  2.1 and 4.0 m² and do not count. Office done? now needs **≥ 5.0 m²** to
  stamp. The area sensor resets ~30 s into a job, so a value that has not
  changed since the job started is the previous job's and counts as not
  cleaned. If the area is unknown, the old 2-min rule applies. Not cleaned:
  no stamp, the run moves on to the final empty, and one quiet notice
  (`rr_office_catchup`, "Rachel's office not cleaned", plus "the door may
  have been closed" under 1 m²) that says when the retry runs. The
  battery-gate skip notice uses the same tag and names the retry.
- **Office catch-up at 19:30 (2026-12-18, group 10).** `i_cu` (19:30 every
  day) and a 60 s tick `i_cutick` → `f_cu`. If
  `input_datetime.rr_last_clean_rachels_office` is from before midnight, the
  office gets **one** more try. That covers a closed door, the battery skip,
  a stall / trap, and a day with no run.
  - **No catch-up** when `input_boolean.rr_schedules_paused` is on, or after
    **any hand stop or dashboard cancel-button press that day** (owner,
    2026-12-18): `f_hstop` sets today's `rr_cu` to `cancelled`, during the
    daily run, while the catch-up waits, or during the catch-up itself, and
    the stop note says the 19:30 retry is cancelled. With no live run (the
    cancel button) and a retry still pending (waiting today, or promised by
    a morning notice, `rr_cu_promise`), one quiet `rr_office_catchup` notice
    says "Office retry at 19:30 cancelled (hand stop)"; nothing pending =
    no notice.
  - **Ready** = on the dock (`charging`), not in a live Node-RED run, no job
    open (`rr_job_active`, the cleaning sensor), battery **≥ 45 %**. Off the
    dock is reported before "busy", so a stalled job off the dock reads "not
    on the dock". The office drains 12-17 % on Max + Deep+; add the 20 %
    self-recharge floor and a margin, the same as the daily office gate. On a
    normal evening she sits at 100 %.
  - Until **21:00** it waits and re-checks every minute; still not ready then
    = skipped, one quiet notice with the reason. 21:00 leaves 60 min before
    do-not-disturb (22:00) for a ~23-min job plus the empty. From 20 % she
    needs 73-115 min to reach 45 % (2.9-4.6 min per 1 %), so after a stall
    that left her low it may skip.
  - **Missed trigger.** If Node-RED was down at 19:30, the first tick between
    19:30 and 21:00 with no `rr_cu` for today acts as the trigger.
  - **Double-start guard.** The file store flushes every 30 s, so a hard crash
    right after the start can lose `rr_cu` = `running`. `f_cu` does not start
    if `sensor.miss_slave_last_clean_begin` is after 19:30 today (a robot job
    already ran in the window; state `robot ran`). A manual job after 19:30
    therefore also blocks that day's catch-up; if the retry was promised, one
    quiet `rr_office_catchup` notice says "Office retry skipped today: Miss
    Slave already ran a job after 19:30".
  - The start is a run of its own: `rr_startgen` bumped, `rr_cancel` cleared,
    tracker event `catchup` (phase "Rachel's office (catch-up)",
    `rr_run.catchup`). It enters the daily office stage at
    `mode: vacuum (O)`: vacuum, max + deep_plus, the same check, segment 8,
    the 75-min dock wait, office done? (area rule), final empty and
    end-of-run mode write. The hand stop, the dock watcher (its alerts name
    the catch-up), HA-reconnect recovery, the recharge watcher, the stage cap
    and a stall work as in the daily run, with catch-up wording.
  - Cleaned → stamped and the morning notice cleared. Under 5 m² again → no
    stamp, one quiet "Rachel's office still not cleaned … skipped today".
  - State: `rr_cu` in the file context store (day, `wait` / `running` /
    `skipped` / `paused` / `not needed` / `cancelled` / `robot ran`). A
    restart keeps a wait; a restart during the job ends it as interrupted
    (`f_boot`). No HA helper was added.
  - **Known limit.** A catch-up job that drops to 20 % recharges mid-job, and
    do-not-disturb from 22:00 stops it resuming, so the office stays
    unstamped that night (`rr_dnd_unfinished_alert` at 21:55 covers it). Not
    expected from ≥ 45 %. A stuck catch-up still sends the urgent
    `rr_run_failed`, also inside DND, on purpose.

**Room order inside a job.** Stage boundaries guarantee the coarse order
(sweep → bedroom → closet → baths → office). Inside the two multi-room jobs
(the sweep and the two baths):

- Evidence. HA's Roborock integration and python-roborock send a plain
  `app_segment_clean [{"segments": [...], "repeat": n}]`: no order. On 11-05
  Mr Slave was handed 12 segments in one call and started with Rachel's
  office, so the robot picks its own order by default. Valetudo's Roborock
  segment capability sends `"clean_order_mode": 1` with the list when the
  firmware supports custom order, and Miss Slave's device features (HA's
  Roborock cache) report `isOrderCleanSupported: true` (python-roborock
  feature bit 123, `is_order_clean_supported`). `get_clean_sequence` could not
  be read back through the local server log.
- Design. `s_49` and `s_R2` send the list with `clean_order_mode: 1`
  (JSONata, `dataType: jsonata`). A failure cannot tell a refusal of the flag
  from a blip: HA's Roborock integration wraps every robot error as "Error
  while calling <command>" (`HomeAssistantError`, `command_failed`), and the
  Node-RED HA node (v0.80.3) passes that text on in `msg.error.message`. So
  `cat_ord` → `f_ordfb` ignores the text and, per stage: first failure → wait
  30 s (`d_ord` → `f_ordgo`, dropped on a hand stop or a newer start, like
  the start retry) and retry **ordered** once; second failure → send it
  **plain** once (`msg.rr_noorder`: same rooms, robot's order); plain fails
  too → the stage's normal path: `s_49` to the start retry (`f_39`, bounded
  at 8; ordered again), `s_R2` to `f_fail` (alert + cancel). `f_35` (every
  start or retry) and `f_mv_R2` (before the closet and the baths job) delete
  `rr_noorder` and `rr_ordtry`.
- Start retry. A hand stop during the 120 s start-retry wait (`f_39` →
  `d_40` → `f_35`) cancels the retry; so does a newer start (generation
  `rr_startgen`).
- Verify on the first run (hand test): watch `sensor.miss_slave_current_room`
  / the live map during stage 1. Laundry first, then garage entry, half bath,
  kitchen, living room, hallway. If the order is wrong but the call was
  accepted, the firmware ignores the flag: split the sweep into more jobs.

**Room buttons** (`t_1` … `t_25` → `f_btn`): each sets vacuum mode first
(`s_btnmode`), then fan and route (`s_btnfan`, `s_btnrt`: max + deep_plus for
the master bedroom, closet and Rachel's office, balanced + standard for the
rest), a 5 s settle, then `app_segment_clean` with that room's segment
(`f_btn` `SEG` map, `msg.rr_segments`). The map view's own room and zone cleans
do **not** set vacuum mode: they run in whatever mode the robot is in.

The run ends with the bin empty, then the end-of-run vacuum-mode set (`s_67`)
and the done event side by side, so a failed mode call can't leave the run
marked active.

## Roborock ↔ Vikunja bridge (Node-RED)

The old duplicate schedulers (Node-RED maintenance timers + `rr_maint_*`
booleans in HomeKit + a dashboard card) were removed 2026-09-21. Now:

- Vikunja project 6 ("Robot Vacuum") holds the recurring chores
  (repeat-from-completion).
- Node-RED polls the project every 5 min; when a chore is completed in
  Vikunja it presses the matching consumable-reset buttons (`f_vk2` `MAP`):

  | Task | Chore | Presses |
  |--:|---|---|
  | 42 | Mr Slave: brush | `button.mr_slave_reset_side_brush_consumable`, `…main_brush…` |
  | 43 | Mr Slave: bag | `button.mr_slave_dock_reset_strainer_consumable` |
  | 44 | Mr Slave: sensors | `button.mr_slave_reset_sensor_consumable` |
  | 47 | Mr Slave: filter | `button.mr_slave_reset_air_filter_consumable` |
  | 92 | Miss Slave: Clean sensors | `button.miss_slave_reset_sensor_consumable` |
  | 94 | Miss Slave: Replace filter | `button.miss_slave_reset_air_filter_consumable` |
  | 95 | Miss Slave: Clean dock strainer | `button.miss_slave_dock_reset_strainer_consumable` |
  | 96 | Miss Slave: Replace side brush | `button.miss_slave_reset_side_brush_consumable` |
  | 97 | Miss Slave: Replace main brush | `button.miss_slave_reset_main_brush_consumable` |

  Task 45 (Mr Slave tray) and 93 (Miss Slave: Change the bag) have no counter
  and press nothing. 46 and 48 were deleted in Vikunja. Miss Slave's reset
  buttons ship **disabled by the integration**: enable them once (Settings →
  Entities) or the presses fail.
- Node-RED stamps `input_datetime.rr_last_clean_<room>` when a stage finishes
  (it is the sole dispatcher) and `rr_next_run` from the schedule.

### Restarts and failures (2026-11-02)

The daily-run flow is hardened against Home Assistant / Node-RED restarts:

- **HA restart / reconnect.** The `unavailable → X` flap no longer fires the
  state-change triggers (`t_idle`, `t_dock`, `t_croom` ignore
  unavailable/unknown previous states), so a reconnect can't cancel a run.
  The dock-waits (`wait dock (A)/(B)/(rest)/(closet + baths)/(office)`) only
  see a state *change*, so a dock that happens during a reconnect would
  otherwise hang them to timeout; a `home_assistant_client`
  **ready/states-loaded** handler (`ev_hareconn` → `f_hareconn`) checks, if a
  run is active and the robot is already docked/charging, which wait is
  pending and advances it the same way the wait's success output would (out 4
  = the closet + baths stage). Each dock-wait is armed with a generation
  token (`arm_*` nodes); a guard on both of its outputs drops a stale firing,
  so the wait that was bypassed on reconnect can't later double-advance the
  run or trip its timeout into a spurious cancel.
- **Node-RED restart.** `settings.js` has a `contextStorage` **file** store
  (localfilesystem under `/data/context`); the run tracker `rr_run` is written
  there, so it survives a restart (the rest of the run flags stay in memory
  by design — a restart ends the run anyway). A startup check (`i_boot` →
  `f_boot`, ~30 s after start) finds an interrupted run: if the robot is no
  longer cleaning it marks the run interrupted with **no room stamps** and
  pushes a *"Run interrupted by a restart — tap Daily clean to resume"*
  alert.
- **Hand stop (2026-11-18).** While a daily run is live, `f_ev_idle` (every
  `vacuum.miss_slave` change, with the change's `context.user_id`) treats
  these as stopped by hand: a change to paused / idle / returning by a person
  (HA card, HomeKit, dashboard: a user id that is not Node-RED's own; Node-RED's
  id is learned at startup by `a_uid`, websocket `auth/current_user`); paused →
  returning / docked with no user and no Node-RED dock command behind it (the
  robot's own button); and → idle from anything but returning / error. The
  dashboard cancel button (`input_button.rr_return_dock`) is a hand stop too.
  A second path (`ev_vaccall` → `f_hcall`) watches HA `call_service` events:
  `vacuum.stop` / `pause` / `return_to_base` / `turn_off` or `send_command`
  `app_stop` / `app_pause` / `app_charge` for `vacuum.miss_slave` whose user is
  not Node-RED's is a hand stop too (a call on Mr Slave never cancels her run).
  Every Node-RED stop/return (`f_hstop`, `f_hs_home`, group 8 `f_own_dock`,
  group 9 `f_dw`) stamps `rr_own_cmd_at` first, the fallback while Node-RED's
  user id is not known yet. Never: the robot's error recovery (error → paused
  → cleaning), a natural job end or recharge (cleaning → returning, no user),
  Node-RED's own return_to_base. `f_hstop` then cancels the rest of the run
  (drops every pending stage wait), sends `vacuum.stop` while a job is open,
  30 s later `return_to_base` unless it is already home or heading home,
  restores the vacuum mode once home, and sends **one** quiet note
  (`rr_hand_stop`, not urgent): *"Stopped by hand — the rest of today's run is
  cancelled, and so is the 19:30 retry of Rachel's office. Tap Daily clean to
  restart."* Since 2026-12-18 every hand stop (and the cancel button, even
  with no run) also cancels that day's office catch-up.
- **Main sweep sanity.** `f_rc` does not stamp the 6 sweep rooms if the sweep
  came home in under 10 min with progress 0; the run moves on and an
  `rr_sweep_short` notice goes out. A mid-sweep recharge that fails to resume
  (progress reset to 0, or ≥ 85 % and not cleaning for ~10 min, or the
  330-min cap) is
  detected by the recharge watcher (`d_rcpoll` → `f_rcpoll`) and the run moves
  on **without** stamping the unfinished rooms, with an `rr_no_resume` alert.
  A closet + baths job back in under 2 min is not stamped (`rr_short_zone`
  notice, the run moves on). The office goes by cleaned area (under 5 m² = not
  stamped, `rr_office_catchup` notice; see the office catch-up above).
- **Stage dock watcher (2026-11-07).** `f_dw` (group 9, fed by every
  `sensor.miss_slave_status` change `t_dw` and a 30 s tick `i_dw`) watches the
  zone A, zone B, main sweep, closet + baths and office dock waits:

  | Step | When | What happens |
  |---|---|---|
  | Detect | after `returning_home` the robot is `idle`/`paused` off the dock for **3 min**, or it has been `returning_home` for **6 min** | it takes the stage over from its wait (bumps `rr_waitgen`, clears `rr_pending`; the wait's own success/timeout is then dropped as stale) |
  | Retry | at once | **one** `vacuum.return_to_base`; phase `Docking retry — <stage>` |
  | Alert | not charging **5 min** after the retry | one urgent `rr_dock_failed` alert *"Roborock could not dock after <stage> — needs a hand (battery X %)"*; phase `Could not dock — <stage>` |
  | Hold | up to **30 min** after the alert | the run waits. Charging (owner put it on the dock) → the run carries on to the next stage, plus a non-urgent "back on the dock" note under the same tag |
  | Cancel | hold ran out | `f_stall`: urgent `rr_run_failed`, rest of run cancelled, phase stays `Could not dock — <stage>` |

  If a stage cap (`f_to_*`) runs out while the robot is heading home or idle
  after a return, it hands over to the watcher instead of stalling. The
  recharge pause is home (status `charging`), so it never trips the watcher.
  The battery waits are not watched. While a daily-run stage is watched, the
  any-time dock retry loop (group 8, `f_dockevt`, up to 3 retries) stands
  aside. Timings are the `C` constants at the top of `f_dw`.
- **Removed 2026-12-06:** the Wednesday mop day (`rrMopDue`, `f_58` mop gate,
  the 7 Node-RED mop steps, `f_mopfail`, the mid-pass water watch, **Mop all
  floors**), the Vikunja "Fill water" auto-complete (`t_86`, `f_vk3`/`f_vk4`)
  and `rr_next_mop` / `rr_last_mop_run`.

Function-node logic has unit tests: `node stacks/home-assistant/node-red/tests/flow-logic.test.js`.

After a flow change is merged, push it to the live board and check it took
(`import` backs up the live flow and restarts node-red):

**On the laptop as jmack, in the kdk-lab-dkr checkout on `main`** (the script
SSHes to kdk-dkr-02 as kdkadmin, `ssh kdkadmin@10.1.30.21`)

```sh
git pull --ff-only
node stacks/home-assistant/node-red/tests/flow-logic.test.js
scripts/nodered-flow-sync.sh diff      # shows the change about to go live
scripts/nodered-flow-sync.sh import
scripts/nodered-flow-sync.sh diff      # "repo matches live"
```

Then watch the next scheduled run's `input_text.rr_run_phase` (dashboard
Current status, or the HA logbook for that entity): main floor sweep (6
rooms), dock — emptying then the master bedroom (battery 75%), master bedroom
zone A, zone B, dock — emptying before the closet and baths, closet and baths —
master closet (carpet), dock — emptying before the master bath and full bath,
closet and baths — master bath and full bath, dock — emptying before Rachel's
office, Rachel's office (last),
then all rooms done and complete. A hand stop shows "Stopped by hand — rest
of run cancelled", one quiet `rr_hand_stop` note, and the robot ends its job
and docks.

On a day the office was not cleaned, check the 19:30 catch-up. The phase reads
"Rachel's office (catch-up)", then "Rachel's office done (catch-up)" and
complete, and `input_datetime.rr_last_clean_rachels_office` moves to the
evening. If she was not ready, the `f_cu` node status shows what it is
waiting for; after 21:00 one quiet notice says why it skipped. On a morning
the office was not cleaned, the run shows "Rachel's office (last)", then
"Complete" (no "All rooms done": no office stamp), and one quiet "Rachel's
office not cleaned … retried at 19:30" notice.

## 3D printer (P1S) heater watchdog and maintenance (2026-11-29)

`config/packages/printer.yaml`, page **Printer** (`/home-controls/printer`, the
Printer tab of Home; the phone has a read-only `#printer` pop-up). Plan and hardware: vault `1. Projects/maker-tools/p1s-home-assistant.md`.
Tests: [Test the printer heater watchdog](../runbooks/test-printer-heater-watchdog.md).

The Bambu P1S runs with a **BIQU Panda Breath** chamber heater and an **EIBOS
Series X** AMS dryer, each on a Zigbee power-metering plug (zigbee2mqtt,
`power_on_behavior: off`). Home Assistant switches the **plug** off: the kill
path does not depend on the heater it protects. A Panda that stops reporting
still gets switched off.

**State on 2026-11-30:** ha-bambulab is installed (HA Marketplace) and the P1S is
added; the four printer adapters (print status, online, HMS errors, total usage)
point at its real entities. The plugs, the smoke alarm and the Panda (PR 2) are
still placeholders, so the watchdog stays off.

**ha-bambulab connection.** The printer was added with the **Bambu cloud login**
plus **"connect directly to printer MQTT"** (`local_mqtt: true`), not LAN-only
mode: telemetry and commands use the printer's local MQTT, the cloud login only
supplies the account details. Entity prefix `p1s_` (the serial-number prefix was
renamed away, see *P1S entity id rename* below).

- Stay on **stable** ha-bambulab releases. The v3 betas move the model and timelapse
  caches to `/media`; do not install a beta without a PR that plans for it.
- The access code is **not** in 1Password (owner decision 2026-11-30). ha-bambulab
  keeps it in its config entry (host `.storage`). If the printer shows a new code,
  ha-bambulab → **Reconfigure** with the code from the printer screen.
- **Total Usage** reads 0 (2026-11-30) until it is seeded once in ha-bambulab with
  the usage hours shown on the printer screen. Until then it is no cross-check.
  When ha-bambulab has no value for it, `total_usage` shows **unavailable** (not 0);
  `sensor.p1s_unwired_count` then reads 9 instead of 8. That is not a wiring fault.
- The ha-bambulab **External AMS heater** option is **not used**. The AMS has an
  aftermarket EIBOS heater lid, so the AMS humidity and temperature readings are not
  usable and the package does not read them.

### Adapters: the one edit after pairing

Every outside entity is read in exactly one place: a template entity whose
`variables: src:` line carries `# SET AFTER PAIRING:`. The rules, counters and the
page only use the `p1s_*` adapters. Wiring = replace each placeholder
(`sensor.set_after_pairing_…`) with the real id, then deploy.

| Adapter | Source | Arrives |
|---|---|---|
| `sensor.p1s_print_state` | `sensor.p1s_print_status`: print status (`idle`, `prepare`, `running`, `pause`, `finish`, `failed`, `offline` …) | wired 2026-11-30 |
| `binary_sensor.p1s_online` | `binary_sensor.p1s_bambu_online` | wired 2026-11-30 |
| `binary_sensor.p1s_hms_serious` | `binary_sensor.p1s_hms_errors`. If the source has `…severity` attributes, only fatal/serious count; without them every active HMS error counts | wired 2026-11-30 |
| `sensor.p1s_total_usage_hours` | `sensor.p1s_total_usage`: Total Usage hours (an estimate, cross-check only; seed it from the printer screen) | wired 2026-11-30 |
| `switch.p1s_panda_plug`, `sensor.p1s_panda_plug_power` | Panda plug switch + power | Zigbee plug |
| `switch.p1s_eibos_plug`, `sensor.p1s_eibos_plug_power` | EIBOS plug switch + power | Zigbee plug |
| `sensor.p1s_panda_chamber_temp`, `binary_sensor.p1s_panda_sensor_fault` (PTC + chamber status, two `src` lines), `binary_sensor.p1s_panda_drying` | Panda native MQTT | **PR 2** |
| `binary_sensor.p1s_smoke` | smoke / CO alarm near the printer | before the heater runs |

Derived from the adapters:

- `binary_sensor.p1s_printing`: status `running`.
- `binary_sensor.p1s_print_active`: a job is under way: `init`, `prepare`, `running`,
  or `pause` for less than `p1s_pause_max_minutes` (30). `slicing` does not count.
- `binary_sensor.p1s_panda_drawing` / `p1s_eibos_drawing`: power above
  `p1s_heater_on_watts` (30 W), **or the plug is on while its power reading is
  missing**.

Adapter notes:

- **Missing vs lost.** An adapter is `unknown` while its source does not exist or has
  no value, and `unavailable` when the source is unavailable. It never turns a
  missing reading into 0 or into "printing".
- **Self-reference.** An adapter whose `src` is its own entity id goes `unavailable`
  (lost data, so R4 trips) instead of reading itself. It can happen if ha-bambulab
  names an entity e.g. `binary_sensor.p1s_online`. HA then calls the later one
  `…_2`; point `src` at the ha-bambulab entity, not the adapter.
- `sensor.p1s_unwired_count` counts adapters without data; its `missing` attribute
  lists them. It reads 12 before pairing and **8** (9 if Total Usage is still unavailable)
  with only the printer wired (the
  four plug adapters, the smoke alarm and the three Panda telemetry adapters). With
  the plugs and the smoke alarm wired it reads 3 (the Panda telemetry) until PR 2,
  and 0 after it.
- The two plugs need zigbee2mqtt **availability** on (per device or globally).
  Without it a plug that stops answering keeps its last power reading, and R4/R6
  never see it go `unavailable`.
- Nothing in HA switches the EIBOS on: it runs on its own dryer settings, and the
  `switch.p1s_eibos_plug` wrapper is for the watchdog (the Printer tab only shows its
  state; since the 2026-12 rework no dashboard card switches it).
- `switch.p1s_panda_plug` refuses `turn_on`:
  - while the Panda trip is latched;
  - while the Panda has **no chamber temperature** (before PR 2, or when its MQTT is
    down), unless `input_boolean.p1s_panda_without_telemetry` is on.

  That override is for attended use only. It has `initial: false`, so every HA
  restart turns it off again. `switch.p1s_eibos_plug` refuses `turn_on` while the
  EIBOS trip is latched.
- **Entity id clash:** since the rename, ha-bambulab ids share the `p1s_` prefix with
  the adapters. The one collision, ha-bambulab Online onto the adapter
  `binary_sensor.p1s_online`, is `binary_sensor.p1s_bambu_online`. `ha_registry.py plan`
  refuses any target that already exists. Similar names, different entities:
  `sensor.p1s_print_status` (source) vs `sensor.p1s_print_state` (adapter),
  `binary_sensor.p1s_hms_errors` vs `binary_sensor.p1s_hms_serious`,
  `sensor.p1s_total_usage` vs `sensor.p1s_total_usage_hours`.

### Watchdog (R1–R7)

**Level-based, not edge-based.** Each condition is a template binary sensor
(`binary_sensor.p1s_rule_*`), and its duration is a `delay_on`. The automation
`p1s_watchdog_evaluate` trips every rule sensor that is on, at each of these times:

- when the sensor turns on;
- at **HA start**;
- when the watchdog is **switched on**;
- **every minute** while a plug the rule protects still reads on (the off command
  was lost, or someone turned it back on). These retries page the phone on the first
  retry and then at most every 15 min (`input_datetime.p1s_retry_paged`); the
  persistent notification and the logbook record every retry.

A hazard that already exists at start or at enable therefore trips. After a restart
in the middle of a delay, the delay starts again from the restart. The rule sensors'
attributes carry the rule id, the reason with the readings, the plugs, the latches,
whether the master switch gates the rule, and the alert level.

**Master switch** `input_boolean.p1s_watchdog_enabled` gates R2–R6. It is off when
first created and then restored across restarts (no `initial`).

- **R1 and R7 act even with it off.**
- **Critical** page (`p1s_watchdog_off_alert`) when the watchdog is off and a heater
  is on. It is checked when the switch goes off, at HA start, and when a heater plug
  comes on or starts drawing.
  - Heater starts page at most every 10 min (`input_datetime.p1s_off_alert_paged`).
  - It stays quiet before pairing, while `sensor.p1s_unwired_count`'s `missing_core`
    (everything except the Panda telemetry) is not empty.
- The page has no toggle for it: **Enable / Disable watchdog** buttons, each with a
  confirmation. The plugs and the trip latches have no toggle on the page either
  (state only since the 2026-12 rework): turn a plug on at the plug itself, or, as an
  HA admin, from its entity page (Settings → Entities is admin-only), where the wrapper
  still refuses while a trip is latched. Non-admins use the button on the plug.

Every trip runs `script.p1s_trip`. It takes the readings first, switches the plug(s)
off, sets the latches, then in parallel (each step `continue_on_error`):

- sends the phone alert (`script.p1s_notify` → `notify.mobile_app_iphone`, tag `p1s_trip_r<N>`);
- creates a persistent notification as a fallback;
- writes the logbook entry (`P1S watchdog`) and `input_text.p1s_last_trip`, plus
  `input_text.p1s_latched_trip` for a latching trip, so later trips do not
  overwrite the cause.

R1 and R7 are critical alerts; the others are time-sensitive.

"Printer lost" means the print state is `unknown`, `unavailable` or `offline`, or
"online" is not `on`. "Panda lost" means the chamber temp is `unavailable`, or
`unknown` without the override.

| Rule | Rule sensor(s) | Fires when | Does | Gated |
|---|---|---|---|---|
| R1 | `rule_r1_overtemp`, `rule_r1_fault` | chamber ≥ `p1s_panda_max_temp` (65 °C) for 1 min, or a Panda PTC/chamber sensor status ≠ 0 | Panda off, **Panda latched** | no |
| R2 | `rule_r2_idle_heat` | Panda drawing, no job active (unknown counts as none), not drying, for `p1s_idle_minutes` (20) | Panda off | yes |
| R3 | `rule_r3_failed` | print `failed` or a serious HMS error, Panda on or drawing, not drying, for `p1s_failed_grace_minutes` (5) | Panda off | yes |
| R4 | `rule_r4_data_lost`, `rule_r4_plug_lost` | Panda drawing while the printer or the Panda is lost, for `p1s_data_lost_minutes` (5); or the Panda power reading is `unavailable` 5 min | Panda off (attempt + page: the plug may not hear it) | yes |
| R5 | `rule_r5_on_too_long` | Panda plug on `p1s_overrun_minutes` (60) after the print ended (or after it came on with no print), no job active, not drying; or on for `p1s_panda_max_hours` (14 h) | Panda off | yes |
| R6 | `rule_r6_data_lost`, `rule_r6_plug_lost`, `rule_r6_cap` | EIBOS drawing while the printer is lost, 5 min; EIBOS power `unavailable` 5 min; EIBOS on for `p1s_eibos_max_hours` (12 h) in one on-cycle | EIBOS off; the cap also **latches the EIBOS** (so the plug button or z2m cannot start a new cycle) | yes |
| R7 | `rule_r7_smoke` | smoke alarm on | Panda + EIBOS off, **both latched** | no |

**Alerts (page, no shutoff):**

- `binary_sensor.p1s_alert_blind_heating` (critical): the watchdog is on, a heater
  draws power, and an adapter has no data for 1 min. This includes the smoke alarm
  not reporting. The three Panda telemetry adapters count only while the Panda itself
  draws power and the override is off, so an EIBOS cycle before PR 2 does not page.
- Watchdog switched off while a heater is on (critical, above).
- Any latch clearing (the reset button, or by hand in Developer Tools) is logged and
  sent to the phone, with who did it.

**Latches.** `input_boolean.p1s_panda_tripped` (R1, R7) and `p1s_eibos_tripped`
(R6 cap, R7) are restored across restarts. While one is on, its plug is switched off
again whenever it comes on, by any route (z2m UI, plug button) and at
HA start. This is not gated by the master switch. The phone gets **one** page per
latch (`input_boolean.p1s_<plug>_reoff_paged`), and none in the first 30 s after
the trip, because the trip has already paged and its own plug-off may still be on
its way. The logbook records every round. **Reset trips** on the page
(`input_button.p1s_reset_trip`, with a confirmation) clears both; the plugs stay off
until someone turns them on.

Further notes:

- **Clocks.** `input_datetime.p1s_<plug>_on_since` / `_off_since` and
  `p1s_print_ended`.
  - `off_since` is stamped when a plug goes on → off.
  - `on_since` is stamped only when the plug is on and `on_since` is not newer than
    `off_since`, i.e. a new on-cycle. So an HA restart or toggling the master switch
    never restarts a cap.
  - R5 and the R6 cap treat a clock that is not newer than `off_since` as **now**. The
    rule sensor re-renders on the plug's on-edge before `p1s_plug_clock` stamps the
    new cycle, and must not see the previous cycle's clock.
  - R5 and R6-cap re-render every minute from the clocks.
- **R5 timing.** "Print time left + 60 min" is measured as 60 min after the print
  ends. While a job is active the heater may run, up to the 14 h cap.
- **R6 is the independent layer.** The EIBOS is controlled only by its own dryer
  settings (temperature, timer) and its plug; ha-bambulab does not drive it. R6
  (printer lost, plug lost, 12 h cap, latch) is the backstop. Do not add humidity
  logic here: the heater lid makes the AMS readings unusable.
- **Before PR 2** there is no chamber temperature, so R1 cannot see an over-temp.
  - The Panda wrapper refuses to turn on without the attended override.
  - With the override on, the Panda must not run unattended.
  - R2/R5 treat "drying" as off, so a drying cycle is cut after 20 min of heating
    with no print.
- **No printer plug.** R7 switches the two heater plugs only. If a printer plug is
  added, add it to R7.

### Settings

The watchdog thresholds and maintenance intervals are `input_number`s with
`initial`, so **the repo owns them**:

- A change in the UI lasts until the next HA restart. The runbook tests use this.
- A real change is a PR.

Also `p1s_pause_max_minutes` (30): how long a paused print still counts as a job.

### Run time and maintenance

**Counters.** Each counter is an `integration` sensor (left Riemann sum,
`max_sub_interval` 1 min, restored across restarts) over a 0/1 template, and it is
unitless:

- `sensor.p1s_print_hours`: status `running`;
- `sensor.p1s_panda_heater_hours`: Panda > 30 W;
- `sensor.p1s_eibos_dryer_hours`: EIBOS > 30 W.

While a source is `unknown` the flag is `unknown` and nothing is added. ha-bambulab's
Total Usage Hours is a cross-check only.

**Per task**, for the task ids `carbon_filter`, `panda_filter`, `rods`, `belts`,
`steinwipe`, `fans`, `z_screws`, `nozzle`, `ams_ptfe`, `eibos`, `firmware` and
`ams_desiccant`:

- `input_datetime.p1s_<task>_last_done`;
- for hour-based tasks, `input_number.p1s_<task>_hours_at_service`;
- `sensor.p1s_<task>_hours_since` (with a `counter` attribute) and `sensor.p1s_<task>_days_since`;
- `binary_sensor.p1s_<task>_due`, which is on at whichever limit comes first. Its `summary` attribute reads like "123.4 / 600 h · 12.0 / 60 d".

A new `input_datetime` starts at midnight of the day it is created, and the counters
start at 0, so every task counts from the first deploy until it is marked done.

`sensor.p1s_maintenance_due` counts the due tasks; its `tasks` attribute lists
them.

`ams_desiccant` is time-based like the others (`p1s_ams_desiccant_every_d`, 60 days
since 2026-11-30; it used to be an AMS humidity alert, dropped because of the EIBOS
heater lid).

**Counter restart.** If a counter falls below a task's `hours_at_service` (the
integration sensor was recreated or reset to 0), that task's `hours_since` attribute
`counter_reset` turns true. Automation `p1s_counter_reset` then re-bases
`hours_at_service` to the counter, logs it, and sends a passive note, so check that
task by hand.

Start intervals (plan):

| Task | Hours | Days |
|---|---|---|
| Bento carbon | 600 print h | 60 |
| Panda filter | 300 heater h | 90 |
| Carbon rods | 200 print h | 30 |
| Belts | 200 print h | 30 |
| SteinWipe pad | 100 print h | 30 |
| Fans | 500 print h | 90 |
| Z lead screws | — | 90 |
| Nozzle / hotend | 500 print h (250 after CF: a PR) | — |
| AMS PTFE + feeders | — | 180 |
| EIBOS check | 500 dryer h | 180 |
| Firmware + notes | — | 30 |
| AMS desiccant | — | 60 |

**Mark done:** tap the task on the page (`input_button.p1s_<task>_done`), or call
`script.p1s_maintenance_done` with `{task: <id>}`. Both set last-done to now and
hours-at-service to the counter now. If the counter has no value, the date is still
set, and a note says the hours were not reset.

**Not built yet (hooks only):**

- **PR 2:** a Mosquitto LAN listener + ACL + UniFi rule for the Panda's native
  MQTT. Then set the Panda `src` lines; R1 and the Panda half of R4 go live. Check
  that the Panda's entities go `unavailable` when its Wi-Fi drops (R4 depends on it).
- **PR 3:** a Vikunja **"3D Printer"** project with one chore per task, and a
  Node-RED bridge. The bridge moves a chore's due date to now when
  `binary_sensor.p1s_<task>_due` turns on, and calls `script.p1s_maintenance_done`
  when the chore is completed. Vikunja stays the single source of truth, so this
  package sends no maintenance notes.

## Areas, floors and naming (2026-12)

The standard: entity_id `<domain>.<room>_<thing>[_<qualifier>]` (snake_case room), device
name "<Room> <Thing>", no hex ids, no `_2` suffixes, no brand names ("TV", "Speaker",
"Shade", "Thermostat", "Printer").

- **Floors**: `main` (Main, level 0) and `basement` (Basement, level -1).
- **Areas**: Main = Master Bedroom, Living Room, Kitchen, Master Closet, Master Bathroom,
  Rachel's Office (`rachels_office`), Spare Bedroom 1, Full Bath, Half Bath, Laundry Room,
  Entry (incl. drop zone), Hallway, Garage. Basement = Theater, Guest Room, Jacob's Office
  (`jacobs_office`), Basement Bathroom, Mechanical Room (the old Datacenter and Computer
  Room areas). HA builds an area id from the name ("Rachel's Office" gives
  `rachel_s_office`), so an apostrophe area is created without the apostrophe and renamed
  afterwards; the id stays.
- **Labels**: `water`, `air`, `energy`, `battery` feed the label-driven Systems views.
- **Zigbee devices**: the z2m friendly_name *is* the device name (HA picks it up from
  discovery). Rename in z2m with `homeassistant_rename: false`, then rename the entity_id
  in HA's entity registry; z2m unique ids are IEEE based, so HA ids never follow a z2m
  rename on their own, and the registry rename keeps history.
- **Tool**: `stacks/home-assistant/tools/ha_registry.py` + `registry_plan.json`
  (`snapshot`, `plan` dry-run, `apply`, `rollback <snapshot>`, `verify`, `z2m`, `refs`;
  `helpers` for YAML helpers renamed in git, used by `vacuum_plan.json`).
  It needs an admin long-lived token (temporary 1Password item, revoked after the run).
  The HomeKit bridge filters by entity_id: `apply` rewrites its include list through
  the options flow so renamed entities stay bridged (accessory ids are unique-id based,
  so Home-app rooms survive).
- Out of scope of the 2026-12 pass: P1S/Bambu ids, homelab REST/NUT sensors, the two
  Aqara door contacts. The vacuums followed on 2026-12-11 and the P1S ids on 2026-12-23
  (below).

### Vacuum id rename (2026-12-11)

Owner decisions of 2026-12-11; plan in `stacks/home-assistant/tools/vacuum_plan.json`
(`ha_registry.py --plan vacuum_plan.json …`).

- **Mr Slave**: his 38 roborock entities lose HA's `_2` suffix (`vacuum.mr_slave`,
  `sensor.mr_slave_battery`, `button.mr_slave_reset_*_consumable`, …), as registry
  renames (`apply`), so the recorder history follows. Long-term statistics follow too,
  except onto an id that already has statistics: the recorder then keeps them on the old
  id ("Cannot rename statistic_id … already in use"), so `plan` refuses such a target.
  `sensor.mr_slave_total_cleaning_count` (his only entity with statistics) had stale
  statistics from the older pairing under the new id; they are cleared before `apply`
  (hand step in PR #658). The devices are "Mr Slave" and
  "Mr Slave Dock" (`name_by_user`). Ids without the suffix (`select.mr_slave_cleaning_mode`,
  `button.mr_slave_dock_*`, …) were already right. HA's `deleted_entities` still holds
  the unsuffixed ids for an older pairing of the robot (same config entry); HA treats
  those ids as free, so they do not block the rename, and that old pairing would only
  get its ids back if they were free again.
- **Room keys** = area ids: `garage`, `master_closet`, `full_bath` in
  `input_button.rr_clean_<key>`, `input_datetime.rr_last_clean_<key>`,
  `sensor.rr_room_<key>_cleaned`, the Node-RED segment / stage maps and the dashboards.
  The `rr_` prefix stays.
- These helpers are YAML, so their ids changed on deploy: HA created new, empty entities
  and orphaned the old ones. `ha_registry.py helpers save` (before the deploy) /
  `helpers restore` / `helpers cleanup` carry the three last-clean stamps over and remove
  the orphaned registry entries. A new `input_datetime` starts at **today 00:00** (HA's
  default, not empty), so until the restore those three rooms read "cleaned today";
  `restore` overwrites that midnight default and keeps only a real stamp written after the
  save. History of those 9 ids starts again at the rename (the old rows stay under the old
  ids until the recorder purges them); none has long-term statistics.

### P1S entity id rename (2026-12-23)

Owner-approved, deferred from PR #665; plan in `stacks/home-assistant/tools/printer_plan.json`
(`ha_registry.py --plan printer_plan.json …`), tests in `tools/tests/test_printer_rename.py`.

- The 71 ha-bambulab entities (4 devices: printer, AMS 1, AMS HT, external spool) drop the
  serial from their ids: `*.p1s_<serial>_*` -> `*.p1s_*`, as registry renames, so
  history and long-term statistics follow (24 have statistics, no target had any).
- ha-bambulab **Online** is `binary_sensor.p1s_bambu_online`: `binary_sensor.p1s_online` is
  the package adapter and keeps its id.
- The device names stay `P1S_01P09C470401525…`. ha-bambulab builds the id of a **new**
  entity (after an update) from that name, so it arrives with the serial;
  `test_printer_rename.py` fails until it is renamed too.
- The watchdog reads ha-bambulab in four adapter `src:` lines only. Their templates did
  not change, so the watchdog behaves as before.

**The window.** Between the registry rename and the reload of `packages/printer.yaml`
the four printer adapters read an id that does not exist. That happens in both orders:
rename first, then the old YAML reads the old ids; deploy and reload first, then the new
YAML reads the new ids. The adapters go `unknown`, never `unavailable`, `off` or 0.
While they are `unknown` (R2–R6 only with the watchdog on):

- R5 (*on too long*) has no `delay_on` and counts `print_active` unknown as "no print".
  If the Panda plug has been on for 60 min or more since it came on or since the last
  print ended (`p1s_overrun_minutes`), R5 switches it off **at once**. This is the
  fastest shutoff in the window.
- R4 and R6 (*data lost*) see "printer lost". If a heater draws power, they switch it
  off after `p1s_data_lost_minutes` (5). No latch.
- R2 counts `print_active` unknown as "no print". It trips after 20 min if the Panda draws.
- The blind-heating alert pages after 1 min if a heater draws.
- R3 cannot fire: print state and HMS read unknown, not `failed` or `on`. R4 covers the
  same case after 5 min.
- R1 and R7, the latch automations and the plug clocks do not read the printer.
- The print-hours counter adds nothing. The print-end clock needs `on` -> `off`, so it
  does not stamp.

Every effect fails safe: a heater goes off or the phone gets a page. None keeps a
heater on. With both heaters off and the printer idle, nothing trips and nothing pages.

**Live order.** Merge first, rename second, restart last. The Komodo deploy only copies
the package files. HA keeps running the old package until the restart, so the window is
just the rename plus the restart (about 2 min). Renaming before the merge would hold
the window open through CI and the deploy, and a failed deploy would leave it open.

Every `ha_registry.py` command below uses a **fresh** `--out ~/ha-p1s-rename`: plan,
apply, verify and rollback. Do not use an older run directory: `~/ha-cleanup` still
holds the 2026-12-06 journal, so `apply` there refuses. Its `--resume` hint would tie
this run to that old snapshot, and a later `rollback` would then revert every registry
change made since 2026-12-06. Never pass `--resume` with a snapshot from an older run.
Run the commands from the repo root on the laptop, with
`HA_TOKEN=$(op read 'op://kdk-cluster/home-assistant-admin-temp/credential')`.

1. Preconditions:
   - Printer powered on, online and idle (no job, not paused).
   - Panda and EIBOS plugs off.
   - Note `sensor.p1s_unwired_count` and the `p1s_*` latches.
   - `mkdir ~/ha-p1s-rename`. It must be new and empty.
   - `python3 stacks/home-assistant/tools/ha_registry.py --plan stacks/home-assistant/tools/printer_plan.json --out ~/ha-p1s-rename plan`
     shows `{"entity_update (rename)": 71}` and no errors.
2. Merge the PR. gitops-sync deploys `home-assistant` at the next :00/:15/:30/:45. The
   deploy only copies files: HA still runs the old package. Until step 4 the Printer tab
   and the phone pop-up show missing entities (cosmetic only).
   If this deploy recreates the HA container (another change in the same deploy), the
   window opens here: run steps 3 and 4 at once.
3. **Gate: do not rename before the new package is on disk.** `check_config` passes with
   the old file and with the new one, so it cannot catch a deploy that has not happened.
   - `ssh kdkadmin@kdk-dkr-02 'grep -c p1s_bambu_online /opt/kdk-lab/home-assistant/config/packages/printer.yaml'`
     prints `1`. It prints `0` while the old file is there (checked 2026-12-23).
   - `ssh kdkadmin@kdk-dkr-02 'sudo git -C /opt/kdk-lab/stacks/home-assistant rev-parse HEAD'`
     prints the merge commit, or a later `main` commit that contains it. This is Komodo's
     clone, the copy `pre_deploy` reads from. Komodo → Stacks → home-assistant shows the
     same deployed hash (API: `GetStack`, `info.deployed_hash`; see
     [Komodo GitOps](../komodo-gitops.md)).
4. `python3 stacks/home-assistant/tools/ha_registry.py --plan stacks/home-assistant/tools/printer_plan.json --out ~/ha-p1s-rename apply`,
   then type `apply`. The summary must again be 71 renames. It writes the snapshot and the
   journal to `~/ha-p1s-rename`. The snapshot path it prints at the end
   (`Rollback snapshot: …`) is the one for rollback.
5. `ssh kdkadmin@kdk-dkr-02 'sudo docker exec homeassistant python -m homeassistant --script check_config -c /config'`,
   then restart HA. A template reload would also re-read the `src:` lines; the restart
   also re-runs the evaluator's `start` check.
6. Verify:
   - `… --out ~/ha-p1s-rename verify` prints `verify: OK`, and `refs` prints none.
   - `sensor.p1s_print_state` reads `idle`, `binary_sensor.p1s_online` reads `on` and
     `binary_sensor.p1s_hms_serious` reads `off`.
   - `sensor.p1s_unwired_count` is back to the step-1 value, and its `missing` lists none
     of the four printer adapters.
   - Every `binary_sensor.p1s_rule_*` is `off`, and the Logbook has no *P1S watchdog* trip.
   - The Printer tab and the `#printer` pop-up render.
   - The new ids keep their history and statistics (e.g. `sensor.p1s_nozzle_temperature`).

**Rollback.**

1. `git revert` the merge and let Komodo deploy it. Check that the file on disk has
   `p1s_bambu_online` count `0`.
2. Run `… --out ~/ha-p1s-rename rollback <Rollback snapshot from step 4>`.
3. **Before you type `rollback`**, check the summary it prints. It must be exactly
   `{"entity_update (rename)": 71}`. Rollback restores **every** registry difference
   since the snapshot, not just this plan, so any other count means unrelated changes
   would be reverted. Answer no and undo the renames by hand instead.
4. Then run check_config and restart HA.

It warns about any statistics conflict. `--reverse` is only for the `helpers` steps:
this plan has no YAML helper renames, so it does not apply here.

## Verify

```sh
# HA up + a homelab sensor populated (from the laptop; token never touches the Pi)
curl -s -H "Authorization: Bearer $(KDK_OP_MODE=sa op read op://kdk-cluster/home-assistant-nodered-token/credential)" \
  https://homeassistant.kmkdp.com/api/states/sensor.kdk_hyp_01_cpu_temp

# printer package loaded: state = adapters without data (8 with only the printer wired, 0 when all wired)
curl -s -H "Authorization: Bearer $(KDK_OP_MODE=sa op read op://kdk-cluster/home-assistant-nodered-token/credential)" \
  https://homeassistant.kmkdp.com/api/states/sensor.p1s_unwired_count

# Node-RED admin API and Z2M frontend refuse anonymous callers
curl -s -o /dev/null -w '%{http_code}\n' https://nodered.kmkdp.com/flows     # 401
curl -s --http1.1 -m 3 -N -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
  -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
  https://zigbee.kmkdp.com/api | strings | grep -c Unauthorized             # 1
```

## Troubleshooting

- **A card control does nothing** — check the entity's `supported_features`;
  covers need OPEN/CLOSE/SET_POSITION. Prefer `tile` cards with features over
  `entities` rows for covers/vacuums.
- **Homelab sensors `unavailable`** — HA must reach Prometheus at
  `10.1.20.30:9090`; the value template returns `unavailable` on an empty
  query result.
- **Server temps show °F** — omit `device_class: temperature` (HA's imperial
  unit system converts it); keep unit `°C` + `state_class: measurement`.
- **Chore card says unavailable** — the command_line sensor needs
  `/config/.vikunja_token` (host-managed, 0600) and tasks.kmkdp.com reachable.
- Editing an existing YAML dashboard file is picked up on browser refresh;
  **registering a new dashboard or the themes dir needs an HA restart**;
  package edits reload with Developer Tools → "Reload all YAML" (a *new*
  package that adds integrations needs a one-time restart).
- **Approval tasks** — `config/packages/approval_tasks.yaml` is a generic
  decision loop: a Vikunja task in the Approvals project raises an actionable
  notification (polled, no inbound path, no container), and Approve/Skip (or
  task-declared choices) is recorded back on the task. Token/project/label ids
  live in the host `secrets.yaml` (`vikunja_approvals_*`). See the
  [approval-tasks runbook](../runbooks/approval-tasks.md).
- **Treadmill integration (retired 2026-11-08)** — owner decision: the treadmill
  keeps only the thud HUD on its console ([Treadmill console HUD](../runbooks/treadmill-hud.md)).
  Gone: the `treadmill-bridge` stack (DIRCON→MQTT) and its broker user, the
  `treadmill.yaml` package (`tm_*` helpers, sessions, walker webhook, totals), the
  `treadmill_wger.yaml` auto-log, the **Treadmill** dashboard (`/treadmill-workouts`)
  and the CI tests for them. Host clean-up:
  [retired treadmill page](../runbooks/treadmill-glassos-bridge.md). `secrets.yaml`
  `tm_webhook_id` is unused since then.
- **"Vacuum: couldn't dock" alert during a daily run** (`rr_dock_failed`,
  *"Roborock could not dock after <stage> — needs a hand (battery X %)"*) —
  the robot came home, one automatic re-dock failed, and the run is on hold
  for 30 min. Clear whatever is in front of or under the dock (rug edge,
  cable, sock), check the dock's power light, wipe the charging contacts,
  then set the robot on the dock (or press its home button). Once
  `sensor.miss_slave_status` reads `charging` the run carries on by itself and
  a "back on the dock" note replaces the alert. Not docked within 30 min →
  `rr_run_failed` "daily clean stopped"; the rest of the run is cancelled and
  the next scheduled run (or the Daily clean button) covers the rooms.
- **OIDC login loop / missing button** — check `auth_oidc:` in
  `configuration.yaml`, the Authelia client `homeassistant`
  (PKCE S256 + `client_secret_post`, policy `ha_access`), and that the user is
  in the LLDAP group `ha-users` (Authelia refuses everyone else). Host-side
  `auth_oidc:` should carry `features: {automatic_user_linking: false}` and
  `roles: {user: ha-users, admin: ha-admins}` (both humans are already linked,
  and without `roles` HA falls back to "anyone" for users and a group literally
  named `admins` for admins).

## Configuration

- Dashboards/themes/packages: **repo** `stacks/home-assistant/config/…` →
  pre_deploy copies to `/opt/kdk-lab/home-assistant/config/…` (url path must
  contain a hyphen; new dashboards need an HA restart).
- SSO: `config/packages/auth_oidc.yaml` is **repo-owned** (since 2026-10-28;
  before that the block lived in `configuration.yaml`). The client secret is
  `!secret oidc_client_secret` in the host `secrets.yaml`.
- Host-side: `configuration.yaml` (only the includes, `default_config`,
  `lovelace` dashboard registrations and the `packages:` include), `secrets.yaml`,
  `/config/.vikunja_token`, `custom_components/`, `.storage/`.
- Custom components (host-side `custom_components/`, installed through the HA
  **Marketplace**, Settings > Marketplace; HACS was migrated into it automatically
  in 2026.11):
  - `auth_oidc` — Authelia OIDC login (YAML, `config/packages/auth_oidc.yaml`).
  - `homeconnect_ws` — the Bosch dishwasher, local websocket (UI config entry).
  - `bambu_lab` (ha-bambulab) — the P1S, cloud login + direct local MQTT (UI config
    entry); stable releases only. See [3D printer](#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29).
  - Removed 2026-11-07: `blueair` and `scrypted` (`koush/ha_scrypted`). Neither had a
    config entry or YAML (unused), and blueair's upstream repo was removed from the
    HACS marketplace, so it would get no more updates.
  Standing rules (no `*.bak` in shipped dirs, unused components out, Zigbee and
  entity-registry pruning, backups): [HA housekeeping runbook](../runbooks/home-assistant-housekeeping.md).
- Adding an SSO user: create the HA user with the same username as LLDAP, add the
  LLDAP user to `ha-users`, set `automatic_user_linking: true` in the package,
  deploy + restart, have them log in once, set it back to `false`, deploy + restart.
- Node-RED: `/opt/kdk-lab/home-assistant/node-red/` (Roborock automation +
  Vikunja bridge; token in the "vik auth" function node). The flow itself is
  **repo-owned** (`stacks/home-assistant/node-red/flows.json`); push a change to the
  live board with `scripts/nodered-flow-sync.sh import` (secrets stay in the
  host-side `flows_cred.json`, never exported). `settings.js` is also
  **repo-owned** — pre_deploy copies it in; Node-RED reads it only at start, so
  a settings-only change needs a node-red restart. Secrets for it live in the
  host-managed `/opt/kdk-lab/home-assistant/node-red.env` (root 600); the Z2M
  frontend token in `zigbee2mqtt.env` beside it. bcrypt hashes in those files
  must be single-quoted (compose interpolates `$` otherwise).
- HomeKit: HA entities are exposed through the existing paired "HASS Bridge"
  (include list in `.storage/core.config_entries` — stop HA before editing).

## Secret Rotation

`home-assistant-nodered-token` (Node-RED → HA, issued by the HA user
`node-red`), `node-red-admin` (editor login; bcrypt hash in
`node-red.env`), `node-red-credential-secret` (**do not rotate casually**:
a new value makes the existing `flows_cred.json` unreadable, so every
credential must be re-entered), `zigbee2mqtt-frontend-token` (`zigbee2mqtt.env`,
then recreate zigbee2mqtt), `kdk-ups-01-nut-upsd` (NUT
client), `homeassistant-oidc-client` (Authelia client secret; digest in the
DMZ `/secrets/authelia-app-secrets/homeassistant_client_secret`, plaintext in
HA `secrets.yaml`), `vikunja-api-ro` (chore sensor + Node-RED bridge),
`scrypted-admin` (the Scrypted server's own login; HA has no Scrypted integration since 2026-11-07).
The P1S access code is not stored in 1Password (owner decision 2026-11-30):
ha-bambulab keeps it in its config entry; if it changes, ha-bambulab →
**Reconfigure** with the code from the printer screen.
`home-assistant-roborock-map-token` (roborock-map → HA, read-only use: the
image proxy): create a new long-lived token on the HA profile page, `op item
edit`, write `HA_TOKEN=` into `roborock-map.env`, recreate `roborock-map`,
then delete the old token in HA.
