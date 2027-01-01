#!/usr/bin/env python3
"""deadman: the dead-man's switch for the alerting pipeline on kdk-mon-01.

Runs on kdk-dkr-03 (a different box and VLAN from mon-01, and not a VM on
kdk-hyp-01 like kdk-dkr-01 or kdk-log-01; whether the two Pis share a switch or
the UPS is not documented). Every CHECK_INTERVAL seconds:

  1. Alertmanager (10.1.20.30:9093) must answer GET /api/v2/alerts and list the
     always-firing `Watchdog` alert (stacks/monitoring/prometheus/rules/
     alerting-pipeline.yml). Prometheus re-sends a firing alert every minute
     with endsAt about 4 minutes ahead, and Alertmanager drops an alert from
     /api/v2/alerts once its endsAt has passed (seen with v0.35.1 on
     2026-12-29), so the alert disappears a few minutes after Prometheus stops
     evaluating or delivering. This script does not compare endsAt with its own
     clock, so a skewed dkr-03 clock cannot fake a missing Watchdog. One check
     covers Alertmanager, Prometheus's rule evaluation and the Prometheus ->
     Alertmanager hop.
  2. Prometheus (10.1.20.30:9090) must answer /-/ready with 200 (makes the page
     text say which part is down).

Timing uses time.monotonic(), never the wall clock: dkr-03 steps its clock
after containers start at boot, and a wall-clock jump must not shorten (or
lengthen) the 10 minutes. When the checks have failed for FAIL_AFTER seconds
it sends a Pushover page straight to api.pushover.net (not through
Alertmanager), and a "recovered" message once the checks have passed for
RECOVER_AFTER seconds. A failing streak also ends only after RECOVER_AFTER
seconds healthy, so a crash loop with a good check now and then still pages.

A page counts as sent only when Pushover answers HTTP 200 with {"status":1}.
Otherwise it is retried after PUSH_RETRY seconds, doubling up to PUSH_RETRY_MAX
(5, 10, 20, 40, 60, 60 ... min). A reply lost after Pushover accepted the
message therefore repeats the page, so delivery is "at least once", but at
most a handful of times an hour. Only `paged`, `paged_at` and `down_since`
(wall-clock, for the message text) persist in STATE_FILE: a restart neither
repeats an accepted page nor loses the recovery message, and a stale "failing
since" can never make a fresh process page on its first loop.

Its own failure is visible three ways:
  * a heartbeat line every HEARTBEAT_EVERY seconds pushed straight to Loki as
    {job="deadman", host=NODE_NAME}; stacks/loki/rules/deadman.yml pages
    (through Alertmanager, which is healthy whenever this matters) when the
    heartbeat stops (DeadmanCheckerSilent), reports that Pushover rejects the
    credentials (DeadmanCannotPage) or that api.pushover.net has been
    unreachable from dkr-03 for 30 min+ (DeadmanPushoverUnreachable);
  * the healthcheck reads ALIVE_FILE, touched after every completed loop, so a
    hung or always-raising loop turns the container unhealthy and dkr-03's
    docker-event-watch pages Pushover;
  * a crash is a non-zero exit, which docker-event-watch also pages.

Pushover credentials are /pushover.env (PUSHOVER_TOKEN, PUSHOVER_USER), the
host file every docker-event-watch already reads; they are validated against
users/validate.json (no message is sent) at start, every VALIDATE_EVERY seconds
while ok and every PUSH_RETRY seconds while not. No secret is ever printed.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Config:
    am_url: str = os.environ.get("AM_URL", "http://10.1.20.30:9093").rstrip("/")
    prom_url: str = os.environ.get("PROM_URL", "http://10.1.20.30:9090").rstrip("/")
    loki_url: str = os.environ.get("LOKI_URL", "http://10.1.20.21:3100").rstrip("/")
    pushover_url: str = os.environ.get("PUSHOVER_URL", "https://api.pushover.net/1").rstrip("/")
    node_name: str = os.environ.get("NODE_NAME", "kdk-dkr-03")
    watchdog: str = os.environ.get("WATCHDOG_ALERTNAME", "Watchdog")
    interval: int = _env_int("CHECK_INTERVAL", 60)
    fail_after: int = _env_int("FAIL_AFTER", 600)
    recover_after: int = _env_int("RECOVER_AFTER", 120)
    push_retry: int = _env_int("PUSH_RETRY", 300)
    push_retry_max: int = _env_int("PUSH_RETRY_MAX", 3600)
    heartbeat_every: int = _env_int("HEARTBEAT_EVERY", 300)
    validate_every: int = _env_int("VALIDATE_EVERY", 1800)
    http_timeout: int = _env_int("HTTP_TIMEOUT", 10)
    state_file: str = os.environ.get("STATE_FILE", "/state/state.json")
    alive_file: str = os.environ.get("ALIVE_FILE", "/tmp/alive")
    pushover_env: str = os.environ.get("PUSHOVER_ENV", "/pushover.env")


_last_log = {}


def log(msg: str, key: str | None = None) -> None:
    """stdout -> docker logs -> dkr-03's Alloy. Transitions and errors only.
    With `key`, a message identical to the last one under that key is dropped
    (a fault that repeats every loop is logged once)."""
    if key is not None:
        if _last_log.get(key) == msg:
            return
        _last_log[key] = msg
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}", flush=True)


# ---- HTTP -------------------------------------------------------------------
def http(method: str, url: str, form: dict | None = None, body: bytes | None = None,
         headers: dict | None = None, timeout: int = 10) -> tuple[int, bytes, str]:
    """(status, body, error). status 0 = no HTTP answer (refused, timeout, DNS)."""
    data = body
    hdrs = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), ""
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:  # noqa: BLE001
            raw = b""
        return e.code, raw, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001  (URLError, timeout, reset, ...)
        reason = getattr(e, "reason", e)
        return 0, b"", f"{type(e).__name__}: {reason}"[:160]


# ---- the check --------------------------------------------------------------
def check_pipeline(cfg: Config, get=http) -> list[str]:
    """Problems found, empty when the pipeline is healthy. Malformed answers
    (no list, entries or labels that are not objects) count as failures and
    never raise."""
    problems = []
    q = urllib.parse.urlencode({"filter": f'alertname="{cfg.watchdog}"'})
    st, raw, err = get("GET", f"{cfg.am_url}/api/v2/alerts?{q}", timeout=cfg.http_timeout)
    if st != 200:
        problems.append(f"Alertmanager API not answering ({err or st})")
    else:
        try:
            alerts = json.loads(raw or b"[]")
        except ValueError:
            alerts = None
        if not isinstance(alerts, list):
            problems.append("Alertmanager API returned no alert list")
        elif not any(isinstance(a, dict) and isinstance(a.get("labels"), dict)
                     and a["labels"].get("alertname") == cfg.watchdog for a in alerts):
            problems.append(f"{cfg.watchdog} alert missing from Alertmanager "
                            "(Prometheus is not evaluating rules or not delivering to Alertmanager)")
    st, _raw, err = get("GET", f"{cfg.prom_url}/-/ready", timeout=cfg.http_timeout)
    if st != 200:
        problems.append(f"Prometheus not ready ({err or st})")
    return problems


# ---- Pushover ---------------------------------------------------------------
def read_pushover_env(path: str) -> dict:
    """KEY=VALUE lines (the format docker-event-watch sources with `.`)."""
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k.startswith("export "):
                    k = k[7:].strip()
                out[k] = v.strip().strip("'\"")
    except OSError:
        pass
    return out


def pushover_result(st: int, raw: bytes) -> str:
    """ok | rejected (Pushover refused it: bad token/user, bad request) |
    unreachable (no answer, or a 5xx/429 worth retrying)."""
    if st == 200:
        try:
            if json.loads(raw or b"{}").get("status") == 1:
                return "ok"
        except (ValueError, AttributeError):
            pass
        return "rejected"
    if 400 <= st < 500 and st != 429:
        return "rejected"
    return "unreachable"


class Pushover:
    def __init__(self, cfg: Config, post=http):
        self.cfg = cfg
        self.post = post
        creds = read_pushover_env(cfg.pushover_env)
        self.token = creds.get("PUSHOVER_TOKEN", "")
        self.user = creds.get("PUSHOVER_USER", "")

    @property
    def configured(self) -> bool:
        return bool(self.token and self.user)

    def validate(self) -> str:
        if not self.configured:
            return "missing"
        st, raw, _ = self.post("POST", f"{self.cfg.pushover_url}/users/validate.json",
                               form={"token": self.token, "user": self.user},
                               timeout=self.cfg.http_timeout + 15)
        return pushover_result(st, raw)

    def send(self, title: str, message: str, priority: int) -> tuple[str, str]:
        if not self.configured:
            return "missing", "PUSHOVER_TOKEN/PUSHOVER_USER not in " + self.cfg.pushover_env
        st, raw, err = self.post("POST", f"{self.cfg.pushover_url}/messages.json",
                                 form={"token": self.token, "user": self.user, "title": title,
                                       "message": message[:1000], "priority": str(priority)},
                                 timeout=self.cfg.http_timeout + 15)
        res = pushover_result(st, raw)
        return res, (err or f"HTTP {st}")


# ---- Loki heartbeat -----------------------------------------------------------
def loki_push(cfg: Config, line: str, now: float, post=http) -> str:
    body = json.dumps({"streams": [{
        "stream": {"job": "deadman", "host": cfg.node_name},
        "values": [[str(int(now * 1e9)), line]],
    }]}).encode()
    st, _raw, err = post("POST", f"{cfg.loki_url}/loki/api/v1/push", body=body,
                         headers={"Content-Type": "application/json"}, timeout=cfg.http_timeout)
    return "" if st in (200, 204) else (err or f"HTTP {st}")


# ---- state machine ------------------------------------------------------------
def fmt_dur(s: float) -> str:
    s = int(max(0, s))
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def _iso(t: float | None) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if t else "?"


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def load_state(path: str) -> dict:
    """Persisted fields only: paged (bool), paged_at / down_since (wall clock,
    message text only). Anything unreadable or of the wrong type is dropped
    (logged once) instead of raising later in every loop."""
    st = {"paged": False, "paged_at": None, "down_since": None}
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return st
    except (OSError, ValueError) as e:
        log(f"state file unreadable, starting clean: {type(e).__name__}")
        return st
    if not isinstance(d, dict):
        log("state file is not an object, starting clean")
        return st
    if isinstance(d.get("paged"), bool):
        st["paged"] = d["paged"]
    elif "paged" in d:
        log("state file: bad 'paged' value ignored")
    st["paged_at"] = _num(d.get("paged_at"))
    st["down_since"] = _num(d.get("down_since"))
    return st


class Deadman:
    """step(wall, mono): `wall` = time.time() (Loki timestamps, message text),
    `mono` = time.monotonic() (every duration)."""

    def __init__(self, cfg: Config, pushover: Pushover, get=http, post=http):
        self.cfg = cfg
        self.po = pushover
        self.get = get
        self.post = post
        self.state = load_state(cfg.state_file)   # persisted
        self.fail_start = None     # mono: start of the current failing streak
        self.ok_start = None       # mono: start of the current healthy streak
        self.next_push = None      # mono: earliest next push attempt (backoff)
        self.push_fails = 0        # unaccepted attempts in a row
        self.problems: list = []
        self.pushover_status = "unknown"
        self.last_validate = None
        self.last_heartbeat = None
        self.last_status = ""

    # -- persistence
    def save(self) -> None:
        tmp = self.cfg.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh)
            os.replace(tmp, self.cfg.state_file)
        except OSError as e:
            log(f"state write failed: {e}", key="state-write")

    def status(self) -> str:
        if self.state["paged"]:
            return "paged"
        return "failing" if self.fail_start is not None else "ok"

    def backoff(self) -> float:
        return min(self.cfg.push_retry * 2 ** max(0, self.push_fails - 1), self.cfg.push_retry_max)

    def _push(self, mono: float, title: str, msg: str, priority: int) -> bool:
        res, detail = self.po.send(title, msg, priority)
        if res == "ok":
            log(f"pushover accepted: {title}")
            self.pushover_status = "ok"
            self.push_fails, self.next_push = 0, None
            return True
        # pushover_status (the heartbeat's "can we page" field) is left to the
        # credentials check; a refused message shows as page=down_failed/up_failed.
        self.push_fails += 1
        wait = self.backoff()
        self.next_push = mono + wait
        log(f"pushover {res} ({detail}): {title} -- retry in {int(wait)}s")
        return False

    def _may_push(self, mono: float) -> bool:
        return self.next_push is None or mono >= self.next_push

    def step(self, wall: float, mono: float) -> str:
        cfg, s = self.cfg, self.state
        # Can we page at all? Re-validated every VALIDATE_EVERY while ok, every
        # PUSH_RETRY while not. The heartbeat carries the result to Loki.
        due = cfg.validate_every if self.pushover_status == "ok" else cfg.push_retry
        if self.last_validate is None or mono - self.last_validate >= due:
            self.last_validate = mono
            res = self.po.validate()
            if res != self.pushover_status:
                log(f"pushover credentials check: {res}")
            self.pushover_status = res
        problems = check_pipeline(cfg, self.get)
        before = dict(s)
        page = ""
        if problems:
            self.ok_start = None
            if self.fail_start is None:
                self.fail_start = mono
                if not s["paged"]:
                    s["down_since"] = wall
                log("pipeline check FAILING: " + "; ".join(problems))
            self.problems = problems
            if not s["paged"] and mono - self.fail_start >= cfg.fail_after and self._may_push(mono):
                msg = (f"Checked from {cfg.node_name}: failing since {_iso(s['down_since'])} "
                       f"({fmt_dur(mono - self.fail_start)}).\n- " + "\n- ".join(problems) +
                       "\nAlertmanager-routed alerts are not reaching you. "
                       "Runbook: docs/runbooks/pushover-alerts.md#dead-mans-switch")
                if self._push(mono, "kdk-lab ALERTING DOWN (kdk-mon-01)", msg, 1):
                    s["paged"], s["paged_at"], page = True, wall, "down_sent"
                else:
                    page = "down_failed"
        else:
            if self.ok_start is None:
                self.ok_start = mono
            healthy_for = mono - self.ok_start
            if s["paged"]:
                if healthy_for >= cfg.recover_after and self._may_push(mono):
                    since = s["down_since"] or s["paged_at"]
                    down = f"about {fmt_dur(wall - since)} " if since else ""
                    msg = (f"Checked from {cfg.node_name}: Alertmanager lists {cfg.watchdog} and "
                           f"Prometheus is ready again. Down {down}(since {_iso(since)}). "
                           "Alerts from that window may arrive late or not at all; "
                           "check the Alertmanager UI.")
                    if self._push(mono, "kdk-lab alerting recovered (kdk-mon-01)", msg, 0):
                        s["paged"], s["paged_at"], s["down_since"] = False, None, None
                        self.fail_start, self.problems = None, []
                        page = "up_sent"
                        log("pipeline recovered, recovery message sent")
                    else:
                        page = "up_failed"
            elif self.fail_start is not None and healthy_for >= cfg.recover_after:
                # Same hysteresis as the recovery path: one good check inside a
                # crash loop (Prometheus OOM-restarting every few minutes) must
                # not restart the 10-min timer, or the loop never pages.
                log(f"pipeline check OK again after {fmt_dur(self.ok_start - self.fail_start)} (no page sent)")
                self.fail_start, self.problems = None, []
                s["down_since"] = None
                self.push_fails, self.next_push = 0, None   # an undelivered page is dropped
        if s != before:
            self.save()
        status = self.status()
        if (page or status != self.last_status or self.last_heartbeat is None
                or mono - self.last_heartbeat >= cfg.heartbeat_every):
            self.heartbeat(wall, mono, status, page)
        self.last_status = status
        return status

    def heartbeat(self, wall: float, mono: float, status: str, page: str) -> None:
        line = json.dumps({
            "check": "deadman", "status": status, "pushover": self.pushover_status,
            "page": page,
            "failing_for_s": int(mono - self.fail_start) if self.fail_start is not None else 0,
            "problems": "; ".join(self.problems),
        }, separators=(",", ":"))
        err = loki_push(self.cfg, line, wall, self.post)
        if err:
            log(f"loki heartbeat push failed: {err}", key="loki")
        else:
            _last_log.pop("loki", None)
            self.last_heartbeat = mono


def touch(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
    except OSError as e:
        log(f"alive file write failed: {e}", key="alive")


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    cfg = Config()
    po = Pushover(cfg)
    dm = Deadman(cfg, po)
    log(f"deadman start: watching {cfg.am_url} ({cfg.watchdog}) and {cfg.prom_url}; "
        f"page after {cfg.fail_after}s failing; pushover creds "
        f"{'present' if po.configured else 'MISSING'}; state paged={dm.state['paged']}")
    while True:
        t0 = time.monotonic()
        try:
            dm.step(time.time(), t0)
            touch(cfg.alive_file)   # only after a completed loop: a loop that keeps
            #                         raising turns the container unhealthy
            _last_log.pop("loop", None)
        except Exception as e:  # noqa: BLE001  never let one bad loop kill the watch
            log(f"loop error: {type(e).__name__}: {e}", key="loop")
        time.sleep(max(1.0, cfg.interval - (time.monotonic() - t0)))


if __name__ == "__main__":
    sys.exit(main())
