#!/usr/bin/env -S python3 -I
"""Image drift check: the `Image` row of each service page vs the pinned tags in stacks/.

Rules:
  - Pages: docs/services/*.md (index.md skipped). Only table rows whose first cell is
    `Image` or `Images` (bold allowed) are read; the rest of the page is not checked.
  - Doc tokens: only backticked `repo:tag` tokens count (`traefik:v3.8.0`,
    `ghcr.io/x/y:1.2@sha256:...`). The digest is dropped. A token with no tag
    (`kdk/dashboard-mealplan`), a bare version (`v4.5.2`), a path or a URL is ignored,
    so write images as `repo:tag` to have them checked. A row with no backticked
    image (searxng's "Images" row lists search engines) checks nothing.
  - Pinned tags: every `image:` line in stacks/<s>/compose*.y*ml plus every `FROM`
    in stacks/<s>/**/Dockerfile* (so local builds' base images count). The repo must
    be spelled exactly as the compose file/Dockerfile does (`docker.io/wger/server`,
    not `wger/server`): Renovate's custom manager for these rows (renovate.json)
    puts a doc row in the same branch as the pin only when the depName is identical.
    Another spelling of an image the page's stack pins is an error. A templated
    reference (`image: ${IMAGE}`, `FROM ${BASE}`, any `$`) is skipped, so a row
    naming such an image errors as "not pinned in any stack": pin it literally.
  - Stacks of a page: its `stack:` frontmatter (a comma list is the union of all
    listed stacks); with no `stack:` the page stem (stacks/<stem>/) if that exists.
    A `stack:` value with no stacks/<value>/ directory is an error (typo or removed).
    A page with neither has no stack: its tokens are compared with all stacks.
  - Match: a doc repo found in the page's stacks must use one of the tags pinned
    there; a repo not in the page's stacks falls back to every stack (an image
    documented on a sibling page, e.g. the immich album job). The tag must match
    exactly. A repo pinned in no stack at all is an error too (image removed).

Usage: scripts/docs-image-drift-check.py [REPO_ROOT]   (default: .; exit 1 on drift)
Stdlib only.
"""
import re
import sys
from collections import defaultdict
from pathlib import Path

FM = re.compile(r"\A---\n(.*?)\n---\n", re.S)
ROW = re.compile(r"^\|\s*(?:\*\*)?Images?(?:\*\*)?\s*\|(.*)$")
TICK = re.compile(r"`([^`\n]+)`")
# repo[:tag] with an optional digest; no spaces, no scheme, no leading slash.
REF = re.compile(r"^(?P<repo>[a-z0-9][a-z0-9._/-]*):(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]*)(?:@sha256:[0-9a-f]+)?$")
IMAGE = re.compile(r"^\s*image:\s*['\"]?([^'\"\s#]+)")
FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*([^\s]+)", re.I)


def norm(repo: str) -> str:
    return repo.lower()


def loose(repo: str) -> str:
    """Docker Hub spellings of one image compare equal: drop docker.io/ and library/."""
    for p in ("docker.io/", "index.docker.io/", "library/"):
        if repo.startswith(p):
            repo = repo[len(p):]
    return repo


def split_ref(ref: str):
    """'repo:tag@sha256:..' -> (repo, tag); tag None when untagged or templated."""
    ref = ref.split("@", 1)[0]
    if "$" in ref:
        return None, None
    head, _, last = ref.rpartition("/")
    if ":" in last:
        name, tag = last.split(":", 1)
        return norm(f"{head}/{name}" if head else name), tag
    return norm(ref), None


def stack_images(stack_dir: Path):
    """{repo: {tag}} pinned in one stack directory."""
    out = defaultdict(set)
    files = sorted(stack_dir.glob("compose*.y*ml"))
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            m = IMAGE.match(line)
            if m:
                repo, tag = split_ref(m.group(1))
                if repo:
                    out[repo].add(tag)
    for f in sorted(stack_dir.rglob("Dockerfile*")):
        stages = set()  # build-stage aliases are per Dockerfile
        for line in f.read_text(encoding="utf-8").splitlines():
            m = FROM.match(line)
            if not m:
                continue
            a = re.search(r"\bAS\s+(\S+)", line, re.I)
            if a:
                stages.add(a.group(1).lower())
            if m.group(1).lower() in stages:
                continue
            repo, tag = split_ref(m.group(1))
            if repo:
                out[repo].add(tag)
    return out


def page_stacks(page: Path, stacks_root: Path):
    m = FM.match(page.read_text(encoding="utf-8"))
    if m:
        s = re.search(r"^stack:\s*(.+?)\s*$", m.group(1), re.M)
        if s:
            raw = s.group(1).strip("[]'\"")
            return [x.strip(" '\"") for x in raw.split(",") if x.strip(" '\"")]
    return [page.stem] if (stacks_root / page.stem).is_dir() else []


def doc_refs(page: Path):
    """[(line_no, repo, tag, token)] from the page's Image rows."""
    out = []
    for n, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        m = ROW.match(line)
        if not m:
            continue
        for tok in TICK.findall(m.group(1)):
            tok = tok.strip()
            if "://" in tok or not REF.match(tok):
                continue
            repo, tag = split_ref(tok)
            if repo and tag:
                out.append((n, repo, tag, tok))
    return out


def check(root: Path):
    stacks_root = root / "stacks"
    per_stack = {d.name: stack_images(d) for d in sorted(stacks_root.iterdir())
                 if d.is_dir() and not d.name.startswith((".", "_"))}
    everywhere = defaultdict(set)
    for imgs in per_stack.values():
        for repo, tags in imgs.items():
            everywhere[repo] |= tags
    problems = []
    for page in sorted((root / "docs" / "services").glob("*.md")):
        if page.name == "index.md":
            continue
        local = defaultdict(set)
        rel = page.relative_to(root).as_posix()
        for s in page_stacks(page, stacks_root):
            if s not in per_stack:
                problems.append(f"{rel}:1: `stack: {s}` but there is no stacks/{s}/")
                continue
            for repo, tags in per_stack[s].items():
                local[repo] |= tags
        for n, repo, tag, tok in doc_refs(page):
            other = [r for r in local if r != repo and loose(r) == loose(repo)]
            if repo not in local and other:
                problems.append(f"{rel}:{n}: `{tok}`: spell the repo as the stack does, `{other[0]}`")
                continue
            pinned = local.get(repo) or everywhere.get(repo)
            if not pinned:
                problems.append(f"{rel}:{n}: `{tok}` is not pinned in any stack")
            elif tag not in pinned:
                want = ", ".join(sorted(t for t in pinned if t)) or "untagged"
                problems.append(f"{rel}:{n}: `{tok}` but stacks pin {repo}:{want}")
    return problems


def main(argv):
    root = Path(argv[1] if len(argv) > 1 else ".")
    problems = check(root)
    for p in problems:
        print(f"ERROR {p}")
    print(f"docs-image-drift-check: {len(problems)} drift(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
