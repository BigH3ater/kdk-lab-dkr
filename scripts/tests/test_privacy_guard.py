"""Tests for scripts/privacy-guard.py on throwaway git repos.

Run: python3 -m pytest scripts/tests/test_privacy_guard.py   (needs Pillow)
"""
import importlib.util
import io
import pathlib
import subprocess

import pytest
from PIL import Image

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "privacy-guard.py"
spec = importlib.util.spec_from_file_location("privacy_guard", SCRIPT)
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)

TERM = "Zorblax"  # made-up stand-in for a private place name


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("PRIVATE_TERMS", "PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA"):
        monkeypatch.delenv(var, raising=False)


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def make_repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def jpeg(gps: bool) -> bytes:
    im = Image.new("RGB", (4, 4), "white")
    exif = Image.Exif()
    exif[0x010F] = "test-camera"
    if gps:
        exif[pg.GPS_IFD] = {1: "N", 2: (45.0, 30.0, 0.0), 3: "W", 4: (69.0, 15.0, 0.0)}
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def run(repo, capsys):
    rc = pg.main(["--root", str(repo)])
    return rc, capsys.readouterr().out


def test_clean_repo_without_secret_warns_and_passes(tmp_path, capsys):
    repo = make_repo(tmp_path, {"README.md": f"we went to {TERM}\n", "a.jpg": jpeg(False)})
    rc, out = run(repo, capsys)
    assert rc == 0
    assert "PRIVATE_TERMS is empty or unset" in out
    assert "privacy-guard image GPS: ok" in out


def test_term_hit_is_masked(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path, {
        "docs/a.md": "line one\nthe zorblax run\n",
        "docs/b.md": "romzorblaxine is a different word\n",
        f"docs/2025-08-{TERM.lower()}.md": "x\n",
    })
    monkeypatch.setenv("PRIVATE_TERMS", f"# comment\nother-term\n{TERM}\n")
    monkeypatch.setenv("PR_TITLE", f"Photos from {TERM.upper()}")
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "docs/a.md:2: private term #2" in out
    assert "docs/b.md" not in out
    assert "PR title:1: private term #2" in out
    assert "tracked path #" in out
    assert TERM.lower() not in out.lower()


def test_term_in_commit_message(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path, {"a.txt": "x\n"})
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("y\n")
    git(repo, "commit", "-qam", f"subject\n\nbody mentions {TERM}")
    monkeypatch.setenv("PRIVATE_TERMS", TERM)
    monkeypatch.setenv("BASE_SHA", base)
    monkeypatch.setenv("HEAD_SHA", git(repo, "rev-parse", "HEAD"))
    rc, out = run(repo, capsys)
    assert rc == 1
    assert ":3: private term #1" in out
    assert TERM.lower() not in out.lower()


@pytest.mark.parametrize("rel", [
    "places.tsv", "docs/runbooks/trip-places.tsv", "x/track.GPX", "a.kml", "b.kmz",
    "stacks/foo/insta360-upload/Trip/IMG_1.insp",
])
def test_forbidden_paths(tmp_path, capsys, rel):
    repo = make_repo(tmp_path, {rel: "x\n", "ok.md": "fine\n"})
    rc, out = run(repo, capsys)
    assert rc == 1
    assert rel in out


def test_allowed_paths(tmp_path, capsys):
    repo = make_repo(tmp_path, {
        "docs/runbooks/insta360-upload/notes.md": "doc\n",
        "places.tsv.example.md": "x\n",
        "replaces.tsv": "x\n",
    })
    rc, out = run(repo, capsys)
    assert rc == 0, out


def test_gps_image_fails(tmp_path, capsys):
    repo = make_repo(tmp_path, {"img/with-gps.jpg": jpeg(True), "img/no-gps.jpg": jpeg(False)})
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "img/with-gps.jpg: image carries GPS EXIF" in out
    assert "no-gps.jpg" not in out


def test_raw_exif_block_fallback():
    # Bytes Pillow cannot open as an image but that embed an EXIF block (as a HEIC would).
    data = b"\x00junk-container\x00" + jpeg(True)[2:]
    assert pg.has_gps(data)
    assert not pg.has_gps(b"\x00junk-container\x00" + jpeg(False)[2:])


def test_term_in_path_is_masked_in_every_check(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path, {
        f"docs/{TERM}-places.tsv": f"20250101\t0900\t0915\t{TERM.lower()}-harbor\n",
        f"img/{TERM.lower()}.jpg": jpeg(True),
        f"stacks/x/insta360-upload/{TERM}/a.txt": "x\n",
    })
    monkeypatch.setenv("PRIVATE_TERMS", TERM)
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "private terms: FAIL" in out
    assert "paths: FAIL 2" in out
    assert "image GPS: FAIL 1" in out
    assert ": forbidden file type" in out and ": raw trip upload path" in out
    assert TERM.lower() not in out.lower()


def test_crash_prints_type_only(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path, {"ok.md": "fine\n"})

    def boom(*_a):
        raise ValueError(f"/secret/{TERM}/path")

    monkeypatch.setattr(pg, "check_paths", boom)
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "paths: crashed (ValueError)" in out
    assert "image GPS: ok" in out
    assert TERM.lower() not in out.lower()


def test_term_in_binary_file(tmp_path, capsys, monkeypatch):
    repo = make_repo(tmp_path, {"blob.bin": b"x\0" + TERM.encode() + b"\0y", "ok.md": "fine\n"})
    monkeypatch.setenv("PRIVATE_TERMS", TERM)
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "blob.bin (binary): private term #1" in out
    assert TERM.lower() not in out.lower()
