"""Offline tests for ha_registry.py: plan validation, ordering, simulation, rollback, HomeKit flow. No live HA."""
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import ha_registry as hr

PLAN = json.loads((TOOLS / "registry_plan.json").read_text(encoding="utf-8"))
OLD_T9 = "sensor.t9_thermostat_current_temperature"
NEW_T9 = "sensor.living_room_thermostat_temperature"


def mini_plan():
    return {
        "floors": [{"floor_id": "main", "name": "Main", "level": 0}],
        "labels": [{"label_id": "air", "name": "Air"}],
        "areas": [
            {"area_id": "living_room", "name": "Living Room", "floor_id": "main", "temperature_entity_id": NEW_T9},
            {"area_id": "rachels_office", "name": "Rachel's Office", "create_as": "Rachels Office", "floor_id": "main"},
        ],
        "delete_areas": ["rachel_s_office"],
        "delete_config_entries": [{"entry_id": "e_dead", "domain": "apple_tv", "title": "Kitchen"}],
        "delete_scripts": [],
        "devices": [{"device_id": "dev_printer", "area_id": "rachels_office", "name_by_user": "Rachel's Office Printer"}],
        "entities": [{"entity_id": OLD_T9, "new_entity_id": NEW_T9, "labels": ["air"]}],
        "homekit": {"entry_id": "hk", "include_before": [OLD_T9, "fan.kept"], "include_after": [NEW_T9, "fan.kept"]},
    }


def area(aid, name, **kw):
    return {"area_id": aid, "name": name, "floor_id": None, "aliases": [], "labels": [], "icon": None,
            "picture": None, "temperature_entity_id": None, "humidity_entity_id": None, **kw}


def mini_snap():
    return {
        "floors": [], "labels": [],
        "areas": [area("living_room", "Living Room"), area("rachel_s_office", "Rachel's Office", icon="mdi:desk")],
        "devices": [{"id": "dev_printer", "name": "DCP", "name_by_user": None, "area_id": "rachel_s_office",
                     "labels": [], "config_entries": ["e_brother"]},
                    {"id": "dev_dead", "name": "Kitchen", "name_by_user": None, "area_id": "rachel_s_office",
                     "labels": [], "config_entries": ["e_dead"]}],
        "entities": [{"id": "u1", "entity_id": OLD_T9, "platform": "homekit_controller", "labels": [], "name": None,
                      "config_entry_id": "e_t9", "area_id": None},
                     {"id": "u3", "entity_id": "fan.kept", "platform": "lutron_caseta", "labels": [], "name": None,
                      "config_entry_id": "e_lutron", "area_id": None},
                     {"id": "u2", "entity_id": "media_player.kitchen", "platform": "apple_tv", "labels": [],
                      "config_entry_id": "e_dead", "area_id": None}],
        "config_entries": [{"entry_id": "e_dead", "domain": "apple_tv", "title": "Kitchen"}],
        "state_ids": [OLD_T9, "fan.kept"],
        "homekit": {"include": [OLD_T9, "fan.kept"]},
        "scripts": {},
    }


def test_happy_path_order_and_simulation():
    ops, errs = hr.build_ops(mini_plan(), mini_snap())
    assert errs == []
    kinds = [o["op"] for o in ops]
    assert kinds.index("floor_create") < kinds.index("area_create") < kinds.index("entry_delete") < kinds.index("device_update")
    assert kinds.index("entity_update") < kinds.index("homekit_include") < kinds.index("area_delete")
    final = [o for o in ops if o.get("final")]
    assert {"area_id": "rachels_office", "name": "Rachel's Office"} in [o["args"] for o in final]
    assert kinds.index("area_delete") < ops.index(final[0])
    after = hr.simulate(mini_snap(), ops)  # no HA uniqueness refusal at any step
    assert after["homekit"]["include"] == [NEW_T9, "fan.kept"]
    assert {a["area_id"]: a["name"] for a in after["areas"]}["rachels_office"] == "Rachel's Office"


def test_dead_device_does_not_block_area_delete():
    _, errs = hr.build_ops(mini_plan(), mini_snap())
    assert not [e for e in errs if "still has members" in e]


def test_area_delete_guard():
    plan = mini_plan()
    plan["delete_config_entries"] = []
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("rachel_s_office still has members" in e for e in errs)


def test_target_collision_and_missing():
    snap = mini_snap()
    snap["state_ids"].append(NEW_T9)
    _, errs = hr.build_ops(mini_plan(), snap)
    assert any("target id already exists" in e for e in errs)
    plan = mini_plan()
    plan["entities"].append({"entity_id": "sensor.nope", "new_entity_id": "sensor.living_room_nope"})
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("sensor.nope not found" in e for e in errs)


def test_apostrophe_area_needs_create_as():
    plan = mini_plan()
    del plan["areas"][1]["create_as"]
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("gives id rachel_s_office" in e for e in errs)


def test_simulate_refuses_duplicate_names():
    with pytest.raises(ValueError, match="collides"):
        hr.simulate(mini_snap(), [{"op": "area_create", "expect_id": "livingroom", "args": {"name": "LivingRoom"}}])
    snap = mini_snap()
    snap["labels"] = [{"label_id": "air", "name": "Air"}]
    with pytest.raises(ValueError):
        hr.simulate(snap, [{"op": "label_create", "args": {"name": "AIR"}}])


def test_protected_ids_refused():
    plan = mini_plan()
    plan["entities"].append({"entity_id": "vacuum.mr_slave_2", "new_entity_id": "vacuum.hallway_vacuum"})
    _, errs = hr.build_ops(plan, mini_snap())
    assert any("protected" in e for e in errs)


def test_idempotent_after_apply():
    snap = mini_snap()
    ops, _ = hr.build_ops(mini_plan(), snap)
    after = hr.simulate(snap, ops)
    ops2, errs = hr.build_ops(mini_plan(), after)
    assert errs == [] and ops2 == []


def test_partial_apply_keeps_homekit_list():
    """Renames done, HomeKit not: HA's flow default has dropped the old id. The plan list must still be sent whole."""
    snap = mini_snap()
    ops, _ = hr.build_ops(mini_plan(), snap)
    done = ops[: [o["op"] for o in ops].index("homekit_include")]
    partial = hr.simulate(snap, done)
    partial["homekit"] = {"include": ["fan.kept"]}  # what the options flow shows now
    _, errs = hr.build_ops(mini_plan(), partial)
    assert any("partial apply" in e for e in errs)  # plain re-run refused
    ops2, errs2 = hr.build_ops(mini_plan(), partial, resume=True)
    assert errs2 == []
    hk = next(o for o in ops2 if o["op"] == "homekit_include")
    assert hk["args"]["entities"] == [NEW_T9, "fan.kept"]


def test_homekit_drift_refused():
    snap = mini_snap()
    snap["homekit"] = {"include": [OLD_T9, "fan.kept", "light.someone_added_this"]}
    _, errs = hr.build_ops(mini_plan(), snap)
    assert any("does not know" in e for e in errs)


def test_rollback_order_avoids_name_collisions():
    snap = mini_snap()
    ops, _ = hr.build_ops(mini_plan(), snap)
    live = hr.simulate(snap, ops)
    rb = hr.rollback_ops(mini_plan(), snap, live)
    kinds = [o["op"] for o in rb]
    # the new rachels_office ("Rachel's Office") goes before rachel_s_office is re-created with that name
    assert rb.index({"op": "area_delete", "args": {"area_id": "rachels_office"}}) < kinds.index("area_create")
    restored = hr.simulate(live, rb)
    assert {a["area_id"] for a in restored["areas"]} == {"living_room", "rachel_s_office"}
    assert next(a for a in restored["areas"] if a["area_id"] == "rachel_s_office")["icon"] == "mdi:desk"
    assert {e["entity_id"] for e in restored["entities"]} >= {OLD_T9, "fan.kept"}
    assert restored["homekit"]["include"] == [OLD_T9, "fan.kept"]
    assert restored["labels"] == [] and restored["floors"] == []


def synthetic_snapshot_from_plan():
    """A pre-apply snapshot in the live dry-run's shape, built from the committed plan (no real registry data)."""
    names = {"apple_tv_master_bedroom": "Apple TV Master Bedroom", "basement": "Basement", "bedroom": "Bedroom",
             "computer_room": "Computer Room", "datacenter": "Datacenter", "front_door": "Front Door",
             "rachel_s_office": "Rachel's Office", "living_room": "Living Room", "kitchen": "Kitchen",
             "master_bedroom": "Master Bedroom", "garage": "Garage", "theater": "Theater"}
    entries = {c["entry_id"]: c for c in PLAN["delete_config_entries"]}
    devices = [{"id": d["device_id"], "name": d["was"], "name_by_user": None, "area_id": "datacenter",
                "labels": [], "config_entries": ["e_live"], "identifiers": []} for d in PLAN["devices"]]
    devices += [{"id": f"dead_{k[:6]}", "name": v["title"], "name_by_user": None, "area_id": "basement",
                 "labels": [], "config_entries": [k], "identifiers": []} for k, v in entries.items()]
    ents = [{"id": f"u{i}", "entity_id": p["entity_id"], "platform": "mqtt", "labels": [],
             "name": "1" if "0x" in p["entity_id"] else None, "config_entry_id": "e_live", "area_id": None}
            for i, p in enumerate(PLAN["entities"])]
    before = PLAN["homekit"]["include_before"]
    known = {e["entity_id"] for e in ents}
    ents += [{"id": f"k{i}", "entity_id": e, "platform": "lutron_caseta", "labels": [], "name": None,
              "config_entry_id": "e_live", "area_id": None} for i, e in enumerate(before) if e not in known]
    return {"floors": [], "labels": [], "areas": [area(k, v) for k, v in names.items()], "devices": devices,
            "entities": ents,
            "config_entries": [{"entry_id": k, "domain": v["domain"], "title": v["title"]} for k, v in entries.items()],
            "state_ids": [e["entity_id"] for e in ents], "homekit": {"include": list(before)}, "scripts": {}}


def test_full_plan_apply_and_rollback_simulate_cleanly():
    snap = synthetic_snapshot_from_plan()
    ops, errs = hr.build_ops(PLAN, snap)
    assert errs == []
    live = hr.simulate(snap, ops)  # every apply step passes HA's uniqueness rules (areas, floors, labels, ids)
    assert len(live["areas"]) == len(PLAN["areas"])
    assert live["homekit"]["include"] == PLAN["homekit"]["include_after"]
    rb = hr.rollback_ops(PLAN, snap, live)
    back = hr.simulate(live, rb)  # and every rollback step does too
    assert sorted((a["area_id"], a["name"]) for a in back["areas"]) == sorted((a["area_id"], a["name"]) for a in snap["areas"])
    assert sorted(e["entity_id"] for e in back["entities"]) == sorted(e["entity_id"] for e in snap["entities"])
    assert back["homekit"]["include"] == PLAN["homekit"]["include_before"]
    assert back["floors"] == [] and back["labels"] == []


class FakeFlowHA:
    """Replays the live HA 2026.11.3 HomeKit options-flow shapes: init -> include (EntitySelector, no option
    list) -> climate (one Required field per climate entity) -> bridged_device_triggers (multi_select)."""

    def __init__(self, include):
        self.include, self.calls, self.step = include, [], 0

    def form(self, step, schema):
        return {"type": "form", "flow_id": "f1", "step_id": step, "data_schema": schema}

    def rest(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "DELETE":
            return None
        self.step += 1
        if self.step == 1:
            return self.form("init", [
                {"name": "mode", "required": True, "default": "bridge", "type": "select", "options": [["bridge", "bridge"]]},
                {"name": "include_exclude_mode", "required": True, "default": "include", "type": "select"},
                {"name": "domains", "required": True, "default": ["light", "sensor"], "type": "multi_select"}])
        if self.step == 2:
            return self.form("include", [{"name": "entities", "required": True, "default": self.include,
                                          "selector": {"entity": {"multiple": True, "include_entities": []}}}])
        if self.step == 3:
            return self.form("climate", [{"name": "Living Room Thermostat (climate.living_room_thermostat)",
                                          "required": True, "default": "automatic", "type": "select"}])
        if self.step == 4:
            return self.form("bridged_device_triggers", [{"name": "devices", "required": False, "default": ["dev1"],
                                                          "type": "multi_select", "options": {"dev1": "Hub"}}])
        return {"type": "create_entry"}


def test_homekit_dry_run_reads_and_aborts():
    ha = FakeFlowHA(["a.b"])
    r = hr.homekit_walk(ha, "hk")
    assert r == {"steps": [{"step": "init", "fields": ["mode", "include_exclude_mode", "domains"]},
                           {"step": "include", "fields": ["entities"]}], "include": ["a.b"], "saved": False}
    assert ha.calls[-1][0] == "DELETE"
    assert not any(c[2] and "entities" in c[2] for c in ha.calls)  # include never submitted


def test_homekit_apply_walks_every_step():
    ha = FakeFlowHA(["a.old"])
    r = hr.homekit_walk(ha, "hk", ["a.new", "b.c"], known_ids={"a.new", "b.c", "x.y"})
    assert r["saved"] is True
    assert [s["step"] for s in r["steps"][:-1]] == ["init", "include", "climate", "bridged_device_triggers"]
    assert ha.calls[1][2] == {"mode": "bridge", "include_exclude_mode": "include", "domains": ["light", "sensor"]}
    assert ha.calls[2][2] == {"entities": ["a.new", "b.c"]}
    assert ha.calls[3][2] == {"Living Room Thermostat (climate.living_room_thermostat)": "automatic"}
    assert ha.calls[4][2] == {"devices": ["dev1"]}  # stored bridged devices kept
    assert not any(c[0] == "DELETE" for c in ha.calls)


def test_homekit_apply_aborts_when_ids_not_in_registry():
    ha = FakeFlowHA(["a.old"])
    with pytest.raises(RuntimeError, match="nothing saved"):
        hr.homekit_walk(ha, "hk", ["a.new", "b.missing"], known_ids={"a.new"})
    assert ha.calls[-1][0] == "DELETE"
    assert len([c for c in ha.calls if c[0] == "POST"]) == 2  # flow start + init only; include never submitted


class FakeWS:
    def __init__(self, script):
        self.script, self.sent = list(script), []

    def send(self, obj):
        self.sent.append(obj)

    def recv(self):
        return self.script.pop(0)(self.sent[-1]) if callable(self.script[0]) else self.script.pop(0)


def fake_ha(script):
    ha = object.__new__(hr.HA)
    ha.ws, ha.write, ha.n, ha.events = FakeWS(script), True, 0, []
    return ha


def ev(sub, payload):
    return {"id": sub, "type": "event", "event": {"variables": {"trigger": {"payload": json.dumps(payload)}}}}


def ok(msg):
    return {"id": msg["id"], "type": "result", "success": True, "result": None}


def test_event_before_result_is_buffered():
    """The z2m response can overtake the call_service result; wait_event must still see it."""
    ha = fake_ha([ev(1, {"status": "ok"}), ok])
    ha.n = 1
    ha.call("call_service", domain="mqtt", service="publish", service_data={})
    assert json.loads(ha.wait_event(1)["variables"]["trigger"]["payload"]) == {"status": "ok"}


Z2M_PLAN = {"z2m": {"base_topic": "zigbee2mqtt", "renames": [
    {"ieee": "0xaaa", "from": "0xaaa", "to": "Kitchen North Shade"},
    {"ieee": "0xbbb", "from": "Theater 1", "to": "Theater Light 1"}]}}


def devices_result(names):
    def r(msg):
        return {"id": msg["id"], "type": "result", "success": True, "result": [
            {"id": k, "name": v, "identifiers": [["mqtt", f"zigbee2mqtt_{k}"]]} for k, v in names.items()]}
    return r


def test_z2m_rename_with_event_first():
    ha = fake_ha([devices_result({"0xaaa": "0xaaa", "0xbbb": "Theater 1"}), ok,
                  ev(2, {"status": "ok"}), ok, ev(2, {"status": "ok"}), ok])
    lines, errs = [], []
    assert hr.z2m_rename(ha, Z2M_PLAN, lines.append, errs.append) == 0
    assert errs == [] and len(lines) == 2
    published = [s for s in ha.ws.sent if s["type"] == "call_service"]
    assert json.loads(published[0]["service_data"]["payload"]) == {"from": "0xaaa", "to": "Kitchen North Shade",
                                                                   "homeassistant_rename": False}


def test_z2m_rerun_is_idempotent():
    """Second run: one device already renamed (skipped, nothing published), the other finishes."""
    ha = fake_ha([devices_result({"0xaaa": "Kitchen North Shade", "0xbbb": "Theater 1"}), ok,
                  ok, ev(2, {"status": "ok"})])
    lines, errs = [], []
    assert hr.z2m_rename(ha, Z2M_PLAN, lines.append, errs.append) == 0
    assert lines[0].startswith("already Kitchen North Shade")
    assert len([s for s in ha.ws.sent if s["type"] == "call_service"]) == 1


def test_z2m_real_error_fails_loudly():
    ha = fake_ha([devices_result({"0xaaa": "0xaaa"}), ok, ok,
                  ev(2, {"status": "error", "error": "friendly_name 'Kitchen North Shade' is already in use"})])
    plan = {"z2m": {"base_topic": "zigbee2mqtt", "renames": Z2M_PLAN["z2m"]["renames"][:1]}}
    errs = []
    assert hr.z2m_rename(ha, plan, lambda m: None, errs.append) == 1
    assert "FAILED 0xaaa" in errs[0]


def test_verify_checks_homekit():
    live = {"floors": [], "labels": [], "areas": [], "devices": [], "entities": [], "config_entries": [],
            "state_ids": [], "homekit": {"include": ["fan.kept"]}}
    errs = hr.verify(mini_plan(), live)
    assert any("HomeKit include differs" in e and NEW_T9 in e for e in errs)


def test_shipped_plan_is_consistent():
    news = [p["new_entity_id"] for p in PLAN["entities"] if p.get("new_entity_id")]
    olds = [p["entity_id"] for p in PLAN["entities"]]
    assert len(news) == len(set(news)) and len(olds) == len(set(olds))
    assert not set(news) & set(olds)
    for n in news:
        assert hr.re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", n), n
        assert not hr.re.search(r"0x[0-9a-f]{6}|(?<!_light)(?<![0-9])_2$|bosch|apple|homepod|t9_|dcp_", n), n
        assert not hr.PROTECTED_ID.search(n)
    for a in PLAN["areas"]:
        assert hr.slugify(a.get("create_as", a["name"])) == a["area_id"]
    assert not {a["area_id"] for a in PLAN["areas"]} & set(PLAN["delete_areas"])
    labels = {lb["label_id"] for lb in PLAN["labels"]}
    for p in PLAN["entities"] + PLAN["devices"]:
        assert set(p.get("labels", [])) <= labels
    before, after = hr.homekit_lists(PLAN)  # raises if include_after drifted from the renames
    assert len(before) == len(after) == 33


def test_repo_has_no_renamed_ids():
    root = TOOLS.parents[2]
    assert hr.repo_refs(PLAN, root) == []
    assert hr.repo_refs(PLAN, root / "stacks" / "..") == []  # tools/ excluded for any spelling of the root
