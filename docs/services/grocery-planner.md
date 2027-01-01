---
title: grocery-planner — weekly meal-plan + shopping-list builder
host: kdk-dkr-01
stack: grocery-planner
tier: apps
status: new
storage: yes
secrets: [dashboard-tandoor-rw, vikunja-api-rw]
updated: 2026-12-29
tags: [homelab/stack, tier/apps, status/new, tandoor, grocery]
---

# grocery-planner — weekly meal-plan + shopping-list builder

A one-shot on [[kdk-dkr-01]] that turns the owner's meal rules into next week's
[[tandoor|Tandoor]] meal plan and a two-store shopping list, then raises one
combined [[dashboard|Vikunja]] approval task (paged to the phone by
[[home-assistant|Home Assistant]], the [approval contract](../runbooks/approval-tasks.md)).
It is **Tandoor-driven, human-submitted**: everything up to the store's front
door is automated; a person does the final order at New Pi (Saturday delivery)
and Target (Drive Up). There is no New Pi / Target ordering API, by design. The
plan page lives in the dashboard mealplan sidecar at `home.kmkdp.com/meal/groceries`.

**Related:** [[tandoor]] · [[dashboard]] · [[home-assistant]] · [grocery-planner runbook](../runbooks/grocery-planner.md) · [approval tasks](../runbooks/approval-tasks.md) · [recipe candidates](../reference/grocery-recipe-candidates.md)

## At a glance

| Field | Value |
|---|---|
| Runs | `grocery-weekly` Tue 18:03 (plan + list + task); `grocery-weekly-poll` Thu 07:05, 12:05, 17:05 (apply the decision; later passes catch a late decision, repeats are no-ops). Both: procedure → stack (deploy=false, destroy_before_deploy) on [[kdk-dkr-01]] |
| Image | `kdk/grocery-planner:latest` built locally (`auto_pull=false`, `run_build=true`) from `python:3.12.16-slim` + requests + pyyaml, uid 1000, read-only rootfs, no caps, 256 MB, one-shot |
| Output | stdout JSON lines, also pushed straight to Loki by the job (`{job="grocery-planner", container="grocery-planner"|"grocery-planner-poll"}`; the host Alloy also ships a `{job="docker"}` copy since 2026-12-29, so select by `job=`); the page `home.kmkdp.com/meal/groceries`; a Vikunja approval task |
| Secrets | `dashboard-tandoor-rw` (the sidecar's Tandoor account), `vikunja-api-rw` (approval task) — op-injected into `.env.op` and **appended** to the `.env` Komodo writes from the stack `environment` (`GROCERY_MODE`/`GROCERY_POLL`/`GROCERY_SUFFIX`); overwriting `.env` drops those |
| Storage | `/opt/kdk-lab/dashboard/pantry/freezer.json` (+ `.bak` = the owner's last Pantry tap, `.prebuild` = before the last reservation, `.freezer.lock`): the freezer inventory, shared read-write with the dashboard sidecar (Pantry tab); seed `stacks/grocery-planner/freezer-seed.json` |
| Blast radius | writes Tandoor meal-plan + shopping-list entries and one Vikunja task, and decrements the freezer counts it reserves; never orders or pays |

## How a week flows

1. **Tuesday 18:03** — `grocery-weekly` picks the season by date (Spring Mar–May,
   Summer Jun–Aug, Fall Sep–Nov, Winter Dec–Feb) and generates **5 dinners**
   (owner 2026-11-11; Sunday to Thursday, `proteins.off_nights` Friday + Saturday
   are leftovers / eat out and get no entry) for the plan week (Sun→Sat) after
   the Saturday delivery: Sunday fish + **1 chicken breast + 1 ground beef + 1
   flex + 1 steak** (fish variant salmon/tuna by ISO-week parity). The **flex**
   dinner alternates pork chop / chicken breast by week; ground-beef dishes vary
   (no repeat, ≤1 Asian-style); feta rides on the weekend eggs. **Every other
   week (parity A) a Wednesday slow-cooker roast replaces the ground-beef
   dinner** (`roast_night`, owner decision), with its leftovers planned as
   **Thursday lunch** (no extra beef).
   It also plans a rotating veg side per dinner (no repeats) **unless the main
   already holds a vegetable** (`sides.vegetables`, matched on the main's Tandoor
   ingredient foods; a `never_buy` vegetable does not count), a **brown-rice
   microwave-packet side** next to every main served over rice (`rice`: the
   `serve-with-rice` keyword, else a "cooked rice" ingredient or a step naming
   rice; `no-rice-side` opts a recipe out), **2 lunch preps at 4 servings**: one
   on **Sunday** (note "lunch (Sunday prep, during dinner)", feeds Mon + Tue), one
   on **Thursday** (feeds Fri + Sat). Wednesday and Thursday lunch are
   **leftovers**: a dinner whose recipe carries the `lunch-friendly` keyword
   (chicken stir fry, chicken sheet pan, chicken orzo) is planned at 4 servings
   the night before and the next day's Lunch is a leftover entry of it (no
   addshopping); on a roast week the roast covers Thursday. 6 lunch days x 2 =
   12 = 4 + 4 + 2 + 2; a day nothing covers goes to the prep before it
   (`lunch_gap`). One snack entry ("Snacks to buy"; `snacks.prep_enabled` brings
   "Snack prep" back), the weekly staples as
   Breakfast, the snack as the **Snack** meal type. Before planning,
   the build creates anything missing that it needs (Snack meal type, the rice
   keywords, the `lunch-friendly` keyword on `lunches.leftovers.recipes`, the
   "Brown Rice (microwave packet)" recipe from `recipes/fixed.yaml`; a no-op
   once done). It writes the meal-plan entries
   (idempotent per week key `gp:<ISO week>`); materializes the shopping list via
   the native meal-plan add-to-shopping (2 servings; bulk dinners, roast and
   lunches 4; on-hand, pet and `never_buy` foods dropped); splits it by the store prefix of each food's supermarket
   category; and creates **one** combined Vikunja approval task
   (`APPROVALS-CHOICES: all / newpi / target`), **due Wednesday 20:00, reminder
   Wednesday noon** — New Pi needs 2–3 days' lead for the Saturday delivery, so
   the order must go in by Wednesday night.
2. **Wednesday** — HA pages the phone; the owner approves both, one store, or lets
   it lapse (nothing is marked bought). Target Drive Up has no lead time and is
   still ordered Friday night for the Saturday delivery, from the same list.
3. **Thursday 07:05** (again 12:05 and 17:05 if still undecided) —
   `grocery-weekly-poll` reads the decision into the Loki audit trail. On a
   single-store approval it **deletes this week's entries for the other store**
   (they are not being ordered, so they must not come back or be counted next
   week); each dropped food is listed in the `poll_applied` line. Approve both
   drops nothing; a skip leaves the list as it is. The owner opens
   `home.kmkdp.com/meal/groceries`: New Pi as a tap-to-tick checklist, Target with
   per-item `target.com` search links for the Drive Up cart, and a manual list
   with an add box. Ticks write `checked` back to Tandoor.
   The **Pantry** tab lists the on-hand pantry and stock-store foods ("used this
   week" first) with a "reorder" button that adds one recipe-less entry; the
   **Thaw** tab lists the week's freezer-stock meats with a move-to-the-fridge time
   and what the build reserved from the freezer. The Pantry tab's **Freezer**
   section holds the freezer counts the build plans from.
4. **Saturday** — New Pi delivers; Sunday is prep + the fresh-fish dinner (salmon
   keeps 1–2 days; tuna weeks have no timing constraint).

## Design decisions

- **Weekly volume + never_buy (owner 2026-11-11):** 5 dinners, 2 lunch preps,
  bulk dinners for the other lunches, one snack entry (see the flow above and
  the lunch arithmetic in `config.yaml` `lunches:`). `never_buy` (brussels
  sprouts, cabbage, red cabbage; substring of the food name) keeps recipe lines
  off every store list (`skipped_never_buy` on the `planned` event, hidden on
  the groceries page) and the kitchen page shows them struck through with a
  "skip" mark. `python -m grocery.cleanup --optional-review` lists optional /
  garnish / to-taste / never_buy lines in the planner's recipes; `--apply`
  deletes the clear-cut ones with a JSON backup per recipe. Runbook:
  [Weekly volume and never_buy](../runbooks/grocery-planner.md#weekly-volume-and-never_buy-2026-11-11).

- **Freezer inventory (2026-11-11):** one JSON file the owner keeps on the
  Pantry tab (Freezer section: −/+/set, fill-in and set-portions markers, add a
  cut (lb each required unless the unit is lb), "Order arrived" for the
  `standing_orders` (once per order per 12 h), undo = the owner's last tap only,
  never the build's reservation). Both writers share an flock. The build
  never plans a dinner/lunch the freezer is short for: a short slot takes
  another protein in stock (`freezer.fallback`: steak → ground beef → poultry →
  fish, `freezer_fallback`), and if nothing fits the dinner is left unplanned
  (`freezer_short_slot`, one more night off); the build never fails over it.
  It prefers the most-stocked cut,
  and decrements what it reserved (`freezer_reserved`). Fish is not counted
  (tuna and salmon are bought from New Pi as needed); a file row no
  `freezer.map` key points at is ignored (`freezer_unknown_cut`). O'Connell
  packages hold 2 breasts / 2 chops. Recipe foods map to cuts by `freezer.map` in
  `config.yaml`. The job's mount is read-write because the build writes the
  decrement; the rootfs stays read-only. No file = the plan as before. Runbook:
  [Freezer inventory](../runbooks/grocery-planner.md#freezer-inventory-pantry-tab-freezer-section).

- **Skip days:** `config.yaml` → `skip_days` (ISO dates, seeded empty; the
  owner fills it for holidays and travel): no dinner, no lunch prep and no
  leftovers on those days, and the lunch count shrinks with them. Runbook:
  [Skip days](../runbooks/grocery-planner.md#skip-days-holidays-travel).

- **Page route:** the page is added to the **dashboard mealplan sidecar** as
  `/groceries` (served at `home.kmkdp.com/meal/groceries`), not a new container.
  The sidecar already has the Tandoor allauth login, the CSRF/session handling,
  the Kodiak styling, and the Authelia ForwardAuth route; a separate `/groceries`
  router would duplicate all of it for no gain.
- **Poll strategy:** **scheduled passes** (`grocery-weekly-poll`, Thu 07:05 / 12:05 / 17:05), not a
  blocking wait. The approval is asynchronous and durable (the Vikunja task is
  the record), so the build pass exits immediately and the poll pass reads the
  outcome later. No long-lived container.
- **Failures page, re-runs go through Komodo (2026-12-29):** the Loki rule
  `GroceryWeeklySilent` (`stacks/loki/rules/grocery.yml`) warns when no weekly
  run has logged `task_created` for 172h (7 d 4 h: a missed Tuesday alerts that
  night; `skip` does not count, so a crash after the plan was written stays
  visible). The compose project
  name is the Komodo stack name (`name: grocery-weekly${GROCERY_SUFFIX:-}`), so
  a hand `docker compose` in a stack clone joins the project Komodo's
  destroy-before-deploy `down` cleans up. Until then it was `grocery-planner`:
  a hand `docker compose up` on 2026-11-11 (re-running the week the Renovate
  Python bump broke) left an exited `grocery-planner` container outside
  Komodo's project, and the Tuesday runs from 2026-11-17 to 2026-12-22 all
  failed on "container name already in use", unnoticed. Re-run a missed week
  with the Komodo `grocery-weekly` procedure (Run), never `docker compose up`.
  `deploy-changed` never deploys the two job stacks (destroy_before_deploy), in
  any state. Runbook: [Troubleshooting](../runbooks/grocery-planner.md#troubleshooting).
- **No Costco bulk run:** dropped 2026-11-04 (owner: it only ever listed one
  item). Costco-routed foods (Nurri shakes, the frozen-salmon fallback) are on
  no list; the weekly build covers New Pi + Target only. Costco is bought by
  hand.

## Recipes are real, imported, and scored

We do **not** write recipes. `recipes/candidates/*.yaml` holds real published
recipes per slot with the ratings read from each page's schema.org data. A
Bayesian score and a good/acceptable/rejected verdict come from `config.yaml`
(`grocery/scoring.py`); thresholds are calibrated for the **reachable** corpus
(Allrecipes is out of scope — it blocks bots with HTTP 402). The review table is
[recipe candidates](../reference/grocery-recipe-candidates.md). **The owner
approves picks** (`require_owner_approval`, on by default): the seed imports and
the generator use only `approved`/`owner_pick` candidates; `rejected_by_owner`
and `pending_owner_approval` are skipped. `exclude_ingredients` (radish, beet,
arugula) are rejected everywhere. The owner-run seed runs a **preflight** that
refuses to apply if any season is short of the hard weekly minimums (1 salmon +
1 tuna + 3 chicken + 2 ground beef + 1 pork + 1 steak + 1 roast + 2 lunches + ≥1
side; sides below 7 are reported, and the interim repeat rule covers them), then
imports each chosen recipe through Tandoor's URL import (`recipe-from-source`),
tags it, adds it to the season book, and routes its foods. Every write lands in
the **Mack House** space and the **"The Macks" household** (Tandoor 2.x shares
meal plans + shopping lists by household) — the job verifies both the active
space and household at login and fails loudly otherwise. Putting jmack + rach in
that household is a space-admin owner step (Space settings → Households). The fixed breakfast/snack feeders are seeded directly (not URL
imports), and the weekly run fails loudly if any is missing. See the
[runbook](../runbooks/grocery-planner.md).

## What it does not do

No store ordering/cart API (New Pi runs its own storefront; Target dropped
Instacart for Shipt and has no public consumer order API). Browser automation of
either store is a ToS breach and is not built. The job stops at an approved,
aisle-sorted list; a person submits the order.
