"""P1S id rename (owner-approved, deferred from PR #665): printer_plan.json, the watchdog adapters
that read the renamed ids, and the guard that the serial-number ids never come back. No live HA.

- The 71 ha-bambulab entities drop the printer serial: *.p1s_01p09c470401525_* -> *.p1s_*.
- binary_sensor.p1s_online is the packages/printer.yaml adapter, so ha-bambulab Online becomes
  binary_sensor.p1s_bambu_online (the adapter keeps its id).
- The four adapter `src:` lines are the only place the watchdog reads ha-bambulab; their
  availability / state templates are unchanged, so the watchdog behaves exactly as before.
"""
import json
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
HA = TOOLS.parent
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
import ha_registry as hr

PLAN = json.loads((TOOLS / "printer_plan.json").read_text(encoding="utf-8"))
SERIAL = "p1s_01p09c470401525"
PKG = (HA / "config" / "packages" / "printer.yaml").read_text(encoding="utf-8")
ONLINE_OLD, ONLINE_NEW = f"binary_sensor.{SERIAL}_online", "binary_sensor.p1s_bambu_online"

# The only files allowed to name the old ids: this plan and this test.
ALLOWED = {"stacks/home-assistant/tools/printer_plan.json", "stacks/home-assistant/tools/tests/test_printer_rename.py"}
SUFFIXES = {".yaml", ".yml", ".json", ".md", ".py", ".js", ".mjs", ".toml", ".sh", ".j2", ".html", ".txt", ".conf"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".ruff_cache", ".pytest_cache"}

# adapter id -> its ha-bambulab source after the rename
ADAPTERS = {
    "p1s_print_state": "sensor.p1s_print_status",
    "p1s_total_usage_hours": "sensor.p1s_total_usage",
    "p1s_online": ONLINE_NEW,
    "p1s_hms_serious": "binary_sensor.p1s_hms_errors",
}


# --------------------------------------------------------------------------- guard: serial ids never come back
def _repo_files():
    for p in REPO.rglob("*"):
        rel = p.relative_to(REPO)
        if p.is_file() and p.suffix in SUFFIXES and not (set(rel.parts) & SKIP_DIRS) \
                and not any(part.startswith(".") and part != ".github" for part in rel.parts[:-1]):
            yield rel.as_posix(), p


def test_no_serial_number_id_in_shipped_config():
    """Shipped HA config (packages, dashboards, themes) and the Node-RED flow."""
    files = [p for p in (HA / "config").rglob("*") if p.is_file()] + list((HA / "node-red").glob("*.js*"))
    hits = [p.relative_to(REPO).as_posix() for p in files
            if SERIAL in p.read_text(encoding="utf-8", errors="ignore")]
    assert hits == []


def test_serial_number_ids_never_come_back_anywhere_in_the_repo():
    """Entity ids are lower case. The device names stay "P1S_01P09C470401525…" (registry_plan.json
    records them): ha-bambulab builds the id of any NEW entity from that name, so a newly wired one
    trips this test until it is renamed too."""
    hits = []
    for rel, p in _repo_files():
        if rel in ALLOWED:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if SERIAL in line:
                hits.append(f"{rel}:{n}")
    assert hits == []


def test_repo_refs_finds_nothing_left():
    assert hr.repo_refs(PLAN, REPO) == []


# --------------------------------------------------------------------------- plan consistency
def test_plan_renames_drop_only_the_serial():
    ents = PLAN["entities"]
    olds = [e["entity_id"] for e in ents]
    news = [e["new_entity_id"] for e in ents]
    assert len(ents) == 71 and len(set(olds)) == 71 and len(set(news)) == 71
    for e in ents:
        old, new = e["entity_id"], e["new_entity_id"]
        assert f".{SERIAL}_" in old, old
        want = ONLINE_NEW if old == ONLINE_OLD else old.replace(f"{SERIAL}_", "p1s_")
        assert new == want, old
    assert [e for e in ents if set(e) != {"entity_id", "new_entity_id"}] == []  # no name / label changes
    assert PLAN["protected_override"] == {"id_prefixes": ["p1s_"], "platforms": ["bambu_lab"]}
    assert "devices" not in PLAN and "homekit" not in PLAN and "yaml_renames" not in PLAN


def test_no_target_is_a_package_entity():
    """No rename may land on an id packages/printer.yaml defines (template `name:` / `unique_id:`, helpers)."""
    pkg_ids = set(re.findall(r"^\s+(?:- )?(?:name|unique_id): (p1s_[a-z0-9_]+)\s*$", PKG, re.MULTILINE))
    pkg_ids |= set(re.findall(r"\{ name: (p1s_[a-z0-9_]+),", PKG))
    pkg_ids |= set(re.findall(r"^  (p1s_[a-z0-9_]+):(?:\s|$)", PKG, re.MULTILINE))  # input_* / script keys
    assert {"p1s_online", "p1s_print_state", "p1s_hms_serious", "p1s_watchdog_enabled"} <= pkg_ids
    assert [e["new_entity_id"] for e in PLAN["entities"] if e["new_entity_id"].split(".", 1)[1] in pkg_ids] == []


def _package_entity_ids():
    """Full entity ids packages/printer.yaml defines: template entities (by `name`), the integration
    sensors, input_* helpers and scripts. Comments and template text do not count."""
    import yaml
    pkg = yaml.safe_load(PKG)
    ids = set()
    for block in pkg["template"]:
        for domain, items in block.items():
            ids |= {f"{domain}.{i['name']}" for i in items}
    ids |= {f"sensor.{s['name']}" for s in pkg["sensor"]}
    for domain in ("input_number", "input_boolean", "input_button", "input_datetime", "input_text", "script"):
        ids |= {f"{domain}.{key}" for key in pkg[domain]}
    return ids


def test_package_entity_ids_are_read_from_the_yaml():
    ids = _package_entity_ids()
    assert {"binary_sensor.p1s_online", "sensor.p1s_print_state", "switch.p1s_panda_plug", "sensor.p1s_print_hours",
            "input_boolean.p1s_watchdog_enabled", "script.p1s_trip"} <= ids
    assert "sensor.p1s_online" not in ids and "binary_sensor.p1s_print_state" not in ids


def test_every_entity_named_in_the_printer_pages_is_in_the_plan_or_the_package():
    """Full ids: a card with the wrong domain (sensor.p1s_online) fails."""
    known = {e["new_entity_id"] for e in PLAN["entities"]} | _package_entity_ids()
    seen = set()
    for f in ("printer.yaml", "phone.yaml"):
        src = (HA / "config" / "dashboards" / "home" / f).read_text(encoding="utf-8")
        for eid in set(re.findall(r"(?<![\w.])([a-z_]+\.p1s_[a-z0-9_]+)(?![\w{])", src)):
            seen.add(eid)
            assert eid in known, f"{f}: {eid}"
    assert "camera.p1s_camera" in seen and "binary_sensor.p1s_online" in seen


# --------------------------------------------------------------------------- the watchdog adapters
def _adapter_block(name):
    m = re.search(rf"^      - name: {name}\n(.*?)(?=^      - name: |^  - |\Z)", PKG, re.MULTILINE | re.DOTALL)
    assert m, name
    return m.group(1)


def test_adapters_read_the_new_ids_with_unchanged_templates():
    news = {e["new_entity_id"] for e in PLAN["entities"]}
    for name, src in ADAPTERS.items():
        block = _adapter_block(name)
        assert re.search(rf"^\s+src: {re.escape(src)}\s", block, re.MULTILINE), name
        assert src in news, src
        assert src != f"{'binary_sensor' if 'binary' in src else 'sensor'}.{name}"  # never itself
        # availability still refuses self-reference and treats only `unavailable` as lost
        assert "availability: &avail" in block or "availability: *avail" in block, name
    assert '&avail "{{ src != this.entity_id and states(src) != \'unavailable\' }}"' in PKG


def test_online_adapter_keeps_its_id_and_the_rules_still_read_it():
    assert re.search(r"^      - name: p1s_online\n        unique_id: p1s_online$", PKG, re.MULTILINE)
    # R4 / R6 printer-lost condition reads the adapter, not the ha-bambulab entity
    for rule in ("p1s_rule_r4_data_lost", "p1s_rule_r6_data_lost"):
        block = _adapter_block(rule)
        assert "is_state('binary_sensor.p1s_online', 'on')" in block and "bambu" not in block, rule
    # only the adapter section names ha-bambulab ids: rules, alerts and automations use adapters
    news = [e["new_entity_id"] for e in PLAN["entities"]]
    used = [eid for eid in news if re.search(rf"(?<![\w.]){re.escape(eid)}(?![\w])", PKG)]
    assert sorted(used) == sorted(ADAPTERS.values())


# --------------------------------------------------------------------------- build_ops with the override
def _snap(extra_states=()):
    return {
        "floors": [], "labels": [], "areas": [], "config_entries": [], "scripts": {}, "devices": [],
        "entities": [{"id": f"u{i}", "entity_id": e["entity_id"], "platform": "bambu_lab", "labels": [], "name": None}
                     for i, e in enumerate(PLAN["entities"])]
        + [{"id": "adapter", "entity_id": "binary_sensor.p1s_online", "platform": "template", "labels": [], "name": None}],
        "state_ids": [e["entity_id"] for e in PLAN["entities"]] + ["binary_sensor.p1s_online", *extra_states],
        "statistic_ids": [f"sensor.{SERIAL}_print_progress", f"sensor.{SERIAL}_total_usage"],
    }


def test_printer_plan_builds_clean_and_is_idempotent():
    snap = _snap()
    ops, errs = hr.build_ops(PLAN, snap)
    assert errs == []
    assert hr.summarize(ops) == {"entity_update (rename)": 71}
    after = hr.simulate(snap, ops)
    assert hr.build_ops(PLAN, after) == ([], [])
    assert "binary_sensor.p1s_online" in {e["entity_id"] for e in after["entities"]}  # the adapter is untouched


def test_naive_online_target_would_clash():
    plan = {**PLAN, "entities": [{"entity_id": ONLINE_OLD, "new_entity_id": "binary_sensor.p1s_online"}]}
    _, errs = hr.build_ops(plan, _snap())
    assert errs == [f"{ONLINE_OLD} -> binary_sensor.p1s_online: target id already exists"]


def test_taken_target_is_an_error():
    _, errs = hr.build_ops(PLAN, _snap(extra_states=["sensor.p1s_print_status"]))
    assert errs == [f"sensor.{SERIAL}_print_status -> sensor.p1s_print_status: target id already exists"]


def test_plan_flags_a_target_that_already_has_statistics():
    snap = _snap()
    snap["statistic_ids"].append("sensor.p1s_nozzle_temperature")
    _, errs = hr.build_ops(PLAN, snap)
    assert len(errs) == 1 and errs[0].startswith(
        f"sensor.{SERIAL}_nozzle_temperature -> sensor.p1s_nozzle_temperature: long-term statistics")


def test_override_covers_only_the_printer():
    """The override lifts the p1s_ / bambu_lab guard for this plan only; vacuums stay protected."""
    plan = {**PLAN, "entities": [{"entity_id": "vacuum.mr_slave", "new_entity_id": "vacuum.slave"}]}
    snap = _snap()
    snap["entities"].append({"id": "v", "entity_id": "vacuum.mr_slave", "platform": "roborock", "labels": []})
    _, errs = hr.build_ops(plan, snap)
    assert errs == ["vacuum.mr_slave: protected id (vacuum / printer) is out of scope"]
    _, errs = hr.build_ops({k: v for k, v in PLAN.items() if k != "protected_override"}, _snap())
    assert len(errs) == 71


def test_override_does_not_cover_package_p1s_entities():
    """The override is for bambu_lab only: the package's template adapters and helpers stay protected."""
    snap = _snap()
    snap["entities"].append({"id": "wd", "entity_id": "input_boolean.p1s_watchdog_enabled",
                             "platform": "input_boolean", "labels": []})
    for old, new in (("binary_sensor.p1s_online", "binary_sensor.p1s_printer_online"),
                     ("input_boolean.p1s_watchdog_enabled", "input_boolean.p1s_watchdog_on")):
        plan = {**PLAN, "entities": [{"entity_id": old, "new_entity_id": new}]}
        ops, errs = hr.build_ops(plan, snap)
        assert ops == [] and errs == [f"{old}: protected id (vacuum / printer) is out of scope"], old
    # a bambu_lab entity renamed ONTO a package-looking id is still checked for clashes
    assert hr.protected(PLAN, "sensor.p1s_print_status", "bambu_lab") is False
    assert hr.protected(PLAN, "sensor.p1s_print_state", "template") is True
    assert hr.protected(PLAN, "sensor.p1s_print_state", None) is True


def test_rollback_restores_the_serial_ids():
    snap = _snap()
    ops, _ = hr.build_ops(PLAN, snap)
    live = hr.simulate(snap, ops)
    live["statistic_ids"] = [o["args"]["new_entity_id"] for o in ops if o["args"]["entity_id"] in snap["statistic_ids"]]
    back_ops = hr.rollback_ops(PLAN, snap, live)
    assert hr.summarize(back_ops) == {"entity_update (rename)": 71}
    back = hr.simulate(live, back_ops)
    assert sorted(e["entity_id"] for e in back["entities"]) == sorted(e["entity_id"] for e in snap["entities"])
    assert hr.stats_conflicts(PLAN, back_ops, live["statistic_ids"], reverse=True) == []


def test_verify_wants_every_new_id_registered_with_a_state():
    live = {"floors": [], "labels": [], "areas": [], "devices": [], "config_entries": [], "homekit": None,
            "entities": [{"entity_id": e["new_entity_id"]} for e in PLAN["entities"]],
            "state_ids": [e["new_entity_id"] for e in PLAN["entities"]]}
    assert hr.verify(PLAN, live) == []
    live["entities"].append({"entity_id": ONLINE_OLD})
    assert hr.verify(PLAN, live) == [f"old id {ONLINE_OLD} still registered"]
