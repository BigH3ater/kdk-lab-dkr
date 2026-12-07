"""house-planner api tests (stdlib unittest; no deps).

Run from the repo root:
  python3 -m unittest discover -s stacks/house-planner/api/tests -v
"""
import json
import os
import shutil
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
        self.assertEqual(st, 503)
        self.assertIn("plan.json", body["error"])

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
        self.assertEqual((st, body["error"]), (503, app.PLAN_MISSING))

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


if __name__ == "__main__":
    unittest.main()
