"""Offline tests for ha_registry.py: plan validation, ordering and rollback, no live HA."""
import copy
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import ha_registry as hr

PLAN = json.loads((TOOLS / "registry_plan.json").read_text(encoding="utf-8"))


def mini_plan():
    return {
        "floors": [{"floor_id": "main", "name": "Main", "level": 0}],
        "labels": [{"label_id": "air", "name": "Air"}],
        "areas": [
            {"area_id": "living_room", "name": "Living Room", "floor_id": "main",
             "temperature_entity_id": "sensor.living_room_thermostat_temperature"},
            {"area_id": "rachels_office", "name": "Rachel's Office", "create_as": "Rachels Office", "floor_id": "main"},
        ],
        "delete_areas": ["rachel_s_office"],
        "delete_config_entries": [{"entry_id": "e_dead", "domain": "apple_tv", "title": "Kitchen"}],
        "delete_scripts": [],
        "devices": [{"device_id": "dev_printer", "area_id": "rachels_office", "name_by_user": "Rachel's Office Printer"}],
        "entities": [{"entity_id": "sensor.t9_thermostat_current_temperature",
                      "new_entity_id": "sensor.living_room_thermostat_temperature", "labels": ["air"]}],
        "homekit": {"entry_id": "hk"},
    }


def mini_snap():
    return {
        "floors": [], "labels": [],
        "areas": [{"area_id": "living_room", "name": "Living Room", "floor_id": None},
                  {"area_id": "rachel_s_office", "name": "Rachel's Office", "floor_id": None}],
        "devices": [{"id": "dev_printer", "name": "DCP", "name_by_user": None, "area_id": "rachel_s_office",
                     "labels": [], "config_entries": ["e_brother"]},
                    {"id": "dev_dead", "name": "Kitchen", "name_by_user": None, "area_id": "rachel_s_office",
                     "labels": [], "config_entries": ["e_dead"]}],
        "entities": [{"id": "u1", "entity_id": "sensor.t9_thermostat_current_temperature", "platform": "homekit_controller",
                      "labels": [], "name": None, "config_entry_id": "e_t9"},
                     {"id": "u2", "entity_id": "media_player.kitchen", "platform": "apple_tv", "labels": [],
                      "config_entry_id": "e_dead"}],
        "config_entries": [{"entry_id": "e_dead", "domain": "apple_tv", "title": "Kitchen"}],
        "state_ids": ["sensor.t9_thermostat_current_temperature"],
        "homekit": {"include": ["sensor.t9_thermostat_current_temperature"]},
        "scripts": {},
    }


def test_happy_path_order_and_counts():
    ops, errs = hr.build_ops(mini_plan(), mini_snap())
    assert errs == []
    kinds = [o["op"] for o in ops]
    # floors/labels before areas, deletes of entries before device/entity work, area delete before the final rename
    assert kinds.index("floor_create") < kinds.index("area_create") < kinds.index("entry_delete") < kinds.index("device_update")
    assert kinds.index("entity_update") < kinds.index("homekit_include") < kinds.index("area_delete")
    final = [o for o in ops if o.get("final")]
    assert {"area_id": "rachels_office", "name": "Rachel's Office"} in [o["args"] for o in final]
    assert kinds.index("area_delete") < ops.index(final[0])
    hk = next(o for o in ops if o["op"] == "homekit_include")
    assert hk["args"]["entities"] == ["sensor.living_room_thermostat_temperature"]


def test_dead_device_does_not_block_area_delete():
    """dev_dead sits in rachel_s_office but leaves with its config entry."""
    _, errs = hr.build_ops(mini_plan(), mini_snap())
    assert not [e for e in errs if "still has members" in e]


def test_area_delete_guard():
    plan = mini_plan()
    plan["delete_config_entries"] = []
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("rachel_s_office still has members" in e for e in errs)


def test_target_collision_and_missing():
    snap = mini_snap()
    snap["state_ids"].append("sensor.living_room_thermostat_temperature")
    _, errs = hr.build_ops(mini_plan(), snap)
    assert any("target id already exists" in e for e in errs)
    plan = mini_plan()
    plan["entities"][0]["entity_id"] = "sensor.nope"
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("sensor.nope not found" in e for e in errs)


def test_apostrophe_area_needs_create_as():
    plan = mini_plan()
    del plan["areas"][1]["create_as"]
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("gives id rachel_s_office" in e for e in errs)


def test_protected_ids_refused():
    plan = mini_plan()
    plan["entities"].append({"entity_id": "vacuum.mr_slave_2", "new_entity_id": "vacuum.hallway_vacuum"})
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("protected" in e for e in errs)


def test_idempotent_after_apply():
    """A second plan against the post-apply state is empty."""
    snap = mini_snap()
    after = copy.deepcopy(snap)
    after["floors"] = [{"floor_id": "main", "name": "Main"}]
    after["labels"] = [{"label_id": "air", "name": "Air"}]
    after["areas"] = [{"area_id": "living_room", "name": "Living Room", "floor_id": "main",
                       "temperature_entity_id": "sensor.living_room_thermostat_temperature"},
                      {"area_id": "rachels_office", "name": "Rachel's Office", "floor_id": "main"}]
    after["devices"] = [{"id": "dev_printer", "name": "DCP", "name_by_user": "Rachel's Office Printer",
                         "area_id": "rachels_office", "labels": [], "config_entries": ["e_brother"]}]
    after["entities"] = [{"id": "u1", "entity_id": "sensor.living_room_thermostat_temperature",
                          "platform": "homekit_controller", "labels": ["air"], "name": None}]
    after["config_entries"] = []
    after["homekit"] = {"include": ["sensor.living_room_thermostat_temperature"]}
    ops, errs = hr.build_ops(mini_plan(), after)
    assert errs == [] and ops == []


def test_rollback_restores_snapshot():
    snap = mini_snap()
    live = copy.deepcopy(snap)
    live["entities"][0]["entity_id"] = "sensor.living_room_thermostat_temperature"
    live["entities"][0]["labels"] = ["air"]
    live["devices"][0]["area_id"] = "rachels_office"
    live["areas"] = [snap["areas"][0], {"area_id": "rachels_office", "name": "Rachel's Office"}]
    live["labels"] = [{"label_id": "air"}]
    live["floors"] = [{"floor_id": "main"}]
    ops = hr.rollback_ops(mini_plan(), snap, live)
    kinds = [o["op"] for o in ops]
    assert kinds[0] == "area_create" and ops[0]["expect_id"] == "rachel_s_office"
    ent = next(o for o in ops if o["op"] == "entity_update")
    assert ent["args"]["new_entity_id"] == "sensor.t9_thermostat_current_temperature" and ent["args"]["labels"] == []
    assert {"op": "area_delete", "args": {"area_id": "rachels_office"}} in ops
    assert "label_delete" in kinds and "floor_delete" in kinds


def test_shipped_plan_is_consistent():
    """The committed plan: valid ids, no duplicates, nothing out of scope, slugs line up."""
    news = [p["new_entity_id"] for p in PLAN["entities"] if p.get("new_entity_id")]
    olds = [p["entity_id"] for p in PLAN["entities"]]
    assert len(news) == len(set(news)) and len(olds) == len(set(olds))
    assert not set(news) & set(olds)
    for n in news:
        assert hr.re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", n) and not hr.re.search(r"0x[0-9a-f]{6}|(?<!_light)(?<![0-9])_2$|bosch|apple|homepod|t9_|dcp_", n), n
        assert not hr.PROTECTED_ID.search(n)
    for a in PLAN["areas"]:
        assert hr.slugify(a.get("create_as", a["name"])) == a["area_id"]
    assert not {a["area_id"] for a in PLAN["areas"]} & set(PLAN["delete_areas"])
    labels = {lb["label_id"] for lb in PLAN["labels"]}
    for p in PLAN["entities"] + PLAN["devices"]:
        assert set(p.get("labels", [])) <= labels


def test_repo_has_no_renamed_ids():
    """Every repo reference moved in the same PR as the registry plan."""
    assert hr.repo_refs(PLAN, TOOLS.parents[2]) == []
