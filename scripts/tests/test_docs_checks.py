"""Tests for scripts/docs-image-drift-check.py and scripts/docs-stack-updated-check.py
on throwaway repo trees.

Run: python3 -m pytest scripts/tests/test_docs_checks.py
"""
import importlib.util
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


drift = load("docs-image-drift-check")
STALE = HERE / "docs-stack-updated-check.py"


def write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def page(stack, row, extra=""):
    fm = f"stack: {stack}\n" if stack else ""
    return f"---\ntitle: t\n{fm}updated: 2026-01-01\n---\n\n| Field | Value |\n|---|---|\n{row}\n{extra}"


# ---------- image drift ----------

def test_match_and_mismatch(tmp_path):
    write(tmp_path, {
        "stacks/proxy/compose.yaml": "services:\n  t:\n    image: traefik:v3.8.0@sha256:abc\n",
        "docs/services/ok.md": page("proxy", "| Image | `traefik:v3.8.0` (digest-pinned) |"),
        "docs/services/old.md": page("proxy", "| Images | `traefik:v3.7.19` |"),
    })
    probs = drift.check(tmp_path)
    assert len(probs) == 1
    assert "old.md:9" in probs[0] and "traefik:v3.8.0" in probs[0]


def test_spelling_must_match_stack(tmp_path):
    # Renovate groups a doc row with the pin only when the depName is identical.
    write(tmp_path, {
        "stacks/tandoor/compose.yaml": "services:\n  db:\n    image: docker.io/postgres:19.0-alpine\n",
        "stacks/wger/compose.yaml": "services:\n  db:\n    image: postgres:19.0-alpine\n",
        "docs/services/tandoor.md": page("tandoor", "| Image | `postgres:19.0-alpine` |"),
        "docs/services/wger.md": page("wger", "| Image | `postgres:19.0-alpine` |"),
    })
    probs = drift.check(tmp_path)
    assert len(probs) == 1
    assert "tandoor.md" in probs[0] and "`docker.io/postgres`" in probs[0]


def test_multi_stack_union_and_dockerfile(tmp_path):
    write(tmp_path, {
        "stacks/a/compose.yaml": "services:\n  x:\n    image: 'postgres:19.0-alpine'\n",
        "stacks/b/compose.yaml": "services:\n  y:\n    image: kdk/thing:1.0\n",
        "stacks/b/sub/Dockerfile": "FROM --platform=linux/amd64 python:3.12.16-slim AS build\nFROM build\n",
        "docs/services/multi.md": page("a, b", "| Images | `postgres:19.0-alpine`, `kdk/thing:1.0`, `python:3.12.16-slim` |"),
    })
    assert drift.check(tmp_path) == []


def test_page_without_stack_uses_stem_then_all(tmp_path):
    write(tmp_path, {
        "stacks/actual/compose.yaml": "services:\n  a:\n    image: docker.io/actualbudget/actual-server:26.11.0\n",
        "stacks/other/compose.yaml": "services:\n  o:\n    image: redis:8.12.0-alpine\n",
        "docs/services/actual.md": page(None, "| Image | `docker.io/actualbudget/actual-server:26.10.0` |"),
        "docs/services/nostack.md": page(None, "| Image | `redis:8.12.0-alpine`, `gone/image:1.0` |"),
    })
    probs = sorted(drift.check(tmp_path))
    assert len(probs) == 2
    assert "actual.md" in probs[0] and "26.11.0" in probs[0]
    assert "nostack.md" in probs[1] and "not pinned in any stack" in probs[1]


def test_sibling_stack_fallback(tmp_path):
    write(tmp_path, {
        "stacks/immich/compose.yaml": "services:\n  s:\n    image: ghcr.io/immich-app/immich-server:v3.4.2\n",
        "stacks/immich-albums/compose.yaml": "services:\n  j:\n    image: salvoxia/album:2.0.3\n",
        "docs/services/immich.md": page("immich", "| Images | `ghcr.io/immich-app/immich-server:v3.4.2`; album job `salvoxia/album:2.0.3` |"),
    })
    assert drift.check(tmp_path) == []


def test_ignored_tokens(tmp_path):
    write(tmp_path, {
        "stacks/searxng/compose.yaml": "services:\n  s:\n    image: searxng/searxng:2026.1.1\n",
        # a feature list (no backticks), bare versions, untagged repos, paths, headers
        "docs/services/searxng.md": page("searxng", "| Images | Google images, Bing images |",
                                         "| Image | `kdk/local` built, Quartz `v4.5.2`, `stacks/x/compose.yaml`, "
                                         "`Authorization: MediaBrowser`, `https://example.invalid:443` |\n"),
        "docs/services/index.md": "| Image | `nope:1` |\n",
    })
    assert drift.check(tmp_path) == []


def test_unknown_stack_is_an_error(tmp_path):
    write(tmp_path, {
        "stacks/x/compose.yaml": "services:\n  a:\n    image: alpine:3.24.4\n",
        "docs/services/x.md": page("x, typo", "| Image | `alpine:3.24.4` |"),
    })
    probs = drift.check(tmp_path)
    assert len(probs) == 1 and "no stacks/typo/" in probs[0]


def test_stage_alias_is_per_dockerfile(tmp_path):
    # "base" is a stage in one Dockerfile and a real image in another
    write(tmp_path, {
        "stacks/x/a/Dockerfile": "FROM python:3.12.16-slim AS base\nFROM base\n",
        "stacks/x/b/Dockerfile": "FROM base:1.0\n",
        "docs/services/x.md": page("x", "| Image | `base:1.0` |"),
    })
    assert drift.check(tmp_path) == []


def test_templated_image_is_not_pinned(tmp_path):
    write(tmp_path, {
        "stacks/x/compose.yaml": "services:\n  a:\n    image: ${IMG:-alpine:3.24.4}\n",
        "docs/services/x.md": page("x", "| Image | `alpine:3.24.4` |"),
    })
    assert "not pinned in any stack" in drift.check(tmp_path)[0]


def test_template_stack_ignored(tmp_path):
    write(tmp_path, {
        "stacks/_template/compose.yaml": "services:\n  a:\n    image: ghcr.io/example/app:1.2.3\n",
        "stacks/x/compose.yaml": "services:\n  a:\n    image: alpine:3.24.4\n",
        "docs/services/x.md": page("x", "| Image | `ghcr.io/example/app:1.2.3` |"),
    })
    assert "not pinned in any stack" in drift.check(tmp_path)[0]


# ---------- stack changed without updated: ----------

def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(repo, files, msg):
    write(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def stale(repo, base, head):
    r = subprocess.run([sys.executable, str(STALE), base, head], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [line for line in r.stdout.splitlines() if line.startswith("::warning")]


def svc(stack, updated):
    fm = f"stack: {stack}\n" if stack else ""
    return f"---\ntitle: t\n{fm}updated: {updated}\n---\n# t\n"


def test_stack_updated(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    base = commit(repo, {
        "stacks/media/compose.yaml": "a\n",
        "stacks/proxy/compose.yaml": "a\n",
        "stacks/actual/compose.yaml": "a\n",
        "stacks/_template/compose.yaml": "a\n",
        "stacks/nopage/compose.yaml": "a\n",
        "docs/services/media.md": svc("media", "2026-01-01"),
        "docs/services/lazylibrarian.md": svc("media", "2026-01-01"),
        "docs/services/traefik.md": svc("proxy", "2026-01-01"),
        "docs/services/actual.md": svc(None, "2026-01-01"),
        "docs/services/index.md": "---\ntitle: i\n---\n",
    }, "base")
    head = commit(repo, {
        "stacks/media/compose.yaml": "b\n",
        "stacks/proxy/compose.yaml": "b\n",
        "stacks/actual/compose.yaml": "b\n",
        "stacks/_template/compose.yaml": "b\n",
        "stacks/nopage/compose.yaml": "b\n",
        "stacks/newstack/compose.yaml": "b\n",
        "docs/services/newstack.md": svc("newstack", "2026-02-01"),
        "docs/services/media.md": svc("media", "2026-02-01"),          # bumped
        "docs/services/traefik.md": svc("proxy", "2026-01-01") + "x\n",  # edited, not bumped
    }, "head")
    warns = stale(repo, base, head)
    files = sorted(w.split("file=")[1].split(",")[0] for w in warns)
    assert files == ["docs/services/actual.md", "docs/services/lazylibrarian.md", "docs/services/traefik.md"]


def test_no_stack_change_no_warning(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    base = commit(repo, {"docs/services/x.md": svc("x", "2026-01-01"), "stacks/x/compose.yaml": "a\n"}, "base")
    head = commit(repo, {"README.md": "hi\n"}, "head")
    assert stale(repo, base, head) == []


# ---------- renovate.json file-scoped rules cover the service pages ----------

def test_renovate_file_rules_name_service_pages():
    """A file-scoped packageRule naming stacks/<s>/** must also name every service
    page that owns <s>, or Renovate puts the doc row in another group/branch than
    the compose pin and docs-image-drift fails on the Renovate PR."""
    import json
    import re

    repo = HERE.parent
    rules = json.loads((repo / "renovate.json").read_text(encoding="utf-8"))["packageRules"]
    owners = {}
    for p in (repo / "docs" / "services").glob("*.md"):
        if p.name == "index.md":
            continue
        for s in drift.page_stacks(p, repo / "stacks"):
            owners.setdefault(s, set()).add(f"docs/services/{p.name}")
    missing = []
    for rule in rules:
        files = rule.get("matchFileNames") or []
        if rule.get("matchManagers"):
            continue  # pep621 / pip / github-actions rules never see docs
        for f in files:
            m = re.fullmatch(r"stacks/(?:\{([^}]*)\}|([^/{}*]+))/\*\*", f)
            if not m:
                continue
            for s in (m.group(1) or m.group(2)).split(","):
                for page in owners.get(s, ()):
                    if page not in files:
                        missing.append((rule.get("description", "")[:40], s, page))
    assert missing == []
