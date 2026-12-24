---
title: Home Assistant dashboard standard
status: active
tier: apps
tags: [home-assistant, dashboards, lovelace, naming]
updated: 2026-12-23
---

# Home Assistant dashboard standard

The contract every Home Assistant dashboard PR follows (redesign step 4, owner-approved
2026-11-30 to 2026-12-06). It was distilled from the redesign's style demo (step 1,
retired in step 7); the working examples are now Home itself
(`stacks/home-assistant/config/dashboards/home/*.yaml`): `main.yaml` / `basement.yaml`
for room sections, `phone.yaml` for the style B phone page, `systems.yaml` for the
label-driven sections, `vacuums.yaml` / `vacuum-map.yaml` / `printer.yaml` for §6. The kiosk snippet in
§4 is the only example not yet built.
Names, areas, floors and labels are the ones applied on 2026-12-06
([Areas, floors and naming](../services/home-assistant.md#areas-floors-and-naming-2026-12),
`stacks/home-assistant/tools/registry_plan.json`). When this page and a dashboard
disagree, the dashboard is wrong.

Steps 5 to 7 built on this page: 5 rebuild Home, 6 move the vacuum UI into Home
(both done 2026-12-07), 7 retire the old Roborock dashboard, the Homelab dashboard, the
style demo and the empty storage Map dashboard (done 2026-12-08). The printer rework
(owner decisions 2026-12-11) moved the Bambu dashboard's live print view into the Printer
tab and retired both Bambu dashboards (`printer-bambu`, YAML, and its UI-made storage
duplicate `dashboard-bambu`). Home (`home-controls`) is the only registered dashboard.

## 1. One dashboard, one tab order

Home (`/home-controls`, `dashboards/home.yaml`, registered in `config/packages/lovelace.yaml`)
is the one household dashboard. The family reaches it from the home.kmkdp.com sidebar;
keep the url path.

| # | Tab | `path` | Content |
|---|---|---|---|
| 1 | Main | `main` | per-floor sections view, Main rooms (§2, §3) |
| 2 | Basement | `basement` | per-floor sections view, Basement rooms |
| 3 | Systems | `systems` | Water, Air, Energy sections, label-driven (§5) |
| 4 | Vacuums | `vacuums` | the vacuum page: robots, rooms, alerts, maintenance (§6); the map is its subview `vacuum-map` |
| 5 | Printer | `printer` | the P1S page: now printing, AMS, watchdog, maintenance (§6) |
| 6 | Phone (icon only, `mdi:cellphone`) | `phone` | the phone page (§4) |

- **Phones**: tab 6, `path: phone`, a **normal visible tab** (owner, step 5: the
  Companion app has no URL bar or bookmark, so a hidden `subview` could not be reached).
  It is the only icon-only tab, one tap from the tab bar. The style B page: room
  buttons, one Bubble Card pop-up per room, a Bubble `horizontal-buttons-stack` as bottom
  navigation (§4).
- **Wall tablets**: the kiosk view (§4) is **deferred** until the two tablets are
  deployed. Not built yet; the design notes in §4 stay for that PR.

Tabs 1 to 5 have **no `icon:`**: the frontend shows a view with an icon as icon only
(`hui-root.ts`), and these tabs should read as words. Every tab sets `type: sections`
and `theme: Bernese`. The one hidden
view is `vacuum-map` (`subview: true`, `back_path: /home-controls/vacuums`, `type:
panel` for the full-width map card, `theme: Bernese`), listed after Vacuums
(`config/themes/bernese.yaml`; Kodiak stays the backend default). Split the file with
`!include` the way `home.yaml` does; `pre_deploy` copies the whole
`config/dashboards/` tree.

```yaml
# dashboards/home.yaml
title: Home
views:
- !include home/main.yaml
- !include home/basement.yaml
- !include home/systems.yaml
- !include home/vacuums.yaml
- !include home/vacuum-map.yaml   # subview of Vacuums
- !include home/printer.yaml
- !include home/phone.yaml
```

## 2. Room order

One order everywhere a floor's rooms are listed (computer tabs, phone footer, kiosk when built).
Rooms with nothing to show get no section; add one when the first device lands.

| Floor | Order |
|---|---|
| Main (`main`) | Master Bedroom, Living Room, Kitchen, Master Closet, Master Bathroom, Rachel's Office, Spare Bedroom 1, Full Bath, Half Bath, Laundry Room, Entry, Hallway, Garage |
| Basement (`basement`) | Theater, Guest Room, Jacob's Office, Basement Bathroom, Mechanical Room |

The phone page lists both floors in one run: Theater, Master Bedroom, Living Room, then
the rest of Main, then the rest of Basement, in the order above. The Mechanical Room
shows house devices only; homelab telemetry (UPS, Pi, iDRAC) belongs in Grafana.

## 3. Room section anatomy

- **One section per room**, `type: grid`, `column_span: 1` for every room (equal widths).
  View: `max_columns: 3`, `dense_section_placement: false` so room order holds.
- **Heading**: native `heading` card (the only card that carries badges inside a section): room name, the area
  icon from the registry, badges for temperature, humidity and alerts. Alert badges carry
  a `visibility` condition so they appear only while true.
- **Card order**: lights → shades → climate/fan → media. No vacuum cards: room cleans live on the Vacuums tab (§6).
- **Sizes**: on/off tiles half width, one row (`grid_options: {columns: 6}`); cards with
  a slider, position control or graph full width (`columns: 12`).
- **Sensors are badges**, not cards: temperature, humidity, battery, leak, door.
- **Card style B**: control cards are Mushroom (`custom:mushroom-*`), pop-ups,
  separators and nav are Bubble Card (`custom:bubble-card`). Native cards only where
  Mushroom has no equivalent: `heading`, `clock`, `weather-forecast` and strategy
  sections. Colour and shape come from the Bernese theme. **No card-mod**, no `mod-card`.
- **Names on cards** drop the room (the heading says it): `Shade`, `North Shade`,
  `Thermostat`, `Lights 1 & 2`, `Outlet`. No brand names on cards either.
- **Button entities hide their state**: a `button.*` / `input_button.*` state is its
  last-press time (`unknown` until pressed once), so Mushroom cards set
  `secondary_info: none` and native cards `show_state: false` (tile: `hide_state: true`).
  The tests check it.

Computer tab section (the pattern `home/main.yaml` and `home/basement.yaml` follow):

```yaml
- type: grid
  column_span: 1
  cards:
  - type: heading
    heading: Living Room
    icon: mdi:sofa
    heading_style: title
    badges:
    - type: entity
      entity: sensor.living_room_thermostat_temperature
    - type: entity
      entity: sensor.living_room_thermostat_humidity
    - type: entity                          # alert: only while the shade battery is low
      entity: sensor.living_room_shade_battery
      color: amber
      visibility:
      - condition: numeric_state
        entity: sensor.living_room_shade_battery
        below: 20
  # lights
  - type: custom:mushroom-entity-card
    entity: switch.living_room_outlet
    name: Outlet
    icon: mdi:power-socket-us
    tap_action: {action: toggle}
    grid_options: {columns: 6}
  # shades
  - type: custom:mushroom-cover-card
    entity: cover.living_room_shade
    name: Shade
    show_position_control: true
    show_buttons_control: true
    grid_options: {columns: 12}
  # climate / fan
  - type: custom:mushroom-climate-card
    entity: climate.living_room_thermostat
    name: Thermostat
    show_temperature_control: true
    hvac_modes: [heat, cool, heat_cool, "off"]
    grid_options: {columns: 12}
```

Numbered sets: the group first, then the pairs (Theater, from the style B pop-up):

```yaml
  - type: custom:mushroom-light-card
    entity: light.theater_lights
    name: All lights
    show_brightness_control: true
    use_light_color: true
    grid_options: {columns: 12}
  - type: custom:mushroom-light-card
    entity: light.theater_lights_1_2
    name: Lights 1 & 2
    show_brightness_control: true
    grid_options: {columns: 12}
```

Media: Apple TVs and HomePods stay off dashboards until the HA voice pilot (owner
2026-12-06); the media slot is for players that are kept on purpose.

## 4. Phones and wall tablets

**Phone page** (`path: phone`). Top: a `mushroom-chips-card` for weather, inside
temperature and alert chips (conditional, only while on). Then one Bubble button per
room in §2 phone order, then one pop-up per room holding that room's §3 cards in the
same order, then the Vacuum pop-up (`#vacuum`, §6; footer entry only), then the
read-only Printer pop-up (`#printer`, §6; footer entry only). The
`horizontal-buttons-stack` must be the **last card of the view**. Room pop-up hash =
area id with `-` for `_` (`#living-room`, `#master-bedroom`). Pop-ups do not show in the
visual editor: edit them in YAML.

```yaml
- type: custom:bubble-card
  card_type: button
  button_type: name
  name: Living Room
  icon: mdi:sofa
  grid_options: {columns: 6}
  button_action:
    tap_action:
      action: navigate
      navigation_path: '#living-room'

- type: custom:bubble-card
  card_type: pop-up
  hash: '#living-room'
  name: Living Room
  icon: mdi:sofa
  entity: switch.living_room_outlet
  cards:
  - type: custom:mushroom-entity-card
    entity: switch.living_room_outlet
    name: Outlet
    icon: mdi:power-socket-us
    tap_action: {action: toggle}

# last card of the view
- type: custom:bubble-card
  card_type: horizontal-buttons-stack
  auto_order: false
  highlight_current_view: true
  1_name: Theater
  1_icon: mdi:theater
  1_link: '#theater'
  1_entity: light.theater_lights
  2_name: Master Bedroom
  2_icon: mdi:bed-king
  2_link: '#master-bedroom'
  3_name: Living Room
  3_icon: mdi:sofa
  3_link: '#living-room'
```

`auto_order` stays off until rooms have motion sensors.

**Kiosk** (deferred, not built yet: added with the wall-tablet deployment, as a tab or
`subview` decided then) (`path: kiosk`): `max_columns: 2`, a native `clock` (`clock_size: large`) and
`weather-forecast` in the first section, then large controls (2 to 3 rows each, vertical
layout) for the rooms the tablet serves, in §2 order. The retired style demo's kiosk used
native vertical tiles; the kiosk PR uses Mushroom controls (`layout: vertical`). Hiding the
HA chrome (kiosk-mode or browser_mod), per-tablet sign-in and screen dimming are decided
when the two tablets are bought.

```yaml
max_columns: 2
sections:
- type: grid
  column_span: 1
  cards:
  - type: clock
    clock_size: large
    grid_options: {columns: 12}
  - type: weather-forecast
    entity: weather.forecast_home
    forecast_type: hourly
    show_current: true
    show_forecast: true
    grid_options: {columns: 12}
```

## 5. Systems tab: label-driven

Water, Air and Energy are `entities` strategy sections with a **label** target, so a
device joins by getting the label and the dashboard needs no edit
(an area target, the form this replaces, would show every entity in the room):

```yaml
- type: grid
  column_span: 1
  strategy:
    type: entities
    title: Water
    target:
      label_id: [water]
    entity_types: [binary_sensor, sensor, valve, switch]
    group_by: area
```

`entity_types` is **required**: the 2026.11 frontend (20261028.8,
`entities-section-strategy.ts`) draws only a "no criteria" note when it is empty, label
target or not (checked in source in step 5). List plain domains (a domain without
`/device_class` matches all of that domain inside the label), wide enough that a newly
labelled device shows with no edit; `tools/tests/test_ha_home_dashboard.py` fails when a
labelled entity's domain is missing.

Labels: `water`, `air`, `energy`, `battery` (battery feeds alerts, not a section). The
2026-12-06 pass put labels on entities. A label on a device also matches in the same
source (the target expands label → devices → their entities; config and diagnostic
entities show only when labelled directly); confirm on the live Systems tab before
relying on device labels.

## 6. Vacuums and the printer

**Vacuums** (built in step 6, owner decisions 2026-12-07). The vacuum UI lives on Home;
the old Roborock dashboard was retired in step 7 (2026-12-08). Logic stays in `config/packages/roborock.yaml` and Node-RED; the dashboards only
read it. Vacuum controls live on the Vacuums tab and the phone pop-up only: room
sections (§3) carry no vacuum cards.

Vacuums tab (`home/vacuums.yaml`), style B, Bernese, `max_columns: 3`, sections in order:

| Section | Content |
|---|---|
| Miss Slave | chip row on top (battery, next clean `input_datetime.rr_next_run`, "Schedules paused" only while `input_boolean.rr_schedules_paused` is on); `mushroom-vacuum-card` (start/pause, stop, dock, locate); a Run card (State + since, Battery + charging, Room, Run phase, Dock + bin emptying, Last finished job); battery; progress while `binary_sensor.rr_job_active` is on, dock state otherwise; Daily clean and Return to dock (both ask first); Pause schedules toggle; Live map link to `/home-controls/vacuum-map` |
| Mr Slave (inside the same section, subtitle heading) | hand-run, no schedule: status (vacuum card without commands), battery, error, Start (asks first), Dock |
| Rooms | the 2+ days banner, then 11 `mushroom-template-card`s in Miss Slave's run order: Laundry Room, Garage Entry, Half Bath, Kitchen, Living Room (includes the entry), Hallway, Master Bedroom, Master Closet, Master Bathroom, Full Bath, Rachel's Office. Secondary "cleaned N d ago" from `sensor.rr_room_<key>_cleaned`; tap = `input_button.rr_clean_<key>` with confirmation; hold = more-info |
| Alerts | ONE markdown block: offline, robot error with the advice text, off the charger, dock error, Mr Slave error, last run did not finish, paused to recharge, consumables under 10 h, else "All clear"; then a 24 h logbook |
| Maintenance | Vikunja chores, one list per robot (split on the `Miss Slave: ` / `Mr Slave: ` title prefix, unprefixed under Other), and the parts-left table (markdown) |

Rules: every clean asks first (`confirmation.text`); a room's "when" comes from the
Node-RED stamps, never `last_changed`; button entities hide their state (§3).

Vacuum map (`home/vacuum-map.yaml`, subview `vacuum-map`, panel): the
`xiaomi-vacuum-map-card` config (calibration, numbered `predefined_selections`,
`image.mr_slave_map_kodiak` source) and the room Key, unchanged from the old Roborock
dashboard's Map view.
**Theme:** Bernese carries the card's `map-card-*` variables, ported from Kodiak in
step 6, so the map view uses Bernese like every other Home view; no Kodiak exception is
needed. The colours are palette-mapped (Kodiak ink → Bernese ground `#100D0B` bubble,
ember → rust `#D0703A` when selected, paper → cream `#F5EEE6` number, ground on rust
for the selected number); the sizes are Kodiak's unchanged (glyph `0px`, bubble `38px`,
number `20px`). The test
checks that Bernese has every `map-card-*` key Kodiak has.

Phone pop-up `#vacuum` (not an area, so its hash is not an area id): Miss Slave's vacuum
card, battery and next clean chips, Daily clean and Return to dock (ask first), rooms not
cleaned for 2+ days, a link to the Vacuums tab. The pop-up sets no vacuum `entity`
(`button_type: name`): Bubble's default switch header would toggle the robot with no
confirmation. Every action that starts a robot (`vacuum.start`, `vacuum.start_pause`)
or presses an `input_button` asks first; the tests check both. Footer entry after the rooms; no room
button.

**Printer** (owner decisions 2026-12-11). The one P1S page is Home's Printer tab
(`home/printer.yaml`); the Bambu dashboards are retired. Logic stays in
`config/packages/printer.yaml` (the heater watchdog is safety-critical: the dashboard
only reads it). Style B, Bernese, `max_columns: 3`, sections in order:

| Section | Content |
|---|---|
| Now printing | chip row (online, watchdog, Panda and EIBOS plugs, tasks due; the old view badges); the latched-trip alert, only while `input_boolean.p1s_panda_tripped` / `p1s_eibos_tripped` is on; HMS errors, only while on; camera; the ha-bambulab print status card (`style: minimal`: no print controls; the firmware blocks them without Developer LAN Mode anyway); job, status, progress, nozzle, bed, filament, weight; time left, ends, layer and stage only while `print_status` is `prepare`, `running` or `pause` |
| AMS | two ha-bambulab ams cards (AMS 1 under the EIBOS lid, AMS HT), HT drying (time left only while drying), HT humidity and temperature. AMS 1 humidity is not shown: the EIBOS lid makes it meaningless |
| Watchdog | the alerts block (trip latched, watchdog off, Panda without telemetry, sources without data, last trip), state of the watchdog and both latches, **Enable watchdog**, **Disable watchdog**, **Reset trips** (each asks first), Panda without telemetry (asks first), the heaters (plugs, power, chamber, drying, sensor fault, smoke) and the printer as the watchdog sees it (`p1s_print_state`, online, serious HMS) |
| Maintenance | the due banner, run-time counters, then one Mushroom template card per task: tap = mark done (asks first), hold = more-info |

Safety rules (the tests check them):

- `input_boolean.p1s_watchdog_enabled`, `switch.p1s_panda_plug`,
  `switch.p1s_eibos_plug` and both trip latches are **never toggled from Home**: every
  card, chip or badge for them sets `tap_action`, `hold_action` and `double_tap_action`
  to `none` (no more-info either: it has a toggle). No `tile` for them: the 2026.11 tile
  and the Mushroom 5.3.0 template card default the **icon** tap to toggle for
  `switch` / `input_boolean` (press for buttons); a template card with such an entity
  sets every `icon_*_action`. A plug is turned on at the plug itself or, by an
  HA admin, from its entity page (Settings → Entities is admin-only), never from the
  dashboard.
- The watchdog changes only through Enable / Disable watchdog and Reset trips, with
  their confirmation texts unchanged; those cards carry no `entity`.
- Custom cards beyond style B: `ha-bambulab-print_status-card` and
  `ha-bambulab-ams-card`, on this tab only. Card bundle 0.8.5 (ha-bambulab, checked
  2026-12-18) has no error card and no `hide_controls` / `show_end_time` /
  `show_percentage` options; its ams-graphic card squeezes the AMS HT.
- ha-bambulab ids are `p1s_*` since the serial-number rename (`tools/printer_plan.json`);
  its Online sensor is `binary_sensor.p1s_bambu_online` because `binary_sensor.p1s_online`
  is the package adapter. The `p1s_*` adapter ids keep theirs.

Phone pop-up `#printer` (not an area): trip and HMS alerts (only while on), camera,
status, progress and time left (only while printing), and a link to the Printer tab.
**Read only**: no pop-up `entity` (`button_type: name`), every card's tap, hold and
double-tap is `none`, no `perform_action`. Footer entry after Vacuum; no room button.

## 7. Naming

| Thing | Rule | Examples |
|---|---|---|
| entity_id | `<domain>.<room>_<thing>[_<qualifier>]`, room = area id | `cover.kitchen_north_shade`, `sensor.living_room_thermostat_humidity`, `binary_sensor.kitchen_dishwasher_aquastop` |
| device name | `<Room> <Thing>` | `Kitchen North Shade`, `Theater Air Sensor`, `Rachel's Office Printer` |
| numbered set | `<room>_<thing>_<n>`, group plural | `light.theater_light_1` … `_8`, groups `light.theater_lights`, `light.theater_lights_1_2` |
| things | generic words | TV, Speaker, Shade, Thermostat, Printer, Air Sensor, Outlet |

Never: hex/IEEE ids, HA's auto `_2` duplicate suffixes (numbered sets are fine), brand or model names (Bosch, Apple TV, HomePod,
T9), the area twice (`theater_theater_…`).

**Exception: vacuums.** Only two things: the robots keep their names
(`vacuum.miss_slave`, `vacuum.mr_slave` and their `miss_slave_*` / `mr_slave_*`
entities, devices "Miss Slave", "Mr Slave" and their docks), and the Roborock helpers
keep the `rr_` prefix (`input_button.rr_clean_<area>`, `input_datetime.rr_last_clean_<area>`,
`sensor.rr_room_<area>_cleaned`). Everything else follows the rules above: the room keys
are area ids and there are no `_2` suffixes (renamed 2026-12-11,
`stacks/home-assistant/tools/vacuum_plan.json`; a test keeps the old ids out).

Floors `main` (level 0) and `basement` (level -1); the 18 areas in §2, each on its
floor; area ids drop apostrophes (`rachels_office`, `jacobs_office`). Areas, not names,
place a device on a floor.

**Adding a device**

1. Zigbee: pair in Zigbee2MQTT, rename to `<Room> <Thing>` with Home Assistant
   renaming **off** (`homeassistant_rename: false`); the z2m name becomes the HA device
   name. Other integrations: rename the device in HA to `<Room> <Thing>`.
2. Rename each entity_id in HA (Settings → Entities) to the §7 pattern. z2m ids are
   IEEE based and never follow a z2m rename; the registry rename keeps history.
3. Set the device's area (that sets the floor).
4. Add the `water` / `air` / `energy` / `battery` label where it applies.
5. Add the cards to the room section in §3 order (and to the room's phone pop-up). If
   the entity is bridged to HomeKit, add the new id to the bridge's include list.
6. Run `uvx --with requests==2.32.3 --with pyyaml==6.0.2 pytest -q stacks/home-assistant/tools/tests` (no hex/brand ids, no
   card-mod, custom cards limited to style B).

## 8. Out of scope

- **Guest QR control**: dropped 2026-12-06. Guest Wi-Fi stays isolated; HA has no
  per-entity ACLs. The Guest Room gets physical wall buttons instead.
- **Homelab HA dashboard**: dropped, Grafana covers it; retired in step 7 (2026-12-08)
  with the empty storage Map dashboard. The `packages/homelab.yaml` sensors stay.
- **Style demo**: retired in step 7 (2026-12-08); Home is the reference.
- **button-card**: was used only by the demo; disallowed now (the tests reject it).
  Uninstalled through the Marketplace on 2026-12-11 (files, loader resource and
  Marketplace entry removed; no dashboard used it).

## 9. Reviewer checklist

- [ ] Tabs in order Main · Basement · Systems · Vacuums · Printer · Phone (icon-only, visible, no `subview`); tabs 1 to 5 without `icon:`; no kiosk view until the tablets; every tab `type: sections`, `theme: Bernese`; the only subview is `vacuum-map` (panel, Bernese, back to Vacuums).
- [ ] Rooms in §2 order; Basement starts Theater, Main starts Master Bedroom then Living Room; no empty room sections.
- [ ] One section per room, all `column_span: 1`; heading card with temperature/humidity and conditional alert badges.
- [ ] Cards in order lights → shades → climate/fan → media (no vacuum cards); on/off half width, sliders/graphs full width; sensors as badges.
- [ ] Control cards Mushroom, pop-ups/nav Bubble Card; no card-mod; no new custom card without an owner decision.
- [ ] Every entity id follows §7 (no hex, `_2`, brand); card names drop the room and brands.
- [ ] New devices have area and labels; Systems sections target labels, not entity lists.
- [ ] Vacuum controls only on the Vacuums tab and the phone `#vacuum` pop-up, rooms in run order, every clean asks first, no link to a retired dashboard (§6).
- [ ] Printer: sections Now printing · AMS · Watchdog · Maintenance; watchdog switch, plugs and trip latches never toggled from Home (tap/hold/double-tap `none`, no tile); watchdog changes only via the confirmed buttons; `#printer` pop-up read only (§6).
- [ ] Phone page: room pop-up hashes match area ids (`#vacuum` and `#printer` are the non-area pop-ups, after the rooms), `horizontal-buttons-stack` is the last card.
- [ ] Button entities (`button.*`, `input_button.*`) never show their state.
- [ ] `stacks/home-assistant/tools/tests` green; `lovelace.yaml` changed only if a dashboard is added or removed (needs an HA restart).
