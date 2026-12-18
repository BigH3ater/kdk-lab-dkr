"""Guards on the HA config dirs pre_deploy ships (config/dashboards, config/packages).

pre_deploy copies with `cp -f` and never deletes, so a stray copy or a retired file in
the repo would stay live on the host. Retired here: the per-exercise ex_* helpers and
script.workout_mark_done (2026-11-06, wger won the tracking pilot) and the whole treadmill
integration (2026-11-08: tm_* helpers, sensor.treadmill_*, the Treadmill dashboard),
the P1S AMS humidity adapter and its desiccant-alert limits (2026-11-30: EIBOS heater lid),
and the Roborock mop day (2026-12-06: Miss Slave took the main floor, vacuum only; the
mop/tank helpers, the water-empty alert, Spare Bedroom 1 and Front Door Entry rooms),
and the Roborock, Homelab and Dashboard Demo dashboards (2026-12-08, redesign step 7),
and both Bambu dashboards (2026-12, printer rework: Home's Printer tab replaces them).
"""
import re
from pathlib import Path

HA = Path(__file__).resolve().parents[2]
DASH = HA / "config" / "dashboards"
PKG = HA / "config" / "packages"

RETIRED = re.compile(
    r"\b(input_number|input_datetime)\.ex_|workout_mark_done"
    r"|\b\w+\.tm_\w+|\bsensor\.treadmill_\w+|treadmill-workouts"
    r"|\bp1s_ams_humidity"
    r"|\brr_mop_all_floors|\brr_tanks_swapped|\brr_\w*tank\w*|\brr_last_mop_run|\brr_next_mop"
    r"|\brr_mopping_now|\brr_job_washes|\brr_water_empty|\bwater_shortage"
    r"|\brr_\w*bedroom_1\b|\brr_\w*front_door_entry"
)


def test_no_backup_files_in_shipped_config():
    """The repo is the backup: no *.bak / *.orig copies in the dirs pre_deploy ships (subfolders included)."""
    stray = [str(p.relative_to(d)) for d in (DASH, PKG) for p in d.rglob("*") if p.is_file() and p.suffix != ".yaml"]
    assert stray == []


def test_no_retired_entities_anywhere():
    """Nothing in the shipped HA config may still point at a retired helper or dashboard."""
    hits = [p.name for d in (DASH, PKG) for p in d.rglob("*.yaml") if RETIRED.search(p.read_text(encoding="utf-8"))]
    assert hits == []
    assert not list(PKG.glob("workout_strength*.yaml"))
    assert not list(PKG.glob("treadmill*.yaml"))
    assert not list(DASH.glob("workout*.yaml"))


# Redesign step 7 (2026-12-08): /roborock-vac -> Home's Vacuums tab, /homelab-hw -> Grafana,
# /dash-demo -> the standard + Home. Printer rework (owner 2026-12-11): /printer-bambu (YAML)
# and /dashboard-bambu (its UI-made storage duplicate) -> Home's Printer tab. Only
# home-controls is registered.
RETIRED_DASHBOARDS = re.compile(r"roborock-vac|dash-demo|homelab-hw|printer-bambu|dashboard-bambu")
REGISTERED_DASHBOARDS = {"home-controls": "dashboards/home.yaml"}


def test_retired_dashboards_stay_gone():
    """No shipped config file (comments included), theme or kitchen-board nav link may
    name a retired dashboard, and none of their files may come back."""
    themes = HA / "config" / "themes"
    nav = HA.parent / "dashboard" / "guides" / "shared-nav.js"
    files = [p for d in (DASH, PKG, themes) for p in d.rglob("*.yaml")] + [nav]
    hits = [f"{p.relative_to(HA.parent)}: {m}" for p in files
            for m in RETIRED_DASHBOARDS.findall(p.read_text(encoding="utf-8"))]
    assert hits == []
    for gone in ("homelab.yaml", "roborock.yaml", "dash-demo.yaml", "dash-demo", "bambu.yaml"):
        assert not (DASH / gone).exists(), gone


def test_lovelace_registers_only_kept_dashboards():
    """packages/lovelace.yaml registers exactly Home, pointing at a shipped file."""
    import yaml

    dashboards = yaml.safe_load((PKG / "lovelace.yaml").read_text(encoding="utf-8"))["lovelace"]["dashboards"]
    assert {k: v["filename"] for k, v in dashboards.items()} == REGISTERED_DASHBOARDS
    for filename in REGISTERED_DASHBOARDS.values():
        assert (HA / "config" / filename).is_file(), filename


LEGACY_NAMES = re.compile(r"\b[a-z_]+\.(0x[0-9a-f]{16}|bosch_dishwasher_\w+|t9_thermostat\w*|\w*dcp_j152w\w*|theater_theater_\w+|apple_tv_\w+)")


def test_no_hex_or_brand_entity_ids():
    """Naming standard (2026-12 registry cleanup): no z2m hex ids or brand ids in shipped config."""
    hits = [f"{p.name}: {m.group(0)}" for d in (DASH, PKG) for p in d.rglob("*.yaml")
            for m in LEGACY_NAMES.finditer(p.read_text(encoding="utf-8"))]
    assert hits == []


def test_main_floor_vacuum_is_miss_slave():
    """2026-12-06: Miss Slave cleans the main floor. Mr Slave may only appear in
    the two-robot stuck alert (his error + battery), the Vacuums tab's Alerts block
    and its compact hand-run Mr Slave section
    (redesign step 6: status, start, dock; no _2 suffix since the 2026-12-11 rename)
    and the vacuum-only guard in the package (his cleaning mode + mop intensity
    selects and vacuum.mr_slave); image.mr_slave_map_kodiak is the template image's
    registered id (unique_id rr_map_kodiak). Per-file allowances are keyed by the
    path relative to config/ (the Roborock dashboard is retired, so vacuum.mr_slave
    on a dashboard is allowed only in home/vacuums.yaml)."""
    allowed = {"sensor.mr_slave_vacuum_error", "sensor.mr_slave_battery", "image.mr_slave_map_kodiak"}
    per_file = {
        "dashboards/home/vacuums.yaml": {"vacuum.mr_slave"},
        "packages/roborock.yaml": {"select.mr_slave_cleaning_mode", "select.mr_slave_mop_intensity",
                                   "vacuum.mr_slave"},
    }
    hits = set()
    for d in (DASH, PKG):
        for p in d.rglob("*.yaml"):
            ok = allowed | per_file.get(p.relative_to(d.parent).as_posix(), set())
            hits |= {f"{p.name}: {m}" for m in re.findall(r"\b[a-z_]+\.mr_slave\w*", p.read_text(encoding="utf-8"))
                     if m not in ok}
    assert hits == set()



# Vacuum only on both robots (owner decision 2026-12-06): mode vacuum, mop intensity off.
VAC_ONLY = {
    "select.miss_slave_cleaning_mode": "vacuum",
    "select.mr_slave_cleaning_mode": "vacuum",
    "select.miss_slave_mop_intensity": "off",
    "select.mr_slave_mop_intensity": "off",
}


def _walk(node):
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_force_vacuum_only_covers_both_robots():
    """rr_force_vacuum_only watches all four mode/intensity selects, only writes vacuum / off,
    re-asserts on HA start and when either vacuum entity comes back, and cannot retrigger
    itself (the drift trigger excludes the targets it writes and waits a few seconds).
    unknown is OFF-TARGET (review of #651): Miss Slave's mode select shows unknown for the
    custom preset she ends every job on, so only unavailable may be skipped."""
    import yaml

    pkg = yaml.safe_load((PKG / "roborock.yaml").read_text(encoding="utf-8"))
    auto = {a["id"]: a for a in pkg["automation"]}["rr_force_vacuum_only"]
    assert auto["mode"] in ("queued", "parallel") and auto["max_exceeded"] == "silent"
    trig = {t["id"]: t for t in auto["triggers"]}
    assert set(trig) == {"drift", "start", "comeback"}
    assert trig["start"]["trigger"] == "homeassistant" and trig["start"]["event"] == "start"
    drift = trig["drift"]
    assert set(drift["entity_id"]) == set(VAC_ONLY)
    assert {"vacuum", "off", "unavailable"} <= set(drift["not_to"])
    assert "unknown" not in drift["not_to"] and "unknown" not in drift.get("not_from", [])
    assert drift["for"] not in (None, "", "00:00:00")
    assert set(trig["comeback"]["entity_id"]) == {"vacuum.miss_slave", "vacuum.mr_slave"}
    assert "unavailable" in trig["comeback"]["from"]
    items = next(n["for_each"] for n in _walk(auto["actions"]) if isinstance(n, dict) and "for_each" in n)
    assert {i["mode"]: "vacuum" for i in items} | {i["water"]: "off" for i in items} == VAC_ONLY
    assert {i["vac"] for i in items} == {"vacuum.miss_slave", "vacuum.mr_slave"}
    steps = next(n["sequence"] for n in _walk(auto["actions"]) if isinstance(n, dict) and "for_each" in n)
    gates = [st["if"] for st in steps]
    assert len(gates) == 3
    for g in gates:
        assert "repeat.item.vac" in g, g
    # steps 2 (mode) and 3 (intensity safety net): unknown is off-target, only unavailable is skipped
    for g in gates[1:]:
        target_skip = re.search(r"states\(repeat\.item\.(?:mode|water)\) not in (\[[^]]*\])", g).group(1)
        assert "unavailable" in target_skip and "unknown" not in target_skip, g
    writes = [n for n in _walk(auto["actions"]) if isinstance(n, dict) and n.get("action") == "select.select_option"]
    assert sorted(w["data"]["option"] for w in writes) == ["off", "off", "vacuum"]
    assert all(w.get("continue_on_error") for w in writes)
    assert [w["target"]["entity_id"] for w in writes] == ["{{ repeat.item.water }}", "{{ repeat.item.mode }}", "{{ repeat.item.water }}"]


def test_force_vacuum_only_keeps_miss_slaves_fan_and_route():
    """2026-12-07: Node-RED runs Miss Slave's carpet rooms on fan max + route deep_plus (water off,
    which HA reads as cleaning mode vacuum). The guard's first step handles vac_and_mop on Miss Slave
    only, with a water-only write (mop intensity off, never the cleaning mode, which would reset fan
    and route); Mr Slave keeps the full vacuum write. The full write stays for everything else off
    vacuum (custom preset = unknown, smart_mode, mop), and the guard never touches fan or route."""
    import yaml

    pkg = yaml.safe_load((PKG / "roborock.yaml").read_text(encoding="utf-8"))
    auto = {a["id"]: a for a in pkg["automation"]}["rr_force_vacuum_only"]
    rep = next(n for n in _walk(auto["actions"]) if isinstance(n, dict) and "for_each" in n)
    first = {i["robot"]: i["water_first"] for i in rep["for_each"]}
    assert first == {"Miss Slave": True, "Mr Slave": False}
    step1 = rep["sequence"][0]
    assert "repeat.item.water_first" in step1["if"] and "is_state(repeat.item.mode, 'vac_and_mop')" in step1["if"]
    w1 = [n for n in step1["then"] if n.get("action") == "select.select_option"]
    assert len(w1) == 1 and w1[0]["target"]["entity_id"] == "{{ repeat.item.water }}" and w1[0]["data"] == {"option": "off"}
    assert any("delay" in n for n in step1["then"]), "step 2 re-reads the mode after the water write"
    # step 2 (full vacuum write) is not limited to Mr Slave: it is the fallback for both robots
    assert "water_first" not in rep["sequence"][1]["if"]
    txt = yaml.safe_dump(auto["actions"])
    for ent in ("fan_speed", "set_fan_speed", "mop_mode", "set_clean_motor_mode", "send_command"):
        assert ent not in txt, f"the guard never writes {ent}"
    assert not any(isinstance(n, dict) and str(n.get("action", "")).startswith(("notify.", "script.rr_notify"))
                   for n in _walk(auto["actions"])), "the guard stays quiet: logbook only"
    assert not any(isinstance(n, dict) and str(n.get("action", "")).startswith(("notify.", "script.rr_notify"))
                   for n in _walk(auto["actions"])), "the guard stays quiet: logbook only"


# Dashboard standard (docs/reference/ha-dashboards.md): style B cards only, never card-mod.
THEMES = HA / "config" / "themes"
CARD_MOD = re.compile(r"^\s*card_mod:|custom:(?:card-mod|mod-card)\b|^\s*card-mod-[a-z-]+:", re.MULTILINE)
CUSTOM_CARD = re.compile(r"\bcustom:([a-z0-9-]+)")
COMMENT = re.compile(r"(?:^|\s)#.*$", re.MULTILINE)  # YAML comment: line or trailing " #"
STYLE_B = re.compile(r"mushroom-[a-z-]+|bubble-card")
# Cards the standard does not cover, each owned by its own dashboard. button-card is
# gone with the demo (step 7) and so is disallowed everywhere.
CARD_OWNERS = {
    "ha-bambulab-ams-card": "home/printer.yaml",  # the Printer tab only (print status + AMS)
    "ha-bambulab-print": "home/printer.yaml",     # ha-bambulab-print_status-card ([a-z0-9-] stops at "_")
    "xiaomi-vacuum-map-card": "home/vacuum-map.yaml",  # the vacuum map subview only
}


def test_no_card_mod():
    """Styling comes from the theme; no card_mod: key, mod-card or card-mod theme keys."""
    hits = [str(p.relative_to(HA)) for d in (DASH, PKG, THEMES) for p in d.rglob("*.yaml")
            if CARD_MOD.search(p.read_text(encoding="utf-8"))]
    assert hits == []


def test_custom_cards_are_style_b_or_owned():
    """Custom cards: Mushroom or Bubble Card anywhere; any other only in the dashboard that owns it."""
    hits = []
    for p in DASH.rglob("*.yaml"):
        rel = p.relative_to(DASH).as_posix()
        for card in CUSTOM_CARD.findall(COMMENT.sub("", p.read_text(encoding="utf-8"))):
            if STYLE_B.fullmatch(card):
                continue
            owner = CARD_OWNERS.get(card)
            if owner is None or not rel.startswith(owner):
                hits.append(f"{rel}: custom:{card}")
    assert hits == []
