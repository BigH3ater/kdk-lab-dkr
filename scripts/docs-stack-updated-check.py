#!/usr/bin/env -S python3 -I
"""Warn when a PR changes a stack but not the `updated:` date of its service page.

For every stacks/<x>/ touched between BASE and HEAD (git diff BASE...HEAD), each
docs/services/*.md that owns <x> must have a different `updated:` value at HEAD
than at BASE. A page owns <x> when <x> is in its `stack:` frontmatter (comma list),
or, with no `stack:`, when its file stem is <x>. A page new in the PR counts as
bumped; stacks/_template and stacks with no page are skipped.

Output is GitHub `::warning` annotations (one per stale page), never a failure:
a stack change can be a comment or a Renovate bump that needs no doc edit. The
workflow runs it on pull requests only and skips Renovate's PRs.

Usage: scripts/docs-stack-updated-check.py BASE_SHA HEAD_SHA   (needs full history)
Exit 0 always, except 2 on a git error. Stdlib only.
"""
import re
import subprocess
import sys

FM = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def show(rev, path):
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def field(text, name):
    m = FM.match(text or "")
    if not m:
        return None
    f = re.search(rf"^{name}:\s*(.+?)\s*$", m.group(1), re.M)
    return f.group(1).strip("'\"") if f else None


def owners(text, stem):
    raw = field(text, "stack")
    if raw is None:
        return {stem}
    return {x.strip(" '\"") for x in raw.strip("[]").split(",") if x.strip(" '\"")}


def stale_pages(base, head):
    changed = git("diff", "--name-only", f"{base}...{head}").split()
    stacks = {p.split("/")[1] for p in changed
              if p.startswith("stacks/") and p.count("/") >= 2 and not p.split("/")[1].startswith("_")}
    if not stacks:
        return []
    pages = [p for p in git("ls-tree", "--name-only", head, "docs/services/").split()
             if p.endswith(".md") and not p.endswith("/index.md")]
    out = []
    for page in sorted(pages):
        now = show(head, page)
        stem = page.rsplit("/", 1)[1][:-3]
        hit = sorted(owners(now, stem) & stacks)
        if not hit:
            continue
        before = show(base, page)
        if before is None:  # new page in this PR
            continue
        if field(before, "updated") == field(now, "updated"):
            out.append((page, hit, field(now, "updated")))
    return out


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        stale = stale_pages(argv[1], argv[2])
    except subprocess.CalledProcessError as e:
        print(f"git failed: {e.stderr.strip()}", file=sys.stderr)
        return 2
    for page, hit, upd in stale:
        print(f"::warning file={page},line=1::stacks/{', stacks/'.join(hit)} changed but "
              f"`updated: {upd}` was not bumped; check the page still matches the stack")
    print(f"docs-stack-updated-check: {len(stale)} page(s) not bumped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
