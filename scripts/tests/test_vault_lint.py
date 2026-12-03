"""Tests for scripts/vault-lint.py against the synthetic vault in fixtures/vault.

Run: python3 -m pytest scripts/tests/test_vault_lint.py
"""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SCRIPT = ROOT.parent / "vault-lint.py"
VAULT = ROOT / "fixtures" / "vault"

EXPECTED = {
    "eli5_notes": 3,
    "eli5_missing_dates": 1,            # gamma has no reviewed:
    "eli5_reviewed_before_updated": 1,  # beta
    "eli5_review_stale": 0,
    "eli5_too_long": 1,                 # gamma: incident note over 160 lines
    "tasks_open": 5,                    # 2 TODO + 2 Followups + 1 #homelab elsewhere
    "tasks_outside_todo": 3,
    "tasks_overdue": 2,                 # one 📅, one [due::]
    "wikilinks_dead": 2,                # nowhere-note, diagram.png (code + Reference skipped)
    "security_reports": 2,
    "security_missing_sections": 1,     # edge report
    "unreadable": 0,
}
NAMES = ("alpha_eli5", "beta_eli5", "gamma_eli5", "plan.md", "side.md", "posture-2026", "TODO.README", "10.Homelab", "1. Projects", "Followups")


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), str(VAULT), "--today", "2026-03-01", *args],
                          capture_output=True, text=True)


def test_counts_json():
    r = run("--json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert {k: data[k] for k in EXPECTED} == EXPECTED


def test_default_and_json_output_has_no_names():
    for args in ((), ("--json",)):
        r = run(*args)
        out = r.stdout + r.stderr
        for name in NAMES:
            assert name not in out, (args, name)


def test_list_prints_names():
    r = run("--list")
    assert "alpha_eli5.md" in r.stdout
    assert "edge-posture-2026-01.md" in r.stdout


def test_review_age():
    r = run("--json", "--review-days", "30")
    # --today 2026-03-01: alpha (01-10) and beta (01-05) are older than 30 days
    assert json.loads(r.stdout)["eli5_review_stale"] == 2


def test_missing_vault_exits_2_without_path(tmp_path):
    missing = tmp_path / "secret-vault-name"
    r = subprocess.run([sys.executable, str(SCRIPT), str(missing)], capture_output=True, text=True)
    assert r.returncode == 2
    assert "secret-vault-name" not in r.stdout + r.stderr


def test_bad_today_is_a_usage_error():
    r = run("--today", "2026-13-45")
    assert r.returncode == 2
    assert "Traceback" not in r.stderr and "YYYY-MM-DD" in r.stderr


def test_bad_due_date_does_not_crash(tmp_path):
    sec = tmp_path / "10.Homelab"
    sec.mkdir()
    (sec / "TODO.README.md").write_text("- [ ] x 📅 2026-13-45\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path), "--json"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["tasks_overdue"] == 0
