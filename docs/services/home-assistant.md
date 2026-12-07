---
title: Home Assistant — dashboards & integrations
host: kdk-dkr-02
stack: home-assistant
tier: apps
status: live
storage: yes
secrets: [home-assistant-nodered-token, home-assistant-roborock-map-token, node-red-admin, node-red-credential-secret, zigbee2mqtt-frontend-token, kdk-ups-01-nut-upsd, scrypted-admin, homeassistant-oidc-client, vikunja-api-ro, vikunja-api-approvals]
updated: 2026-12-06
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
| Dashboards | **Home** (iOS-Home-style rooms, sections+tile; second view **3D Printer**), **Roborock**, **Homelab**, **Dashboard Demo** (admin) — YAML-mode, registered in `config/packages/lovelace.yaml` (since the dash-demo PR; before that in the host `configuration.yaml`). Storage dashboards (Bambu, Map) and resources stay in `.storage` (`resource_mode: storage`, so the Marketplace can register card JS) |
| 3D printer | P1S heater watchdog (R1–R7) on the Panda Breath + EIBOS plugs, print/heater/dryer hour counters, maintenance due sensors (`config/packages/printer.yaml`); built 2026-11-29, printer wired 2026-11-30 (plugs, smoke alarm, Panda not yet) — see [3D printer](#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29) |
| Home controls | per-room sections: shades (Zigbee covers), theater lights (+group), thermostat, ceiling fan, outlets, dishwasher, speakers/TVs; names, areas and floors follow [Areas, floors and naming](#areas-floors-and-naming-2026-12) |
| Homelab telemetry | REST sensors pulling [[observability]] Prometheus (`10.1.20.30:9090`): iDRAC fans/temps/power + per-host CPU/mem/uptime, plus the [[nut]] UPS |
| Roborock | fully local vacuum — live map (tap-to-clean), per-room buttons, routines, per-room last-cleaned stamps, next-run; automation in Node-RED |
| Maintenance chores | **Vikunja is the single source of truth** (tasks.kmkdp.com project 6); HA shows them via a command_line sensor; Node-RED bridges completions both ways |
| Other integrations | Apple TV ×several, Lutron Caséta, Zigbee2MQTT (Sonoff dongle), HomeKit bridge/controller, [[nut]] UPS |
| Node-RED | `nodered.kmkdp.com`; editor + admin API need a login (`adminAuth`, user `jmack`, bcrypt hash in host `node-red.env`); `flows_cred.json` encrypted with `credentialSecret`; admin API audit events in the container log; HA access through the dedicated, local-only HA user `node-red` (Administrator **on**: the websocket nodes refused a non-admin user on 2026-10-28, "User required to have admin privileges") |
| Zigbee2MQTT | `zigbee.kmkdp.com`; the frontend asks for the auth token once per browser (`ZIGBEE2MQTT_CONFIG_FRONTEND_AUTH_TOKEN` from host `zigbee2mqtt.env`); `advanced.log_level: info` set by env override in compose |
| Scrypted | on [[kdk-dkr-03]], v0.148.14 (`-noble-full`); UI ports 10443/11080 are reachable from VLAN 30 (the planned UniFi rule was dropped 2026-10-28: dkr-02 and dkr-03 share VLAN 30, so the gateway cannot filter that path; the 0.147 upgrade is the fix). Cameras reach HA only via HomeKit today (no video); the `koush/ha_scrypted` HACS integration was never configured and was removed 2026-11-07 |

## Dashboards

Every dashboard PR follows the [dashboard standard](../reference/ha-dashboards.md)
(tab order, room order, section anatomy, naming, reviewer checklist).

- **Home** (`/home-controls`, `dashboards/home.yaml` + `dashboards/home/`, rebuilt
  to the standard 2026-12) — tabs Main · Basement · Systems · Vacuums · Printer: one
  section per room in standard order (Mushroom cards, Bubble Card nav, Bernese theme),
  Systems = Water/Air/Energy label sections, Vacuums = the old vacuum cards unchanged
  until the vacuum session replaces them. Subviews out of the tab bar: phones bookmark
  `/home-controls/phone` (room buttons, pop-ups, bottom nav), wall tablets open
  `/home-controls/kiosk`. Apple TV / HomePod players are off it until the voice pilot.
  The family reaches it same-tab from the home.kmkdp.com Kodiak sidebar.
- **Roborock** (`/roborock-vac`) — sections *Current status*, *Rooms*, *Mop run*,
  *Alerts*, *Maintenance*, plus the **Map** tab (Marketplace
  `lovelace-xiaomi-vacuum-map-card`, manual calibration — do not re-derive;
  rooms numbered by segment id with a Key card below). See
  [Roborock dashboard](#roborock-dashboard-2026-11-04).
- **3D Printer** (`/home-controls/printer`, the Printer tab of the Home dashboard,
  `dashboards/home/printer.yaml`) — watchdog on/latched/reset, heater plugs and
  power, chamber temp, run-time counters, maintenance due tiles (tap = mark done).
  See [3D printer](#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29).
- **Homelab** (`/homelab-hw`) — iDRAC gauges for [[kdk-hyp-01]] and
  [[kdk-nas-01]], the [[nut]] UPS, and CPU/memory/uptime for all monitored hosts.
- **Bambu** (`/printer-bambu`, `config/dashboards/bambu.yaml`, since 2026-11-30)
  — P1S status/camera, current print, AMS 1 + AMS HT, watchdog tiles (plug and
  watchdog tiles open more-info, no one-tap toggles; status card in the minimal style, which has no print controls; do not switch it to `simple`) and a
  link to the 3D Printer page. The ha-bambulab cards load from the storage-mode
  resource `/bambu_lab/ha-bambulab-cards.js`; YAML dashboards use it too because
  the main `lovelace` mode is `storage`. Registered in `config/packages/lovelace.yaml`
  as `printer-bambu` (not `dashboard-bambu`: that was the old storage dashboard).
- **Dashboard Demo** (`/dash-demo`, admin only) — redesign step 1: the same
  rooms in three styles (A native, B Mushroom + Bubble Card, C button-card) plus
  Patterns / Floors / Kiosk views and a room subview, all on the **Bernese**
  theme (`config/themes/bernese.yaml`, per view; Kodiak stays the default).
  Split files under `config/dashboards/dash-demo/` (pre_deploy copies the whole
  `config/dashboards/` tree). B and C need Mushroom, Bubble Card and
  button-card from Settings → Marketplace. Throwaway once Home is rebuilt.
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

## Roborock dashboard (2026-11-04)

`config/dashboards/roborock.yaml`, helpers in `config/packages/roborock.yaml`.

| Section | Shows | Source |
|---|---|---|
| Current status | state + since, error in words with the fix, battery, room (only while cleaning), run phase + time, mode, dock error/activity, tanks, last job | `sensor.rr_vacuum_error`, `input_text.rr_run_phase/near`, dock sensors |
| Rooms | 13 tiles: tap = clean that room now (asks first); state = "2 days ago · Tue Nov 3 09:24"; banner for rooms not cleaned in 2+ days | `sensor.rr_room_<room>_cleaned` (timestamp view of the Node-RED stamps) |
| Mop run | in-progress banner, dock washing/drying, last + next mop pass, clean tank, mode/flow/route, Mop all floors | `rr_last_mop_run`, `rr_next_mop`, dock switches |
| Alerts | every active condition as a coloured banner (error, off charger, dock error, tanks, real water shortage, unfinished run, swap due, parts under 10 h), then a 24 h logbook of the error sensors and the `rr_*` automations | live states |
| Maintenance | Vikunja chores, parts left in hours, tank swap age + Tanks swapped | `sensor.rr_vikunja_chores`, consumable sensors |

Rules the page follows:

- **Polarity.** The dock tank binary sensors are problem class: ON = out, empty
  or full. `binary_sensor.mr_slave_water_shortage_2` only re-evaluates when the
  dock pumps water, so it is shown (and alerted) only while the clean tank has
  not been reseated since it rose.
- **Times** come from the stamps, never from a helper's `last_changed` (every HA
  restart resets it). A stamp means the room's stage *finished*.
- **Room names.** `sensor.mr_slave_current_room_2` and `rr_run_near` carry the
  robot's own room names (Bathroom2 = the dock spot, three rooms are just
  "Bedroom"), not the 13 segment names. Renaming the rooms in the Roborock app
  to the segment names fixes the label (hand step, not done).
- **Alerts** (`rr_stuck_alert`) are titled by error kind: stuck, jam, can't
  charge, dock wash tray, dock water, dirty sensor. `rr_dock_error_alert` pages
  dock errors other than an empty clean tank after 10 min. The off-charger
  alert stays quiet while the robot reports an error (the error alert has
  already paged). Follow-up, not built: the 1-3 s `clean_carousel_*` blips
  (six on 11-03) never page; a repeat counter would catch a failing wash tray.

### Map tab: numbered rooms, key, path colour (2026-11-04)

The Map tab (`/roborock-vac/map`) is a panel view holding a `vertical-stack`:
the `xiaomi-vacuum-map-card` on top, a markdown **Key** below.

- **Numbers.** Each of the 13 `predefined_selections` has `label.text` = its
  segment id ("1".."13"), centred on the room's tap bubble. The Kodiak theme
  carries the card's `map-card-room-*` variables (glyph hidden, ink bubble,
  20 px paper number, ember when selected); the view sets `theme: Kodiak` so
  the tab looks the same whatever theme the browser picked. Tap-to-select is
  unchanged. Theme edits need Developer Tools → YAML → *Themes* reload (or
  "Reload all YAML"); dashboard edits only a browser refresh.
- **Key.** The table `# | Dashboard name | Robot app name | Notes` under the
  map is the only place the number → name mapping is written. A correction
  is a one-row edit there. The robot-app column is "?" until the owner
  matches each number to the app's name (the app still uses the old labels,
  see *Room names* above). Renaming a **helper** (tile, `input_button`,
  Node-RED stamp) is a separate, bigger change: package + Rooms tiles + flows.
- **Renames and fixes.** 2026-11-04: segment 3 "Bedroom 1" → **West
  Bedroom** (display names only: Key, Rooms tile, Home tile, `input_button` /
  `input_datetime` friendly names; entity ids and the `bedroom_1` keys stay).
  Segment 11 (Front Door Entry) marker moved from Rachel's Office onto the
  dark-blue L-shaped room by the front door/stairs (x 18125, y 25300).
- **Calibration** (3 points, mm → px on the 1728 × 1568 image) is unchanged;
  do not re-derive.
- **Path colour.** The image is drawn by HA's Roborock integration
  (`vacuum-map-parser-roborock`) with the library's default palette; the path
  is light blue (147, 194, 238), the same as rooms 2 and 12, so it vanishes on
  them. Neither the integration nor the card has a colour option. The
  integration's options do have **Show rooms**: off makes every room fill
  transparent, so the map shows walls, the dock, the robot and the path on
  the card's dark ink surface, where the light-blue path stands out. The
  numbers and the Key replace the room colours. Hand step (UI, not in git):
  Settings → Devices & services → Roborock → ⚙ Configure → untick
  **Show rooms** → Submit; the integration reloads and the next map update
  redraws. Revert = tick it again. Optional in the same form: **Mop path**
  draws a wide translucent white band where it mopped. Status: not applied
  (owner decision). If the rooms must keep their colours *and* the path must
  show, use the map renderer below (it needs Show rooms back **on**).

### Map renderer (roborock-map sidecar, 2026-11)

`stacks/home-assistant/roborock-map/` — a small Flask service in this stack
that recolours HA's own map PNG into the Kodiak palette. No robot protocol, no
python-roborock: it fetches `image.mr_slave_main_floor_2` through
`/api/image_proxy` and pixel-remaps it (the parser palette is fixed and not
anti-aliased, so every pixel is an exact palette colour).

- **What it draws.** 13 muted Kodiak room fills (distinct per room), carpet
  stipple as a lighter tint of its room, walls ash `#8d8377`, path paper
  `#ece2d0` (ember vanished on the kitchen fill), dock ember, robot paper. Rooms
  2/12 and 8/13 share a parser colour, so rooms are told apart by a seed point
  each (the tap-bubble pixel) and a flood fill, not by colour alone.
- **Glass-door spill.** A polygon in `roborock-map/config.json` (`mask`) is
  cleared to transparent and a `seal` line in wall colour closes the kitchen
  outline. Image pixels, measured on the 1728 × 1568 render.
- **Geometry** is untouched (same size and pixels), so the card's calibration
  points stay valid. The Map tab now reads `image.mr_slave_map_kodiak`.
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
- **Needs Show rooms ON** (Settings → Devices & services → Roborock → ⚙
  Configure → tick **Show rooms**). With it off the sidecar still works but
  has no room fills to recolour.
- **Change colours / mask / seeds:** edit `roborock-map/config.json`, PR,
  deploy (Komodo rebuilds the image: `run_build = true`). Preview locally:
  `python render.py in.png out.png --bg '#1b1a18'` with a saved HA map. If
  the robot re-segments the map (new room ids or moved rooms), re-check the
  seeds against the card's `predefined_selections` pixel positions.
- **Check:** `ssh kdkadmin@10.1.30.21 'curl -s 127.0.0.1:8125/healthz'`
  (`last_error` null, `rendered_at` recent once the tab was viewed).
- **Roll back:** point the Map tab back at `image.mr_slave_main_floor_2`
  (the original entity is untouched).

### Mop runs, dock visits and recharge pauses (2026-11-04)

Learned from the robot's own "Mopping" routine on 11-04 (5 washes, one
low-battery pause). The robot's routines leave `select.mr_slave_cleaning_mode`
at `vac_and_mop` and do not touch `rr_run_phase`, so the page reads the job
from the robot through four package helpers:

| Helper | On / value when | Why |
|---|---|---|
| `binary_sensor.rr_job_active` | `cleaning_2` on, or status is a cleaning or dock-visit status (going to wash, washing, emptying, returning); 2 min `delay_off` | `cleaning_2` drops off for ~40-70 s at every wash/empty visit; tiles keyed on it flickered |
| `binary_sensor.rr_recharge_pause` | status `charging`/`charging_complete` with `cleaning_2` still on and progress > 0, for 1 min | Pauses at ≤ 20 %, resumes by itself at 80 %; shown as "Paused to recharge · X % · resumes at 80 %", never as idle or finished |
| `sensor.rr_job_washes` | +1 each time status turns `washing_the_mop`; 0 when cleaning starts after ≥ 20 min off | Wash count for the current job. Not reset on `last_clean_begin_2`: that sensor updates when a job **ends** |
| `binary_sensor.rr_mopping_now` | job active and (dock washing, or washed this job, or cleaning with mop mode + flow + pads and water box attached) | Washes are the proof; pads are always attached on this robot, so they count only with the mop settings |

- An app/HomeKit job that is vacuum-only but leaves the select at
  `vac_and_mop` shows as mopping until it ends; a wash count of 0 is the hint.
- Node-RED (`f_track`): when the robot starts cleaning outside a daily run or
  mop pass, the phase becomes "Robot job started outside the daily run", so
  an old "Stopped by hand" no longer sits on the page. `error → idle` (an error
  being cleared) is no longer logged as a manual stop.
- `rr_off_charger_alert` only runs on docking when an off-charger alert is out
  (`input_boolean.rr_off_charger_alerted`), so wash visits and the recharge
  pause no longer show as triggers in the logbook.

### Weekly water-tank swap (2026-11-19)

A spare clean + dirty tank pair goes in every week so the used pair can dry.
Before 11-19 the swap was logged only by a tap; nobody tapped, so the 18:00
reminder said "Last swap 25 days ago" after the 11-15 swap.

- **Logs itself.** `rr_tank_swap_detect` stamps `input_datetime.rr_clean_tank_back`
  / `rr_dirty_tank_back` each time a dock tank sensor goes on → off and stays off
  2 min. When both stamps are within **35 min** of each other, both are newer
  than the last swap and both tanks are in, it logs the swap. The sensors read
  ON for "out" *and* "empty/full", so a tank can read out for days before the
  swap (11-15: clean on since 11-12); only the return counts. One tank alone
  never logs. Emptying and refilling both tanks in one go looks the same.
- **Swap logged note.** Passive (no sound) to both phones, tag `rr_tank_swap`,
  with an **Undo** action (`RR_TANK_SWAP_UNDO`): it puts back the old date from
  `input_datetime.rr_tank_swap_previous`.
- **One writer.** `script.rr_tank_swap_log` is the only writer of
  `rr_last_tank_swap`. The dashboard **Tanks swapped** button and the
  reminder's **Swapped** action still work and go through it (no note, they
  clear the reminder).
- **Reminder.** 18:00 once 6.5 days have passed, then every third day while
  still overdue (day 0, 3, 6 …), not daily. It counts from `rr_last_tank_swap`,
  so any logged swap (or Undo) resets it.
- **Test without waiting a week.** Easiest is the real dock: pull both tanks,
  put them back. About 2 min after the second one the note arrives and
  `rr_last_tank_swap` is now; Undo puts the old date back. Pull and reseat one
  tank alone: no note. Without touching the dock: Developer Tools → States, set
  `binary_sensor.mr_slave_dock_dirty_water_box` to `on`, then `off`, then the
  same for the clean one (the integration's next poll may also write `off`;
  either way counts). Faking the clean tank's return also lets Node-RED
  complete the Vikunja "Fill water" chore. Reminder: the condition checks the
  date, not the hour, so set `rr_last_tank_swap` to 08:00 N days ago and
  trigger `automation.roborock_weekly_water_tank_swap_reminder` with
  `skip_condition: false`: N = 7 or 10 sends, 6, 8 or 9 does not.

## Roborock ↔ Vikunja bridge (Node-RED)

The old duplicate schedulers (Node-RED maintenance timers + `rr_maint_*`
booleans in HomeKit + a dashboard card) were removed 2026-09-21. Now:

- Vikunja project 6 ("Robot Vacuum") holds the recurring chores
  (repeat-from-completion).
- Node-RED polls the project every 5 min; when a chore is completed in
  Vikunja it presses the matching consumable-reset buttons (brush/filter/bag).
- Dock-sensor evidence auto-completes "Fill water" (water-shortage clears /
  clean tank returns).
- Node-RED stamps `input_datetime.rr_last_clean_<room>` when it dispatches
  rooms (it is the sole dispatcher) and `rr_next_run` from the schedule.

### Restarts and failures (2026-11-02)

The daily-run flow is hardened against Home Assistant / Node-RED restarts and
reports a failed mop:

- **HA restart / reconnect.** The `unavailable → X` flap no longer fires the
  state-change triggers (`t_idle`, `t_86`, `t_dock`, `t_croom` ignore
  unavailable/unknown previous states), so a reconnect can't cancel a run or
  falsely complete the "Fill water" chore. The dock-waits
  (`wait dock (A)/(B)/(rest)/(office)`) only see a state *change*, so a dock that
  happens during a reconnect would otherwise hang them to timeout; a
  `home_assistant_client` **ready/states-loaded** handler (`ev_hareconn` →
  `f_hareconn`) checks, if a run is active and the robot is already
  docked/charging, which wait is pending and advances it the same way the
  wait's success output would. Each dock-wait is armed with a generation token
  (`arm_*` nodes); a guard on both of its outputs drops a stale firing, so the
  wait that was bypassed on reconnect can't later double-advance the run or trip
  its timeout into a spurious cancel.
- **Node-RED restart.** `settings.js` now has a `contextStorage` **file** store
  (localfilesystem under `/data/context`); the run tracker `rr_run` and the
  water-refill throttle `vik_fill_last` are written there, so they survive a
  restart (the rest of the run flags stay in memory by design — a restart ends
  the run anyway). A startup check (`i_boot` → `f_boot`, ~30 s after start)
  finds an interrupted run: if the robot is no longer cleaning it marks the run
  interrupted with **no room stamps** and pushes a *"Run interrupted by a
  restart — tap Daily clean to resume"* alert. **The file store only exists
  once `settings.js` is deployed, so deploy the stack before importing a
  `flows.json` that uses it (see below).**
- **Mop day, Wednesday only (2026-11-18; catch-up removed).** One rule,
  `rrMopDue`, sits byte-identical in `f_35`, `f_pre`, `f_58` (the mop gate) and
  `f_nx` (`rr_next_mop`); the tests fail if the copies drift. One clean tank
  lasts one mop pass, so at most one a week:

  | Day | Mop? |
  |---|---|
  | Wednesday | yes, unless `input_datetime.rr_last_mop_run` is within the last 48 h |
  | any other day | never. No Thursday/Friday catch-up: a missed or failed Wednesday waits for next Wednesday (or tap **Mop all floors**) |

  Wednesday is **mop only** since 2026-11-12: the run skips stages 1–4 (so the
  carpet rooms are skipped that day) and goes straight to the mop pass (stage 5),
  vacuum and mop together in one pass, starting at 08:30 on a full battery. The start-of-run
  water/dock gate (`f_pre` → `rr_mop_skip`) still applies: if it finds a
  problem, the day falls back to the normal vacuum run (stages 1–4) and the mop
  gate sends `rr_mop_failed`. The Daily clean button enters the same way
  (`f_34` → `f_35` → `f_pre`), so on a mop-due day it also mops only; once
  `rr_last_mop_run` is within 48 h it vacuums. The 07:45 "needs clean water"
  nag fires when `rr_next_mop` is today.
- **Mop steps (2026-11-18): Node-RED owns the mop pass.** Nothing presses
  `button.mr_slave_mopping` any more: that ran a 7-step routine inside the local
  Roborock server, which sent the next room 1–5 min after every hand stop
  (11-18 18:09, 18:25, 18:47, 19:03). `f_59` starts the pass, `f_mstep` sends one
  step at a time, LVP first, then tile:

  | Step | Rooms (segments) |
  |---|---|
  | 1 | Front door entry [11] |
  | 2 | Hallway [10] |
  | 3 | Living room [12] |
  | 4 | Kitchen [13] |
  | 5 | Bathroom 1 [5] |
  | 6 | Master bathroom [4] |
  | 7 | Half bath + Garage entrance + Laundry [7, 6, 8] |

  Each step: cancel guard → `set_custom_mode [102]`, `set_water_box_custom_mode
  [201]`, `set_mop_mode [300]` (vacuum and mop together; replaces the old
  "mode: mop" select; `set_mop_template_id` is not supported by this robot) →
  `app_segment_clean` → `f_mstepchk` polls every 30 s. The phase reads
  "Mop pass 3/7 — Living room". A step is **finished** when its job closed
  (`cleaning_2` off) and the robot has been home and quiet for 90 s (status
  `charging`/`charging_complete` or docked, not `washing_the_mop` /
  `emptying_the_bin`). A mid-job mop wash (`cleaning_2` stays on), a recharge
  pause and the wash/empty after the job are neither finished nor a failure. A
  step whose commands fail (e.g. a transient "Connection lost") or whose job does
  not start within 5 min is sent again after 60 s (`cat_mstep` / `f_mretry`, up
  to 4 times). `rr_last_mop_run` is stamped only when all 7 steps finished
  (`f_64`, the only writer).
- **Mop failures.** A mid-pass water watch (`t_mopwater` → `f_mopwater`) fires when
  `binary_sensor.mr_slave_water_shortage_2` turns on during a pass (and `f_59` /
  `f_mstepchk` check it too). Any mop that does not complete (water ran out,
  battery timeout, a step that did not finish within 240 min or could not be
  started after 4 retries, or a start-time skip) sends **one** urgent
  `rr_mop_failed` alert (`f_mopfail`), does **not** stamp `rr_last_mop_run`, and
  says the next mop is next Wednesday.
- **Mop all floors** (`input_button.rr_mop_all_floors` → `f_mopman`) runs the same
  7 steps on any day, straight away (no battery wait; the robot recharges
  mid-step by itself), with the same cancel and hand-stop handling. It stamps no
  room; it does stamp `rr_last_mop_run` after 7/7, so the 48 h rule keeps a
  Wednesday mop from following it on the same tank. Ignored while a run is live.
- **Hand stop (2026-11-18).** While a daily run or a mop pass is live, `f_ev_idle`
  (every `vacuum.mr_slave_2` change, with the change's `context.user_id`) treats
  these as stopped by hand: a change to paused / idle / returning by a person
  (HA card, HomeKit, dashboard: a user id that is not Node-RED's own; Node-RED's
  id is learned at startup by `a_uid`, websocket `auth/current_user`); paused →
  returning / docked with no user and no Node-RED dock command behind it (the
  robot's own button); and → idle from anything but returning / error. The
  dashboard cancel button (`input_button.rr_return_dock`) is a hand stop too.
  A second path (`ev_vaccall` → `f_hcall`) watches HA `call_service` events:
  `vacuum.stop` / `pause` / `return_to_base` / `turn_off` or `send_command`
  `app_stop` / `app_pause` / `app_charge` for `vacuum.mr_slave_2` whose user is
  not Node-RED's is a hand stop too. This catches calls with no user id, such as
  HomeKit (its bridge calls services with an empty context; "off" =
  `return_to_base`), whose state change looks like a normal job end. Every
  Node-RED stop/return (`f_hstop`, `f_hs_home`, group 8 `f_own_dock`, group 9
  `f_dw`) stamps `rr_own_cmd_at` first, the fallback while Node-RED's user id is
  not known yet.
  Never: the robot's error recovery (error → paused → cleaning), a natural job
  end or recharge (cleaning → returning, no user), Node-RED's own return_to_base
  (cancel, group 8, group 9). `f_hstop` then cancels the rest of the run (drops
  every pending stage wait and the mop-step poll), sends `vacuum.stop` while a
  job is open (a paused + docked job otherwise resumes by itself after the
  recharge, 11-14 15:43, 11-16 16:23), 30 s later `return_to_base` unless it is
  already home or heading home, restores the vacuum mode once home, and sends
  **one** quiet note (`rr_hand_stop`, not urgent): *"Stopped by hand — the rest
  of today's run is cancelled. Tap Daily clean to restart."*
- **Daily run stages** (since 2026-11-05). Each stage is its own robot job; the
  flow waits for the dock (`sensor.mr_slave_status_2` = `charging`) before the
  next, and a wait that runs out is a stall (alert, rest of run cancelled).
  The dock wait is a cap on the whole stage (cleaning plus the trip home);
  a robot that is home but not charging is caught much sooner by the stage
  dock watcher below.

  | # | Stage (`input_text.rr_run_phase`) | Robot job | Dock wait | Stamps |
  |---|---|---|---|---|
  | 1 | Master bedroom — zone A | `app_zoned_clean` | 40 min | — |
  | 2 | Master bedroom — zone B | `app_zoned_clean` | 40 min | master bedroom |
  | 3 | Main floor sweep (11 rooms) | `app_segment_clean` [1,4,5,3,13,12,11,6,7,8,10] | 150 min (+ recharge watcher) | the 11 rooms |
  | 4 | Rachel's office (last) | battery gate (≥30 %, 90 min), mode re-set to vacuum (set, 5 s settle, check, one retry), then `app_segment_clean` [9] | 40 min | Rachel's office |
  | 5 | Mop pass N/7 — <room>, Wednesday only | battery ≥ 80 % (180 min), then the 7 Node-RED mop steps (above) | per step: job closed + 90 s home (`f_mstepchk`), 240 min cap | `rr_last_mop_run` after 7/7 |

  Branch at `f_pre` (2026-11-12):

  | Day | `f_pre` output | Stages run |
  |---|---|---|
  | Not mop-due | out 0 (`lo_runA`) | 1 → 2 → 3 → 4 → mop gate `f_58` says no mop → done |
  | Mop-due, dock/water OK | out 2 (`f_ev_start` + `f_58`) | 5 only; phase "Mop day — mop pass only, starting", then "Mop pass 1/7 — Front door entry" … "7/7"; no room stamps |
  | Mop-due, dock/water problem | out 0 + preflight notice | 1 → 4, then `f_58` → `rr_mop_failed`, no `rr_last_mop_run` stamp |

  The mop pass has no dock wait: `f_mstepchk` reads HA state every 30 s, so an
  HA reconnect cannot strand it and `f_hareconn` only recovers stages 1–4.

  Between stages the dock empties the bin (8 s settle, best-effort
  `app_start_collect_dust`, 50 s) and the run checks `rr_cancel`. The robot
  ignores the order of a segment list: on 11-05 it was handed all 12 segments
  in one call, started in Rachel's office, hit `nogo_zone_detected` after
  25 min and the whole sweep died. The office now goes only after the 11-room
  job docked normally. An office job back in under 2 min is not stamped
  (`rr_short_zone` notice, the run moves on). The robot reverts the mode to
  vac_and_mop after every job, so the office stage sets vacuum again like the
  sweep does. If the battery does not reach 30 % within 90 min, the office is
  skipped, not stalled: phase "Rachel's office skipped (battery)", an
  `rr_office_skipped` notice, no stamp, and the run goes on to the mop gate.
  A short sweep or a failed recharge-resume skips the office too (straight to
  the mop gate). The office
  dock wait has its own HA-reconnect recovery (`f_hareconn` out 4).
- **Main sweep sanity.** `f_rc` does not stamp the 11 rooms if the sweep came
  home in under 10 min with progress 0 (11-03: 1.7 min); the run moves on and an
  `rr_sweep_short` notice goes out. A mid-sweep recharge that fails to
  resume (progress reset to 0, or charged & full for ~10 min, or 150 min cap) is
  detected by the recharge watcher (`d_rcpoll` → `f_rcpoll`) and routed to the
  mop gate **without** stamping the unfinished rooms, with an `rr_no_resume`
  alert (it no longer waits out a 240-min timeout and then stamps everything).
- **Stage dock watcher (2026-11-07).** After zone A came home on 11-07, tried
  to dock for 20 min and gave up idle beside the dock, the 40-min stage wait
  was the first alert. `f_dw` (group 9, fed by every `sensor.mr_slave_status_2`
  change `t_dw` and a 30 s tick `i_dw`) watches the zone A, zone B, main sweep
  and office dock waits:

  | Step | When | What happens |
  |---|---|---|
  | Detect | after `returning_home` the robot is `idle`/`paused` off the dock for **3 min**, or it has been `returning_home` for **6 min** (a normal return takes ~2 min; every return before 11-07 was charging within 90 s) | it takes the stage over from its wait (bumps `rr_waitgen`, clears `rr_pending`; the wait's own success/timeout is then dropped as stale) |
  | Retry | at once | **one** `vacuum.return_to_base`; phase `Docking retry — <stage>` |
  | Alert | not charging **5 min** after the retry | one urgent `rr_dock_failed` alert *"Roborock could not dock after <stage> — needs a hand (battery X %)"*; phase `Could not dock — <stage>` |
  | Hold | up to **30 min** after the alert | the run waits. Charging (owner put it on the dock) → the run carries on to the next stage, plus a non-urgent "back on the dock" note under the same tag |
  | Cancel | hold ran out | `f_stall`: urgent `rr_run_failed` ("could not dock and was not back on the charger 30 min after the alert"), rest of run cancelled, phase stays `Could not dock — <stage>` |

  So the alert lands about 8 min after the robot gives up, or 11 min after it
  started for home when it keeps shuffling at the dock (11-07 replayed: retry
  18:32:30, alert 18:37:30 instead of the 18:40 stall, with one re-dock tried,
  a clear message and the run still able to finish). If a stage cap (`f_to_*`) runs
  out while the robot is heading home or idle after a return, it hands over to
  the watcher instead of stalling. The recharge pause is home (status
  `charging`, `binary_sensor.rr_recharge_pause`), so it never trips the watcher;
  a robot still cleaning when the cap runs out is a plain `Stalled — <stage>`.
  The mop pass is not watched (wash visits; `f_mopfail` covers it). While a
  daily-run stage is watched, the any-time dock retry loop (group 8,
  `f_dockevt`, up to 3 retries) stands aside; outside a run it works as before.
  Group 8 never ran before the 2026-11-19 fix (`t_dock` passed no `msg.data`, so
  the old state was unknown). It skips a returning → idle made by a person (a user on the
  change that is not `rr_nr_uid`) and one during a hand stop (`rr_cancel` and a
  Node-RED stop / return within 2 min), which `f_hstop` / `f_hs_home` handle.
  Timings are the `C` constants at the top of `f_dw`.

Function-node logic has unit tests: `node stacks/home-assistant/node-red/tests/flow-logic.test.js`.

After a flow change is merged, push it to the live board and check it took
(`import` backs up the live flow and restarts node-red):

**On the laptop as jmack, in the kdk-lab-dkr checkout on `main`** (the script
SSHes to kdk-dkr-02 as kdkadmin, `ssh kdkadmin@10.1.30.21`)

```sh
git pull --ff-only
node stacks/home-assistant/node-red/tests/flow-logic.test.js
scripts/nodered-flow-sync.sh import
scripts/nodered-flow-sync.sh diff      # "repo matches live"
```

Then watch the next scheduled run's `input_text.rr_run_phase` (dashboard
Current status, or the HA logbook for that entity): zone A, zone B, emptying
before main sweep, main floor sweep (11 rooms), emptying before Rachel's
office, Rachel's office (last), then main sweep complete and complete. On a
Wednesday: "Mop day — mop pass only, starting", "Mop pass 1/7 — Front door
entry" through "Mop pass 7/7 — Half bath + Garage entrance + Laundry", then
complete, with no `rr_last_clean_*` stamps that day and `rr_last_mop_run`
stamped once. A hand stop shows "Stopped by hand — rest of run cancelled", one
quiet `rr_hand_stop` note, and the robot ends its job and docks.

## 3D printer (P1S) heater watchdog and maintenance (2026-11-29)

`config/packages/printer.yaml`, page **3D Printer** (`/home-controls/printer`, a
second view on the Home dashboard). Plan and hardware: vault `1. Projects/maker-tools/p1s-home-assistant.md`.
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
supplies the account details. Device prefix `p1s_01p09c470401525`.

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
| `sensor.p1s_print_state` | `sensor.p1s_01p09c470401525_print_status`: print status (`idle`, `prepare`, `running`, `pause`, `finish`, `failed`, `offline` …) | wired 2026-11-30 |
| `binary_sensor.p1s_online` | `binary_sensor.p1s_01p09c470401525_online` | wired 2026-11-30 |
| `binary_sensor.p1s_hms_serious` | `binary_sensor.p1s_01p09c470401525_hms_errors`. If the source has `…severity` attributes, only fatal/serious count; without them every active HMS error counts | wired 2026-11-30 |
| `sensor.p1s_total_usage_hours` | `sensor.p1s_01p09c470401525_total_usage`: Total Usage hours (an estimate, cross-check only; seed it from the printer screen) | wired 2026-11-30 |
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
  `switch.p1s_eibos_plug` wrapper is for the watchdog and the page only.
- `switch.p1s_panda_plug` refuses `turn_on`:
  - while the Panda trip is latched;
  - while the Panda has **no chamber temperature** (before PR 2, or when its MQTT is
    down), unless `input_boolean.p1s_panda_without_telemetry` is on.

  That override is for attended use only. It has `initial: false`, so every HA
  restart turns it off again. `switch.p1s_eibos_plug` refuses `turn_on` while the
  EIBOS trip is latched.
- **Entity id clash:** ha-bambulab entity ids start with the device name
  (`sensor.p1s_01p09c470401525_…`). None equals a `p1s_*` id here (checked in the
  entity registry 2026-11-30). If one ever did, HA would append `_2` to the later one.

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
  confirmation.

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
  (`snapshot`, `plan` dry-run, `apply`, `rollback <snapshot>`, `verify`, `z2m`, `refs`).
  It needs an admin long-lived token (temporary 1Password item, revoked after the run).
  The HomeKit bridge filters by entity_id: `apply` rewrites its include list through
  the options flow so renamed entities stay bridged (accessory ids are unique-id based,
  so Home-app rooms survive).
- Out of scope of the 2026-12 pass: Roborock/vacuum, P1S/Bambu ids, homelab REST/NUT
  sensors, the two Aqara door contacts.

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
  `sensor.mr_slave_status_2` reads `charging` the run carries on by itself and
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
