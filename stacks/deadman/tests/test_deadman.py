"""Unit tests for stacks/deadman/deadman.py (no network: HTTP is faked).

Run: python -m pytest -q stacks/deadman/tests
"""
import importlib.util
import json
import os
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("deadman", HERE.parent / "deadman.py")
dm = importlib.util.module_from_spec(spec)
sys.modules["deadman"] = dm   # dataclasses look the module up while it loads
spec.loader.exec_module(dm)

T0 = 1_800_000_000.0


def iso(t):
    return dm.datetime.fromtimestamp(t, dm.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


class Lab:
    """Fake mon-01 + Loki + Pushover. Flip the flags to break things."""

    def __init__(self):
        self.am_up = True
        self.prom_up = True
        self.watchdog = True
        self.watchdog_ends = None     # None = now + 4 min at request time
        self.am_payload = None        # raw override for the AM answer (malformed cases)
        self.lost_reply = False       # Pushover delivers but the reply never arrives
        self.now = T0
        self.pushover_status = 200
        self.pushover_body = {"status": 1}
        self.validate_status = 200
        self.loki_status = 204
        self.messages = []            # accepted Pushover messages
        self.attempts = 0
        self.validates = 0
        self.loki = []

    def get(self, method, url, form=None, body=None, headers=None, timeout=10):
        if "/api/v2/alerts" in url:
            assert 'alertname%3D%22Watchdog%22' in url
            if not self.am_up:
                return 0, b"", "URLError: [Errno 111] Connection refused"
            if self.am_payload is not None:
                return 200, json.dumps(self.am_payload).encode(), ""
            alerts = []
            if self.watchdog:
                ends = self.watchdog_ends if self.watchdog_ends is not None else self.now + 240
                alerts.append({"labels": {"alertname": "Watchdog", "severity": "heartbeat"},
                               "endsAt": iso(ends), "status": {"state": "active"}})
            return 200, json.dumps(alerts).encode(), ""
        if url.endswith("/-/ready"):
            return (200, b"ready", "") if self.prom_up else (0, b"", "TimeoutError: timed out")
        raise AssertionError("unexpected GET " + url)

    def post(self, method, url, form=None, body=None, headers=None, timeout=10):
        if url.endswith("/loki/api/v1/push"):
            self.loki.append(json.loads(body))
            return self.loki_status, b"", "" if self.loki_status == 204 else f"HTTP {self.loki_status}"
        if url.endswith("/users/validate.json"):
            self.validates += 1
            return self.validate_status, json.dumps({"status": 1 if self.validate_status == 200 else 0}).encode(), ""
        if url.endswith("/messages.json"):
            assert form["token"] == "T0KEN-x91" and form["user"] == "US3R-q77"
            self.attempts += 1
            if self.lost_reply:
                self.messages.append(form)
                return 0, b"", "TimeoutError: timed out"
            if self.pushover_status == 200 and self.pushover_body.get("status") == 1:
                self.messages.append(form)
            return self.pushover_status, json.dumps(self.pushover_body).encode(), ""
        raise AssertionError("unexpected POST " + url)

    def lines(self):
        return [json.loads(s["values"][0][1]) for p in self.loki for s in p["streams"]]


@pytest.fixture
def env(tmp_path):
    po_env = tmp_path / "pushover.env"
    po_env.write_text("PUSHOVER_TOKEN=T0KEN-x91\nPUSHOVER_USER=US3R-q77\n")
    cfg = dm.Config(state_file=str(tmp_path / "state.json"), alive_file=str(tmp_path / "alive"),
                    pushover_env=str(po_env), am_url="http://am", prom_url="http://prom",
                    loki_url="http://loki", pushover_url="https://po", node_name="kdk-dkr-03",
                    interval=60, fail_after=600, recover_after=120, push_retry=300,
                    push_retry_max=3600, heartbeat_every=300, validate_every=1800)
    lab = Lab()

    def make():
        return dm.Deadman(cfg, dm.Pushover(cfg, post=lab.post), get=lab.get, post=lab.post)

    return cfg, lab, make


def run(d, lab, start, end, step=60, skew=0):
    """t is the monotonic clock; the wall clock is t + skew."""
    t = start
    while t <= end:
        lab.now = t + skew
        d.step(t + skew, t)
        t += step


def test_healthy_never_pages(env):
    cfg, lab, make = env
    d = make()
    run(d, lab, T0, T0 + 3600)
    assert lab.messages == [] and lab.attempts == 0
    lines = lab.lines()
    assert lines and all(x["status"] == "ok" and x["pushover"] == "ok" for x in lines)
    # heartbeat every 5 min (+ the first one), not every loop
    assert 12 <= len(lines) <= 14


@pytest.mark.parametrize("breakage,needle", [
    ("am_up", "Alertmanager API not answering"),
    ("watchdog", "Watchdog alert missing"),
    ("prom_up", "Prometheus not ready"),
])
def test_down_pages_once_after_10_min_then_recovers_once(env, breakage, needle):
    cfg, lab, make = env
    d = make()
    run(d, lab, T0, T0 + 120)
    setattr(lab, breakage, False)
    run(d, lab, T0 + 180, T0 + 180 + 540)          # 9 min failing: no page yet
    assert lab.messages == []
    run(d, lab, T0 + 780, T0 + 780 + 3 * 3600)     # 10 min reached, then hours more
    assert len(lab.messages) == 1, "pages exactly once, no repeats"
    m = lab.messages[0]
    assert m["priority"] == "1" and "DOWN" in m["title"] and needle in m["message"]
    setattr(lab, breakage, True)
    t = T0 + 780 + 3 * 3600 + 60
    run(d, lab, t, t + 3600)
    assert len(lab.messages) == 2
    assert lab.messages[1]["priority"] == "0" and "recovered" in lab.messages[1]["title"]
    statuses = [x["status"] for x in lab.lines()]
    assert "failing" in statuses and "paged" in statuses and statuses[-1] == "ok"


def test_short_outage_does_not_page(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 540)        # 9 min
    lab.am_up = True
    run(d, lab, T0 + 600, T0 + 1800)
    assert lab.attempts == 0


def test_crash_loop_with_short_good_windows_still_pages(env):
    cfg, lab, make = env
    d = make()
    for k in range(6):               # 6 x (4 min down, 1 min up): Prometheus OOM-looping
        lab.prom_up = False
        run(d, lab, T0 + k * 300, T0 + k * 300 + 180)
        lab.prom_up = True
        run(d, lab, T0 + k * 300 + 240, T0 + k * 300 + 240)
    assert len(lab.messages) == 1 and "DOWN" in lab.messages[0]["title"]


def test_two_min_healthy_ends_the_streak(env):
    cfg, lab, make = env
    d = make()
    for k in range(4):               # 8 min down, 3 min up: each streak ends before 10 min
        lab.prom_up = False
        run(d, lab, T0 + k * 660, T0 + k * 660 + 420)
        lab.prom_up = True
        run(d, lab, T0 + k * 660 + 480, T0 + k * 660 + 600)
    assert lab.attempts == 0


def test_pushover_not_accepted_is_retried_with_backoff_until_accepted(env):
    cfg, lab, make = env
    d = make()
    lab.prom_up = False
    lab.pushover_status = 0          # api.pushover.net unreachable (internet down)
    run(d, lab, T0, T0 + 1500)       # attempts at +10m, +15m, +25m (backoff 5, 10 min)
    assert lab.messages == [] and lab.attempts == 3
    lab.pushover_status = 200
    lab.pushover_body = {"status": 1}
    run(d, lab, T0 + 1560, T0 + 3000)  # next attempt at +45m (backoff 20 min)
    assert len(lab.messages) == 1 and lab.attempts == 4 and d.state["paged"]


def test_status_0_in_body_is_not_success(env):
    cfg, lab, make = env
    assert dm.pushover_result(200, b'{"status":0}') == "rejected"
    assert dm.pushover_result(200, b'not json') == "rejected"
    assert dm.pushover_result(200, b'{"status":1}') == "ok"
    assert dm.pushover_result(400, b'{"status":0}') == "rejected"
    assert dm.pushover_result(429, b'') == "unreachable"
    assert dm.pushover_result(503, b'') == "unreachable"
    assert dm.pushover_result(0, b'') == "unreachable"


def test_recovers_before_page_delivered_sends_nothing_stale(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    lab.pushover_status = 0
    run(d, lab, T0, T0 + 900)        # page attempted, not delivered
    assert lab.attempts >= 1 and lab.messages == []
    lab.am_up = True
    lab.pushover_status = 200
    run(d, lab, T0 + 960, T0 + 3600)
    assert lab.messages == [], "no late DOWN page and no recovery for a page never sent"
    assert not d.state["paged"] and d.fail_start is None


def test_state_survives_restart_no_repeat_and_recovery_still_sent(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 900)
    assert len(lab.messages) == 1
    d2 = make()                      # container restarted while still down
    assert d2.state["paged"]
    run(d2, lab, T0 + 960, T0 + 4000)
    assert len(lab.messages) == 1
    lab.am_up = True
    run(d2, lab, T0 + 4060, T0 + 4400)
    assert len(lab.messages) == 2 and "recovered" in lab.messages[1]["title"]


def test_recovery_needs_2_min_healthy(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 900)
    lab.am_up = True
    run(d, lab, T0 + 960, T0 + 1020)   # 1 min healthy
    assert len(lab.messages) == 1
    run(d, lab, T0 + 1080, T0 + 1080)  # 2 min
    assert len(lab.messages) == 2


def test_rejected_credentials_reported_in_heartbeat(env):
    cfg, lab, make = env
    lab.validate_status = 400
    d = make()
    run(d, lab, T0, T0 + 600)
    assert lab.lines()[0]["pushover"] == "rejected"
    assert lab.validates == 3          # T0, +5m, +10m: retried every PUSH_RETRY while not ok
    lab.validate_status = 200
    run(d, lab, T0 + 660, T0 + 900)
    assert lab.lines()[-1]["pushover"] == "ok"


def test_missing_credentials(env, tmp_path):
    cfg, lab, make = env
    pathlib.Path(cfg.pushover_env).write_text("# empty\n")
    d = make()
    run(d, lab, T0, T0)
    assert lab.lines()[0]["pushover"] == "missing"
    assert lab.validates == 0


def test_validate_every_30_min_when_ok(env):
    cfg, lab, make = env
    d = make()
    run(d, lab, T0, T0 + 12 * 3600, step=300)
    assert lab.validates == 25         # start, then every 30 min for 12 h


def test_loki_failure_does_not_stop_paging(env):
    cfg, lab, make = env
    lab.loki_status = 500
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 900)
    assert len(lab.messages) == 1


def test_env_file_parsing(tmp_path):
    p = tmp_path / "e"
    p.write_text('# c\nexport PUSHOVER_TOKEN="abc"\nPUSHOVER_USER=\'u1\'\n\nJUNK\n')
    assert dm.read_pushover_env(str(p)) == {"PUSHOVER_TOKEN": "abc", "PUSHOVER_USER": "u1"}
    assert dm.read_pushover_env(str(tmp_path / "nope")) == {}


def test_no_secret_in_heartbeat_or_logs(env, capsys):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 900)
    out = capsys.readouterr().out + json.dumps(lab.lines())
    assert "T0KEN-x91" not in out and "US3R-q77" not in out


def test_lost_reply_backs_off(env):
    """Pushover delivers but the reply is lost: at least once, at most a few an hour."""
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    lab.lost_reply = True
    run(d, lab, T0, T0 + 600 + 3600)
    assert 1 <= len(lab.messages) <= 5      # +10m, +15m, +25m, +45m, then 60 min apart
    n = len(lab.messages)
    run(d, lab, T0 + 4260, T0 + 4260 + 3 * 3600)
    assert len(lab.messages) - n <= 3       # capped at one per hour


def test_wall_clock_jump_forward_does_not_page_early(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 120)
    run(d, lab, T0 + 180, T0 + 540, skew=3600)    # clock stepped +1h while failing
    assert lab.attempts == 0
    run(d, lab, T0 + 600, T0 + 600, skew=3600)
    assert len(lab.messages) == 1


def test_wall_clock_jump_backward_does_not_delay(env):
    cfg, lab, make = env
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 120)
    run(d, lab, T0 + 180, T0 + 600, skew=-7200)
    assert len(lab.messages) == 1


def test_stale_failing_since_in_old_state_never_pages_on_first_loop(env):
    cfg, lab, make = env
    pathlib.Path(cfg.state_file).write_text(json.dumps(
        {"failing_since": T0 - 86400, "ok_since": None, "paged": False, "last_push_try": 0}))
    d = make()
    lab.am_up = False
    run(d, lab, T0, T0 + 540)
    assert lab.attempts == 0
    run(d, lab, T0 + 600, T0 + 600)
    assert len(lab.messages) == 1


def test_stale_paged_state_sends_the_owed_recovery(env):
    cfg, lab, make = env
    pathlib.Path(cfg.state_file).write_text(json.dumps(
        {"paged": True, "paged_at": T0 - 86400, "down_since": T0 - 86500}))
    d = make()
    run(d, lab, T0, T0 + 60)
    assert lab.messages == []
    run(d, lab, T0 + 120, T0 + 300)
    assert len(lab.messages) == 1 and "recovered" in lab.messages[0]["title"]


@pytest.mark.parametrize("content", [
    "{not json", "[1, 2]", '"x"',
    json.dumps({"paged": "yes", "paged_at": "soon", "down_since": [1]}),
])
def test_bad_state_file_is_ignored(env, content):
    cfg, lab, make = env
    pathlib.Path(cfg.state_file).write_text(content)
    d = make()
    assert d.state == {"paged": False, "paged_at": None, "down_since": None}
    lab.am_up = False
    run(d, lab, T0, T0 + 600)          # runs, saves a clean state, pages on time
    assert len(lab.messages) == 1
    assert json.loads(pathlib.Path(cfg.state_file).read_text())["paged"] is True


@pytest.mark.parametrize("payload", [
    {"labels": "Watchdog"}, [{"labels": ["Watchdog"]}], [{"labels": None}], ["Watchdog"], [None],
    [{"labels": {"alertname": "Other"}}],
])
def test_malformed_alertmanager_answer_is_a_failure_not_a_crash(env, payload):
    cfg, lab, make = env
    lab.am_payload = payload
    problems = dm.check_pipeline(cfg, lab.get)
    assert problems and ("missing" in problems[0] or "no alert list" in problems[0])


def test_watchdog_present_is_healthy_without_comparing_clocks(env):
    cfg, lab, make = env
    lab.watchdog_ends = T0 - 3600     # dkr-03 clock far ahead: endsAt looks past, still healthy
    assert dm.check_pipeline(cfg, lab.get) == []
