"""Guards on the HA config dirs pre_deploy ships (config/dashboards, config/packages).

pre_deploy copies with `cp -f` and never deletes, so a stray copy or a retired file in
the repo would stay live on the host. Retired here: the per-exercise ex_* helpers and
script.workout_mark_done (2026-11-06, wger won the tracking pilot) and the whole treadmill
integration (2026-11-08: tm_* helpers, sensor.treadmill_*, the Treadmill dashboard), and
the P1S AMS humidity adapter and its desiccant-alert limits (2026-11-30: EIBOS heater lid).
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


LEGACY_NAMES = re.compile(r"\b[a-z_]+\.(0x[0-9a-f]{16}|bosch_dishwasher_\w+|t9_thermostat\w*|\w*dcp_j152w\w*|theater_theater_\w+|apple_tv_\w+)")


def test_no_hex_or_brand_entity_ids():
    """Naming standard (2026-12 registry cleanup): no z2m hex ids or brand ids in shipped config."""
    hits = [f"{p.name}: {m.group(0)}" for d in (DASH, PKG) for p in d.rglob("*.yaml")
            for m in LEGACY_NAMES.finditer(p.read_text(encoding="utf-8"))]
    assert hits == []
