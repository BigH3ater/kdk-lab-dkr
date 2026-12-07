"""Guards the Home dashboard (dashboards/home.yaml + home/) against the dashboard standard.

docs/reference/ha-dashboards.md: tab order, room order, no vacuum controls or Apple TV /
HomePod players in the room views (§3, §6), phone pop-ups and footer (§4), and Systems
sections that are label-driven AND render (§5: the 2026.11 entities section strategy shows
only a "no criteria" note when entity_types is empty).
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
    assert [v["path"] for v in views] == TABS
    for v in views:
        assert not v.get("subview"), v[
            "path"
        ]  # every view is reachable from the tab bar
        # HA shows a view with an icon as icon-only: the new tabs read as words, Phone is
        # the one icon-only tab (Printer keeps whatever the printer session gave it).
        if v["path"] == "phone":
            assert v["icon"] == "mdi:cellphone"
        elif v["path"] != "printer":
            assert "icon" not in v, v["path"]
        if v["path"] != "printer":  # printer session owns that view, moved unchanged
            assert v["type"] == "sections", v["path"]
            assert v["theme"] == "Bernese", v["path"]


def test_rooms_in_standard_order_one_section_each():
    views = _views()
    for path, order in ROOM_ORDER.items():
        seen = _headings(views[path])
        assert seen and set(seen) <= set(order), (path, seen)
        assert _in_order(seen, order), (path, seen)
        assert len(seen) == len(set(seen)), (path, seen)
        assert all(s.get("column_span") == 1 for s in views[path]["sections"]), path
        assert views[path]["dense_section_placement"] is False


def test_room_views_have_no_vacuum_or_media_controls():
    views = _views()
    for path in ROOM_VIEWS:
        text = yaml.safe_dump(views[path])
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
    assert popups
    for p in popups:
        assert p["hash"] == "#" + areas[p["name"]].replace("_", "-"), p["name"]
    names = [p["name"] for p in popups]
    assert _in_order(names, PHONE_ORDER), names
    buttons = [c["name"] for c in cards if c.get("card_type") == "button"]
    assert buttons == names
    footer = cards[-1]
    assert footer.get("card_type") == "horizontal-buttons-stack"
    links = [footer[f"{i}_link"] for i in range(1, len(names) + 1)]
    assert links == [p["hash"] for p in popups]
    assert f"{len(names) + 1}_link" not in footer  # no footer entry without a pop-up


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
