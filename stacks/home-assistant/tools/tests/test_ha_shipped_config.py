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


# Dashboard standard (docs/reference/ha-dashboards.md): style B cards only, never card-mod.
THEMES = HA / "config" / "themes"
CARD_MOD = re.compile(r"^\s*card_mod:|custom:(?:card-mod|mod-card)\b|^\s*card-mod-[a-z-]+:", re.MULTILINE)
CUSTOM_CARD = re.compile(r"\bcustom:([a-z0-9-]+)")
COMMENT = re.compile(r"(?:^|\s)#.*$", re.MULTILINE)  # YAML comment: line or trailing " #"
STYLE_B = re.compile(r"mushroom-[a-z-]+|bubble-card")
# Cards the standard does not cover, each owned by its own dashboard.
CARD_OWNERS = {
    "button-card": "dash-demo/",                 # demo view C; retired with the demo
    "ha-bambulab-ams-card": "bambu.yaml",         # printer session owns Bambu
    "ha-bambulab-print": "bambu.yaml",
    "xiaomi-vacuum-map-card": "roborock.yaml",    # vacuum session owns the map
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
