"""stacks/wizarr: upstream refuses existing LDAP users, and the pins agree.

fixtures/client_<version>.py is upstream's /app/app/services/ldap/client.py,
byte for byte from the image the Dockerfile FROM pins (docker create + docker cp
from ghcr.io/wizarrrr/wizarr:v2026.12.2@sha256:078d754c..., 2026-12-28).
Upstream licence: MIT. The fixture name follows the FROM version, so a
Renovate bump stays red until the new upstream file is copied in and re-read.

Until v2026.12.0 Wizarr's create_user() overwrote an existing entry's mail and
password (finding F1, GHSA-6hqr-cjjg-c9v7) and the lab carried a local patch.
Upstream's fix replaced it; these tests check that the fix is still there.
"""
import ast
import hashlib
import re
from pathlib import Path

STACK = Path(__file__).resolve().parents[1]
REPO = STACK.parents[1]
FIXTURE_SHA256 = "bf4ea414f23c73f29390a5c9f30bc0535ded8942684318dadcdacdffc50c2559"


def _from_ref():
    refs = re.findall(r"^FROM\s+(\S+)", (STACK / "Dockerfile").read_text(), re.M)
    assert len(refs) == 1, refs
    return refs[0]


def _version():
    return _from_ref().split(":", 1)[1].split("@")[0]


def _fixture():
    return STACK / f"tests/fixtures/client_{_version()}.py"


def _func(tree, cls, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return item
    raise AssertionError(f"{cls}.{name} not found")


def _methods(tree, cls):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return {i.name for i in node.body if isinstance(i, ast.FunctionDef)}
    raise AssertionError(f"{cls} not found")


def _calls(fn):
    return {n.func.attr for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def test_fixture_matches_the_from_pin():
    # A FROM bump fails here until the new upstream file is in fixtures/.
    assert _fixture().is_file(), f"copy upstream client.py to {_fixture().name}"
    assert hashlib.sha256(_fixture().read_bytes()).hexdigest() == FIXTURE_SHA256


def test_upstream_create_user_refuses_existing_entries():
    src = _fixture().read_text()
    tree = ast.parse(src)
    fn = _func(tree, "LDAPClient", "create_user")
    calls = _calls(fn)
    # Looks the name up first, refuses a hit, and only ever adds a new entry.
    assert "_existing_user_dn" in calls
    assert "_create_new_user" in calls
    assert not calls & {"modify", "_update_existing_user"}
    assert "modify_password" not in ast.get_source_segment(src, fn)
    assert "warning" in calls
    # The helper that overwrote mail + password is gone from the class.
    assert "_update_existing_user" not in _methods(tree, "LDAPClient")


def test_upstream_existing_user_lookup_searches_the_whole_user_base():
    fn = _func(ast.parse(_fixture().read_text()), "LDAPClient", "_existing_user_dn")
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    assert "SUBTREE" in names and "BASE" not in names


def test_dockerfile_from_is_digest_pinned_upstream():
    assert re.fullmatch(r"ghcr\.io/wizarrrr/wizarr:v[\d.]+@sha256:[0-9a-f]{64}", _from_ref())


def test_dockerfile_pins_the_shipped_client_to_the_fixture():
    # The build checks the image's client.py against the reviewed fixture's hash,
    # so the two can never drift: same hash here, in the Dockerfile, and on disk.
    dockerfile = (STACK / "Dockerfile").read_text()
    pinned = re.findall(
        r'^RUN echo "([0-9a-f]{64})  /app/app/services/ldap/client\.py" \\\n\s+\| sha256sum -c -$',
        dockerfile, re.M)
    assert pinned == [FIXTURE_SHA256]
    assert hashlib.sha256(_fixture().read_bytes()).hexdigest() == pinned[0]


def test_local_tag_and_docs_match_the_from_pin():
    # A Renovate FROM bump turns this red until the local tag and the docs row
    # move with it: the cue to re-check upstream's LDAP create path.
    ref, version = _from_ref(), _version()
    compose = (STACK / "compose.yaml").read_text()
    assert re.search(rf"^\s+image: kdk/wizarr:{re.escape(version)}-kdk\d+$", compose, re.M)
    assert "build:" in compose
    docs = (REPO / "docs/services/wizarr.md").read_text()
    assert f"`{ref}`" in docs


def test_build_context_is_the_dockerfile_only():
    ignore = (STACK / ".dockerignore").read_text().split()
    assert {"*", "!Dockerfile"} <= set(ignore)


def test_dockerfile_apk_upgrade_has_cache_buster():
    # Bumping APK_REFRESH is the only in-file way to re-run the cached apk layer.
    dockerfile = (STACK / "Dockerfile").read_text()
    assert re.search(r"^ARG APK_REFRESH=\d{4}-\d{2}-\d{2}$", dockerfile, re.M)
    assert re.search(r"^RUN echo \"apk refresh \$APK_REFRESH\" && apk upgrade --no-cache$", dockerfile, re.M)
