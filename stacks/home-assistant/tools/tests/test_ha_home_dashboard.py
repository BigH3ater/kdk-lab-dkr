"""Guards the Home dashboard (dashboards/home.yaml + home/) against the dashboard standard.

docs/reference/ha-dashboards.md: tab order, room order, no vacuum controls or Apple TV /
HomePod players in the room views (§3, §6), phone pop-ups and footer (§4), Systems
sections that are label-driven AND render (§5: the 2026.11 entities section strategy shows
only a "no criteria" note when entity_types is empty), and the Vacuums tab + vacuum map
subview (§6: rooms in run order, every room tap asks first, nothing links the retired
Roborock dashboard), and the Printer tab + phone #printer pop-up (§6: the watchdog switch,
heater plugs and trip latches are never toggled from Home; the watchdog changes only
through the confirmed buttons; the pop-up is read only).
"""

import json
import re
from pathlib import Path

import yaml

HA = Path(__file__).resolve().parents[2]
DASH = HA / "config" / "dashboards"
PLAN = HA / "tools" / "registry_plan.json"

# Phone is a normal icon-only tab after Printer (owner 2026-12-07: the Companion app
# cannot reach a hidden subview); the kiosk view is deferred until the wall tablets.
TABS = ["main", "basement", "systems", "vacuums", "printer", "phone"]
# Hidden subviews (not tabs) -> their back_path. The vacuum map is a panel view (one
# full-width map card), the only non-sections view.
SUBVIEWS = {"vacuum-map": "/home-controls/vacuums"}
# Vacuums tab Rooms: Miss Slave's daily run order (PR #649) -> helper key.
VACUUM_RUN_ORDER = [
    ("Laundry Room", "laundry_room"),
    ("Garage Entry", "garage"),
    ("Half Bath", "half_bath"),
    ("Kitchen", "kitchen"),
    ("Living Room", "living_room"),
    ("Hallway", "hallway"),
    ("Master Bedroom", "master_bedroom"),
    ("Master Closet", "master_closet"),
    ("Master Bathroom", "master_bathroom"),
    ("Full Bath", "full_bath"),
    ("Rachel's Office", "rachels_office"),
]
# Phone pop-ups that are not areas: hash -> name, footer entries after the rooms.
EXTRA_POPUPS = {"#vacuum": "Vacuum", "#printer": "Printer"}
ROOM_ORDER = {
    "main": [
        "Master Bedroom",
        "Living Room",
        "Kitchen",
        "Master Closet",
        "Master Bathroom",
        "Rachel's Office",
        "Spare Bedroom 1",
        "Full Bath",
        "Half Bath",
        "Laundry Room",
        "Entry",
        "Hallway",
        "Garage",
    ],
    "basement": [
        "Theater",
        "Guest Room",
        "Jacob's Office",
        "Basement Bathroom",
        "Mechanical Room",
    ],
}
PHONE_ORDER = (
    ["Theater", "Master Bedroom", "Living Room"]
    + [r for r in ROOM_ORDER["main"] if r not in ("Master Bedroom", "Living Room")]
    + ROOM_ORDER["basement"][1:]
)
# Ids owned by the vacuum session (§6) and players kept off dashboards until the voice pilot (§3).
VACUUM = re.compile(
    r"\b(vacuum\.\w+|input_button\.rr_\w+|input_boolean\.rr_\w+|\w+\.mr_slave\w*)"
)
MEDIA = re.compile(r"\b(media_player|remote)\.\w+")
ROOM_VIEWS = ("main", "basement", "phone")
COMMENT_RE = re.compile(r"(?:^|\s)#\s.*$", re.MULTILINE)  # YAML comments ("#" + space)


class _Loader(yaml.SafeLoader):
    pass


def _include(loader, node):
    path = Path(loader.name).parent / loader.construct_scalar(node)
    with path.open(encoding="utf-8") as f:
        return yaml.load(f, _Loader)  # SafeLoader subclass


_Loader.add_constructor("!include", _include)


def _home():
    with (DASH / "home.yaml").open(encoding="utf-8") as f:
        return yaml.load(f, _Loader)  # SafeLoader subclass


def _views():
    return {v["path"]: v for v in _home()["views"]}


def _headings(view):
    return [
        s["cards"][0]["heading"]
        for s in view["sections"]
        if s.get("cards") and s["cards"][0].get("type") == "heading"
    ]


def _in_order(seen, order):
    idx = [order.index(r) for r in seen]
    return idx == sorted(idx)


def test_view_order_and_tabs():
    views = _home()["views"]
    tabs = [v for v in views if not v.get("subview")]
    assert [v["path"] for v in tabs] == TABS  # every tab is reachable from the tab bar
    subs = {v["path"]: v for v in views if v.get("subview")}
    assert {p: v.get("back_path") for p, v in subs.items()} == SUBVIEWS
    for v in tabs:
        # HA shows a view with an icon as icon-only: the tabs read as words, Phone is
        # the one icon-only tab.
        if v["path"] == "phone":
            assert v["icon"] == "mdi:cellphone"
        else:
            assert "icon" not in v, v["path"]
        assert v["type"] == "sections", v["path"]
        assert v["theme"] == "Bernese", v["path"]
    # vacuum map: panel layout, Bernese (map-card-* vars ported from Kodiak, step 6)
    assert subs["vacuum-map"]["type"] == "panel"
    assert subs["vacuum-map"]["theme"] == "Bernese"


def test_bernese_carries_the_map_card_variables():
    themes = HA / "config" / "themes"
    kodiak = yaml.safe_load((themes / "kodiak.yaml").read_text(encoding="utf-8"))
    bernese = yaml.safe_load((themes / "bernese.yaml").read_text(encoding="utf-8"))
    want = {k for k in kodiak["Kodiak"]["modes"]["dark"] if k.startswith("map-card-")}
    have = {k for k in bernese["Bernese"]["modes"]["dark"] if k.startswith("map-card-")}
    assert want and want == have


def test_rooms_in_standard_order_one_section_each():
    views = _views()
    for path, order in ROOM_ORDER.items():
        seen = _headings(views[path])
        assert seen and set(seen) <= set(order), (path, seen)
        assert _in_order(seen, order), (path, seen)
        assert len(seen) == len(set(seen)), (path, seen)
        assert all(s.get("column_span") == 1 for s in views[path]["sections"]), path
        assert views[path]["dense_section_placement"] is False


def _without_vacuum_popup(view):
    """The phone view minus its #vacuum pop-up (the one place it may hold vacuum ids)."""
    view = dict(view)
    view["sections"] = [
        dict(s, cards=[c for c in s["cards"] if c.get("hash") not in EXTRA_POPUPS])
        for s in view["sections"]
    ]
    return view


def test_room_views_have_no_vacuum_or_media_controls():
    views = _views()
    for path in ROOM_VIEWS:
        text = yaml.safe_dump(_without_vacuum_popup(views[path]))
        assert VACUUM.findall(text) == [], path
        assert MEDIA.findall(text) == [], path


def test_phone_popups_match_area_ids_and_footer_is_last():
    phone = _views()["phone"]
    cards = [c for s in phone["sections"] for c in s["cards"]]
    areas = {
        a["name"]: a["area_id"]
        for a in json.loads(PLAN.read_text(encoding="utf-8"))["areas"]
    }
    popups = [c for c in cards if c.get("card_type") == "pop-up"]
    rooms = [p for p in popups if p["hash"] not in EXTRA_POPUPS]
    extras = [p for p in popups if p["hash"] in EXTRA_POPUPS]
    assert rooms
    for p in rooms:
        assert p["hash"] == "#" + areas[p["name"]].replace("_", "-"), p["name"]
    for p in extras:
        assert p["name"] == EXTRA_POPUPS[p["hash"]]
        assert p["name"] not in areas  # an extra pop-up never shadows an area
    assert [p["hash"] for p in extras] == list(EXTRA_POPUPS)
    assert popups == rooms + extras  # extra pop-ups after the rooms
    names = [p["name"] for p in rooms]
    assert _in_order(names, PHONE_ORDER), names
    buttons = [c["name"] for c in cards if c.get("card_type") == "button"]
    assert buttons == names  # room buttons; extras are reached from the footer
    footer = cards[-1]
    assert footer.get("card_type") == "horizontal-buttons-stack"
    links = [footer[f"{i}_link"] for i in range(1, len(popups) + 1)]
    assert links == [p["hash"] for p in popups]
    assert f"{len(popups) + 1}_link" not in footer  # no footer entry without a pop-up


def test_systems_sections_are_label_driven_and_render():
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    labelled = {}
    for e in plan["entities"]:
        for label in e.get("labels", []):
            labelled.setdefault(label, set()).add(
                (e.get("new_entity_id") or e["entity_id"]).split(".")[0]
            )
    sections = _views()["systems"]["sections"]
    seen = []
    for s in sections:
        st = s["strategy"]
        assert st["type"] == "entities"
        assert set(st["target"]) == {"label_id"}, st["title"]
        assert st["entity_types"], st["title"]  # empty -> frontend shows "no criteria"
        for label in st["target"]["label_id"]:
            seen.append(label)
            missing = labelled.get(label, set()) - set(st["entity_types"])
            assert not missing, (label, missing)
    assert seen == ["water", "air", "energy"]


def _cards(node):
    """Every card under a view, pop-up and stack contents included."""
    if isinstance(node, dict):
        if "type" in node and ("entity" in node or "cards" in node or "card" in node):
            yield node
        for v in node.values():
            yield from _cards(v)
    elif isinstance(node, list):
        for v in node:
            yield from _cards(v)


def test_button_cards_hide_state():
    """A button / input_button entity's state is its last-press time ("unknown" until
    pressed once), so a card for one never shows it."""
    hits = []
    for v in _home()["views"]:
        for c in _cards(v):
            entity = c.get("entity", "")
            if not isinstance(entity, str) or entity.split(".")[0] not in (
                "button",
                "input_button",
            ):
                continue
            if c["type"].startswith("custom:mushroom-"):
                ok = c.get("secondary_info") == "none"
            else:
                ok = c.get("show_state") is False or c.get("hide_state") is True
            if not ok:
                hits.append(f"{v['path']}: {entity}")
    assert hits == []


def _tap_press(card):
    """(button entity, has confirmation) for a perform-action input_button.press tap."""
    tap = card.get("tap_action") or {}
    if tap.get("perform_action") != "input_button.press":
        return None, False
    return tap["target"]["entity_id"], bool((tap.get("confirmation") or {}).get("text"))


def test_vacuums_rooms_in_run_order_and_every_clean_asks_first():
    vac = _views()["vacuums"]
    rooms = next(s for s in vac["sections"] if s["cards"][0].get("heading") == "Rooms")
    tiles = [c for c in rooms["cards"] if c["type"] == "custom:mushroom-template-card"]
    assert [(c["primary"], c["entity"]) for c in tiles] == [
        (name, f"sensor.rr_room_{key}_cleaned") for name, key in VACUUM_RUN_ORDER
    ]
    for c, (name, key) in zip(tiles, VACUUM_RUN_ORDER):
        assert _tap_press(c) == (f"input_button.rr_clean_{key}", True), name
        assert c["hold_action"] == {"action": "more-info"}, name
    # every input_button press anywhere on Home asks first (rooms, daily clean, dock)
    pressed = []
    for v in _home()["views"]:
        for c in _cards(v):
            target, confirmed = _tap_press(c)
            if target:
                pressed.append(target)
                assert confirmed, (v["path"], target)
    assert {"input_button.rr_daily_clean", "input_button.rr_return_dock"} <= set(
        pressed
    )
    # every action that starts a robot asks first (Mr Slave's Start card)
    starts = []
    for v in _home()["views"]:
        for path, action in _actions(v):
            if action.get("perform_action") in START_ACTIONS:
                starts.append(f"{v['path']}: {path}")
                assert (action.get("confirmation") or {}).get("text"), starts[-1]
    assert starts  # Mr Slave's Start is one


START_ACTIONS = ("vacuum.start", "vacuum.start_pause")


def _actions(node, path=""):
    """(where, action) for every *_action mapping under node (any card, any depth)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k.endswith("_action") and isinstance(v, dict):
                yield f"{path}.{k}", v
            yield from _actions(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _actions(v, f"{path}[{i}]")


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_no_bubble_card_toggles_a_vacuum():
    """Bubble's default button_type is switch: a pop-up header or button with a vacuum
    entity would start/stop it on one tap, with no confirmation."""
    hits = []
    for v in _home()["views"]:
        for c in _walk(v):
            if c.get("type") != "custom:bubble-card":
                continue
            if c.get("card_type") not in ("pop-up", "button"):
                continue
            if not str(c.get("entity", "")).startswith("vacuum."):
                continue
            if c.get("button_type", "switch") not in ("name", "state"):
                hits.append(f"{v['path']}: {c.get('hash') or c.get('name')}")
    assert hits == []


def test_vacuums_sections_and_alerts():
    vac = _views()["vacuums"]
    heads = [
        next(c["heading"] for c in s["cards"] if c.get("type") == "heading")
        for s in vac["sections"]
    ]
    assert heads == ["Miss Slave", "Rooms", "Alerts", "Maintenance"]
    robots = vac["sections"][0]["cards"]
    assert robots[0]["type"] == "custom:mushroom-chips-card"  # chip row on top
    assert "Mr Slave" in [c.get("heading") for c in robots]  # compact, under Miss Slave
    text = json.dumps(vac)
    for alert in (
        "offline",
        "Off the charger",
        "Dock error",
        "Mr Slave has an error",
        "Last run did not finish",
        "Paused to recharge",
        "h left",
        "Not cleaned for 2+ days",
    ):
        assert alert in text, alert


def test_no_roborock_vac_links_from_home():
    """The Roborock dashboard (/roborock-vac) was retired in step 7: nothing on Home may point at it.
    test_ha_shipped_config.test_retired_dashboards_stay_gone also covers comments."""
    hits = [
        p.relative_to(DASH).as_posix()
        for p in [DASH / "home.yaml", *sorted((DASH / "home").glob("*.yaml"))]
        if "/roborock-vac" in COMMENT_RE.sub("", p.read_text(encoding="utf-8"))
    ]
    assert hits == []


# --- Printer tab + phone #printer pop-up (owner decisions 2026-12-11) ---------------

# Never toggled from Home: one tap on any of these could leave a heater running with no
# watchdog, or clear a latch without "Reset trips". more-info is out too (it has a toggle).
PRINTER_LOCKED = {
    "input_boolean.p1s_watchdog_enabled",
    "switch.p1s_panda_plug",
    "switch.p1s_eibos_plug",
    "input_boolean.p1s_panda_tripped",
    "input_boolean.p1s_eibos_tripped",
}
# The only actions on Home that may change the watchdog: perform_action -> (target, text).
WATCHDOG_BUTTONS = {
    "Enable watchdog": (
        "input_boolean.turn_on",
        "input_boolean.p1s_watchdog_enabled",
        "Enable the watchdog? Only after every runbook test passed.",
    ),
    "Disable watchdog": (
        "input_boolean.turn_off",
        "input_boolean.p1s_watchdog_enabled",
        "Disable the watchdog? R2-R6 stop acting and your phone gets a critical alert while a heater is on.",
    ),
    "Reset trips": (
        "input_button.press",
        "input_button.p1s_reset_trip",
        "Reset the latched trips? Only after you found the cause. The plugs stay off until someone turns them on.",
    ),
}
NONE = {"action": "none"}
LOCKED_RE = re.compile("|".join(re.escape(e) + r"\b" for e in sorted(PRINTER_LOCKED)))
# The only actions on Home that may name a locked id, compared as whole mappings.
ALLOWED_LOCKED_ACTIONS = [
    {
        "action": "perform-action",
        "perform_action": service,
        "target": {"entity_id": target},
        "confirmation": {"text": text},
    }
    for service, target, text in WATCHDOG_BUTTONS.values()
    if target in PRINTER_LOCKED
]
CARD_ACTIONS = ("tap_action", "hold_action", "double_tap_action")
ICON_ACTIONS = ("icon_tap_action", "icon_hold_action", "icon_double_tap_action")
# Mushroom 5.3.0 template card and the native tile default icon_tap_action to toggle for
# these domains (checked in the installed bundles 2026-12-18), press for buttons.
ICON_TOGGLES = ("fan", "input_boolean", "light", "switch", "group", "automation",
                "humidifier", "valve", "button", "input_button", "scene")
PRINTING = ["prepare", "running", "pause"]


def _printer_popup():
    phone = _views()["phone"]
    return next(
        c for s in phone["sections"] for c in s["cards"] if c.get("hash") == "#printer"
    )


def _entity_cards(node):
    """Cards, chips and badges with an entity (visibility / conditional conditions excluded)."""
    for n in _walk(node):
        if "entity" in n and "condition" not in n:
            yield n


def _targets(action):
    ids = (action.get("target") or {}).get("entity_id") or []
    return [ids] if isinstance(ids, str) else list(ids)


def test_printer_tab_sections_in_order():
    printer = _views()["printer"]
    assert _headings(printer) == ["Now printing", "AMS", "Watchdog", "Maintenance"]
    now = printer["sections"][0]["cards"]
    # the latched-trip alert sits at the top, shown only while a latch is on
    alert = next(c for c in now if c["type"] == "markdown")
    assert now.index(alert) < [c["type"] for c in now].index("picture-entity")
    shown_on = {
        c["entity"] for c in alert["visibility"][0]["conditions"] if c["state"] == "on"
    }
    assert shown_on == {"input_boolean.p1s_panda_tripped", "input_boolean.p1s_eibos_tripped"}
    # HMS errors only while on; the minimal status card (no print controls)
    hms = next(c for c in now if c.get("entity", "").endswith("_hms_errors"))
    assert hms["visibility"] == [
        {"condition": "state", "entity": hms["entity"], "state": "on"}
    ]
    status = next(c for c in now if c["type"] == "custom:ha-bambulab-print_status-card")
    assert status["style"] == "minimal"
    for name in ("Time left", "Ends", "Layer", "Stage"):
        card = next(c for c in now if c.get("name") == name)
        assert card["visibility"][0]["state"] == PRINTING, name
    # AMS: both units on the ams card, AMS 1 humidity stays off the page (EIBOS lid)
    ams = printer["sections"][1]["cards"]
    assert [c["type"] for c in ams].count("custom:ha-bambulab-ams-card") == 2
    assert "ams_1_humidity" not in json.dumps(printer)


# Keys whose string values are display text or templates (markdown, Mushroom templates):
# a locked id there is read, never acted on.
TEXT_KEYS = {"content", "primary", "secondary", "badge_text", "badge_icon", "badge_color",
             "color", "icon", "icon_color", "picture", "name"}


def _locked_hits(node, path, under_entities=False):
    """Every place a locked id appears outside the allowed contexts: (a) `entity` of a
    card/chip/badge whose tap, hold, double-tap and icon actions are all none (no tile,
    no Bubble card, not an entities-card row), (b) visibility / conditional conditions,
    (c) display text and templates (TEXT_KEYS), (d) a confirmed watchdog on/off action."""
    hits = []
    if isinstance(node, dict):
        if node in ALLOWED_LOCKED_ACTIONS or "condition" in node:
            return hits
        if node.get("entity") in PRINTER_LOCKED:
            where = f"{path}: {node.get('type')} {node['entity']}"
            if under_entities:
                hits.append(f"{where}: entities row (rows toggle)")
            if node.get("type") in ("tile", "custom:bubble-card"):
                hits.append(f"{where}: card type")
            for k in CARD_ACTIONS + ICON_ACTIONS:
                if (k in CARD_ACTIONS or k in node or node.get("type") ==
                        "custom:mushroom-template-card") and node.get(k) != NONE:
                    hits.append(f"{where}: {k}={node.get(k)}")
        for k, v in node.items():
            if k == "entity" and v in PRINTER_LOCKED:
                continue  # checked above
            if k in ("conditions", "visibility"):
                continue  # (b), legacy chip conditions included
            if k in TEXT_KEYS and isinstance(v, str):
                continue  # (c)
            hits += _locked_hits(v, f"{path}.{k}", under_entities=k == "entities")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            hits += _locked_hits(v, f"{path}[{i}]", under_entities)
    elif isinstance(node, str) and LOCKED_RE.search(node):
        hits.append(f"{path}: {node[:80]}")
    return hits


def test_printer_locked_entities_never_toggle():
    """Watchdog switch, heater plugs and trip latches may appear on Home only as
    state-only cards, in conditions, in display text, or in the confirmed watchdog
    buttons. Anything else (an action in data / service_data / target, an entities-card
    call-service row, a picture-elements service-button, a Bubble `N_entity`) fails."""
    hits = []
    for v in _home()["views"]:
        hits += _locked_hits(v, v["path"])
        if v["path"] == "printer":
            hits += [f"printer{w}: one-tap toggle" for w, a in _actions(v)
                     if a.get("action") == "toggle"]
    assert hits == []


def test_printer_watchdog_buttons_ask_first():
    """Enable / Disable watchdog and Reset trips exist once each, with their exact
    action, target and confirmation text, and nothing else on the card can act."""
    cards = [c for s in _views()["printer"]["sections"] for c in s["cards"]]
    # by action: each confirmed watchdog action exists exactly once on all of Home
    for allowed in ALLOWED_LOCKED_ACTIONS + [{
        "action": "perform-action",
        "perform_action": WATCHDOG_BUTTONS["Reset trips"][0],
        "target": {"entity_id": WATCHDOG_BUTTONS["Reset trips"][1]},
        "confirmation": {"text": WATCHDOG_BUTTONS["Reset trips"][2]},
    }]:
        n = sum(a == allowed for v in _home()["views"] for _, a in _actions(v))
        assert n == 1, (allowed["perform_action"], n)
    for name, (service, target, text) in WATCHDOG_BUTTONS.items():
        found = [c for c in cards if c.get("primary") == name or c.get("name") == name]
        assert len(found) == 1, name
        card = found[0]
        assert "entity" not in card, name  # no icon action can fall back to a toggle
        tap = card["tap_action"]
        assert tap["action"] == "perform-action", name
        assert tap["perform_action"] == service, name
        assert _targets(tap) == [target], name
        assert tap["confirmation"]["text"] == text, name
        assert card["hold_action"] == NONE and card["double_tap_action"] == NONE, name
    # Panda without telemetry: toggles only after a confirmation, the icon does nothing
    tel = [c for c in cards if c.get("entity") == "input_boolean.p1s_panda_without_telemetry"]
    assert len(tel) == 1
    tap = tel[0]["tap_action"]
    assert tap["perform_action"] == "input_boolean.toggle"
    assert _targets(tap) == ["input_boolean.p1s_panda_without_telemetry"]
    assert tap["confirmation"]["text"]
    for k in ("hold_action", "double_tap_action") + ICON_ACTIONS:
        assert tel[0][k] == NONE, k


def test_printer_icon_taps_are_explicit():
    """On the Printer tab and the #printer pop-up, a tile or Mushroom template card whose
    entity's domain defaults the icon tap to toggle/press must set icon_tap_action."""
    hits = []
    for name, node in (("printer", _views()["printer"]), ("#printer", _printer_popup())):
        for c in _walk(node):
            if c.get("type") not in ("tile", "custom:mushroom-template-card"):
                continue
            domain = str(c.get("entity", "")).split(".")[0]
            if domain in ICON_TOGGLES and "icon_tap_action" not in c:
                hits.append(f"{name}: {c['entity']}")
    assert hits == []


def test_phone_printer_popup_is_read_only():
    """#printer: no pop-up entity (Bubble's default switch header), every card's tap,
    hold and double-tap is none, the only other action is the link to the Printer tab,
    and it shows the trip and HMS alerts, camera, status, progress and time left."""
    pop = _printer_popup()
    assert pop["button_type"] == "name" and "entity" not in pop
    actions = list(_actions(pop["cards"]))
    assert actions
    for where, action in actions:
        if action.get("action") == "navigate":
            assert action["navigation_path"] == "/home-controls/printer", where
        else:
            assert action == NONE, where
    for c in _entity_cards(pop["cards"]):
        if c.get("type") != "custom:bubble-card":
            for k in CARD_ACTIONS:
                assert c.get(k) == NONE, (c["entity"], k)
    text = json.dumps(pop)
    for eid in (
        "input_boolean.p1s_panda_tripped",
        "input_boolean.p1s_eibos_tripped",
        "binary_sensor.p1s_01p09c470401525_hms_errors",
        "camera.p1s_01p09c470401525_camera",
        "sensor.p1s_01p09c470401525_print_status",
        "sensor.p1s_01p09c470401525_print_progress",
        "sensor.p1s_01p09c470401525_remaining_time",
    ):
        assert eid in text, eid
    assert "perform_action" not in text and '"toggle"' not in text
