#!/usr/bin/env python3
"""house-planner api: furniture layouts for the house plan (stdlib only).

Serves the plan (/data/plan.json, read-only), the furniture catalog (built-in
catalog.json + custom items in SQLite) and whole-house layouts with a revision
per save. SQLite lives at /data/layouts.db.

WHO IS ASKING: the user comes from the `Remote-User` header (display name from
`Remote-Name`). That is safe ONLY because this container is reachable solely
through the stack's nginx, and nginx solely through Traefik with the
forwardauth@file (Authelia) middleware, which overwrites those headers. The api
publishes no port and is not on the `proxy` network. Never expose it any other
way. A request without Remote-User gets 401.

Environment:
  HP_DATA_DIR    default /data           (plan.json + layouts.db)
  HP_PLAN_PATH   default $HP_DATA_DIR/plan.json
  HP_DB_PATH     default $HP_DATA_DIR/layouts.db
  HP_PORT        default 8080
  HP_STATIC_DIR  dev only: also serve the frontend from this dir
  HP_DEV_USER    dev only: user when Remote-User is missing (never set in compose)
"""
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("HP_DATA_DIR", "/data")
PLAN_PATH = os.environ.get("HP_PLAN_PATH", os.path.join(DATA, "plan.json"))
DB_PATH = os.environ.get("HP_DB_PATH", os.path.join(DATA, "layouts.db"))
CATALOG_PATH = os.path.join(HERE, "catalog.json")
STATIC_DIR = os.environ.get("HP_STATIC_DIR", "")
DEV_USER = os.environ.get("HP_DEV_USER", "")
MAX_BODY = 2 * 1024 * 1024
MAX_ITEMS = 2000

SCHEMA = """
CREATE TABLE IF NOT EXISTS layouts (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
  items TEXT NOT NULL, created_by TEXT, created_at REAL,
  updated_by TEXT, updated_name TEXT, updated_at REAL, deleted_at REAL);
CREATE TABLE IF NOT EXISTS revisions (
  layout_id TEXT NOT NULL, rev INTEGER NOT NULL, version INTEGER NOT NULL,
  who TEXT, who_name TEXT, at REAL, note TEXT, kind TEXT NOT NULL,
  name TEXT NOT NULL, item_count INTEGER NOT NULL, data TEXT NOT NULL,
  started_at REAL,
  PRIMARY KEY (layout_id, rev));
CREATE TABLE IF NOT EXISTS custom_catalog (
  key TEXT PRIMARY KEY, data TEXT NOT NULL, created_by TEXT, created_at REAL,
  updated_at REAL, deleted_at REAL);
"""

# Numeric limits for item and catalog fields: the one source of truth. The
# frontend gets them from GET /api/catalog ("limits") and clamps to them.
LIMITS = {
    "x": [-100000, 100000], "y": [-100000, 100000], "rot_deg": [-3600, 3600],
    "w": [0.5, 2000], "d": [0.5, 2000], "h": [0.1, 400], "z": [0, 400],
    "clearance": [0, 400], "price": [0, 10_000_000], "params": [0, 2000],
}
TEXT_LIMITS = {"name": 120, "note": 2000, "url": 1000, "layout_name": 80}
HISTORY_LIMIT = 200          # revisions returned by /history (newest first)
COALESCE_SECONDS = 600       # autosaves by one person share a revision for at most 10 min

STATUSES = ("owned", "considering", "bought")
SHAPES = ("box", "sofa", "sectional-L", "chair", "table", "bed", "rug", "tv",
          "cabinet", "stool", "round-table")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class ApiError(Exception):
    def __init__(self, status, msg, extra=None):
        super().__init__(msg)
        self.status, self.msg, self.extra = status, msg, extra or {}


# ---- storage -------------------------------------------------------------

def db():
    # Default rollback journal (not WAL): an idle DB is one file, so the nightly
    # rsync of /opt/kdk-lab copies a consistent layouts.db.
    con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = db()
    con.executescript(SCHEMA)
    # Migration (idempotent): PR #646 created `revisions` without started_at.
    # Adding a nullable column keeps every row, and the old code still runs
    # against the new table (it names its columns and never reads this one).
    cols = [r["name"] for r in con.execute("PRAGMA table_info(revisions)")]
    if "started_at" not in cols:
        try:
            con.execute("ALTER TABLE revisions ADD COLUMN started_at REAL")
        except sqlite3.OperationalError as e:   # another start added it first
            if "duplicate column" not in str(e):
                raise
    con.execute("UPDATE revisions SET started_at = at WHERE started_at IS NULL")
    con.close()


def now():
    return time.time()


# ---- validation ----------------------------------------------------------

def _lim(v, name, default=None):
    lo, hi = LIMITS[name.split(".")[0]]
    return _num(v, name, lo, hi, default)


def _num(v, name, lo, hi, default=None):
    if v is None or v == "":
        if default is not None:
            return default
        raise ApiError(400, f"{name} is required")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ApiError(400, f"{name} must be a number")
    if not (lo <= v <= hi):
        raise ApiError(400, f"{name} out of range")
    return float(v)


def _str(v, name, maxlen, default=""):
    if v is None:
        return default
    if not isinstance(v, str):
        raise ApiError(400, f"{name} must be text")
    return v.strip()[:maxlen]


def _url(v):
    v = _str(v, "url", TEXT_LIMITS["url"])
    if v and not re.match(r"^https?://", v):
        raise ApiError(400, "url must start with http:// or https://")
    return v


def _color(v, default="#9a8f80"):
    v = _str(v, "color", 7, default) or default
    if not COLOR_RE.match(v):
        raise ApiError(400, "color must be #rrggbb")
    return v.lower()


def clean_item(it):
    if not isinstance(it, dict):
        raise ApiError(400, "item must be an object")
    status = it.get("status") or "considering"
    if status not in STATUSES:
        raise ApiError(400, "status must be owned, considering or bought")
    shape = it.get("shape") or "box"
    if shape not in SHAPES:
        raise ApiError(400, "unknown shape")
    out = {
        "uid": _str(it.get("uid"), "uid", 64) or uuid.uuid4().hex[:12],
        "catalog_key": _str(it.get("catalog_key"), "catalog_key", 80),
        "name": _str(it.get("name"), "name", TEXT_LIMITS["name"]) or "Item",
        "shape": shape,
        "level": _str(it.get("level"), "level", 40),
        "x": _lim(it.get("x"), "x"),
        "y": _lim(it.get("y"), "y"),
        "rot_deg": _lim(it.get("rot_deg"), "rot_deg", 0.0) % 360,
        "w": _lim(it.get("w"), "w"),
        "d": _lim(it.get("d"), "d"),
        "h": _lim(it.get("h"), "h"),
        "z": _lim(it.get("z"), "z", 0.0),
        "clearance": _lim(it.get("clearance"), "clearance", 0.0),
        "color": _color(it.get("color")),
        "price": _lim(it.get("price"), "price", 0.0),
        "url": _url(it.get("url")),
        "status": status,
        "note": _str(it.get("note"), "note", TEXT_LIMITS["note"]),
    }
    # Shape parameters copied from the catalog (seat depth, leg width, ...).
    params = it.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "params must be an object")
    out["params"] = {str(k)[:20]: _lim(v, f"params.{k}")
                     for k, v in list(params.items())[:10]}
    if not out["level"]:
        raise ApiError(400, "level is required")
    return out


def clean_items(items):
    if not isinstance(items, list):
        raise ApiError(400, "items must be a list")
    if len(items) > MAX_ITEMS:
        raise ApiError(400, "too many items")
    seen, out = set(), []
    for it in items:
        c = clean_item(it)
        if c["uid"] in seen:
            c["uid"] = uuid.uuid4().hex[:12]
        seen.add(c["uid"])
        out.append(c)
    return out


def version_of(b):
    """`version` is required and must be an integer: no unconditional writes."""
    v = b.get("version")
    if isinstance(v, bool) or not isinstance(v, int):
        raise ApiError(400, "version (integer) is required")
    return v


def clean_custom(c):
    if not isinstance(c, dict):
        raise ApiError(400, "body must be an object")
    shape = c.get("shape") or "box"
    if shape not in SHAPES:
        raise ApiError(400, "unknown shape")
    status = c.get("status") or "considering"
    if status not in STATUSES:
        raise ApiError(400, "status must be owned, considering or bought")
    name = _str(c.get("name"), "name", TEXT_LIMITS["name"])
    if not name:
        raise ApiError(400, "name is required")
    return {
        "name": name,
        "category": _str(c.get("category"), "category", 40) or "Custom",
        "shape": shape,
        "w": _lim(c.get("w"), "w"),
        "d": _lim(c.get("d"), "d"),
        "h": _lim(c.get("h"), "h"),
        "z": _lim(c.get("z"), "z", 0.0),
        "color": _color(c.get("color")),
        "price": _lim(c.get("price"), "price", 0.0),
        "url": _url(c.get("url")),
        "status": status,
    }


# ---- layouts -------------------------------------------------------------

def layout_row(r, with_items=True):
    out = {"id": r["id"], "name": r["name"], "version": r["version"],
           "created_by": r["created_by"], "created_at": r["created_at"],
           "updated_by": r["updated_by"], "updated_name": r["updated_name"],
           "updated_at": r["updated_at"]}
    if with_items:
        out["items"] = json.loads(r["items"])
    else:
        out["item_count"] = len(json.loads(r["items"]))
    return out


def get_layout_row(con, lid):
    r = con.execute("SELECT * FROM layouts WHERE id=? AND deleted_at IS NULL",
                    (lid,)).fetchone()
    if not r:
        raise ApiError(404, "layout not found")
    return r


def add_revision(con, lid, version, who, who_name, name, items, note, kind):
    """Append a revision. kind: create | save | auto | rename | restore.

    An autosave folds into the newest revision when that one is also an
    autosave by the same person that STARTED less than COALESCE_SECONDS ago
    (started_at stays fixed, `at` moves), so a long editing session leaves one
    revision per 10 minutes instead of hundreds. Explicit saves, renames and
    restores always append (an explicit save that changes nothing never gets
    here: save_layout calls checkpoint() instead). started_at is NULL on a row the PR #646 code wrote
    after the migration ran; `at` stands in for it then."""
    t, data = now(), json.dumps({"name": name, "items": items})
    last = con.execute("SELECT rev, who, kind, COALESCE(started_at, at) AS started "
                       "FROM revisions WHERE layout_id=? ORDER BY rev DESC LIMIT 1",
                       (lid,)).fetchone()
    if (kind == "auto" and last and last["kind"] == "auto" and last["who"] == who
            and t - last["started"] < COALESCE_SECONDS):
        con.execute("UPDATE revisions SET version=?, who_name=?, at=?, note=?, name=?, "
                    "item_count=?, data=? WHERE layout_id=? AND rev=?",
                    (version, who_name, t, note, name, len(items), data, lid, last["rev"]))
        return last["rev"]
    rev = (last["rev"] if last else 0) + 1
    con.execute("INSERT INTO revisions (layout_id, rev, version, who, who_name, at, note, "
                "kind, name, item_count, data, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (lid, rev, version, who, who_name, t, note, kind, name, len(items), data, t))
    return rev


def checkpoint(con, lid):
    """Explicit save of an unchanged layout: make the newest revision a restore
    point. Its data already equals the layout (every write adds or folds a
    revision), so an autosave revision is promoted to kind "save" and no later
    autosave can fold into it. Any other kind already never folds: no-op."""
    con.execute("UPDATE revisions SET kind='save', note='saved' WHERE layout_id=? AND kind='auto' "
                "AND rev=(SELECT MAX(rev) FROM revisions WHERE layout_id=?)", (lid, lid))


def create_layout(con, user, name, items, note="created"):
    lid = uuid.uuid4().hex[:12]
    t = now()
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("INSERT INTO layouts VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                    (lid, name, 1, json.dumps(items), user["user"], t,
                     user["user"], user["name"], t))
        add_revision(con, lid, 1, user["user"], user["name"], name, items, note, "create")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return layout_row(get_layout_row(con, lid))


def save_layout(con, user, lid, name, items, expected_version, note, kind):
    """Write a new version if expected_version is current, else 409."""
    con.execute("BEGIN IMMEDIATE")
    try:
        r = get_layout_row(con, lid)
        if expected_version != r["version"]:
            raise ApiError(409, "layout changed since you loaded it", {
                "current_version": r["version"], "updated_by": r["updated_by"],
                "updated_name": r["updated_name"], "updated_at": r["updated_at"]})
        name = name if name is not None else r["name"]
        items = items if items is not None else json.loads(r["items"])
        if kind == "save" and name == r["name"] and items == json.loads(r["items"]):
            # Nothing changed (the autosave got there first): keep the version,
            # so the other person's next save does not get a needless 409.
            checkpoint(con, lid)
            con.execute("COMMIT")
            return layout_row(r)
        v = r["version"] + 1
        con.execute("UPDATE layouts SET name=?, version=?, items=?, updated_by=?, "
                    "updated_name=?, updated_at=? WHERE id=?",
                    (name, v, json.dumps(items), user["user"], user["name"], now(), lid))
        add_revision(con, lid, v, user["user"], user["name"], name, items, note, kind)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return layout_row(get_layout_row(con, lid))


# ---- plan + catalog ------------------------------------------------------

PLAN_MISSING = ("plan.json not found: copy it to the data dir "
                "(/opt/kdk-lab/house-planner/data/plan.json)")
PLAN_INVALID = "plan.json is not a valid house-planner plan"


def read_plan():
    try:
        with open(PLAN_PATH, "rb") as f:   # read-only; the owner copies it in by hand
            raw = f.read()
    except FileNotFoundError:
        raise ApiError(503, PLAN_MISSING)
    try:
        plan = json.loads(raw)
    except ValueError:   # includes a UnicodeDecodeError
        raise ApiError(503, PLAN_INVALID + " (not valid JSON)")
    if not isinstance(plan, dict):
        raise ApiError(503, PLAN_INVALID + " (top level is not an object)")
    if plan.get("format") != "house-planner/plan@1":
        raise ApiError(503, "plan.json format must be house-planner/plan@1")
    return raw


def builtin_catalog():
    with open(CATALOG_PATH) as f:
        return json.load(f)["items"]


def full_catalog(con):
    items = [dict(c, source="builtin") for c in builtin_catalog()]
    for r in con.execute("SELECT * FROM custom_catalog WHERE deleted_at IS NULL "
                         "ORDER BY created_at"):
        items.append(dict(json.loads(r["data"]), key=r["key"], source="custom",
                          created_by=r["created_by"]))
    return items


# ---- HTTP ----------------------------------------------------------------

ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


@route("GET", "/healthz")
def h_health(h, con, user):
    con.execute("SELECT 1").fetchone()   # DB reachable; plan.json is optional
    return 200, {"ok": True}


@route("GET", "/api/me")
def h_me(h, con, user):
    return 200, user


@route("GET", "/api/plan")
def h_plan(h, con, user):
    return 200, read_plan()   # bytes: sent as-is


@route("GET", "/api/catalog")
def h_catalog(h, con, user):
    return 200, {"items": full_catalog(con), "limits": LIMITS, "text_limits": TEXT_LIMITS}


@route("POST", "/api/catalog/custom")
def h_custom_new(h, con, user):
    c = clean_custom(h.json_body())
    key = "custom-" + uuid.uuid4().hex[:10]
    con.execute("INSERT INTO custom_catalog VALUES (?,?,?,?,?,NULL)",
                (key, json.dumps(c), user["user"], now(), now()))
    return 201, dict(c, key=key, source="custom", created_by=user["user"])


@route("PUT", "/api/catalog/custom/(?P<key>[\\w-]+)")
def h_custom_put(h, con, user, key):
    c = clean_custom(h.json_body())
    cur = con.execute("UPDATE custom_catalog SET data=?, updated_at=? WHERE key=? "
                      "AND deleted_at IS NULL", (json.dumps(c), now(), key))
    if cur.rowcount == 0:
        raise ApiError(404, "custom item not found")
    return 200, dict(c, key=key, source="custom")


@route("DELETE", "/api/catalog/custom/(?P<key>[\\w-]+)")
def h_custom_del(h, con, user, key):
    cur = con.execute("UPDATE custom_catalog SET deleted_at=? WHERE key=? AND "
                      "deleted_at IS NULL", (now(), key))
    if cur.rowcount == 0:
        raise ApiError(404, "custom item not found")
    return 200, {"deleted": key}


@route("GET", "/api/layouts")
def h_layouts(h, con, user):
    rows = con.execute("SELECT * FROM layouts WHERE deleted_at IS NULL "
                       "ORDER BY created_at").fetchall()
    return 200, {"layouts": [layout_row(r, with_items=False) for r in rows]}


@route("POST", "/api/layouts")
def h_layout_new(h, con, user):
    b = h.json_body()
    name = _str(b.get("name"), "name", TEXT_LIMITS["layout_name"]) or "Option A"
    items = clean_items(b.get("items") or [])
    return 201, create_layout(con, user, name, items)


@route("GET", "/api/layouts/(?P<lid>\\w+)")
def h_layout_get(h, con, user, lid):
    return 200, layout_row(get_layout_row(con, lid))


@route("PUT", "/api/layouts/(?P<lid>\\w+)")
def h_layout_put(h, con, user, lid):
    b = h.json_body()
    version = version_of(b)
    name = _str(b["name"], "name", TEXT_LIMITS["layout_name"]) if "name" in b else None
    if name == "":
        raise ApiError(400, "name cannot be empty")
    items = clean_items(b["items"]) if "items" in b else None
    if items is None and name is not None:
        note, kind = "renamed", "rename"
    elif b.get("autosave") is True:
        note, kind = "autosaved", "auto"
    else:
        note, kind = "saved", "save"
    return 200, save_layout(con, user, lid, name, items, version, note, kind)


@route("DELETE", "/api/layouts/(?P<lid>\\w+)")
def h_layout_del(h, con, user, lid):
    get_layout_row(con, lid)
    con.execute("UPDATE layouts SET deleted_at=?, updated_by=?, updated_name=? "
                "WHERE id=?", (now(), user["user"], user["name"], lid))
    return 200, {"deleted": lid}


@route("POST", "/api/layouts/(?P<lid>\\w+)/duplicate")
def h_layout_dup(h, con, user, lid):
    r = get_layout_row(con, lid)
    b = h.json_body(optional=True)
    name = _str(b.get("name"), "name", TEXT_LIMITS["layout_name"]) or (r["name"] + " (copy)")
    items = json.loads(r["items"])
    for it in items:
        it["uid"] = uuid.uuid4().hex[:12]
    return 201, create_layout(con, user, name, items, note=f"duplicated from {r['name']}")


@route("GET", "/api/layouts/(?P<lid>\\w+)/history")
def h_history(h, con, user, lid):
    get_layout_row(con, lid)
    rows = con.execute("SELECT rev, version, who, who_name, at, note, kind, name, item_count "
                       "FROM revisions WHERE layout_id=? ORDER BY rev DESC LIMIT ?",
                       (lid, HISTORY_LIMIT)).fetchall()
    return 200, {"history": [dict(r) for r in rows]}


@route("POST", "/api/layouts/(?P<lid>\\w+)/restore/(?P<rev>\\d+)")
def h_restore(h, con, user, lid, rev):
    version = version_of(h.json_body(optional=True))
    get_layout_row(con, lid)
    r = con.execute("SELECT data FROM revisions WHERE layout_id=? AND rev=?",
                    (lid, int(rev))).fetchone()
    if not r:
        raise ApiError(404, "revision not found")
    d = json.loads(r["data"])
    # Restoring appends a new revision (history is never rewritten).
    return 200, save_layout(con, user, lid, d["name"], d["items"], version,
                            f"restored revision {rev}", "restore")


STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
                ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml",
                ".png": "image/png", ".txt": "text/plain"}


class Handler(BaseHTTPRequestHandler):
    server_version = "house-planner"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.headers.get("Remote-User", "-"), fmt % args))

    def user(self):
        # Trusted only because the sole route here is Traefik forwardauth -> nginx.
        u = (self.headers.get("Remote-User") or DEV_USER).strip()
        if not u:
            return None
        name = (self.headers.get("Remote-Name") or "").strip() or u
        return {"user": u[:80], "name": name[:80]}

    def json_body(self, optional=False):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ApiError(413, "body too large")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            if optional:
                return {}
            raise ApiError(400, "JSON body required")
        try:
            b = json.loads(raw)
        except ValueError:
            raise ApiError(400, "invalid JSON")
        if not isinstance(b, dict):
            raise ApiError(400, "body must be an object")
        return b

    def send(self, status, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self, method):
        path = urlparse(self.path).path
        if STATIC_DIR and method == "GET" and not path.startswith("/api/") and path != "/healthz":
            return self.static(path)
        for m, rx, fn in ROUTES:
            mt = rx.match(path)
            if not mt:
                continue
            if m != method:
                continue
            user = self.user()
            if user is None and path != "/healthz":
                return self.send(401, {"error": "no Remote-User (not signed in)"})
            con = db()
            try:
                status, body = fn(self, con, user, **mt.groupdict())
            except ApiError as e:
                return self.send(e.status, dict({"error": e.msg}, **e.extra))
            except Exception as e:   # noqa: BLE001 -- log, never leak a trace
                sys.stderr.write(f"error {method} {path}: {e!r}\n")
                return self.send(500, {"error": "internal error"})
            finally:
                con.close()
            return self.send(status, body)
        if any(rx.match(path) for _, rx, _ in ROUTES):
            return self.send(405, {"error": "method not allowed"})
        return self.send(404, {"error": "not found"})

    def static(self, path):   # dev only (HP_STATIC_DIR); nginx serves it in compose
        rel = unquote(path).lstrip("/") or "index.html"
        full = os.path.realpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.realpath(STATIC_DIR)) or not os.path.isfile(full):
            return self.send(404, {"error": "not found"})
        with open(full, "rb") as f:
            data = f.read()
        return self.send(200, data, STATIC_TYPES.get(os.path.splitext(full)[1],
                                                     "application/octet-stream"))

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")


def make_server(port, host="0.0.0.0"):
    init_db()
    return ThreadingHTTPServer((host, port), Handler)


def main():
    port = int(os.environ.get("HP_PORT", "8080"))
    srv = make_server(port)
    sys.stderr.write(f"house-planner api on :{port} db={DB_PATH} plan={PLAN_PATH}\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
