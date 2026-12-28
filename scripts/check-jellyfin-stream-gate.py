#!/usr/bin/env python3
"""Consistency checks for the Jellyfin stream gate (stacks/jellyfin/compose.yaml).

1. The open `jellyfin` router's rule is the exact complement of the gate router
   `jellyfin-stream`: both carry the same media-path expression. If the copies
   drift, a media path can land on the open router (the file, no token check),
   or a normal path on the gate. The gate's explicit priority must also beat
   the open router's default priority (Traefik: the rule's length).
2. The gate's auth wiring is intact: the gate router runs the ForwardAuth
   middleware, uses the same service and entrypoints as the open router,
   the middleware points at the shim with trustForwardHeader=false and the
   expected authRequestHeaders, and the shim keeps its pinned 10.211.2.4
   (Jellyfin's Known proxies trusts that address).
3. The `kdk.config-rev` label on jellyfin-stream-auth equals the hash of
   stacks/jellyfin/stream-auth/. nginx reads its config at start only; the label
   change is what makes a deploy recreate the container, so a stale label would
   leave the old config running.

Usage: scripts/check-jellyfin-stream-gate.py [--write]   (--write fixes the label)
Stdlib only; reads the compose file as text.
"""
import hashlib
import pathlib
import re
import sys

COMPOSE = pathlib.Path("stacks/jellyfin/compose.yaml")
CONF_DIR = pathlib.Path("stacks/jellyfin/stream-auth")
HOST = "Host(`jellyfin.kmkdp.com`)"
GATE_RE = re.compile(r"^" + re.escape(HOST + " && !Method(`OPTIONS`) && (") + r"(?P<p>.+)\)$")
OPEN_RE = re.compile(r"^" + re.escape(HOST + " && (Method(`OPTIONS`) || !(") + r"(?P<p>.+)\)\)$")
MW = "traefik.http.middlewares.jellyfin-stream-auth.forwardauth."
GR = "traefik.http.routers.jellyfin-stream."
OR = "traefik.http.routers.jellyfin."
EXPECT = {
    GR + "middlewares": "jellyfin-stream-auth",
    MW + "address": "http://jellyfin-stream-auth.:8080/auth",
    MW + "trustForwardHeader": "false",
    MW + "authRequestHeaders": "Authorization,User-Agent,Cf-Connecting-Ip",
}
SHIM_PIN = "10.211.2.4"
REV_RE = re.compile(r'^(?P<pre>\s*kdk\.config-rev:\s*")(?P<v>[^"]*)(?P<post>".*)$', re.M)


def label(text, key):
    m = re.search(r'^\s*' + re.escape(key) + r':\s*"(?P<v>.*)"\s*$', text, re.M)
    return m.group("v") if m else None


def conf_hash():
    h = hashlib.sha256()
    for f in sorted(p for p in CONF_DIR.rglob("*") if p.is_file()):
        h.update(f.relative_to(CONF_DIR).as_posix().encode() + b"\0")
        h.update(f.read_bytes() + b"\0")
    return "sha256-" + h.hexdigest()[:16]


def main():
    write = "--write" in sys.argv[1:]
    text = COMPOSE.read_text()
    errors = []

    gate = label(text, "traefik.http.routers.jellyfin-stream.rule")
    open_ = label(text, "traefik.http.routers.jellyfin.rule")
    g = GATE_RE.match(gate or "")
    o = OPEN_RE.match(open_ or "")
    if not g:
        errors.append("jellyfin-stream.rule is not `Host(...) && !Method(`OPTIONS`) && (<paths>)`")
    if not o:
        errors.append("jellyfin.rule is not `Host(...) && (Method(`OPTIONS`) || !(<paths>))`")
    if g and o and g.group("p") != o.group("p"):
        errors.append("the media-path expression differs between jellyfin-stream.rule and jellyfin.rule")
    if g and "PathRegexp(" not in g.group("p"):
        errors.append("jellyfin-stream.rule has no PathRegexp")
    prio = label(text, "traefik.http.routers.jellyfin-stream.priority")
    open_len = len((open_ or "").replace("$$", "$"))
    if not (prio or "").isdigit() or int(prio) <= open_len:
        errors.append(f"jellyfin-stream.priority ({prio!r}) must be a number above the jellyfin "
                      f"router's default priority (its rule length, {open_len})")

    for key, want_v in EXPECT.items():
        got = label(text, key)
        if got != want_v:
            errors.append(f"{key} is {got!r}, expected {want_v!r}")
    gate_svc = label(text, GR + "service")
    open_svc = label(text, OR + "service") or "jellyfin"  # Traefik's default: the container's one service
    if gate_svc != open_svc or label(text, f"traefik.http.services.{gate_svc}.loadbalancer.server.port") is None:
        errors.append(f"jellyfin-stream.service is {gate_svc!r}; it must be the open router's service "
                      f"({open_svc!r}), defined on the jellyfin container")
    if label(text, GR + "entrypoints") != label(text, OR + "entrypoints"):
        errors.append("jellyfin-stream.entrypoints differ from jellyfin.entrypoints")
    shim = re.search(r"^  jellyfin-stream-auth:\n(?P<body>(?:^(?:    .*|\s*)\n)+)", text, re.M)
    if not shim or not re.search(r"^\s+ipv4_address:\s*" + re.escape(SHIM_PIN) + r"\s*$", shim.group("body"), re.M):
        errors.append(f"service jellyfin-stream-auth is not pinned at ipv4_address {SHIM_PIN} "
                      "(Jellyfin Known proxies trusts that address)")

    want = conf_hash()
    revs = list(REV_RE.finditer(text))
    if len(revs) != 1:
        errors.append(f"expected exactly one kdk.config-rev label, found {len(revs)}")
    elif revs[0].group("v") != want:
        if write:
            m = revs[0]
            text = text[:m.start()] + m.group("pre") + want + m.group("post") + text[m.end():]
            COMPOSE.write_text(text)
            print(f"kdk.config-rev set to {want}")
        else:
            errors.append(f"kdk.config-rev is {revs[0].group('v')!r}, stream-auth/ hashes to {want!r} "
                          "(run: python3 scripts/check-jellyfin-stream-gate.py --write)")

    for e in errors:
        print(f"::error file={COMPOSE}::{e}")
    print(f"jellyfin stream gate: {len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
