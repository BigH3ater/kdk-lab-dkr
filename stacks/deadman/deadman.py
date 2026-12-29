#!/usr/bin/env python3
"""deadman: the dead-man's switch for the alerting pipeline on kdk-mon-01.

Runs on kdk-dkr-03 (a different box and VLAN from mon-01, and not a VM on
kdk-hyp-01 like kdk-dkr-01 or kdk-log-01; whether the two Pis share a switch or
the UPS is not documented). Every CHECK_INTERVAL seconds:

  1. Alertmanager (10.1.20.30:9093) must answer GET /api/v2/alerts and list the
     always-firing `Watchdog` alert (stacks/monitoring/prometheus/rules/
     alerting-pipeline.yml) with an endsAt in the future. Prometheus re-sends a
     firing alert every minute with endsAt about 4 minutes ahead, so the alert
     drops out a few minutes after Prometheus stops evaluating or stops
     delivering. One check covers Alertmanager, Prometheus's rule evaluation and
     the Prometheus -> Alertmanager hop.
  2. Prometheus (10.1.20.30:9090) must answer /-/ready with 200 (makes the page
     text say which part is down).

When the checks have failed continuously for FAIL_AFTER seconds it sends ONE
Pushover page straight to api.pushover.net (not through Alertmanager), and one
"recovered" message once the checks have passed for RECOVER_AFTER seconds. A
failing streak also ends only after RECOVER_AFTER seconds healthy, so a crash
loop with a good check now and then still pages. A
page counts as sent only when Pushover answers HTTP 200 with {"status":1};
otherwise it is retried no more than once per PUSH_RETRY seconds. The state
(failing since, paged or not) lives in STATE_FILE, so a container restart
neither repeats a page nor loses the recovery message.

Its own failure is visible three ways:
  * a heartbeat line every HEARTBEAT_EVERY seconds pushed straight to Loki as
    {job="deadman", host=NODE_NAME}; stacks/loki/rules/deadman.yml pages
    (through Alertmanager, which is healthy whenever this matters) when the
    heartbeat stops (DeadmanCheckerSilent) or reports that Pushover rejects the
    credentials (DeadmanCannotPage);
  * the healthcheck reads ALIVE_FILE, touched every loop, so a hung loop turns
    the container unhealthy and dkr-03's docker-event-watch pages Pushover;
  * a crash is a non-zero exit, which docker-event-watch also pages.

Pushover credentials are /pushover.env (PUSHOVER_TOKEN, PUSHOVER_USER), the
host file every docker-event-watch already reads; they are validated against
users/validate.json (no message is sent) at start and every VALIDATE_EVERY
seconds. No secret is ever printed. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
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
    heartbeat_every: int = _env_int("HEARTBEAT_EVERY", 300)
    validate_every: int = _env_int("VALIDATE_EVERY", 21600)
    http_timeout: int = _env_int("HTTP_TIMEOUT", 10)
    state_file: str = os.environ.get("STATE_FILE", "/state/state.json")
    alive_file: str = os.environ.get("ALIVE_FILE", "/tmp/alive")
    pushover_env: str = os.environ.get("PUSHOVER_ENV", "/pushover.env")


def log(msg: str) -> None:
    """stdout -> docker logs -> dkr-03's Alloy. Transitions and errors only."""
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


# ---- time -------------------------------------------------------------------
_TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$")


def parse_ts(s: str | None) -> float | None:
    """Alertmanager RFC 3339 (nanosecond fractions allowed) -> epoch seconds."""
    m = _TS.match(s or "")
    if not m:
        return None
    frac = (m.group(2) or ".0")[:7]          # Python takes at most microseconds
    tz = "+00:00" if m.group(3) == "Z" else m.group(3)
    try:
        return datetime.fromisoformat(m.group(1) + frac + tz).timestamp()
    except ValueError:
        return None


# ---- the check --------------------------------------------------------------
def check_pipeline(cfg: Config, now: float, get=http) -> list[str]:
    """Problems found, empty when the pipeline is healthy."""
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
        else:
            live = []
            for a in alerts:
                if not isinstance(a, dict):
                    continue
                if (a.get("labels") or {}).get("alertname") != cfg.watchdog:
                    continue
                ends = parse_ts(a.get("endsAt"))
                if ends is None or ends > now:
                    live.append(a)
            if not live:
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
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if t else ""


@dataclass
class State:
    failing_since: float | None = None
    ok_since: float | None = None
    paged: bool = False
    paged_at: float | None = None
    last_push_try: float = 0.0
    problems: list = field(default_factory=list)

    def dump(self) -> dict:
        return {"failing_since": self.failing_since, "ok_since": self.ok_since, "paged": self.paged,
                "paged_at": self.paged_at, "last_push_try": self.last_push_try,
                "problems": self.problems}

    @classmethod
    def load(cls, path: str) -> "State":
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            return cls(failing_since=d.get("failing_since"), ok_since=d.get("ok_since"),
                       paged=bool(d.get("paged")), paged_at=d.get("paged_at"),
                       last_push_try=float(d.get("last_push_try") or 0),
                       problems=list(d.get("problems") or []))
        except (OSError, ValueError, TypeError, AttributeError):
            return cls()


class Deadman:
    def __init__(self, cfg: Config, pushover: Pushover, get=http, post=http):
        self.cfg = cfg
        self.po = pushover
        self.get = get
        self.post = post
        self.state = State.load(cfg.state_file)
        self.pushover_status = "unknown"
        self.last_validate = 0.0
        self.last_heartbeat = 0.0
        self.last_status = ""

    def save(self) -> None:
        tmp = self.cfg.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.state.dump(), fh)
            os.replace(tmp, self.cfg.state_file)
        except OSError as e:
            log(f"state write failed: {e}")

    def status(self) -> str:
        s = self.state
        if s.paged:
            return "paged"
        return "failing" if s.failing_since is not None else "ok"

    def _push(self, now: float, title: str, msg: str, priority: int) -> bool:
        self.state.last_push_try = now
        res, detail = self.po.send(title, msg, priority)
        if res == "ok":
            log(f"pushover accepted: {title}")
            self.pushover_status = "ok"
            return True
        # pushover_status (the heartbeat's "can we page" field) is left to the
        # credentials check; a refused message shows as page=down_failed/up_failed.
        log(f"pushover {res} ({detail}): {title} -- retry in {self.cfg.push_retry}s")
        return False

    def step(self, now: float) -> str:
        cfg, s = self.cfg, self.state
        # Can we page at all? Re-validated every VALIDATE_EVERY while ok, every
        # PUSH_RETRY while not. The heartbeat carries the result to Loki.
        due = cfg.validate_every if self.pushover_status == "ok" else cfg.push_retry
        if now - self.last_validate >= due:
            self.last_validate = now
            res = self.po.validate()
            if res != self.pushover_status:
                log(f"pushover credentials check: {res}")
            self.pushover_status = res
        problems = check_pipeline(cfg, now, self.get)
        before = json.dumps(s.dump(), sort_keys=True)
        page = ""
        retry_ok = now - s.last_push_try >= cfg.push_retry
        if problems:
            s.ok_since = None
            if s.failing_since is None:
                s.failing_since = now
                log("pipeline check FAILING: " + "; ".join(problems))
            s.problems = problems
            down_for = now - s.failing_since
            if not s.paged and down_for >= cfg.fail_after and retry_ok:
                msg = (f"Checked from {cfg.node_name}: failing since {_iso(s.failing_since)} "
                       f"({fmt_dur(down_for)}).\n- " + "\n- ".join(problems) +
                       "\nAlertmanager-routed alerts are not reaching you. "
                       "Runbook: docs/runbooks/pushover-alerts.md#dead-mans-switch")
                if self._push(now, "kdk-lab ALERTING DOWN (kdk-mon-01)", msg, 1):
                    s.paged, s.paged_at, page = True, now, "down_sent"
                else:
                    page = "down_failed"
        else:
            if s.ok_since is None:
                s.ok_since = now
            if s.paged:
                if now - s.ok_since >= cfg.recover_after and retry_ok:
                    down = now - (s.failing_since or s.paged_at or now)
                    msg = (f"Checked from {cfg.node_name}: Alertmanager lists {cfg.watchdog} and "
                           f"Prometheus is ready again. Down about {fmt_dur(down)} "
                           f"(since {_iso(s.failing_since)}). Alerts from that window may "
                           "arrive late or not at all; check the Alertmanager UI.")
                    if self._push(now, "kdk-lab alerting recovered (kdk-mon-01)", msg, 0):
                        s.paged, s.paged_at, s.failing_since, s.problems = False, None, None, []
                        page = "up_sent"
                        log("pipeline recovered, recovery message sent")
                    else:
                        page = "up_failed"
            elif s.failing_since is not None and now - s.ok_since >= cfg.recover_after:
                # Same hysteresis as the recovery path: one good check inside a
                # crash loop (Prometheus OOM-restarting every few minutes) must
                # not restart the 10-min timer, or the loop never pages.
                log(f"pipeline check OK again after {fmt_dur(s.ok_since - s.failing_since)} (no page sent)")
                s.failing_since, s.problems = None, []
        changed = json.dumps(s.dump(), sort_keys=True) != before
        if changed:
            self.save()
        status = self.status()
        if (page or status != self.last_status
                or now - self.last_heartbeat >= cfg.heartbeat_every):
            self.heartbeat(now, status, page)
        self.last_status = status
        return status

    def heartbeat(self, now: float, status: str, page: str) -> None:
        s = self.state
        line = json.dumps({
            "check": "deadman", "status": status, "pushover": self.pushover_status,
            "page": page,
            "failing_for_s": int(now - s.failing_since) if s.failing_since is not None else 0,
            "problems": "; ".join(s.problems),
        }, separators=(",", ":"))
        err = loki_push(self.cfg, line, now, self.post)
        if err:
            log(f"loki heartbeat push failed: {err}")
        else:
            self.last_heartbeat = now


def touch(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
    except OSError as e:
        log(f"alive file write failed: {e}")


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    cfg = Config()
    po = Pushover(cfg)
    dm = Deadman(cfg, po)
    log(f"deadman start: watching {cfg.am_url} ({cfg.watchdog}) and {cfg.prom_url}; "
        f"page after {cfg.fail_after}s failing; pushover creds "
        f"{'present' if po.configured else 'MISSING'}; state paged={dm.state.paged}")
    while True:
        t0 = time.time()
        try:
            dm.step(t0)
            touch(cfg.alive_file)   # only after a completed loop: a loop that keeps
            #                         raising turns the container unhealthy
        except Exception as e:  # noqa: BLE001  never let one bad loop kill the watch
            log(f"loop error: {type(e).__name__}: {e}")
        time.sleep(max(1.0, cfg.interval - (time.time() - t0)))


if __name__ == "__main__":
    sys.exit(main())
