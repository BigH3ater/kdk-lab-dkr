#!/usr/bin/env python3
"""Apply an HA registry plan: the area / floor / label / name cleanup in registry_plan.json (default),
or another plan via --plan (vacuum_plan.json: the 2026-12-11 vacuum rename; printer_plan.json:
the 2026-12-23 P1S serial-number rename).

Standard library only (the laptop has no websockets/PyYAML).

  ha_registry.py snapshot            read registries + HomeKit include list -> snapshot JSON
  ha_registry.py plan                dry-run: validate the plan against live HA, print every call
  ha_registry.py apply               snapshot, then run the calls (journal JSONL next to the snapshot);
                                     refuses to run again while a journal exists unless --resume FIRST_SNAPSHOT
  ha_registry.py rollback SNAPSHOT   put names / areas / labels / HomeKit back; always pass the FIRST
                                     pre-apply snapshot
  ha_registry.py verify              exit 1 unless live HA (HomeKit include list too) matches the plan
  ha_registry.py z2m [--execute]     print (or publish via HA mqtt.publish) the z2m friendly_name renames
  ha_registry.py refs [ROOT]         list repo lines that still use a renamed entity_id
  ha_registry.py helpers save|restore FILE|cleanup [--execute] [--reverse]
                                     YAML helpers renamed in git (plan "yaml_renames"): save the old
                                     input_datetime values before the deploy, set them on the new ids
                                     after it, then remove the orphaned old registry entries

The token is an admin long-lived token: HA_TOKEN env or --token-file (0600). It is never printed.
`snapshot`, `plan`, `verify` and `helpers save` only read. The one exception: `plan` opens the HomeKit
options flow, submits its first (init) step to see the include form, and aborts the flow.
The init step only moves the flow forward and saves nothing.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import ssl
import struct
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = HERE / "registry_plan.json"
DEFAULT_URL = "http://10.1.30.21:8123"
# Platforms other sessions own this round; the plan must never rename their entities.
PROTECTED_PLATFORMS = {"roborock", "bambu_lab", "rest", "nut"}
PROTECTED_ID = re.compile(r"(^|\.)(rr_|p1s_|mr_slave|miss_slave)")


PLAN_LISTS = ("floors", "labels", "areas", "devices", "entities")


def plan_defaults(plan: dict) -> dict:
    """A plan may leave out the sections it does not touch (vacuum_plan.json has no floors/areas)."""
    return {**{k: [] for k in PLAN_LISTS}, **plan}


def protected(plan: dict, entity_id: str, platform: str | None = None) -> bool:
    """PROTECTED_ID unless the plan explicitly takes over that id prefix (protected_override.id_prefixes).
    When the override also names platforms, it covers only entities of those platforms: printer_plan.json
    takes over p1s_ for bambu_lab, while the package's p1s_ template adapters and helpers stay protected."""
    if not PROTECTED_ID.search(entity_id):
        return False
    override = plan.get("protected_override") or {}
    prefixes = override.get("id_prefixes") or []
    if not any(entity_id.split(".", 1)[-1].startswith(px) for px in prefixes):
        return True
    platforms = override.get("platforms") or []
    return bool(platforms) and platform not in platforms


def protected_platforms(plan: dict) -> set:
    return PROTECTED_PLATFORMS - set((plan.get("protected_override") or {}).get("platforms") or [])


def slugify(name: str) -> str:
    """Same result as HA's slugify for the plain ASCII names used here."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


# --------------------------------------------------------------------------- transport
class WS:
    """Minimal RFC 6455 client (text frames, client masking, fragmentation, ping)."""

    def __init__(self, url: str):
        u = urllib.parse.urlparse(url)
        secure = u.scheme in ("https", "wss")
        port = u.port or (443 if secure else 80)
        sock = socket.create_connection((u.hostname, port), timeout=30)
        if secure:
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            sock = ctx.wrap_socket(sock, server_hostname=u.hostname)
        self.s = sock
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /api/websocket HTTP/1.1\r\nHost: {u.hostname}:{port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.s.recv(1)
            if not chunk:
                raise ConnectionError("websocket handshake closed")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("websocket upgrade refused: " + head.split(b"\r\n", 1)[0].decode())

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("websocket closed")
            buf += chunk
        return buf

    def _frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, obj: dict) -> None:
        self._frame(0x1, json.dumps(obj).encode())

    def recv(self) -> dict:
        data = b""
        while True:
            b1, b2 = self._read(2)
            fin, opcode, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            payload = self._read(n)
            if opcode == 0x9:
                self._frame(0xA, payload)
                continue
            if opcode == 0x8:
                raise ConnectionError("websocket closed by server")
            data += payload
            if fin:
                return json.loads(data)


class HA:
    def __init__(self, url: str, token: str, write: bool):
        self.url, self.token, self.write = url.rstrip("/"), token, write
        self.ws = WS(self.url)
        if self.ws.recv().get("type") != "auth_required":
            raise ConnectionError("unexpected websocket greeting")
        self.ws.send({"type": "auth", "access_token": token})
        if self.ws.recv().get("type") != "auth_ok":
            raise PermissionError("HA rejected the token")
        self.n = 0
        self.events: list[dict] = []  # subscription events that arrived while waiting for a result

    READ_TYPES = frozenset({"config/area_registry/list", "config/floor_registry/list", "config/label_registry/list",
                  "config/device_registry/list", "config/entity_registry/list", "config_entries/get", "get_states",
                  "auth/current_user", "recorder/list_statistic_ids"})

    def call(self, type_: str, **kw):
        if not self.write and type_ not in self.READ_TYPES:
            raise RuntimeError(f"read-only run refused websocket call {type_}")
        self.n += 1
        self.ws.send({"id": self.n, "type": type_, **kw})
        while True:
            msg = self.ws.recv()
            if msg.get("type") == "event":
                self.events.append(msg)
                continue
            if msg.get("id") == self.n and msg.get("type") == "result":
                if not msg.get("success"):
                    raise RuntimeError(f"{type_} failed: {msg.get('error')}")
                return msg.get("result")

    def wait_event(self, sub_id: int, timeout: float = 15.0) -> dict:
        """Next event message for a subscription id (used by `z2m --execute`)."""
        for i, msg in enumerate(self.events):
            if msg.get("id") == sub_id:
                return self.events.pop(i)["event"]
        end = time.time() + timeout
        while time.time() < end:
            try:
                msg = self.ws.recv()
            except OSError as exc:
                raise TimeoutError(str(exc)) from None
            if msg.get("id") == sub_id and msg.get("type") == "event":
                return msg["event"]
            if msg.get("type") == "event":
                self.events.append(msg)
        raise TimeoutError("no event before timeout")

    def rest(self, method: str, path: str, body: dict | None = None):
        flow = path.startswith("/api/config/config_entries/options/flow")
        if not self.write and method != "GET" and not flow:
            raise RuntimeError(f"read-only run refused {method} {path}")
        req = urllib.request.Request(self.url + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 and method == "GET":
                return None
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}") from None
        return json.loads(raw) if raw else None


# --------------------------------------------------------------------------- HomeKit options flow
def _defaults(schema: list) -> dict:
    out = {}
    for f in schema or []:
        if "default" in f:
            out[f["name"]] = f["default"]
        elif isinstance(f.get("description"), dict) and "suggested_value" in f["description"]:
            out[f["name"]] = f["description"]["suggested_value"]
    return out


def homekit_walk(ha: HA, entry_id: str, new_include: list | None = None, known_ids: set | None = None) -> dict:
    """Open the HomeKit options flow. Without new_include: read the include step and abort (dry-run).
    With new_include: submit it and finish the flow (apply / rollback). known_ids = entity ids in the
    registry right now; any id to submit that is not there aborts the flow before anything is saved.
    (The live 2026.11 include field is an EntitySelector without an option list, so the registry is the check.)"""
    r = ha.rest("POST", "/api/config/config_entries/options/flow", {"handler": entry_id, "show_advanced_options": False})
    flow_id, steps, current = r["flow_id"], [], None
    try:
        for _ in range(8):
            if r.get("type") == "create_entry":
                steps.append("create_entry")
                return {"steps": steps, "include": current, "saved": True}
            if r.get("type") != "form":
                raise RuntimeError(f"HomeKit options flow ended with {r.get('type')}: {r.get('reason')}")
            step, schema = r["step_id"], r.get("data_schema") or []
            steps.append({"step": step, "fields": [f["name"] for f in schema]})
            values = _defaults(schema)
            if step == "include":
                current = values.get("entities", [])
                if new_include is None:
                    return {"steps": steps, "include": current, "saved": False}
                missing = [e for e in new_include if known_ids is not None and e not in known_ids]
                if missing or len(set(new_include)) != len(new_include):
                    # HA would drop these silently and the bridge would lose accessories: abort, save nothing.
                    raise RuntimeError(f"HomeKit include: not selectable {missing} (or duplicates); flow aborted, nothing saved")
                values["entities"] = list(new_include)
            elif step == "init":
                if values.get("mode") not in (None, "bridge") or values.get("include_exclude_mode") not in (None, "include"):
                    raise RuntimeError(f"HomeKit bridge is not bridge/include mode: {values}")
            elif new_include is None:
                raise RuntimeError(f"dry-run reached unexpected step {step} before include")
            r = ha.rest("POST", f"/api/config/config_entries/options/flow/{flow_id}", values)
        raise RuntimeError("HomeKit options flow did not finish in 8 steps")
    finally:
        if steps and steps[-1] != "create_entry":
            try:
                ha.rest("DELETE", f"/api/config/config_entries/options/flow/{flow_id}")
            except RuntimeError:
                pass


# --------------------------------------------------------------------------- snapshot
def snapshot(ha: HA, plan: dict) -> dict:
    snap = {
        "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "floors": ha.call("config/floor_registry/list"),
        "labels": ha.call("config/label_registry/list"),
        "areas": ha.call("config/area_registry/list"),
        "devices": ha.call("config/device_registry/list"),
        "entities": ha.call("config/entity_registry/list"),
        "config_entries": [{k: e.get(k) for k in ("entry_id", "domain", "title", "state")} for e in ha.call("config_entries/get")],
        "state_ids": sorted(s["entity_id"] for s in ha.call("get_states")),
        # long-term statistics ids: a rename onto an id that already has statistics leaves the
        # statistics on the old id (recorder: "Cannot rename statistic_id ... already in use")
        "statistic_ids": sorted(x["statistic_id"] for x in ha.call("recorder/list_statistic_ids")),
        "scripts": {},
    }
    for s in plan.get("delete_scripts", []):
        snap["scripts"][s["key"]] = ha.rest("GET", f"/api/config/script/config/{s['key']}")
    hk = plan.get("homekit")
    if hk:
        snap["homekit"] = homekit_walk(ha, hk["entry_id"])
    return snap


# --------------------------------------------------------------------------- planning (pure)
def homekit_lists(plan: dict) -> tuple[list, list]:
    """(include_before, include_after) from the plan; after = before mapped through ALL plan renames."""
    hkp = plan.get("homekit") or {}
    before = list(hkp.get("include_before") or [])
    renames = {p["entity_id"]: p["new_entity_id"] for p in plan["entities"] if p.get("new_entity_id")}
    after = [renames.get(e, e) for e in before]
    if hkp.get("include_after") is not None and hkp["include_after"] != after:
        raise ValueError("registry_plan.json include_after is not include_before mapped through the renames")
    return before, after


def normalize_name(name: str) -> str:
    """HA's registry name key: names that differ only by case or spaces collide."""
    import unicodedata
    return unicodedata.normalize("NFKD", name).casefold().replace(" ", "")


def simulate(snap: dict, ops: list[dict]) -> dict:
    """Run ops against an in-memory copy of the registries with HA's uniqueness rules.
    Raises ValueError at the first call HA would refuse. Used by `plan`, `rollback` and the tests."""
    import copy
    st = copy.deepcopy(snap)
    areas = {a["area_id"]: a for a in st["areas"]}
    floors = {f["floor_id"]: f for f in st["floors"]}
    labels = {lb["label_id"]: lb for lb in st["labels"]}
    devices = {d["id"]: d for d in st["devices"]}
    ents = {e["entity_id"]: e for e in st["entities"]}

    def unique(reg: dict, key: str, name: str, skip: str | None = None, what: str = "area"):
        for k, v in reg.items():
            if k != skip and normalize_name(v["name"]) == normalize_name(name):
                raise ValueError(f"{what} name {name!r} collides with {k}")

    for i, op in enumerate(ops, 1):
        kind, a = op["op"], op["args"]
        try:
            if kind == "floor_create":
                fid = slugify(a["name"])
                if fid in floors:
                    raise ValueError(f"floor id {fid} exists")
                unique(floors, "floor_id", a["name"], what="floor")
                floors[fid] = {"floor_id": fid, **a}
            elif kind == "floor_delete":
                floors.pop(a["floor_id"])
                for ar in areas.values():
                    if ar.get("floor_id") == a["floor_id"]:
                        ar["floor_id"] = None
            elif kind == "label_create":
                lid = slugify(a["name"])
                if lid in labels:
                    raise ValueError(f"label id {lid} exists")
                unique(labels, "label_id", a["name"], what="label")
                labels[lid] = {"label_id": lid, **a}
            elif kind == "label_delete":
                labels.pop(a["label_id"])
                for x in list(devices.values()) + list(ents.values()) + list(areas.values()):
                    if a["label_id"] in (x.get("labels") or []):
                        x["labels"] = [lb for lb in x["labels"] if lb != a["label_id"]]
            elif kind == "area_create":
                aid = slugify(a["name"])
                if aid in areas or aid != op.get("expect_id", aid):
                    raise ValueError(f"area id {aid} exists or differs from {op.get('expect_id')}")
                unique(areas, "area_id", a["name"])
                if a.get("floor_id") and a["floor_id"] not in floors:
                    raise ValueError(f"unknown floor {a['floor_id']}")
                areas[aid] = {"area_id": aid, "floor_id": None, "aliases": [], "labels": [], **a}
            elif kind == "area_update":
                ar = areas[a["area_id"]]
                if "name" in a:
                    unique(areas, "area_id", a["name"], skip=a["area_id"])
                if a.get("floor_id") and a["floor_id"] not in floors:
                    raise ValueError(f"unknown floor {a['floor_id']}")
                for k in ("temperature_entity_id", "humidity_entity_id"):
                    if a.get(k) and a[k] not in ents:
                        raise ValueError(f"{k} {a[k]} does not exist")
                ar.update({k: v for k, v in a.items() if k != "area_id"})
            elif kind == "area_delete":
                areas.pop(a["area_id"])
                for x in list(devices.values()) + list(ents.values()):
                    if x.get("area_id") == a["area_id"]:
                        x["area_id"] = None
            elif kind == "device_update":
                d = devices[a["device_id"]]
                if a.get("area_id") and a["area_id"] not in areas:
                    raise ValueError(f"unknown area {a['area_id']}")
                if any(lb not in labels for lb in a.get("labels") or []):
                    raise ValueError(f"unknown label in {a.get('labels')}")
                d.update({k: v for k, v in a.items() if k != "device_id"})
            elif kind == "entity_update":
                e = ents.pop(a["entity_id"])
                new = a.get("new_entity_id", a["entity_id"])
                if new in ents:
                    raise ValueError(f"entity id {new} exists")
                if any(lb not in labels for lb in a.get("labels") or []):
                    raise ValueError(f"unknown label in {a.get('labels')}")
                e.update({k: v for k, v in a.items() if k not in ("entity_id", "new_entity_id")})
                e["entity_id"] = new
                ents[new] = e
            elif kind == "entry_delete":
                for did in [d for d, v in devices.items() if (v.get("config_entries") or []) == [a["entry_id"]]]:
                    devices.pop(did)
                for eid in [k for k, v in ents.items() if v.get("config_entry_id") == a["entry_id"]]:
                    ents.pop(eid)
                st["config_entries"] = [c for c in st["config_entries"] if c["entry_id"] != a["entry_id"]]
            elif kind == "homekit_include":
                missing = [x for x in a["entities"] if x not in ents]
                if missing:
                    raise ValueError(f"HomeKit include ids do not exist yet: {missing}")
                st["homekit"] = {"include": list(a["entities"])}
            elif kind in ("script_delete", "script_restore"):
                pass
            else:
                raise ValueError(f"unknown op {kind}")
        except (KeyError, ValueError) as exc:
            raise ValueError(f"step {i} {kind} {json.dumps(a)[:120]}: {exc}") from None
    st["areas"], st["floors"], st["labels"] = list(areas.values()), list(floors.values()), list(labels.values())
    st["devices"], st["entities"] = list(devices.values()), list(ents.values())
    return st


def stats_msg(old: str, new: str) -> str:
    return (f"{old} -> {new}: long-term statistics already exist under {new} (stale?); HA would keep the "
            f"statistics on {old}. Clear {new} first (Developer Tools -> Statistics, or recorder/clear_statistics)")


def stats_conflicts(plan: dict, ops: list[dict], stat_ids, reverse: bool = False) -> list[str]:
    """Rename targets (registry ops and, for the YAML helpers, the ids the deploy creates) that already
    have long-term statistics. Pure."""
    stat_ids = set(stat_ids)
    out = [stats_msg(o["args"]["entity_id"], o["args"]["new_entity_id"]) for o in ops
           if o["op"] == "entity_update" and o["args"].get("new_entity_id") in stat_ids]
    out += [stats_msg(src, dst) for src, dst, _ in helper_pairs(plan, reverse) if dst in stat_ids]
    return out


def build_ops(plan: dict, snap: dict, resume: bool = False) -> tuple[list[dict], list[str]]:
    """Return (ordered calls, errors). Pure: no I/O, unit-tested offline.
    resume=True accepts a HomeKit list already shortened by a failed apply (the plan list is used anyway)."""
    plan = plan_defaults(plan)
    ops: list[dict] = []
    errs: list[str] = []
    floors = {f["floor_id"]: f for f in snap["floors"]}
    labels = {lb["label_id"]: lb for lb in snap["labels"]}
    areas = {a["area_id"]: a for a in snap["areas"]}
    devices = {d["id"]: d for d in snap["devices"]}
    ents = {e["entity_id"]: e for e in snap["entities"]}
    states = set(snap.get("state_ids", []))
    stat_ids = set(snap.get("statistic_ids", []))
    entries = {e["entry_id"]: e for e in snap["config_entries"]}

    plan_floor_ids = {f["floor_id"] for f in plan["floors"]}
    plan_label_ids = {lb["label_id"] for lb in plan["labels"]}
    plan_area_ids = {a["area_id"] for a in plan["areas"]}
    delete_areas = set(plan.get("delete_areas", []))

    for f in plan["floors"]:
        if slugify(f["name"]) != f["floor_id"]:
            errs.append(f"floor {f['name']!r} would get id {slugify(f['name'])}, not {f['floor_id']}")
        if f["floor_id"] not in floors:
            ops.append({"op": "floor_create", "args": {k: f[k] for k in ("name", "level", "icon") if k in f}})
    for lb in plan["labels"]:
        if slugify(lb["name"]) != lb["label_id"]:
            errs.append(f"label {lb['name']!r} would get id {slugify(lb['name'])}")
        if lb["label_id"] not in labels:
            ops.append({"op": "label_create", "args": {k: lb[k] for k in ("name", "icon", "color") if k in lb}})

    final_area_updates = []
    for a in plan["areas"]:
        aid = a["area_id"]
        if a["floor_id"] not in floors and a["floor_id"] not in plan_floor_ids:
            errs.append(f"area {aid}: unknown floor {a['floor_id']}")
        if aid in delete_areas:
            errs.append(f"area {aid} is both planned and deleted")
        if aid not in areas:
            create_name = a.get("create_as", a["name"])
            if slugify(create_name) != aid:
                errs.append(f"area {a['name']!r}: create name {create_name!r} gives id {slugify(create_name)}, not {aid}")
            ops.append({"op": "area_create", "expect_id": aid,
                        "args": {"name": create_name, "floor_id": a["floor_id"], **({"icon": a["icon"]} if "icon" in a else {})}})
        else:
            cur = areas[aid]
            upd = {k: a[k] for k in ("floor_id", "icon") if k in a and cur.get(k) != a[k]}
            if upd:
                ops.append({"op": "area_update", "args": {"area_id": aid, **upd}})
        final = {"area_id": aid}
        cur = areas.get(aid) or {"name": a.get("create_as", a["name"])}
        if cur.get("name") != a["name"]:
            final["name"] = a["name"]
        if "aliases" in a and sorted(cur.get("aliases") or []) != sorted(a["aliases"]):
            final["aliases"] = a["aliases"]
        for k in ("temperature_entity_id", "humidity_entity_id"):
            if k in a and cur.get(k) != a[k]:
                final[k] = a[k]
        if len(final) > 1:
            final_area_updates.append(final)

    removed_devices, removed_entities = set(), set()
    for ce in plan.get("delete_config_entries", []):
        if ce["entry_id"] not in entries:
            continue  # already gone
        if entries[ce["entry_id"]]["domain"] != ce["domain"]:
            errs.append(f"config entry {ce['entry_id']} is {entries[ce['entry_id']]['domain']}, plan says {ce['domain']}")
            continue
        for d in devices.values():
            if ce["entry_id"] in (d.get("config_entries") or []) and len(d.get("config_entries") or []) == 1:
                removed_devices.add(d["id"])
        for e in ents.values():
            if e.get("config_entry_id") == ce["entry_id"]:
                removed_entities.add(e["entity_id"])
        ops.append({"op": "entry_delete", "args": {"entry_id": ce["entry_id"]}, "note": f"{ce['domain']} {ce['title']}"})

    for s in plan.get("delete_scripts", []):
        if snap.get("scripts", {}).get(s["key"]) is None and f"script.{s['key']}" not in ents:
            continue
        ops.append({"op": "script_delete", "args": {"key": s["key"]}})

    def label_ok(lid):
        return lid in labels or lid in plan_label_ids

    def area_ok(aid):
        return aid is None or ((aid in areas or aid in plan_area_ids) and aid not in delete_areas)

    dev_area_after = {d: devices[d].get("area_id") for d in devices}
    for p in plan["devices"]:
        did = p["device_id"]
        if did not in devices:
            errs.append(f"device {did[:8]} ({p.get('was')}) not found")
            continue
        if did in removed_devices:
            errs.append(f"device {did[:8]} is removed by a config-entry delete")
            continue
        cur = devices[did]
        has_area = "area_id" in p  # a plan entry without area_id leaves the device's area alone
        if has_area and not area_ok(p["area_id"]):
            errs.append(f"device {did[:8]}: area {p.get('area_id')} not planned")
        bad = [lb for lb in p.get("labels", []) if not label_ok(lb)]
        if bad:
            errs.append(f"device {did[:8]}: unknown labels {bad}")
        upd = {}
        if has_area and cur.get("area_id") != p["area_id"]:
            upd["area_id"] = p["area_id"]
        if "name_by_user" in p and cur.get("name_by_user") != p["name_by_user"]:
            upd["name_by_user"] = p["name_by_user"]
        if p.get("labels"):
            want = sorted(set(cur.get("labels") or []) | set(p["labels"]))
            if want != sorted(cur.get("labels") or []):
                upd["labels"] = want
        if has_area:
            dev_area_after[did] = p["area_id"]
        if upd:
            ops.append({"op": "device_update", "args": {"device_id": did, **upd}, "note": p.get("was")})

    new_ids, renames = set(), {}
    for p in plan["entities"]:
        old, new = p["entity_id"], p.get("new_entity_id")
        platform = (ents.get(old) or ents.get(new) or {}).get("platform")
        if protected(plan, old, platform) or (new and protected(plan, new, platform)):
            errs.append(f"{old}: protected id (vacuum / printer) is out of scope")
            continue
        if old not in ents:
            if new and new in ents:
                continue  # already renamed
            errs.append(f"entity {old} not found")
            continue
        cur = ents[old]
        if cur.get("platform") in protected_platforms(plan):
            errs.append(f"{old}: platform {cur['platform']} is out of scope")
            continue
        if old in removed_entities:
            errs.append(f"{old} is removed by a config-entry delete")
            continue
        upd = {}
        if new and new != old:
            if old.split(".")[0] != new.split(".")[0]:
                errs.append(f"{old} -> {new}: domain change")
            if new in ents or new in states or new in new_ids:
                errs.append(f"{old} -> {new}: target id already exists")
            elif new in stat_ids:
                errs.append(stats_msg(old, new))
            if not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", new) or "__" in new or new.endswith("_"):
                errs.append(f"{new}: not a valid entity_id")
            new_ids.add(new)
            renames[old] = new
            upd["new_entity_id"] = new
        if "name" in p and cur.get("name") != p["name"]:
            upd["name"] = p["name"]
        if p.get("labels"):
            bad = [lb for lb in p["labels"] if not label_ok(lb)]
            if bad:
                errs.append(f"{old}: unknown labels {bad}")
            want = sorted(set(cur.get("labels") or []) | set(p["labels"]))
            if want != sorted(cur.get("labels") or []):
                upd["labels"] = want
        if upd:
            ops.append({"op": "entity_update", "args": {"entity_id": old, **upd}})

    hk = snap.get("homekit")
    hkp = plan.get("homekit")
    if hkp:
        before, after = homekit_lists(plan)
        if not hk or hk.get("include") is None:
            errs.append("HomeKit include list could not be read")
        else:
            live = hk["include"]
            # The options-flow default drops ids that no longer exist, so after a partial apply the live list is
            # a subset of before+after. Anything else means the bridge drifted from the plan: stop.
            drift = [e for e in live if e not in before and e not in after]
            if drift:
                errs.append(f"HomeKit include has entries the plan does not know: {drift}")
            if not resume and len(live) < len(before) and live != after:
                errs.append(f"HomeKit include list has {len(live)} of {len(before)} entries: partial apply? "
                            "use apply --resume FIRST_SNAPSHOT (the plan's include_after is still used)")
            all_new = {p["new_entity_id"] for p in plan["entities"] if p.get("new_entity_id")}
            gone = [e for e in after if e in removed_entities or (e not in ents and e not in new_ids and e not in all_new)]
            if gone:
                errs.append(f"HomeKit include targets missing after the plan: {gone}")
            if live != after:
                ops.append({"op": "homekit_include", "args": {"entry_id": hkp["entry_id"], "entities": after},
                            "changed": sum(1 for a, b in zip(before, after) if a != b)})

    for src, dst, _ in helper_pairs(plan):
        if dst in stat_ids:
            errs.append(stats_msg(src, dst))

    for aid in sorted(delete_areas):
        if aid not in areas:
            continue
        left = [d["name_by_user"] or d["name"] for d in devices.values()
                if d["id"] not in removed_devices and dev_area_after[d["id"]] == aid]
        left += [e["entity_id"] for e in ents.values() if e.get("area_id") == aid and e["entity_id"] not in removed_entities]
        if left:
            errs.append(f"area {aid} still has members after the plan: {left}")
        ops.append({"op": "area_delete", "args": {"area_id": aid}})

    for upd in final_area_updates:
        for k in ("temperature_entity_id", "humidity_entity_id"):
            if k in upd and upd[k] not in ents and upd[k] not in new_ids:
                errs.append(f"area {upd['area_id']}: {k} {upd[k]} will not exist")
        ops.append({"op": "area_update", "args": upd, "final": True})
    return ops, errs


def rollback_ops(plan: dict, snap: dict, live: dict) -> list[dict]:
    """Calls that put names / areas / labels / HomeKit back to `snap` (the FIRST pre-apply snapshot).
    Order avoids HA's unique-name refusals: drop areas the snapshot never had, give kept areas their old
    names back, and only then re-create the deleted areas. Config entries and z2m names are manual."""
    ops = []
    s_areas = {a["area_id"]: a for a in snap["areas"]}
    l_areas = {a["area_id"]: a for a in live["areas"]}
    fields = ("name", "floor_id", "icon", "aliases", "labels", "picture")
    sensors = ("temperature_entity_id", "humidity_entity_id")
    # 1. areas the snapshot never had (e.g. rachels_office holds the name "Rachel's Office")
    ops += [{"op": "area_delete", "args": {"area_id": aid}} for aid in l_areas if aid not in s_areas]
    # 2. kept areas: old name / floor / icon / aliases back (sensor fields wait for the entity ids)
    for aid, a in l_areas.items():
        if aid in s_areas:
            o = s_areas[aid]
            upd = {k: o.get(k) for k in fields if a.get(k) != o.get(k)}
            if upd:
                ops.append({"op": "area_update", "args": {"area_id": aid, **upd}})
    # 3. re-create deleted areas with everything except the sensor fields
    for aid, o in s_areas.items():
        if aid not in l_areas:
            args = {k: o[k] for k in fields if o.get(k) not in (None, [], "")}
            ops.append({"op": "area_create", "expect_id": aid, "args": args})
    s_dev = {d["id"]: d for d in snap["devices"]}
    for d in live["devices"]:
        o = s_dev.get(d["id"])
        if not o:
            continue
        upd = {k: o.get(k) for k in ("area_id", "name_by_user") if d.get(k) != o.get(k)}
        if sorted(d.get("labels") or []) != sorted(o.get("labels") or []):
            upd["labels"] = o.get("labels") or []
        if upd:
            ops.append({"op": "device_update", "args": {"device_id": d["id"], **upd}})
    s_ent = {e["id"]: e for e in snap["entities"]}
    for e in live["entities"]:
        o = s_ent.get(e["id"])
        if not o:
            continue
        upd = {}
        if e["entity_id"] != o["entity_id"]:
            upd["new_entity_id"] = o["entity_id"]
        if e.get("name") != o.get("name"):
            upd["name"] = o.get("name")
        if sorted(e.get("labels") or []) != sorted(o.get("labels") or []):
            upd["labels"] = o.get("labels") or []
        if upd:
            ops.append({"op": "entity_update", "args": {"entity_id": e["entity_id"], **upd}})
    # 4. area sensor fields, now that the old entity ids exist again
    for aid, o in s_areas.items():
        cur = l_areas.get(aid, {})
        upd = {k: o.get(k) for k in sensors if (cur.get(k) if aid in l_areas else None) != o.get(k)}
        if upd:
            ops.append({"op": "area_update", "args": {"area_id": aid, **upd}})
    if plan.get("homekit"):
        before, _ = homekit_lists(plan)
        if before:
            ops.append({"op": "homekit_include", "args": {"entry_id": plan["homekit"]["entry_id"], "entities": before}})
    s_lab = {lb["label_id"] for lb in snap["labels"]}
    ops += [{"op": "label_delete", "args": {"label_id": lb["label_id"]}} for lb in live["labels"] if lb["label_id"] not in s_lab]
    s_fl = {f["floor_id"] for f in snap["floors"]}
    ops += [{"op": "floor_delete", "args": {"floor_id": f["floor_id"]}} for f in live["floors"] if f["floor_id"] not in s_fl]
    for key, cfg in (snap.get("scripts") or {}).items():
        if cfg is not None:
            ops.append({"op": "script_restore", "args": {"key": key, "config": cfg}})
    return ops


# --------------------------------------------------------------------------- execution
WS_OP = {
    "floor_create": "config/floor_registry/create", "floor_delete": "config/floor_registry/delete",
    "label_create": "config/label_registry/create", "label_delete": "config/label_registry/delete",
    "area_create": "config/area_registry/create", "area_update": "config/area_registry/update",
    "area_delete": "config/area_registry/delete", "device_update": "config/device_registry/update",
    "entity_update": "config/entity_registry/update",
}


def run_op(ha: HA, op: dict):
    kind, args = op["op"], op["args"]
    if kind in WS_OP:
        res = ha.call(WS_OP[kind], **args)
        if kind == "area_create" and res.get("area_id") != op["expect_id"]:
            raise RuntimeError(f"area created as {res.get('area_id')}, expected {op['expect_id']}")
        return res
    if kind == "entry_delete":
        return ha.rest("DELETE", f"/api/config/config_entries/entry/{args['entry_id']}")
    if kind == "script_delete":
        return ha.rest("DELETE", f"/api/config/script/config/{args['key']}")
    if kind == "script_restore":
        return ha.rest("POST", f"/api/config/script/config/{args['key']}", args["config"])
    if kind == "homekit_include":
        known = {e["entity_id"] for e in ha.call("config/entity_registry/list")}
        return homekit_walk(ha, args["entry_id"], args["entities"], known)
    raise ValueError(kind)


def execute(ha: HA, ops: list[dict], journal: Path) -> None:
    with journal.open("a", encoding="utf-8") as j:
        for i, op in enumerate(ops, 1):
            run_op(ha, op)
            j.write(json.dumps({"n": i, **op}) + "\n")
            j.flush()
            print(f"[{i}/{len(ops)}] {op['op']} {op['args'].get('entity_id') or op['args'].get('device_id', '')[:8] or op['args'].get('area_id') or op['args'].get('name') or ''}")


# --------------------------------------------------------------------------- verify
def verify(plan: dict, live: dict) -> list[str]:
    plan = plan_defaults(plan)
    errs = []
    ents = {e["entity_id"]: e for e in live["entities"]}
    devices = {d["id"]: d for d in live["devices"]}
    areas = {a["area_id"]: a for a in live["areas"]}
    for f in plan["floors"]:
        if f["floor_id"] not in {x["floor_id"] for x in live["floors"]}:
            errs.append(f"floor {f['floor_id']} missing")
    for lb in plan["labels"]:
        if lb["label_id"] not in {x["label_id"] for x in live["labels"]}:
            errs.append(f"label {lb['label_id']} missing")
    for a in plan["areas"]:
        cur = areas.get(a["area_id"])
        if not cur:
            errs.append(f"area {a['area_id']} missing")
            continue
        for k in ("name", "floor_id", "temperature_entity_id", "humidity_entity_id"):
            if k in a and cur.get(k) != a[k]:
                errs.append(f"area {a['area_id']}: {k}={cur.get(k)!r}, want {a[k]!r}")
    errs += [f"area {a} not deleted" for a in plan.get("delete_areas", []) if a in areas]
    live_entries = {e["entry_id"] for e in live["config_entries"]}
    errs += [f"config entry {c['title']} still present" for c in plan.get("delete_config_entries", []) if c["entry_id"] in live_entries]
    errs += [f"script.{s['key']} still present" for s in plan.get("delete_scripts", []) if f"script.{s['key']}" in ents]
    for p in plan["devices"]:
        d = devices.get(p["device_id"])
        if not d:
            errs.append(f"device {p['device_id'][:8]} missing")
            continue
        if "area_id" in p and d.get("area_id") != p["area_id"]:
            errs.append(f"device {p['device_id'][:8]}: area {d.get('area_id')}, want {p.get('area_id')}")
        if "name_by_user" in p and d.get("name_by_user") != p["name_by_user"]:
            errs.append(f"device {p['device_id'][:8]}: name_by_user {d.get('name_by_user')!r}")
        errs += [f"device {p['device_id'][:8]}: label {lb} missing" for lb in p.get("labels", []) if lb not in (d.get("labels") or [])]
    for z in plan.get("z2m", {}).get("renames", []):
        hit = [d for d in devices.values() if any(i[1] == f"zigbee2mqtt_{z['ieee']}" for i in d.get("identifiers", []))]
        if hit and hit[0].get("name") != z["to"]:
            errs.append(f"z2m {z['ieee']}: HA device name {hit[0].get('name')!r}, want {z['to']!r}")
    if plan.get("homekit"):
        _, after = homekit_lists(plan)
        got = (live.get("homekit") or {}).get("include")
        if got is None:
            errs.append("HomeKit include list not read")
        elif got != after:
            errs.append(f"HomeKit include differs from the plan: missing {[e for e in after if e not in got]}, "
                        f"extra {[e for e in got if e not in after]}")
    states = set(live.get("state_ids", []))
    for p in plan["entities"]:
        new = p.get("new_entity_id") or p["entity_id"]
        if new not in ents:
            errs.append(f"{new} missing from the entity registry")
        elif not ents[new].get("disabled_by") and new not in states:
            errs.append(f"{new} enabled but has no state")
        if p.get("new_entity_id") and p["entity_id"] in ents:
            errs.append(f"old id {p['entity_id']} still registered")
        errs += [f"{new}: label {lb} missing" for lb in p.get("labels", []) if new in ents and lb not in (ents[new].get("labels") or [])]
    for y in plan.get("yaml_renames", []):
        if y["new"] not in ents:
            errs.append(f"{y['new']} (YAML) missing from the entity registry: deployed and restarted?")
        elif y["new"] not in states:
            errs.append(f"{y['new']} (YAML) has no state")
        if y["old"] in ents:
            errs.append(f"old YAML id {y['old']} still registered: run `helpers cleanup --execute`")
    return errs


# --------------------------------------------------------------------------- z2m renames
def z2m_rename(ha: HA, plan: dict, out=print, err=None) -> int:
    """Publish the friendly_name renames through HA's mqtt.publish and check each z2m response.
    Idempotent: a device whose current name (HA's copy of the z2m friendly_name) already equals the
    target is skipped, and "already in use" for such a device counts as done. Returns the failure count."""
    err = err or (lambda m: print(m, file=sys.stderr))
    base = plan["z2m"]["base_topic"]
    names = {}
    for d in ha.call("config/device_registry/list"):
        for ident in d.get("identifiers") or []:
            if ident[0] == "mqtt" and str(ident[1]).startswith("zigbee2mqtt_0x"):
                names[ident[1].removeprefix("zigbee2mqtt_")] = d.get("name")
    ha.call("subscribe_trigger", trigger={"platform": "mqtt", "topic": f"{base}/bridge/response/device/rename"})
    sub = ha.n
    failed = 0
    for z in plan["z2m"]["renames"]:
        if names.get(z["ieee"]) == z["to"]:
            out(f"already {z['to']} ({z['ieee']}), skipped")
            continue
        ha.call("call_service", domain="mqtt", service="publish",
                service_data={"topic": f"{base}/bridge/request/device/rename",
                              "payload": json.dumps({"from": z["ieee"], "to": z["to"], "homeassistant_rename": False})})
        try:
            trig = ha.wait_event(sub)["variables"]["trigger"]
            resp = json.loads(trig.get("payload") or "{}")
        except (TimeoutError, KeyError, ValueError) as exc:
            resp = {"status": "error", "error": f"no usable response: {exc}"}
        if resp.get("status") == "ok":
            out(f"renamed {z['ieee']} -> {z['to']}")
        elif "already in use" in str(resp.get("error")) and names.get(z["ieee"]) == z["to"]:
            out(f"already {z['to']} ({z['ieee']})")
        else:
            failed += 1
            err(f"FAILED {z['ieee']} -> {z['to']}: {resp.get('error')}")
    return failed


# --------------------------------------------------------------------------- YAML helper renames
# A helper defined in YAML (input_datetime / input_button, template sensors) gets a new entity id when
# its key changes in git: HA creates a new, empty entity and the old one is orphaned (state lost).
# `helpers save` keeps the old input_datetime values before the deploy, `helpers restore` sets them on
# the new ids after it, `helpers cleanup` removes the orphaned registry entries. --reverse swaps old/new
# (rollback after a git revert).
def helper_pairs(plan: dict, reverse: bool = False) -> list[tuple[str, str, dict]]:
    """(source, target, entry) per plan yaml_renames entry; reverse = rollback direction."""
    return [((y["new"], y["old"]) if reverse else (y["old"], y["new"])) + (y,) for y in plan.get("yaml_renames", [])]


def helpers_save(plan: dict, states: list[dict], reverse: bool = False) -> tuple[dict, list[str]]:
    """Values to carry ({target: {from, state, timestamp}}) from live states. Pure."""
    by = {s["entity_id"]: s for s in states}
    values, errs = {}, []
    for src, dst, y in helper_pairs(plan, reverse):
        if y.get("carry") != "datetime":
            continue
        s = by.get(src)
        ts = ((s or {}).get("attributes") or {}).get("timestamp")
        if s is None or s.get("state") in ("unknown", "unavailable") or ts is None:
            errs.append(f"{src}: no value to carry (state {(s or {}).get('state')!r})")
            continue
        values[dst] = {"from": src, "state": s["state"], "timestamp": ts}
    return {"reverse": reverse, "values": values}, errs


def saved_at(saved: dict) -> float:
    """Epoch of `helpers save` (taken_ts; older files only have the local `taken` string)."""
    if saved.get("taken_ts") is not None:
        return float(saved["taken_ts"])
    import datetime
    return datetime.datetime.strptime(saved["taken"], "%Y-%m-%dT%H:%M:%S%z").timestamp()


def helpers_restore_calls(saved: dict, states: list[dict]) -> tuple[list[dict], list[str], list[str]]:
    """(input_datetime.set_datetime calls, errors, notes). Pure.

    A new input_datetime without restore data starts at TODAY 00:00 local (HA 2026.11.3
    input_datetime/entity.py, default_value = now 00:00:00), so "newer than the saved stamp" does not
    mean "Node-RED stamped it". A target is kept only if it was set after the save (timestamp later than
    the save file's taken_ts) AND is not exactly local midnight (HA's default; Node-RED stamps carry the
    real time of day, and no run ends at 00:00:00). Everything else gets the saved value.
    (Not last_changed: a fresh entity's last_changed is the restart, after the save as well.)"""
    by = {s["entity_id"]: s for s in states}
    taken = saved_at(saved)
    calls, errs, notes = [], [], []
    for dst, v in saved["values"].items():
        s = by.get(dst)
        if s is None or s.get("state") in ("unavailable", "unknown"):
            errs.append(f"{dst} does not exist yet: deploy the package and restart HA first")
            continue
        cur = float(((s.get("attributes") or {}).get("timestamp")) or 0)
        midnight = str(s.get("state", "")).endswith(" 00:00:00")
        if abs(cur - float(v["timestamp"])) < 1:
            notes.append(f"{dst} already {s.get('state')}, nothing to do")
            continue
        if cur > taken and not midnight:
            notes.append(f"{dst} = {s.get('state')}, stamped after the save: kept")
            continue
        calls.append({"entity_id": dst, "timestamp": v["timestamp"], "was": s.get("state"), "to": v["state"]})
    return calls, errs, notes


def helpers_cleanup_ids(plan: dict, entities: list[dict], states: list[dict], reverse: bool = False) -> tuple[list[str], list[str]]:
    """Old YAML registry entries that are safe to remove: the replacement is registered and the old id is
    orphaned (no state, or only HA's restored placeholder). Pure."""
    reg = {e["entity_id"] for e in entities}
    by = {s["entity_id"]: s for s in states}
    ids, errs = [], []
    for src, dst, _ in helper_pairs(plan, reverse):
        if src not in reg:
            continue  # already gone
        if dst not in reg:
            errs.append(f"{dst} is not registered yet: deploy the package and restart HA first")
            continue
        s = by.get(src)
        if s is not None and not (s.get("attributes") or {}).get("restored"):
            errs.append(f"{src} is still provided (state {s.get('state')!r}): is the old YAML still deployed?")
            continue
        ids.append(src)
    return ids, errs


def helpers_cmd(ha: HA, plan: dict, sub: str, file: str | None, out: Path, stamp: str, execute: bool, reverse: bool) -> int:
    if not plan.get("yaml_renames"):
        sys.exit("this plan has no yaml_renames")
    states = ha.call("get_states")
    if sub == "save":
        saved, errs = helpers_save(plan, states, reverse)
        saved["taken"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        saved["taken_ts"] = time.time()
        fp = out / f"ha-helpers-{'reverse-' if reverse else ''}{stamp}.json"
        fp.write_text(json.dumps(saved, indent=1))
        for dst, v in saved["values"].items():
            print(f"{v['from']} = {v['state']}  -> later onto {dst}")
        print("\n".join(errs))
        print(f"saved: {fp}")
        return 1 if errs else 0
    if sub == "restore":
        if not file:
            sys.exit("helpers restore needs the file written by `helpers save`")
        calls, errs, notes = helpers_restore_calls(json.loads(Path(file).read_text()), states)
        print("\n".join(notes + errs))
        for c in calls:
            print(f"{'set' if execute else 'would set'} {c['entity_id']}: {c['was']} -> {c['to']}")
            if execute:
                ha.call("call_service", domain="input_datetime", service="set_datetime",
                        service_data={"entity_id": c["entity_id"], "timestamp": c["timestamp"]})
        return 1 if errs else 0
    if sub == "cleanup":
        ids, errs = helpers_cleanup_ids(plan, ha.call("config/entity_registry/list"), states, reverse)
        print("\n".join(errs))
        for eid in ids:
            print(f"{'removed' if execute else 'would remove'} orphaned registry entry {eid}")
            if execute:
                ha.call("config/entity_registry/remove", entity_id=eid)
        return 1 if errs else 0
    sys.exit("helpers: save | restore FILE | cleanup")


# --------------------------------------------------------------------------- repo refs
def repo_refs(plan: dict, root: Path) -> list[str]:
    olds = [p["entity_id"] for p in plan_defaults(plan)["entities"] if p.get("new_entity_id") and p["new_entity_id"] != p["entity_id"]]
    olds += [y["old"] for y in plan.get("yaml_renames", [])]
    pat = re.compile(r"(?<![\w.])(" + "|".join(re.escape(o) for o in olds) + r")(?![\w])")
    hits = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".yaml", ".yml", ".json", ".md", ".py", ".js"} or path.name == PLAN.name:
            continue
        if "node_modules" in path.parts or ".git" in path.parts or HERE.resolve() in path.resolve().parents:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if pat.search(line):
                hits.append(f"{path.relative_to(root)}:{n}: {pat.search(line).group(1)}")
    return hits


# --------------------------------------------------------------------------- CLI
def token_from(args) -> str:
    if args.token_file:
        tok = Path(args.token_file).read_text().strip()
    else:
        tok = os.environ.get("HA_TOKEN", "").strip()
    if not tok:
        sys.exit("no token: set HA_TOKEN or --token-file")
    return tok


def summarize(ops: list[dict]) -> dict:
    out: dict = {}
    for op in ops:
        k = op["op"] + (" (rename)" if op["op"] == "entity_update" and "new_entity_id" in op["args"] else "")
        out[k] = out.get(k, 0) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["snapshot", "plan", "apply", "rollback", "verify", "z2m", "refs", "helpers"])
    ap.add_argument("arg", nargs="?", help="rollback: snapshot file; refs: repo root; helpers: save|restore|cleanup")
    ap.add_argument("file", nargs="?", help="helpers restore: the file `helpers save` wrote")
    ap.add_argument("--url", default=os.environ.get("HA_URL", DEFAULT_URL))
    ap.add_argument("--token-file")
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--out", default=".", help="directory for snapshot / dry-run / journal files")
    ap.add_argument("--execute", action="store_true",
                    help="z2m: publish via HA; helpers restore/cleanup: make the calls (default: print them)")
    ap.add_argument("--reverse", action="store_true", help="helpers: new ids -> old ids (rollback after a git revert)")
    ap.add_argument("--yes", action="store_true", help="apply/rollback: do not ask")
    ap.add_argument("--resume", metavar="FIRST_SNAPSHOT", help="apply: continue after a failed apply")
    a = ap.parse_args(argv)
    plan = plan_defaults(json.loads(Path(a.plan).read_text(encoding="utf-8")))
    out = Path(a.out)
    stamp = time.strftime("%Y%m%d-%H%M%S")

    if a.cmd == "refs":
        hits = repo_refs(plan, Path(a.arg or HERE.parents[2]))
        print("\n".join(hits) or "no references to renamed entity ids")
        return 1 if hits else 0

    if a.cmd == "helpers":
        write = a.arg in ("restore", "cleanup") and a.execute
        return helpers_cmd(HA(a.url, token_from(a), write=write), plan, a.arg, a.file, out, stamp, a.execute, a.reverse)

    if a.cmd == "z2m":
        if not plan.get("z2m"):
            sys.exit("this plan has no z2m renames")
        renames = plan["z2m"]["renames"]
        topic = plan["z2m"]["base_topic"] + "/bridge/request/device/rename"
        if not a.execute:
            for z in renames:
                print(json.dumps({"topic": topic, "payload": {"from": z["ieee"], "to": z["to"], "homeassistant_rename": False}}))
            return 0
        failed = z2m_rename(HA(a.url, token_from(a), write=True), plan)
        if failed:
            print(f"{failed} z2m rename(s) failed: stop here, do not run apply", file=sys.stderr)
        return 1 if failed else 0

    write = a.cmd in ("apply", "rollback")
    ha = HA(a.url, token_from(a), write=write)

    if a.cmd == "snapshot":
        p = out / f"ha-snapshot-{stamp}.json"
        p.write_text(json.dumps(snapshot(ha, plan), indent=1))
        print(p)
        return 0

    journals = sorted(out.glob("ha-apply-*.jsonl"))
    firsts = {json.loads(j.read_text().splitlines()[0]).get("first_snapshot") for j in journals if j.read_text().strip()}
    firsts.discard(None)
    if a.cmd == "apply":
        if journals and not a.resume:
            sys.exit(f"an apply journal exists ({journals[-1]}): use --resume <first snapshot> or rollback <first snapshot>")
        if a.resume and str(Path(a.resume).resolve()) not in firsts:
            sys.exit(f"--resume must name the first snapshot recorded in the journal: {sorted(firsts)}")
    if a.cmd == "rollback" and firsts and str(Path(a.arg).resolve()) not in firsts:
        sys.exit(f"rollback must use the first pre-apply snapshot: {sorted(firsts)}")

    if a.cmd in ("plan", "apply"):
        snap = snapshot(ha, plan)
        sp = out / f"ha-snapshot-{stamp}.json"
        sp.write_text(json.dumps(snap, indent=1))
        ops, errs = build_ops(plan, snap, resume=bool(getattr(a, "resume", None)))
        if not errs:
            try:
                simulate(snap, ops)
            except ValueError as exc:
                errs.append(f"simulation: {exc}")
        report = {"snapshot": str(sp), "summary": summarize(ops), "errors": errs,
                  "homekit_flow": snap.get("homekit", {}).get("steps"), "ops": ops}
        rp = out / f"ha-dryrun-{stamp}.json"
        rp.write_text(json.dumps(report, indent=1))
        print(json.dumps({"summary": report["summary"], "errors": errs, "homekit_flow": report["homekit_flow"]}, indent=1))
        print(f"snapshot: {sp}\ndry-run:  {rp}")
        if errs:
            return 1
        if a.cmd == "plan":
            return 0
        if not a.yes and input(f"apply {len(ops)} calls? type 'apply': ") != "apply":
            return 1
        jp = out / f"ha-apply-{stamp}.jsonl"
        first = str(Path(a.resume).resolve()) if a.resume else str(sp.resolve())
        jp.write_text(json.dumps({"first_snapshot": first}) + "\n")
        execute(ha, ops, jp)
        print(f"done: now merge + deploy, then `verify`. Rollback snapshot: {first}")
        return 0

    if a.cmd == "rollback":
        snap = json.loads(Path(a.arg).read_text())
        live = snapshot(HA(a.url, token_from(a), write=False), {k: v for k, v in plan.items() if k != "delete_scripts"})
        ops = rollback_ops(plan, snap, live)
        try:
            simulate(live, ops)
        except ValueError as exc:
            sys.exit(f"rollback would fail: {exc}")
        for w in stats_conflicts(plan, ops, live.get("statistic_ids", []), reverse=True):
            print(f"WARNING {w}", file=sys.stderr)
        print(json.dumps(summarize(ops)))
        if not a.yes and input(f"roll back with {len(ops)} calls? type 'rollback': ") != "rollback":
            return 1
        execute(ha, ops, out / f"ha-rollback-{stamp}.jsonl")
        print("names/areas/labels/HomeKit restored. Manual: re-add deleted config entries if needed, reverse z2m renames (`z2m` with from/to swapped).")
        return 0

    if a.cmd == "verify":
        live = {
            "floors": ha.call("config/floor_registry/list"), "labels": ha.call("config/label_registry/list"),
            "areas": ha.call("config/area_registry/list"), "devices": ha.call("config/device_registry/list"),
            "entities": ha.call("config/entity_registry/list"),
            "config_entries": [{"entry_id": e["entry_id"]} for e in ha.call("config_entries/get")],
            "state_ids": [s["entity_id"] for s in ha.call("get_states")],
            "homekit": homekit_walk(ha, plan["homekit"]["entry_id"]) if plan.get("homekit") else None,
        }
        errs = verify(plan, live)
        print("\n".join(errs) or "verify: OK")
        return 1 if errs else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
