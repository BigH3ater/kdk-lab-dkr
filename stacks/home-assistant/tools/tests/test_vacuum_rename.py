"""Vacuum id rename (owner decisions 2026-12-11): vacuum_plan.json and the `helpers` steps of
ha_registry.py, plus the guard that the old ids never come back. No live HA.

- Mr Slave drops HA's `_2` suffix (vacuum.mr_slave_2 -> vacuum.mr_slave, ...), registry renames
  through `apply`; his devices lose the dot ("Mr. Slave" -> "Mr Slave").
- rr_* helpers keep the prefix; three room keys follow the area ids:
  garage_entrance -> garage, master_bedroom_closet -> master_closet, bathroom_1 -> full_bath.
  Those are YAML keys, so they change id on deploy (`helpers save/restore/cleanup`).
"""
import datetime
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
import ha_registry as hr

PLAN = json.loads((TOOLS / "vacuum_plan.json").read_text(encoding="utf-8"))
AREAS = {a["area_id"] for a in json.loads((TOOLS / "registry_plan.json").read_text(encoding="utf-8"))["areas"]}
CHI = ZoneInfo("America/Chicago")
KEYS = {"garage_entrance": "garage", "master_bedroom_closet": "master_closet", "bathroom_1": "full_bath"}

# The only files allowed to name the old ids: this plan and this test.
ALLOWED = {"stacks/home-assistant/tools/vacuum_plan.json", "stacks/home-assistant/tools/tests/test_vacuum_rename.py"}
OLD_MR = re.compile(r"(?<![a-z0-9])mr_slave\w*_2(?!\w)")
OLD_KEY = re.compile(r"(?<![a-z0-9])(garage_entrance|master_bedroom_closet|bathroom_1)(?![a-z0-9])")
SUFFIXES = {".yaml", ".yml", ".json", ".md", ".py", ".js", ".mjs", ".toml", ".sh", ".j2", ".html", ".txt"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".ruff_cache", ".pytest_cache"}


# --------------------------------------------------------------------------- guard: old ids never come back
def _repo_files():
    for p in REPO.rglob("*"):
        rel = p.relative_to(REPO)
        if p.is_file() and p.suffix in SUFFIXES and not (set(rel.parts) & SKIP_DIRS) \
                and not any(part.startswith(".") and part != ".github" for part in rel.parts[:-1]):
            yield rel.as_posix(), p


def test_old_vacuum_ids_never_come_back():
    hits = []
    for rel, p in _repo_files():
        if rel in ALLOWED:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            m = OLD_MR.search(line) or OLD_KEY.search(line)
            if m:
                hits.append(f"{rel}:{n}: {m.group(0)}")
    assert hits == []


def test_no_dotted_mr_slave_in_shipped_ha_config_or_flow():
    """Device names are "Mr Slave" / "Mr Slave Dock" since 2026-12-11."""
    ha = TOOLS.parent
    files = list((ha / "config").rglob("*.yaml")) + [ha / "node-red" / "flows.json"]
    assert [p.name for p in files if "Mr. Slave" in p.read_text(encoding="utf-8")] == []


# --------------------------------------------------------------------------- plan consistency
def test_plan_mr_slave_renames_drop_only_the_suffix():
    ents = PLAN["entities"]
    assert len(ents) == 38 and len({e["entity_id"] for e in ents}) == 38
    for e in ents:
        old, new = e["entity_id"], e["new_entity_id"]
        assert ".mr_slave" in old and old.endswith("_2") and new == old[:-2], old
    assert "vacuum.mr_slave_2" in {e["entity_id"] for e in ents}
    assert {d["name_by_user"] for d in PLAN["devices"]} == {"Mr Slave", "Mr Slave Dock"}
    assert all("area_id" not in d for d in PLAN["devices"])  # the area stays as it is


def test_plan_yaml_renames_use_area_ids_and_match_the_package():
    pkg = (TOOLS.parent / "config" / "packages" / "roborock.yaml").read_text(encoding="utf-8")
    news = {y["new"] for y in PLAN["yaml_renames"]}
    assert len(PLAN["yaml_renames"]) == 9
    for new in KEYS.values():
        assert new in AREAS
        for pre, post in (("input_datetime.rr_last_clean_", ""), ("input_button.rr_clean_", ""),
                          ("sensor.rr_room_", "_cleaned")):
            assert f"{pre}{new}{post}" in news
            obj = f"{pre}{new}{post}".split(".", 1)[1]
            assert re.search(rf"^\s+(- name: )?{obj}:?\s", pkg, re.MULTILINE), obj  # defined in the package
    carried = [y["new"] for y in PLAN["yaml_renames"] if y.get("carry")]
    assert sorted(carried) == sorted(f"input_datetime.rr_last_clean_{k}" for k in KEYS.values())


def test_room_keys_on_the_vacuum_pages_are_area_ids():
    keys = set()
    for f in ("vacuums.yaml", "phone.yaml"):
        src = (TOOLS.parent / "config" / "dashboards" / "home" / f).read_text(encoding="utf-8")
        blocks = re.findall(r"set rooms = \[(.*?)\]", src, re.DOTALL)
        assert blocks, f
        for b in blocks:
            keys |= set(re.findall(r"\((?:'[^']+'|\"[^\"]+\")\s*,\s*'([a-z_]+)'\)", b))
    assert len(keys) == 11 and keys <= AREAS


# --------------------------------------------------------------------------- build_ops with the override
def _snap():
    return {
        "floors": [], "labels": [], "areas": [], "config_entries": [], "scripts": {},
        "devices": [{"id": d["device_id"], "name": d["was"], "name_by_user": None, "area_id": None, "labels": []}
                    for d in PLAN["devices"]],
        "entities": [{"id": f"u{i}", "entity_id": e["entity_id"], "platform": "roborock", "labels": [], "name": None}
                     for i, e in enumerate(PLAN["entities"])],
        "state_ids": [e["entity_id"] for e in PLAN["entities"]],
    }


def test_vacuum_plan_builds_clean_and_is_idempotent():
    snap = _snap()
    ops, errs = hr.build_ops(PLAN, snap)
    assert errs == []
    assert hr.summarize(ops) == {"device_update": 2, "entity_update (rename)": 38}
    assert all("area_id" not in o["args"] for o in ops if o["op"] == "device_update")
    after = hr.simulate(snap, ops)
    assert hr.build_ops(PLAN, after) == ([], [])


def test_override_covers_only_mr_slave():
    plan = {**PLAN, "entities": [{"entity_id": "vacuum.miss_slave", "new_entity_id": "vacuum.miss"},
                                 {"entity_id": "input_button.rr_daily_clean", "new_entity_id": "input_button.daily"}]}
    snap = _snap()
    snap["entities"] += [{"id": "m", "entity_id": "vacuum.miss_slave", "platform": "roborock", "labels": []},
                         {"id": "r", "entity_id": "input_button.rr_daily_clean", "platform": "input_button", "labels": []}]
    _, errs = hr.build_ops(plan, snap)
    assert len([e for e in errs if "protected" in e]) == 2
    # without the override the Mr Slave renames are refused like before (#640 behaviour)
    _, errs = hr.build_ops({k: v for k, v in PLAN.items() if k != "protected_override"}, _snap())
    assert len(errs) == 38


def test_taken_target_is_an_error():
    snap = _snap()
    snap["state_ids"].append("vacuum.mr_slave")
    _, errs = hr.build_ops(PLAN, snap)
    assert errs == ["vacuum.mr_slave_2 -> vacuum.mr_slave: target id already exists"]


def test_rollback_restores_ids_and_device_names():
    snap = _snap()
    ops, _ = hr.build_ops(PLAN, snap)
    live = hr.simulate(snap, ops)
    back = hr.simulate(live, hr.rollback_ops(PLAN, snap, live))
    assert sorted(e["entity_id"] for e in back["entities"]) == sorted(e["entity_id"] for e in snap["entities"])
    assert {d["name_by_user"] for d in back["devices"]} == {None}


# --------------------------------------------------------------------------- helpers save / restore / cleanup
def st(eid, state, ts=None, **attrs):
    a = dict(attrs)
    if ts is not None:
        a["timestamp"] = ts
    return {"entity_id": eid, "state": state, "attributes": a}


OLD_DT = "input_datetime.rr_last_clean_garage_entrance"
NEW_DT = "input_datetime.rr_last_clean_garage"


def test_helpers_save_reads_only_the_datetimes():
    states = [st(f"input_datetime.rr_last_clean_{k}", "2026-12-11 09:15:40", 1765466140.0) for k in KEYS]
    states.append(st("input_button.rr_clean_garage_entrance", "unknown"))
    saved, errs = hr.helpers_save(PLAN, states)
    assert errs == [] and saved["reverse"] is False
    assert set(saved["values"]) == {f"input_datetime.rr_last_clean_{v}" for v in KEYS.values()}
    assert saved["values"][NEW_DT] == {"from": OLD_DT, "state": "2026-12-11 09:15:40", "timestamp": 1765466140.0}


def test_helpers_save_reports_a_missing_value():
    saved, errs = hr.helpers_save(PLAN, [st(OLD_DT, "unavailable", 0)])
    assert NEW_DT not in saved["values"] and len(errs) == 3


def test_helpers_save_reverse_reads_the_new_ids():
    saved, _ = hr.helpers_save(PLAN, [st(NEW_DT, "2026-12-12 08:40:00", 1765550400.0)], reverse=True)
    assert saved["values"] == {OLD_DT: {"from": NEW_DT, "state": "2026-12-12 08:40:00", "timestamp": 1765550400.0}}


def lts(local: str) -> float:
    """Epoch of a local (America/Chicago) 'YYYY-MM-DD HH:MM:SS', like input_datetime's timestamp attribute."""
    return datetime.datetime.strptime(local, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CHI).timestamp()


def dt(eid, local):
    return st(eid, local, lts(local))


FB, MC = "input_datetime.rr_last_clean_full_bath", "input_datetime.rr_last_clean_master_closet"


def saved_file(taken_local):
    return {"taken_ts": lts(taken_local), "values": {
        NEW_DT: {"from": OLD_DT, "state": "2026-12-11 09:15:40", "timestamp": lts("2026-12-11 09:15:40")},
        FB: {"from": "x", "state": "2026-12-11 10:07:03", "timestamp": lts("2026-12-11 10:07:03")},
        MC: {"from": "y", "state": "2026-12-11 10:07:03", "timestamp": lts("2026-12-11 10:07:03")}}}


def test_helpers_restore_same_day_overwrites_the_midnight_default():
    """HA 2026.11.3 starts a new input_datetime at TODAY 00:00 local, not empty."""
    calls, errs, notes = hr.helpers_restore_calls(saved_file("2026-12-11 18:40:00"),
                                                  [dt(NEW_DT, "2026-12-11 00:00:00"), dt(FB, "2026-12-11 00:00:00"),
                                                   dt(MC, "2026-12-11 00:00:00")])
    assert sorted(c["entity_id"] for c in calls) == sorted([NEW_DT, FB, MC]) and errs == [] and notes == []


def test_helpers_restore_next_day_still_overwrites_the_midnight_default():
    """Saved on the 11th, restart on the 12th: the default (12th 00:00) is later than the save and later than
    the stamp, but it is HA's midnight default, not a Node-RED stamp, so the saved values win."""
    calls, errs, _ = hr.helpers_restore_calls(saved_file("2026-12-11 18:40:00"),
                                              [dt(NEW_DT, "2026-12-12 00:00:00"), dt(FB, "2026-12-12 00:00:00"),
                                               dt(MC, "2026-12-12 00:00:00")])
    assert errs == [] and len(calls) == 3
    assert {c["entity_id"]: c["to"] for c in calls}[NEW_DT] == "2026-12-11 09:15:40"


def test_helpers_restore_keeps_a_stamp_written_after_the_save():
    calls, errs, notes = hr.helpers_restore_calls(saved_file("2026-12-11 18:40:00"),
                                                  [dt(NEW_DT, "2026-12-12 00:00:00"),   # default -> restored
                                                   dt(FB, "2026-12-12 08:40:12")])       # Node-RED stamped it
    assert [c["entity_id"] for c in calls] == [NEW_DT]
    assert len(notes) == 1 and "kept" in notes[0]
    assert errs == [f"{MC} does not exist yet: deploy the package and restart HA first"]


def test_helpers_restore_older_value_before_the_save_is_overwritten_and_rerun_is_a_noop():
    saved = saved_file("2026-12-11 18:40:00")
    calls, _, _ = hr.helpers_restore_calls(saved, [dt(NEW_DT, "2026-12-10 09:00:01")])
    assert [c["entity_id"] for c in calls] == [NEW_DT]
    calls, _, notes = hr.helpers_restore_calls(saved, [dt(NEW_DT, "2026-12-11 09:15:40")])
    assert calls == [] and "nothing to do" in notes[0]


def test_helpers_restore_reverse_file_uses_the_same_rule():
    saved, _ = hr.helpers_save(PLAN, [dt(NEW_DT, "2026-12-12 08:40:00")], reverse=True)
    saved["taken_ts"] = lts("2026-12-12 18:00:00")
    calls, errs, _ = hr.helpers_restore_calls(saved, [dt(OLD_DT, "2026-12-13 00:00:00")])
    assert errs == [] and calls[0]["entity_id"] == OLD_DT and calls[0]["to"] == "2026-12-12 08:40:00"


def test_helpers_restore_reads_an_old_style_taken_string():
    saved = saved_file("2026-12-11 18:40:00")
    del saved["taken_ts"]
    saved["taken"] = "2026-12-11T18:40:00-0600"
    calls, _, _ = hr.helpers_restore_calls(saved, [dt(NEW_DT, "2026-12-12 00:00:00")])
    assert len(calls) == 1


# --------------------------------------------------------------------------- long-term statistics on a target id
def test_plan_flags_a_target_that_already_has_statistics():
    """Live 2026-12-11: sensor.mr_slave_total_cleaning_count has stale statistics from the old pairing."""
    snap = _snap()
    snap["statistic_ids"] = ["sensor.mr_slave_total_cleaning_count", "sensor.mr_slave_total_cleaning_count_2"]
    _, errs = hr.build_ops(PLAN, snap)
    assert len(errs) == 1 and errs[0].startswith(
        "sensor.mr_slave_total_cleaning_count_2 -> sensor.mr_slave_total_cleaning_count: long-term statistics")


def test_plan_flags_yaml_targets_with_statistics_and_passes_without():
    snap = _snap()
    snap["statistic_ids"] = ["sensor.rr_room_garage_cleaned"]
    _, errs = hr.build_ops(PLAN, snap)
    assert len(errs) == 1 and "sensor.rr_room_garage_cleaned" in errs[0]
    snap["statistic_ids"] = ["sensor.mr_slave_total_cleaning_count_2"]  # only the source: fine
    assert hr.build_ops(PLAN, snap)[1] == []


def test_rollback_direction_reports_statistics_conflicts():
    snap = _snap()
    ops, _ = hr.build_ops(PLAN, snap)
    live = hr.simulate(snap, ops)
    back = hr.rollback_ops(PLAN, snap, live)
    warn = hr.stats_conflicts(PLAN, back, ["sensor.mr_slave_battery_2", OLD_DT], reverse=True)
    assert len(warn) == 2
    assert any(w.startswith("sensor.mr_slave_battery -> sensor.mr_slave_battery_2") for w in warn)
    assert any(w.startswith(f"{NEW_DT} -> {OLD_DT}") for w in warn)


def test_helpers_cleanup_only_removes_orphans():
    ents = [{"entity_id": y[k]} for y in PLAN["yaml_renames"] for k in ("old", "new")]
    states = [st(y["new"], "x") for y in PLAN["yaml_renames"]]
    states += [st(y["old"], "unavailable", restored=True) for y in PLAN["yaml_renames"]]
    ids, errs = hr.helpers_cleanup_ids(PLAN, ents, states)
    assert errs == [] and sorted(ids) == sorted(y["old"] for y in PLAN["yaml_renames"])
    # an old id that still has a real state (old YAML still deployed) is refused
    states[-1] = st(PLAN["yaml_renames"][-1]["old"], "2026-12-11T15:15:40+00:00")
    ids, errs = hr.helpers_cleanup_ids(PLAN, ents, states)
    assert len(ids) == 8 and len(errs) == 1 and "still provided" in errs[0]


def test_helpers_cleanup_waits_for_the_new_ids_and_skips_gone_ones():
    ents = [{"entity_id": y["old"]} for y in PLAN["yaml_renames"]]
    ids, errs = hr.helpers_cleanup_ids(PLAN, ents, [])
    assert ids == [] and len(errs) == 9 and all("not registered yet" in e for e in errs)
    ids, errs = hr.helpers_cleanup_ids(PLAN, [{"entity_id": y["new"]} for y in PLAN["yaml_renames"]], [])
    assert ids == [] and errs == []


def test_helpers_cleanup_reverse_targets_the_new_ids():
    ents = [{"entity_id": y[k]} for y in PLAN["yaml_renames"] for k in ("old", "new")]
    ids, errs = hr.helpers_cleanup_ids(PLAN, ents, [], reverse=True)
    assert errs == [] and sorted(ids) == sorted(y["new"] for y in PLAN["yaml_renames"])


def test_verify_checks_the_yaml_renames():
    live = {"floors": [], "labels": [], "areas": [], "devices": [{"id": d["device_id"], "name_by_user": d["name_by_user"],
                                                                  "area_id": None, "labels": []} for d in PLAN["devices"]],
            "config_entries": [], "homekit": None,
            "entities": [{"entity_id": e["new_entity_id"]} for e in PLAN["entities"]]
            + [{"entity_id": y["new"]} for y in PLAN["yaml_renames"]],
            "state_ids": [e["new_entity_id"] for e in PLAN["entities"]] + [y["new"] for y in PLAN["yaml_renames"]]}
    assert hr.verify(PLAN, live) == []
    live["entities"].append({"entity_id": OLD_DT})
    assert hr.verify(PLAN, live) == [f"old YAML id {OLD_DT} still registered: run `helpers cleanup --execute`"]


def test_refs_include_the_yaml_olds(tmp_path):
    (tmp_path / "a.yaml").write_text("entity: input_button.rr_clean_bathroom_1\n")
    assert hr.repo_refs(PLAN, tmp_path) == ["a.yaml:1: input_button.rr_clean_bathroom_1"]
