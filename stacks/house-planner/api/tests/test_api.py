"""house-planner api tests (stdlib unittest; no deps).

Run from the repo root:
  python3 -m unittest discover -s stacks/house-planner/api/tests -v
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.dirname(HERE)
SAMPLE = os.path.join(os.path.dirname(API), "sample", "plan.json")

TMP = tempfile.mkdtemp(prefix="hp-test-")
os.environ["HP_DATA_DIR"] = TMP
os.environ["HP_PLAN_PATH"] = os.path.join(TMP, "plan.json")
os.environ["HP_DB_PATH"] = os.path.join(TMP, "layouts.db")
os.environ.pop("HP_DEV_USER", None)
os.environ.pop("HP_STATIC_DIR", None)
sys.path.insert(0, API)
import app  # noqa: E402

JACOB = {"Remote-User": "jmack", "Remote-Name": "Jacob"}
RACH = {"Remote-User": "rach", "Remote-Name": "Rachel"}

# The revisions table exactly as PR #646 created it (live on the host).
PR646_REVISIONS = """
CREATE TABLE revisions (
  layout_id TEXT NOT NULL, rev INTEGER NOT NULL, version INTEGER NOT NULL,
  who TEXT, who_name TEXT, at REAL, note TEXT, kind TEXT NOT NULL,
  name TEXT NOT NULL, item_count INTEGER NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY (layout_id, rev));
"""


def item(**kw):
    it = {"catalog_key": "sofa", "name": "Sofa", "shape": "sofa", "level": "ground",
          "x": 100, "y": 120, "rot_deg": 0, "w": 84, "d": 38, "h": 34,
          "color": "#7d8a96", "price": 1200, "status": "considering"}
    it.update(kw)
    return it


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.copy(SAMPLE, os.environ["HP_PLAN_PATH"])
        cls.srv = app.make_server(0, "127.0.0.1")
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)

    def call(self, method, path, body=None, headers=JACOB):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=dict(headers or {}, **({"Content-Type": "application/json"} if data else {})))
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    # -- basics --------------------------------------------------------
    def test_healthz_needs_no_user(self):
        self.assertEqual(self.call("GET", "/healthz", headers={}), (200, {"ok": True}))

    def test_no_remote_user_is_401(self):
        self.assertEqual(self.call("GET", "/api/layouts", headers={})[0], 401)

    def test_me(self):
        self.assertEqual(self.call("GET", "/api/me", headers=RACH),
                         (200, {"user": "rach", "name": "Rachel"}))

    def test_plan_served(self):
        st, plan = self.call("GET", "/api/plan")
        self.assertEqual(st, 200)
        self.assertEqual(plan["format"], "house-planner/plan@1")
        self.assertIn("views", plan)

    def test_plan_missing_is_503(self):
        old = app.PLAN_PATH
        app.PLAN_PATH = os.path.join(TMP, "nope.json")
        try:
            st, body = self.call("GET", "/api/plan")
        finally:
            app.PLAN_PATH = old
        self.assertEqual((st, body["error"]), (503, app.PLAN_MISSING))

    # -- layouts -------------------------------------------------------
    def test_layout_crud_and_soft_delete(self):
        st, lay = self.call("POST", "/api/layouts", {"name": "Option A", "items": [item()]})
        self.assertEqual(st, 201)
        self.assertEqual(lay["version"], 1)
        self.assertEqual(lay["created_by"], "jmack")
        lid = lay["id"]
        st, got = self.call("GET", f"/api/layouts/{lid}")
        self.assertEqual(got["items"][0]["w"], 84)
        self.assertEqual(len(got["items"][0]["uid"]), 12)
        st, upd = self.call("PUT", f"/api/layouts/{lid}",
                            {"version": 1, "items": got["items"] + [item(name="Chair", w=34)]})
        self.assertEqual((st, upd["version"], len(upd["items"])), (200, 2, 2))
        st, ren = self.call("PUT", f"/api/layouts/{lid}", {"version": 2, "name": "Plan A"})
        self.assertEqual((ren["name"], len(ren["items"])), ("Plan A", 2))
        names = [x["name"] for x in self.call("GET", "/api/layouts")[1]["layouts"]]
        self.assertIn("Plan A", names)
        self.assertEqual(self.call("DELETE", f"/api/layouts/{lid}")[0], 200)
        self.assertEqual(self.call("GET", f"/api/layouts/{lid}")[0], 404)
        ids = [x["id"] for x in self.call("GET", "/api/layouts")[1]["layouts"]]
        self.assertNotIn(lid, ids)
        # soft delete: the row and its history are still in the DB
        con = app.db()
        self.assertIsNotNone(con.execute("SELECT deleted_at FROM layouts WHERE id=?",
                                         (lid,)).fetchone()[0])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM revisions WHERE layout_id=?",
                                     (lid,)).fetchone()[0], 3)
        con.close()

    def test_stale_version_is_409_with_who(self):
        lid = self.call("POST", "/api/layouts", {"name": "Shared"})[1]["id"]
        self.assertEqual(self.call("PUT", f"/api/layouts/{lid}",
                                   {"version": 1, "items": [item()]}, RACH)[0], 200)
        st, body = self.call("PUT", f"/api/layouts/{lid}", {"version": 1, "items": []}, JACOB)
        self.assertEqual(st, 409)
        self.assertEqual(body["current_version"], 2)
        self.assertEqual((body["updated_by"], body["updated_name"]), ("rach", "Rachel"))
        # nothing was written
        self.assertEqual(len(self.call("GET", f"/api/layouts/{lid}")[1]["items"]), 1)

    def test_put_and_restore_require_int_version(self):
        lid = self.call("POST", "/api/layouts", {"name": "V", "items": [item()]})[1]["id"]
        for body in ({"items": []}, {"version": None, "items": []}, {"version": "1", "items": []},
                     {"version": 1.0, "items": []}, {"version": True, "items": []}):
            st, b = self.call("PUT", f"/api/layouts/{lid}", body)
            self.assertEqual(st, 400, body)
            self.assertIn("version", b["error"])
        for body in (None, {}, {"version": None}, {"version": "1"}):
            self.assertEqual(self.call("POST", f"/api/layouts/{lid}/restore/1", body)[0], 400, body)
        # nothing was written
        self.assertEqual(self.call("GET", f"/api/layouts/{lid}")[1]["version"], 1)

    def test_plan_not_an_object_is_503(self):
        old = app.PLAN_PATH
        bad = os.path.join(TMP, "list.json")
        with open(bad, "w") as f:
            json.dump([1, 2], f)
        app.PLAN_PATH = bad
        try:
            st, body = self.call("GET", "/api/plan")
        finally:
            app.PLAN_PATH = old
        self.assertEqual(st, 503)
        self.assertTrue(body["error"].startswith(app.PLAN_INVALID), body)

    def test_plan_bad_json_is_503(self):
        old = app.PLAN_PATH
        bad = os.path.join(TMP, "broken.json")
        with open(bad, "w") as f:
            f.write('{"format": ')
        app.PLAN_PATH = bad
        try:
            st, body = self.call("GET", "/api/plan")
        finally:
            app.PLAN_PATH = old
        self.assertEqual(st, 503)
        self.assertTrue(body["error"].startswith(app.PLAN_INVALID), body)

    def test_catalog_exposes_limits(self):
        body = self.call("GET", "/api/catalog")[1]
        self.assertEqual(body["limits"]["w"], [0.5, 2000])
        self.assertEqual(body["limits"]["price"], [0, 10_000_000])
        self.assertEqual(body["text_limits"]["name"], 120)
        st, _ = self.call("POST", "/api/layouts", {"name": "Lim", "items": [item(h=400.5)]})
        self.assertEqual(st, 400)
        st, _ = self.call("POST", "/api/layouts", {"name": "Lim", "items": [item(h=400, w=0.5, price=10_000_000)]})
        self.assertEqual(st, 201)

    def test_autosaves_coalesce_per_person(self):
        lid = self.call("POST", "/api/layouts", {"name": "Auto"})[1]["id"]
        v = 1
        for n in range(3):    # three autosaves by Jacob -> one revision
            v = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True,
                                                         "items": [item()] * (n + 1)})[1]["version"]
        h = self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]
        self.assertEqual([(r["rev"], r["kind"], r["item_count"]) for r in h],
                         [(2, "auto", 3), (1, "create", 0)])
        self.assertEqual(h[0]["version"], v)
        # an explicit save appends; the next autosave starts a new revision
        v = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "items": [item()]})[1]["version"]
        v = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True, "items": []})[1]["version"]
        # another person's autosave never folds into Jacob's
        v = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True, "items": []}, RACH)[1]["version"]
        h = self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]
        self.assertEqual([(r["kind"], r["who"]) for r in h],
                         [("auto", "rach"), ("auto", "jmack"), ("save", "jmack"),
                          ("auto", "jmack"), ("create", "jmack")])
        # older than 10 minutes -> appends
        real_now = app.now
        app.now = lambda: real_now() + app.COALESCE_SECONDS + 5
        try:
            self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True, "items": []}, RACH)
        finally:
            app.now = real_now
        self.assertEqual(len(self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]), 6)

    def history(self, lid):
        return self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]

    def test_explicit_save_of_clean_layout_is_a_restore_point(self):
        lid = self.call("POST", "/api/layouts", {"name": "Check"})[1]["id"]
        lay = self.call("PUT", f"/api/layouts/{lid}", {"version": 1, "autosave": True,
                                                       "items": [item()]})[1]
        v = lay["version"]
        self.assertEqual(self.history(lid)[0]["kind"], "auto")
        # Save clicked after the autosave already wrote the same items
        st, lay = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "name": "Check",
                                                           "items": lay["items"]})
        self.assertEqual((st, lay["version"]), (200, v))   # nothing changed: same version
        h = self.history(lid)
        self.assertEqual([(r["rev"], r["kind"], r["note"], r["item_count"]) for r in h],
                         [(2, "save", "saved", 1), (1, "create", "created", 0)])
        # a second click is a no-op, a stale one still gets 409
        self.assertEqual(self.call("PUT", f"/api/layouts/{lid}", {"version": v, "items": lay["items"]})[0], 200)
        self.assertEqual(len(self.history(lid)), 2)
        self.assertEqual(self.call("PUT", f"/api/layouts/{lid}", {"version": v - 1, "items": lay["items"]})[0], 409)
        # the next autosave by the same person starts a new revision: the restore point stays
        self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True, "items": []})
        h = self.history(lid)
        self.assertEqual([(r["rev"], r["kind"], r["item_count"]) for r in h],
                         [(3, "auto", 0), (2, "save", 1), (1, "create", 0)])
        con = app.db()
        data = json.loads(con.execute("SELECT data FROM revisions WHERE layout_id=? AND rev=2",
                                      (lid,)).fetchone()[0])
        con.close()
        self.assertEqual(data["items"], lay["items"])

    def test_explicit_save_does_not_promote_after_a_change(self):
        # a dirty explicit save still writes a new version and appends
        lid = self.call("POST", "/api/layouts", {"name": "Dirty"})[1]["id"]
        self.call("PUT", f"/api/layouts/{lid}", {"version": 1, "autosave": True, "items": []})
        st, lay = self.call("PUT", f"/api/layouts/{lid}", {"version": 2, "items": [item()]})
        self.assertEqual((st, lay["version"]), (200, 3))
        self.assertEqual([r["kind"] for r in self.history(lid)], ["save", "auto", "create"])

    def test_autosave_fold_window_is_10_min_from_first_save(self):
        lid = self.call("POST", "/api/layouts", {"name": "Window"})[1]["id"]
        real_now, t0, v = app.now, app.now(), 1
        try:
            for off, n in ((0, 1), (300, 2), (590, 3), (610, 4), (900, 5)):
                app.now = lambda off=off: t0 + off
                v = self.call("PUT", f"/api/layouts/{lid}", {"version": v, "autosave": True,
                                                             "items": [item()] * n})[1]["version"]
        finally:
            app.now = real_now
        h = self.history(lid)
        # 0/300/590 share a revision; 610 is 610 s after its start, so it appends
        # (the old code measured from the last fold, 20 s, and folded forever)
        self.assertEqual([(r["rev"], r["kind"], r["item_count"]) for r in h],
                         [(3, "auto", 5), (2, "auto", 3), (1, "create", 0)])
        self.assertAlmostEqual(h[1]["at"], t0 + 590, places=3)
        self.assertAlmostEqual(h[0]["at"], t0 + 900, places=3)

    def test_history_is_capped_newest_first(self):
        lid = self.call("POST", "/api/layouts", {"name": "Long"})[1]["id"]
        con = app.db()
        con.execute("BEGIN")
        for v in range(2, 2 + app.HISTORY_LIMIT + 10):
            app.add_revision(con, lid, v, "jmack", "Jacob", "Long", [], "saved", "save")
        con.execute("COMMIT")
        con.close()
        h = self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]
        self.assertEqual(len(h), app.HISTORY_LIMIT)
        self.assertEqual(h[0]["rev"], app.HISTORY_LIMIT + 11)
        self.assertNotIn("data", h[0])

    def test_history_and_restore(self):
        lid = self.call("POST", "/api/layouts", {"name": "Hist", "items": [item()]})[1]["id"]
        self.call("PUT", f"/api/layouts/{lid}", {"version": 1, "items": []}, RACH)
        st, h = self.call("GET", f"/api/layouts/{lid}/history")
        self.assertEqual([(r["rev"], r["who"], r["item_count"]) for r in h["history"]],
                         [(2, "rach", 0), (1, "jmack", 1)])
        st, res = self.call("POST", f"/api/layouts/{lid}/restore/1", {"version": 2})
        self.assertEqual((st, res["version"], len(res["items"])), (200, 3, 1))
        self.assertEqual(res["updated_by"], "jmack")
        h = self.call("GET", f"/api/layouts/{lid}/history")[1]["history"]
        self.assertEqual(len(h), 3)   # restore appends; history is not rewritten
        self.assertEqual(h[0]["note"], "restored revision 1")
        self.assertEqual(self.call("POST", f"/api/layouts/{lid}/restore/1", {"version": 1})[0], 409)
        self.assertEqual(self.call("POST", f"/api/layouts/{lid}/restore/99", {"version": 3})[0], 404)
        self.assertEqual([r["kind"] for r in h], ["restore", "save", "create"])

    def test_duplicate_is_independent(self):
        src = self.call("POST", "/api/layouts", {"name": "Option A", "items": [item()]})[1]
        st, dup = self.call("POST", f"/api/layouts/{src['id']}/duplicate", {"name": "Option B"}, RACH)
        self.assertEqual((st, dup["name"], dup["created_by"]), (201, "Option B", "rach"))
        self.assertNotEqual(dup["items"][0]["uid"], src["items"][0]["uid"])
        self.call("PUT", f"/api/layouts/{dup['id']}", {"version": 1, "items": []})
        self.assertEqual(len(self.call("GET", f"/api/layouts/{src['id']}")[1]["items"]), 1)

    def test_item_validation(self):
        for bad in (item(status="maybe"), item(w=-1), item(color="red"), item(url="javascript:x"),
                    item(level=""), item(x="12")):
            st, _ = self.call("POST", "/api/layouts", {"name": "Bad", "items": [bad]})
            self.assertEqual(st, 400, bad)

    def test_item_keeps_its_own_dimensions(self):
        lay = self.call("POST", "/api/layouts", {"name": "Dims", "items": [item(w=90, rot_deg=375)]})[1]
        self.assertEqual((lay["items"][0]["w"], lay["items"][0]["rot_deg"]), (90, 15))

    # -- catalog -------------------------------------------------------
    def test_catalog_builtin(self):
        cat = self.call("GET", "/api/catalog")[1]["items"]
        keys = {c["key"]: c for c in cat}
        self.assertEqual((keys["sofa"]["w"], keys["sofa"]["d"]), (84, 38))
        self.assertEqual(keys["tv-75"]["z"], 40)
        self.assertEqual(keys["pool-table-8"]["clearance"], 60)
        for c in cat:
            self.assertIn(c["shape"], app.SHAPES)

    def test_custom_catalog_crud(self):
        body = {"name": "Grandma's hutch", "w": 50, "d": 18, "h": 80, "color": "#553322",
                "shape": "cabinet", "price": 0, "status": "owned"}
        st, c = self.call("POST", "/api/catalog/custom", body, RACH)
        self.assertEqual((st, c["created_by"], c["source"]), (201, "rach", "custom"))
        key = c["key"]
        st, c2 = self.call("PUT", f"/api/catalog/custom/{key}", dict(body, w=52))
        self.assertEqual(c2["w"], 52)
        self.assertIn(key, [x["key"] for x in self.call("GET", "/api/catalog")[1]["items"]])
        self.assertEqual(self.call("DELETE", f"/api/catalog/custom/{key}")[0], 200)
        self.assertNotIn(key, [x["key"] for x in self.call("GET", "/api/catalog")[1]["items"]])
        self.assertEqual(self.call("PUT", f"/api/catalog/custom/{key}", body)[0], 404)
        self.assertEqual(self.call("POST", "/api/catalog/custom", dict(body, name=""))[0], 400)

    def test_catalog_edit_does_not_resize_placed_item(self):
        c = self.call("POST", "/api/catalog/custom",
                      {"name": "Chest", "w": 40, "d": 20, "h": 30, "shape": "cabinet"})[1]
        lay = self.call("POST", "/api/layouts", {"name": "Copy dims", "items": [
            item(catalog_key=c["key"], name="Chest", w=40, d=20, h=30, shape="cabinet")]})[1]
        self.call("PUT", f"/api/catalog/custom/{c['key']}",
                  {"name": "Chest", "w": 70, "d": 20, "h": 30, "shape": "cabinet"})
        got = self.call("GET", f"/api/layouts/{lay['id']}")[1]
        self.assertEqual(got["items"][0]["w"], 40)

    def test_unknown_route_and_method(self):
        self.assertEqual(self.call("GET", "/api/nope")[0], 404)
        self.assertEqual(self.call("DELETE", "/api/catalog")[0], 405)


class MigrationTest(unittest.TestCase):
    """A layouts.db made by PR #646 keeps its rows and works after init_db."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="hp-mig-")
        self.old_db = app.DB_PATH
        app.DB_PATH = os.path.join(self.dir, "layouts.db")
        con = sqlite3.connect(app.DB_PATH)
        con.executescript(app.SCHEMA.split("CREATE TABLE IF NOT EXISTS revisions")[0] + PR646_REVISIONS)
        items = [dict(item(), uid="a1")]
        con.execute("INSERT INTO layouts VALUES ('L1','Old',3,?,'jmack',100,'jmack','Jacob',300,NULL)",
                    (json.dumps(items),))
        for rev, at, kind in ((1, 100, "create"), (2, 200, "save"), (3, 300, "auto")):
            con.execute("INSERT INTO revisions VALUES ('L1',?,?,'jmack','Jacob',?,?,?,'Old',1,?)",
                        (rev, rev, at, kind, kind, json.dumps({"name": "Old", "items": items})))
        con.commit()
        con.close()

    def tearDown(self):
        app.DB_PATH = self.old_db
        shutil.rmtree(self.dir, ignore_errors=True)

    def rows(self):
        con = app.db()
        out = [dict(r) for r in con.execute("SELECT rev, at, started_at, kind FROM revisions ORDER BY rev")]
        con.close()
        return out

    def test_rows_survive_and_new_saves_work(self):
        app.init_db()
        app.init_db()   # idempotent
        self.assertEqual(self.rows(), [{"rev": 1, "at": 100, "started_at": 100, "kind": "create"},
                                       {"rev": 2, "at": 200, "started_at": 200, "kind": "save"},
                                       {"rev": 3, "at": 300, "started_at": 300, "kind": "auto"}])
        con = app.db()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM layouts").fetchone()[0], 1)
        user = {"user": "jmack", "name": "Jacob"}
        lay = app.save_layout(con, user, "L1", None, [], 3, "autosaved", "auto")   # rev 3 is old: appends
        self.assertEqual(lay["version"], 4)
        app.save_layout(con, user, "L1", None, [], 4, "saved", "save")              # unchanged: promotes
        con.close()
        self.assertEqual([(r["rev"], r["kind"]) for r in self.rows()],
                         [(1, "create"), (2, "save"), (3, "auto"), (4, "save")])

    def test_old_code_still_runs_on_migrated_db(self):
        # Rollback claim: the PR #646 statements (named columns) work on the new
        # table, and the new code copes with the NULL started_at they leave.
        app.init_db()
        con = app.db()
        empty = json.dumps({"name": "Old", "items": []})
        con.execute("INSERT INTO revisions (layout_id, rev, version, who, who_name, at, note, "
                    "kind, name, item_count, data) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    ("L1", 4, 4, "jmack", "Jacob", app.now(), "autosaved", "auto", "Old", 0, empty))
        con.execute("UPDATE revisions SET version=?, who_name=?, at=?, note=?, name=?, "
                    "item_count=?, data=? WHERE layout_id=? AND rev=?",
                    (4, "Jacob", app.now(), "autosaved", "Old", 0, empty, "L1", 4))
        con.execute("SELECT rev, who, at, kind FROM revisions WHERE layout_id='L1' "
                    "ORDER BY rev DESC LIMIT 1").fetchone()
        self.assertIsNone(self.rows()[-1]["started_at"])
        # new code: a fresh autosave folds into it (at stands in for started_at)
        self.assertEqual(app.add_revision(con, "L1", 5, "jmack", "Jacob", "Old", [], "autosaved", "auto"), 4)
        con.close()
        app.init_db()   # the next start backfills it
        self.assertIsNotNone(self.rows()[-1]["started_at"])


if __name__ == "__main__":
    unittest.main()
