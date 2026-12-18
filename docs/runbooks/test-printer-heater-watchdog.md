---
title: Test the printer heater watchdog (P1S, Panda Breath, EIBOS)
updated: 2026-12-18
---

# Test the printer heater watchdog

Every watchdog rule in `stacks/home-assistant/config/packages/printer.yaml` is made
to fire **on purpose** before the watchdog is left on. The design and the rule
table are in the [service page](../services/home-assistant.md#3d-printer-p1s-heater-watchdog-and-maintenance-2026-11-29).
Run the tests attended, next to the printer, with the phone at hand. A false trip
only costs print time. A heater left on is not acceptable.

> **Until PR 2 wires the Panda's chamber temperature, the Panda Breath must not run
> unattended.** Without it R1 cannot see an over-temperature. The Panda plug
> refuses to turn on unless **Panda without telemetry (attended)** is on, and that
> override turns itself off at every HA restart.

## Before you start

All of these must be true:

1. ha-bambulab is installed (HA Marketplace; cloud login + direct local MQTT,
   wired 2026-11-30). Both Zigbee plugs are paired with
   `power_on_behavior: off` and zigbee2mqtt **availability** on, so a plug that
   stops answering goes `unavailable`. The smoke alarm is paired.
2. The adapter edit is deployed (every `# SET AFTER PAIRING:` line in
   `printer.yaml` points at a real entity), and HA was restarted once after the
   first deploy of the package.
3. On the **Printer** tab (`/home-controls/printer`, Watchdog section), *Sources without data*
   reads **0**. Before PR 2 it reads **3**: the Panda chamber temp, the sensor
   fault and drying have no data yet. Then skip the tests marked *(PR 2)*. With
   only the printer wired (no plugs or smoke alarm yet) it reads **8** (9 if Total Usage is still unavailable): do
   not start the tests then.
4. Settings → Automations: every `P1S …` automation is enabled.
5. Before PR 2 only: for every test that needs the Panda on, turn on **Panda without
   telemetry (attended)** on the page and stay with the printer.

**Shortening a limit.** Set the `input_number.p1s_*` value in the UI (Settings →
Devices & services → Helpers, or the entity's more-info dialog). The repo owns the
real values (`initial`), so an **HA restart puts every limit back**. The last step
of this runbook is that restart.

**Faking a reading.** Developer Tools → **States**, pick the *source* entity (the
real ha-bambulab / zigbee2mqtt / Panda entity, not the `p1s_*` adapter), set a
state, **Set state**. The device overwrites it on its next report, so use this only
for rules that act at once.

**Each test passes when all of these happen:**

- the plug is off;
- the phone shows *Printer watchdog R<N>: … off* with the readings;
- the **Last trip** line on the page names the rule;
- Settings → Logbook has a *P1S watchdog* entry: "R<N> tripped: …".

Turn the watchdog on for the tests with **Enable watchdog** on the page (it asks
first). R1 and R7 act even with the watchdog off.

## R1: chamber over-temperature (PR 2)

1. Heat the chamber: Panda in Auto mode, preheat the bed from the printer screen
   (no print), and wait until *Chamber* reads about 35 °C.
2. Set `input_number.p1s_panda_max_temp` to 2 °C below the chamber reading. The
   rules are level-based, so a limit lowered below the current reading trips just
   like a rising temperature does.
3. Within about 1 min: a **critical** R1 alert, the Panda plug off, and *Panda trip
   latched* on. The **Trip latched** banner names the cause.
4. **Latch, HA:** the Printer tab has no plug toggle (since 2026-12), so open
   `switch.p1s_panda_plug` in Settings → Entities (admin-only: run this test as an HA
   admin) and turn it on. It stays off, and a note says the trip is latched.
5. **Latch, other routes:** press the button on the plug, or toggle it in
   `zigbee.kmkdp.com`. It comes on, then goes off again within seconds, with a
   "switched off again" note.
6. **Reset:** tap **Reset trips** and confirm. *Panda trip latched* goes off, a
   "Panda trip cleared" note names who cleared it, and the plug stays off. Turn it
   on by hand to check that it now stays on.
7. Set `p1s_panda_max_temp` back to 65 and switch the bed preheat off.

## R1: Panda sensor fault (PR 2)

1. With the Panda plug on, set the Panda's PTC sensor status source entity to `1`
   in Developer Tools → States.
2. The trip is immediate: critical R1 alert ("sensor fault"), plug off, latched.
3. Repeat with the chamber sensor status source set to `2`.
4. Reset the trip as in R1 step 6.

## R2: heater drawing power with no print

1. Set `input_number.p1s_idle_minutes` to **1**.
2. Panda in Auto mode and plug on; preheat the bed from the printer screen (no
   print), so the Panda heats while the printer is `idle`.
3. *Panda power* goes above 30 W. About 1 min later: R2, Panda off.
4. *(PR 2)* Start a Panda drying cycle and repeat: R2 must **not** fire while
   *Panda drying* is on. Stop the cycle.
5. Set `p1s_idle_minutes` back to 20 and switch the bed preheat off.

## R3: failed print or serious HMS error

1. Set `input_number.p1s_failed_grace_minutes` to **0** and turn the Panda plug on.
2. Set the ha-bambulab print status source entity to `failed` in Developer Tools → States.
3. The trip is immediate: R3 "print failed", Panda off.
4. Turn the plug on again. Set the ha-bambulab HMS errors source to `on`, with
   attribute `1-Severity: serious` (or with no attributes): R3 "serious HMS error".
   Set it back to `off`.
5. Set `p1s_failed_grace_minutes` back to 5.

## R4: lost data while heating

The real test cuts the device's network in UniFi (Clients → the device → **Block**,
then **Unblock** afterwards). Faking states does not work here: the 5 min wait is
longer than a device's report interval.

1. Set `input_number.p1s_data_lost_minutes` to **1**.
2. **Printer lost:** Panda heating (bed preheat as in R2, Panda plug on). Block the
   **P1S** in UniFi. Within a few minutes ha-bambulab shows the printer offline or
   unavailable. About 1 min later: R4 "data is lost", Panda off. Unblock the P1S.
3. **Panda lost** *(PR 2)*: Panda heating again. Block the **Panda Breath** in
   UniFi. *Chamber* goes `unavailable`, then R4 fires. Unblock it.
   - If *Chamber* never goes unavailable (it keeps its last value), the Panda's MQTT
     entities have no availability topic, and R4 cannot see a lost Panda. Stop and
     raise it in PR 2; do not enable the watchdog until that is fixed.
4. **Plug not reporting:** with the Panda plug on, pull the plug out of the wall.
   After zigbee2mqtt's availability timeout (10 min by default for mains devices)
   *Panda power* goes `unavailable`. About 1 min later: R4 "Panda plug not
   reporting", plus an attempt to switch it off. Plug it back in.
5. Set `p1s_data_lost_minutes` back to 5.

## R5: Panda on too long

1. **After the print / with no print:** set `input_number.p1s_overrun_minutes` to
   **1**. Turn the Panda plug on with no print. Within 2 min: R5 "after the print
   ended or with no print", Panda off. Set it back to 60.
2. **14 h cap:** turn the Panda plug on. In Developer Tools → **Actions**, run
   `input_datetime.set_datetime` on `input_datetime.p1s_panda_off_since` with a
   `datetime` 16 hours ago, then on `input_datetime.p1s_panda_on_since` with 15
   hours ago. A clock that is not newer than the last off counts as a new cycle, so
   set `off_since` first. Within 1 min: R5 "on for 15.0 h (cap 14 h)". This fires
   even during a print.

## Normal starts do not trip

1. Leave both plugs off for a while (or set both `…_on_since` and `…_off_since` clocks
   to about 20 hours ago, with `off_since` the newer one).
2. With the watchdog on and a print running, turn the Panda and the EIBOS on.
3. Wait 2 min: no R5 or R6 trip and no EIBOS latch, and both `…_on_since` clocks now
   show the current time.

## R6: EIBOS independent watchdog

1. **Printer lost:** turn the EIBOS plug on by hand and start a drying cycle on the
   EIBOS, so it draws more than 30 W. Set
   `p1s_data_lost_minutes` to **1**. Block the P1S in UniFi. About 1 min after the
   printer shows offline: R6, EIBOS off. Unblock the P1S.
2. **Plug not reporting:** as in R4 step 4, with the EIBOS plug: R6 "EIBOS plug not reporting".
3. **12 h cap:** EIBOS plug on, then set `input_datetime.p1s_eibos_off_since` to 14
   hours ago and `input_datetime.p1s_eibos_on_since` to 13 hours ago (as in R5 step 2). Within 1 min: R6 "cap 12 h", EIBOS off and *EIBOS trip
   latched* on. Turn the EIBOS plug on by hand: it goes off again, with one
   "switched off again" page (not one per round). Reset trips.
4. Set `p1s_data_lost_minutes` back to 5.

## R7: smoke alarm

1. Turn both plugs on.
2. Press the alarm's test button. If its test does not report `smoke: on` (many
   only beep), set the smoke alarm source entity to `on` in Developer Tools → States.
3. The trip is immediate: **critical** R7, both plugs off, both latched. This
   also works with the watchdog off.
4. While the alarm is still on, turn the EIBOS plug on by hand: it goes off again.
5. Let the alarm clear (or set the source back to `off`), then reset the trip.

## Master switch

1. Turn the Panda plug on, then tap **Disable watchdog** and confirm. A **critical**
   "Printer watchdog is OFF" alert arrives at once. Turn the plug off, wait 10 min,
   and turn it on again with the watchdog still off: the same alert arrives (heater
   starts page at most every 10 min).
2. Repeat the R3 fake (print status `failed`, grace 0, plug on). Nothing happens:
   no trip and no note.
3. **Hazard already present:** leave the fake `failed` state in place and tap
   **Enable watchdog**. R3 trips at once (the evaluator checks every rule on
   enable, and likewise at HA start).
4. Clear the fake state and turn the Panda off.

## Sources missing while heating

1. Panda heating (bed preheat, as in R2), watchdog on.
2. Set the smoke alarm source entity to `unavailable` in Developer Tools → States.
3. About 1 min later: a **critical** "Printer heating with sources missing" alert
   naming `binary_sensor.p1s_smoke`. Set the source back to `off`.

## Restart with a hazard present

1. Tap **Disable watchdog**, turn the Panda plug on, and set
   `input_datetime.p1s_panda_off_since` to 16 hours ago and
   `input_datetime.p1s_panda_on_since` to 15 hours ago (as in R5 step 2). R5's rule
   sensor is now on, but gated.
2. Restart HA. About 1 min after the start, a **critical** "Printer watchdog is OFF"
   alert arrives, because a heater plug is on.
3. Tap **Enable watchdog**. R5 "on for 15.x h (cap 14 h)" trips at once, which shows
   that the clock survived the restart.

## Counters and maintenance

1. During any short real print, *Print hours* rises (about 0.02 h per minute).
   While the Panda draws power, *Panda heater hours* rises too.
2. Tap a maintenance task (e.g. *Firmware + notes*) and confirm. It shows OK, and
   its summary reads "0.0 / 30 d". For an hour-based task, `hours_at_service` now
   equals the counter.
3. Desiccant (time-based, 60 days): first set
   `input_datetime.p1s_ams_desiccant_last_done` to two days ago (so the step works
   even if the task was marked done in the last 24 h), then set
   `input_number.p1s_ams_desiccant_every_d` to **1** (0 means no limit). *AMS
   desiccant* turns due at once. Tap it and confirm: it shows OK with "0.0 / 1 d".
   No phone note is sent for maintenance.

## Finish

1. **Restart HA** (Settings → System → Restart). Every `p1s_*` limit returns to the
   repo value. Spot-check `p1s_panda_max_temp` 65, `p1s_idle_minutes` 20,
   `p1s_data_lost_minutes` 5, `p1s_overrun_minutes` 60 and `p1s_ams_desiccant_every_d` 60.
2. Check that **Watchdog enabled** is still on after the restart (it is restored),
   that both *trip latched* tiles are off (Reset trips if not), and that *Panda
   without telemetry* is off.
3. Unblock anything still blocked in UniFi, and switch the bed preheat off.
4. Mark each maintenance task done once at its real state, so each one counts from
   its real last service (until then every task counts from the first deploy).
5. Note the date and the result of each test in the vault TODO (section 3D printer).

## Rollback

- **Stop the watchdog acting:** tap **Disable watchdog**. R2–R6 stop, but R1, R7
  and the latches still act, and a critical alert reminds you while a heater is on.
  To stop everything, disable the `P1S watchdog evaluator` and `P1S latch` automations.
- **Remove the whole package:** delete `printer.yaml` and the `printer` view in a
  PR. `pre_deploy` (`cp -f`) never deletes, so also remove
  `/opt/kdk-lab/home-assistant/config/packages/printer.yaml` on kdk-dkr-02, restart
  HA, and prune the orphan entities ([housekeeping](home-assistant-housekeeping.md)).
