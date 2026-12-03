#!/usr/bin/env python3
"""Keep personal data out of this public repo (docs/index.md, "Public repo: no personal data").

Three checks over the tracked tree (git ls-files):

1. Private terms: newline-separated terms from env PRIVATE_TERMS (a GitHub Actions
   secret; the list is never committed). Case-insensitive whole-word match over every
   tracked text file and path, plus commit messages (git log BASE_SHA..HEAD_SHA) and the
   PR title/body (env PR_TITLE / PR_BODY). A hit prints only "<where>:<line>: private
   term #<n>" -- never the term or the line, because CI logs are public. A file whose
   path holds a term is named "tracked path #<n>" (git ls-files order) in every message.
   PRIVATE_TERMS empty/unset -> warning, check skipped, not a failure.
2. Paths: no places.tsv, *-places.tsv, *.gpx, *.kml, *.kmz, and nothing under a path
   containing insta360-upload/ outside docs/.
3. Images: no tracked image carrying GPS EXIF (Pillow).

Exit 0 clean, 1 on any finding.
Run: python3 scripts/privacy-guard.py [--root DIR]
"""
from __future__ import annotations

import argparse
import fnmatch
import io
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".heif", ".dng"}
FORBIDDEN_NAMES = ("places.tsv", "*-places.tsv", "*.gpx", "*.kml", "*.kmz")
GPS_IFD = 0x8825
# What Pillow raises on a malformed or unsupported file / EXIF block.
PARSE_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, struct.error)


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True
    ).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def load_terms(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [t.strip() for t in raw.splitlines() if t.strip() and not t.strip().startswith("#")]


def term_patterns(terms: list[str]) -> list[re.Pattern]:
    # Whole word = not glued to another letter or digit ("-", "_", "." and "/" are
    # boundaries, so slugs and file names match too).
    return [
        re.compile(r"(?<![0-9A-Za-z])" + re.escape(t) + r"(?![0-9A-Za-z])", re.IGNORECASE)
        for t in terms
    ]


def scan_text(where: str, text: str, pats: list[re.Pattern]) -> list[str]:
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for idx, pat in enumerate(pats, 1):
            if pat.search(line):
                hits.append(f"{where}:{lineno}: private term #{idx}")
    return hits


def commit_messages(root: Path) -> list[tuple[str, str]]:
    base, head = os.environ.get("BASE_SHA", ""), os.environ.get("HEAD_SHA", "")
    if not base or not head or set(base) == {"0"}:
        return []
    proc = subprocess.run(
        ["git", "-C", str(root), "log", "--format=%H%x00%B%x01", f"{base}..{head}"],
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0:
        print("::warning::privacy-guard: could not list commits for the message check")
        return []
    msgs = []
    for rec in proc.stdout.decode("utf-8", "replace").split("\x01"):
        rec = rec.strip("\n")
        if "\x00" in rec:
            sha, body = rec.split("\x00", 1)
            msgs.append((f"commit {sha[:12]}", body))
    return msgs


def label(n: int, rel: str, masked: set[int]) -> str:
    """A tracked file's name for the log: its position when the path holds a term."""
    return f"tracked path #{n}" if n in masked else rel


def check_terms(root: Path, files: list[str]) -> tuple[list[str], set[int]]:
    """Return (findings, positions of files whose path holds a term)."""
    terms = load_terms(os.environ.get("PRIVATE_TERMS"))
    if not terms:
        print("::warning::privacy-guard: PRIVATE_TERMS is empty or unset; term check skipped")
        return [], set()
    pats = term_patterns(terms)
    hits: list[str] = []
    masked: set[int] = set()
    for n, rel in enumerate(files, 1):
        for idx, pat in enumerate(pats, 1):
            if pat.search(rel):
                masked.add(n)
                hits.append(f"tracked path #{n}: private term #{idx}")
    for n, rel in enumerate(files, 1):
        p = root / rel
        if p.is_symlink() or not p.is_file():
            continue
        data = p.read_bytes()
        if b"\0" in data[:8192]:
            # Binary (PDF text, XMP/EXIF strings in images): no line numbers.
            text = data.decode("latin-1")
            hits += [
                f"{label(n, rel, masked)} (binary): private term #{idx}"
                for idx, pat in enumerate(pats, 1)
                if pat.search(text)
            ]
            continue
        hits += scan_text(label(n, rel, masked), data.decode("utf-8", "replace"), pats)
    for where, body in commit_messages(root):
        hits += scan_text(where, body, pats)
    for env, where in (("PR_TITLE", "PR title"), ("PR_BODY", "PR body")):
        hits += scan_text(where, os.environ.get(env, ""), pats)
    return hits, masked


def check_paths(files: list[str], masked: set[int]) -> list[str]:
    bad = []
    for n, rel in enumerate(files, 1):
        name = rel.rsplit("/", 1)[-1].lower()
        if any(fnmatch.fnmatchcase(name, pat) for pat in FORBIDDEN_NAMES):
            bad.append(f"{label(n, rel, masked)}: forbidden file type (trip places / GPS track)")
        elif "insta360-upload/" in rel and not rel.startswith("docs/"):
            bad.append(f"{label(n, rel, masked)}: raw trip upload path")
    return bad


def has_gps(data: bytes) -> bool:
    from PIL import Image

    exif = None
    try:
        with Image.open(io.BytesIO(data)) as im:
            exif = im.getexif()
    except PARSE_ERRORS:
        exif = None
    if exif is None or GPS_IFD not in exif:
        # Formats Pillow cannot open (HEIC without a plugin) or EXIF it did not attach:
        # parse a raw EXIF block if one is embedded.
        at = data.find(b"Exif\x00\x00")
        if at < 0:
            return False
        exif = Image.Exif()
        try:
            exif.load(data[at:])
        except PARSE_ERRORS:
            return False
    if GPS_IFD not in exif:
        return False
    try:
        return bool(exif.get_ifd(GPS_IFD))
    except PARSE_ERRORS:
        return True


def check_images(root: Path, files: list[str], masked: set[int]) -> list[str]:
    bad = []
    for n, rel in enumerate(files, 1):
        if Path(rel).suffix.lower() not in IMAGE_EXT:
            continue
        p = root / rel
        if p.is_file() and has_gps(p.read_bytes()):
            bad.append(
                f"{label(n, rel, masked)}: image carries GPS EXIF (strip it: exiftool -gps:all= <file>)"
            )
    return bad


def report(name: str, findings: list[str]) -> bool:
    for f in findings:
        print(f"::error::{f}", flush=True)
    print(f"privacy-guard {name}: {'FAIL ' + str(len(findings)) if findings else 'ok'}", flush=True)
    return bool(findings)


def crashed(name: str, exc: Exception) -> bool:
    # Exception type only: a message or traceback can carry a path or a matched line.
    print(f"::error::privacy-guard {name}: crashed ({type(exc).__name__})", flush=True)
    return True


def run(root: Path) -> int:
    files = tracked_files(root)
    failed = False
    masked: set[int] = set()
    try:
        hits, masked = check_terms(root, files)
        failed |= report("private terms", hits)
    except Exception as exc:  # noqa: BLE001 -- never let a traceback reach the log
        failed |= crashed("private terms", exc)
        # Unknown which paths hold a term: mask every path in later messages.
        masked = set(range(1, len(files) + 1))
    for name, check in (
        ("paths", lambda: check_paths(files, masked)),
        ("image GPS", lambda: check_images(root, files, masked)),
    ):
        try:
            failed |= report(name, check())
        except Exception as exc:  # noqa: BLE001
            failed |= crashed(name, exc)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".", help="git checkout to scan (default: .)")
    args = ap.parse_args(argv)
    try:
        return run(Path(args.root).resolve())
    except Exception as exc:  # noqa: BLE001
        crashed("setup", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
