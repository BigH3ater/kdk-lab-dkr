#!/usr/bin/env -S python3 -I
"""vault-lint one-shot: run scripts/vault-lint.py --json on the synced vault, push COUNTS to Loki.

The vault is private. This wrapper never prints or pushes a note name, a path, a
title or task text: it rebuilds the output line from a fixed list of integer
count keys, and it never echoes the lint script's stderr or a traceback.

Guard: an empty or missing vault must not report zeros as healthy. docs-to-vault
creates <section>/Reference on the same host, so "the section folder exists" is
not enough: the run fails unless the section holds at least one .md outside
Reference/. On failure a status line without counts is pushed.

Output: one JSON line on stdout and on Loki {job="vault-lint", host=NODE_NAME}.
Exit: 0 ok (lint findings are a metric, not a failure); 3 vault missing/empty;
4 the lint script failed or printed something unexpected; 5 the Loki push failed.

Env: VAULT (/vault), VAULT_SECTION (10.Homelab), VAULT_LINT (/lint/vault-lint.py),
LOKI_URL (empty = stdout only), NODE_NAME, LOKI_TRIES (3), LOKI_RETRY_DELAY (10).
Stdlib only.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

JOB = "vault-lint"
COUNT_KEYS = (
    "eli5_notes", "eli5_missing_dates", "eli5_reviewed_before_updated", "eli5_review_stale",
    "eli5_too_long", "tasks_open", "tasks_outside_todo", "tasks_overdue", "wikilinks_dead",
    "security_reports", "security_missing_sections", "unreadable")
SKIP_DIRS = {".obsidian", ".git", ".trash"}


def vault_populated(vault: Path, section: str) -> bool:
    """True when the section has at least one .md note outside Reference/ (the docs mirror)."""
    sec = vault / section
    if not sec.is_dir():
        return False
    for p in sec.rglob("*.md"):
        parts = p.relative_to(sec).parts
        if parts[0] != "Reference" and not SKIP_DIRS.intersection(parts):
            return True
    return False


def counts_line(raw: str) -> dict:
    """Rebuild the output from known integer keys only; raise ValueError on anything else."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    counts = {}
    for k in COUNT_KEYS:
        v = data.get(k)
        if type(v) is not int or v < 0:
            raise ValueError("bad count")
        counts[k] = v
    today = dt.date.fromisoformat(str(data.get("today"))).isoformat()
    return {"job": JOB, "status": "ok", "today": today, **counts}


def loki_push(url: str, host: str, line: str, tries: int, delay: float) -> None:
    body = {"streams": [{"stream": {"job": JOB, "host": host},
                         "values": [[str(time.time_ns()), line]]}]}
    req = urllib.request.Request(url.rstrip("/") + "/loki/api/v1/push", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(1, tries + 1):
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return
        except Exception:
            if attempt == tries:
                raise
            time.sleep(delay)


def emit(obj: dict) -> bool:
    """Print the line and push it; False when the push failed (never prints the error text)."""
    line = json.dumps(obj, sort_keys=True)
    print(line, flush=True)
    url = os.environ.get("LOKI_URL", "")
    if not url:
        return True
    try:
        loki_push(url, os.environ.get("NODE_NAME", "unknown"), line,
                  int(os.environ.get("LOKI_TRIES", "3")), float(os.environ.get("LOKI_RETRY_DELAY", "10")))
        return True
    except Exception:
        print("vault-lint: Loki push failed", file=sys.stderr)
        return False


def main() -> int:
    vault = Path(os.environ.get("VAULT", "/vault"))
    section = os.environ.get("VAULT_SECTION", "10.Homelab")
    lint = os.environ.get("VAULT_LINT", "/lint/vault-lint.py")

    if not vault_populated(vault, section):
        print("vault-lint: vault missing or empty (no notes outside Reference/)", file=sys.stderr)
        emit({"job": JOB, "status": "vault_empty"})
        return 3

    try:
        r = subprocess.run([sys.executable, "-I", lint, str(vault), "--section", section, "--json"],
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise RuntimeError("lint exit")
        out = counts_line(r.stdout.strip())
    except Exception:
        print("vault-lint: lint script failed or printed unexpected output", file=sys.stderr)
        emit({"job": JOB, "status": "lint_error"})
        return 4

    return 0 if emit(out) else 5


if __name__ == "__main__":
    sys.exit(main())
