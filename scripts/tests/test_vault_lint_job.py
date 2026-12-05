"""Tests for stacks/vault-lint/run.py (the scheduled count-only job) against fixtures/vault.

Run: python3 -m pytest scripts/tests/test_vault_lint_job.py
"""
import http.server
import importlib.util
import json
import pathlib
import socket
import subprocess
import sys
import threading

import pytest

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent.parent
RUN = REPO / "stacks" / "vault-lint" / "run.py"
LINT = REPO / "scripts" / "vault-lint.py"
VAULT = ROOT / "fixtures" / "vault"
NAMES = ("alpha_eli5", "beta_eli5", "gamma_eli5", "plan.md", "side.md", "posture-2026", "TODO.README",
         "10.Homelab/", "1. Projects", "Followups", "mirror")

spec = importlib.util.spec_from_file_location("vault_lint_run", RUN)
run_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_mod)


@pytest.fixture
def loki():
    bodies = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", bodies
    srv.shutdown()


def job(vault, loki_url="", lint=LINT):
    env = {"VAULT": str(vault), "VAULT_LINT": str(lint), "LOKI_URL": loki_url, "NODE_NAME": "test",
           "LOKI_TRIES": "1", "LOKI_RETRY_DELAY": "0", "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, "-I", str(RUN)], env=env, capture_output=True, text=True, timeout=60)


def assert_private(*texts):
    for t in texts:
        for name in NAMES:
            assert name not in t, name


def test_fixture_vault_pushes_counts_only(loki):
    url, bodies = loki
    r = job(VAULT, url)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert len(lines) == 1
    out = json.loads(lines[0])
    assert out["job"] == "vault-lint" and out["status"] == "ok"
    assert out["eli5_notes"] == 3 and out["security_reports"] == 2
    assert set(out) == {"job", "status", "today", *run_mod.COUNT_KEYS}
    assert len(bodies) == 1
    stream = json.loads(bodies[0])["streams"][0]
    assert stream["stream"] == {"job": "vault-lint", "host": "test"}
    assert json.loads(stream["values"][0][1]) == out
    assert_private(r.stdout, r.stderr, *bodies)


@pytest.mark.parametrize("layout", ["empty", "no_section", "reference_only", "obsidian_only"])
def test_empty_vault_fails_without_counts(tmp_path, loki, layout):
    url, bodies = loki
    vault = tmp_path / "private-vault-name"
    vault.mkdir()
    if layout == "no_section":
        (vault / "other").mkdir()
        (vault / "other" / "note.md").write_text("x\n", encoding="utf-8")
    elif layout == "reference_only":  # docs-to-vault recreates this on an empty vault
        (vault / "10.Homelab" / "Reference").mkdir(parents=True)
        (vault / "10.Homelab" / "Reference" / "x.md").write_text("x\n", encoding="utf-8")
    elif layout == "obsidian_only":
        (vault / "10.Homelab" / ".obsidian").mkdir(parents=True)
        (vault / "10.Homelab" / ".obsidian" / "x.md").write_text("x\n", encoding="utf-8")
    r = job(vault, url)
    assert r.returncode == 3
    out = json.loads(r.stdout)
    assert out == {"job": "vault-lint", "status": "vault_empty"}
    assert not set(run_mod.COUNT_KEYS) & set(json.loads(json.loads(bodies[0])["streams"][0]["values"][0][1]))
    assert "private-vault-name" not in r.stdout + r.stderr + bodies[0]


def test_missing_vault_dir_exits_3(tmp_path):
    r = job(tmp_path / "nope")
    assert r.returncode == 3
    assert "nope" not in r.stdout + r.stderr


def test_lint_failure_exits_4_without_echoing_stderr(tmp_path):
    bad = tmp_path / "lint.py"
    bad.write_text("import sys\nsys.stderr.write('alpha_eli5.md secret\\n')\nsys.exit(1)\n", encoding="utf-8")
    r = job(VAULT, lint=bad)
    assert r.returncode == 4
    assert json.loads(r.stdout) == {"job": "vault-lint", "status": "lint_error"}
    assert_private(r.stdout, r.stderr)


def test_lint_printing_names_is_rejected(tmp_path):
    bad = tmp_path / "lint.py"
    payload = {k: 0 for k in run_mod.COUNT_KEYS}
    payload.update(today="2026-01-01", tasks_open="alpha_eli5.md")
    bad.write_text(f"print({json.dumps(json.dumps(payload))})\n", encoding="utf-8")
    r = job(VAULT, lint=bad)
    assert r.returncode == 4
    assert_private(r.stdout, r.stderr)


def test_counts_line_drops_unknown_keys():
    raw = {k: 1 for k in run_mod.COUNT_KEYS}
    raw.update(check="vault-lint", today="2026-03-01", extra="alpha_eli5.md")
    out = run_mod.counts_line(json.dumps(raw))
    assert "extra" not in out and out["today"] == "2026-03-01"


@pytest.mark.parametrize("bad", [True, -1, 1.5, None, "3"])
def test_counts_line_rejects_non_int(bad):
    raw = {k: 0 for k in run_mod.COUNT_KEYS}
    raw.update(today="2026-03-01", tasks_open=bad)
    with pytest.raises(ValueError):
        run_mod.counts_line(json.dumps(raw))


def test_loki_down_exits_5():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = job(VAULT, f"http://127.0.0.1:{port}")
    assert r.returncode == 5
    assert json.loads(r.stdout)["status"] == "ok"   # the line still reaches stdout
    assert "Loki push failed" in r.stderr
    assert_private(r.stdout, r.stderr)
