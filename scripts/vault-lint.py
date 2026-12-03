#!/usr/bin/env -S python3 -I
"""Lint the homelab part of an Obsidian vault and report COUNTS ONLY.

The vault is private: the default and --json output never contain a note name, a
path or any note text, and neither do warnings or errors. Only --list prints note
names, and it is for a local terminal only: never use it in CI, a scheduled job,
a log shipper or anything that leaves the machine.

Scope is the section folder (--section, default 10.Homelab) under VAULT:

  eli5_notes              Explained/**/*_eli5.md
  eli5_missing_dates      ELI5 notes without `updated:` or `reviewed:` frontmatter
  eli5_reviewed_before_updated   `reviewed:` older than `updated:`
  eli5_review_stale       `reviewed:` older than --review-days (default 90)
  eli5_too_long           over the homelab-eli5 skill cap: 250 lines for a setup
                          note, 160 for an incident note (one with a
                          "## What happened" heading)
  tasks_open              open tasks (`- [ ]`) in the section, plus open tasks
                          tagged #homelab anywhere in the vault
  tasks_outside_todo      of those, the ones not in <section>/TODO.README.md
  tasks_overdue           open tasks with a due date (`📅 YYYY-MM-DD` or
                          `[due:: YYYY-MM-DD]`) before --today
  wikilinks_dead          [[links]] in the section that resolve to no vault file
                          (by file name, case-insensitive, or by a trailing part
                          of its vault path;
                          code fences and inline code ignored)
  security_reports        Security/*-posture-*.md (the homelab-security-review naming)
  security_missing_sections   reports lacking a heading for one of: executive
                          summary; currency/version/CVE/advisory table; findings;
                          could not verify (the skill's report format)
  unreadable              files that could not be read as UTF-8

Reference/ (the read-only mirror of the repo's docs/) is skipped everywhere.

Usage: scripts/vault-lint.py VAULT [--section 10.Homelab] [--json] [--list]
                             [--today YYYY-MM-DD] [--review-days N]
Exit 0 (it reports, it does not gate); 2 when VAULT/section is missing. Stdlib only.
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

FM = re.compile(r"\A---\n(.*?)\n---\n", re.S)
FENCE = re.compile(r"```.*?```", re.S)
INLINE = re.compile(r"`[^`\n]*`")
WIKI = re.compile(r"!?\[\[([^\]|#\n]*)(?:#[^\]|\n]*)?(?:\|[^\]\n]*)?\]\]")
OPEN_TASK = re.compile(r"^\s*[-*] \[ \] ", re.M)
DUE = re.compile(r"(?:📅\s*|\[due::\s*)(\d{4}-\d{2}-\d{2})")
SETUP_CAP, INCIDENT_CAP = 250, 160
SECURITY_SECTIONS = {
    "executive_summary": re.compile(r"executive summary", re.I),
    "currency": re.compile(r"currency|version|cve|advisor", re.I),
    "findings": re.compile(r"findings", re.I),
    "could_not_verify": re.compile(r"could not verify", re.I),
}
SKIP_DIRS = {".obsidian", ".git", ".trash"}


def iso(s):
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def iso_arg(s):
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD") from None


def date(fm, name):
    m = re.search(rf"^{name}:\s*['\"]?(\d{{4}}-\d{{2}}-\d{{2}})", fm, re.M)
    return iso(m.group(1)) if m else None


def md_files(root):
    for p in sorted(root.rglob("*.md")):
        if not SKIP_DIRS.intersection(p.relative_to(root).parts):
            yield p


def lint(vault: Path, section: str, today: dt.date, review_days: int):
    sec = vault / section
    counts = {k: 0 for k in (
        "eli5_notes", "eli5_missing_dates", "eli5_reviewed_before_updated", "eli5_review_stale",
        "eli5_too_long", "tasks_open", "tasks_outside_todo", "tasks_overdue", "wikilinks_dead",
        "security_reports", "security_missing_sections", "unreadable")}
    names = {k: [] for k in counts}

    def hit(key, rel, n=1):
        counts[key] += n
        names[key].append(rel)

    texts = {}
    by_name, by_path = set(), set()
    for p in vault.rglob("*"):
        rel = p.relative_to(vault)
        if not p.is_file() or SKIP_DIRS.intersection(rel.parts):
            continue
        by_name.add(p.name.lower())
        # every trailing part of the path resolves, as in Obsidian ([[Followups/plan]])
        low = [x.lower() for x in rel.parts]
        for i in range(len(low)):
            r = "/".join(low[i:])
            by_path.add(r)
            if r.endswith(".md"):
                by_path.add(r[:-3])
        if p.suffix == ".md":
            by_name.add(p.stem.lower())
            try:
                texts[p] = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                counts["unreadable"] += 1
    reference = sec / "Reference"
    todo = sec / "TODO.README.md"

    for p, text in texts.items():
        rel = p.relative_to(vault).as_posix()
        in_sec = sec in p.parents and reference not in p.parents
        if not in_sec and "#homelab" not in text:
            continue
        # tasks: whole section, or #homelab-tagged task lines elsewhere
        for line in text.splitlines():
            if not OPEN_TASK.match(line) or (not in_sec and "#homelab" not in line):
                continue
            hit("tasks_open", rel)
            if p != todo:
                hit("tasks_outside_todo", rel)
            d = DUE.search(line)
            if d and (iso(d.group(1)) or today) < today:
                hit("tasks_overdue", rel)
        if not in_sec:
            continue
        body = INLINE.sub("", FENCE.sub("", text))
        for target in WIKI.findall(body):
            t = target.strip().lower()
            if t and t not in by_name and t not in by_path and t + ".md" not in by_name:
                hit("wikilinks_dead", rel)
        parts = p.relative_to(sec).parts
        m = FM.match(text)
        fm = m.group(1) if m else ""
        if parts[0] == "Explained" and p.name.endswith("_eli5.md"):
            hit("eli5_notes", rel)
            upd, rev = date(fm, "updated"), date(fm, "reviewed")
            if not upd or not rev:
                hit("eli5_missing_dates", rel)
            if upd and rev and rev < upd:
                hit("eli5_reviewed_before_updated", rel)
            if rev and (today - rev).days > review_days:
                hit("eli5_review_stale", rel)
            cap = INCIDENT_CAP if re.search(r"^## What happened", text, re.M) else SETUP_CAP
            if len(text.splitlines()) > cap:
                hit("eli5_too_long", rel)
        if parts[0] == "Security" and len(parts) == 2 and re.search(r"-posture-", p.name):
            hit("security_reports", rel)
            heads = "\n".join(re.findall(r"^#{1,3} .*$", text, re.M))
            if not all(rx.search(heads) for rx in SECURITY_SECTIONS.values()):
                hit("security_missing_sections", rel)
    return counts, names


def main():
    ap = argparse.ArgumentParser(description="Count-only lint of a vault's homelab notes.")
    ap.add_argument("vault")
    ap.add_argument("--section", default="10.Homelab")
    ap.add_argument("--json", action="store_true", help="one JSON object (for Loki)")
    ap.add_argument("--list", action="store_true",
                    help="also print note names per check: LOCAL USE ONLY, never in CI or logs")
    ap.add_argument("--today", type=iso_arg, default=dt.date.today())
    ap.add_argument("--review-days", type=int, default=90)
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()
    if not (vault / a.section).is_dir():
        print("vault-lint: vault or section folder not found", file=sys.stderr)
        return 2
    counts, names = lint(vault, a.section, a.today, a.review_days)
    if a.json:
        print(json.dumps({"check": "vault-lint", "today": a.today.isoformat(), **counts}, sort_keys=True))
    else:
        for k, v in counts.items():
            print(f"{k}: {v}")
    if a.list:
        for k, v in names.items():
            for rel in sorted(set(v)):
                print(f"{k}\t{rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
