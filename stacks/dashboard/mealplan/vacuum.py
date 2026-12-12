"""Robot vacuum line for the kitchen board, from Home Assistant (read-only).

One GET /api/states with the dashboard's long-lived HA token (env
HOMEPAGE_VAR_HA_TOKEN; the name is left from the retired Homepage widgets), filtered to
the roborock entities below. The room sensors are a family
(sensor.rr_room_<room>_cleaned), so one list read is cheaper and simpler than
one GET per entity. Cached 60 s by the caller.

  sensor.rr_room_*_cleaned               state = last clean (ISO), attribute `at`
                                         = "Mon Nov 9 13:32" (local)
  input_datetime.rr_next_run             next scheduled run (local)
  sensor.rr_vacuum_error                 "no error" or the error, advice.title
  sensor.miss_slave_*_time_left          consumable time left (h); < 0 = overdue

The main floor is Miss Slave (vacuum.miss_slave) since 2026-12-06, vacuum only:
no water-tank alert any more (the dock's clean tank is not used).
"""
from __future__ import annotations

import datetime
import re
from zoneinfo import ZoneInfo

import requests

ROOM_RE = re.compile(r"^sensor\.rr_room_.+_cleaned$")
CONSUMABLE_RE = re.compile(r"^sensor\.miss_slave_.+_time_left")
NEXT_RUN = "input_datetime.rr_next_run"
ERROR = "sensor.rr_vacuum_error"
_NO_ERROR = {"", "no error", "none", "ok", "unknown", "unavailable"}


def wanted(entity_id: str) -> bool:
    return bool(ROOM_RE.match(entity_id) or CONSUMABLE_RE.match(entity_id)
                or entity_id in (NEXT_RUN, ERROR))


def fetch_states(base: str, token: str, timeout: float = 8) -> dict[str, dict]:
    """{entity_id: {state, attributes, last_changed}} for the vacuum entities."""
    if not token:
        raise RuntimeError("HA token not set")
    r = requests.get(f"{base.rstrip('/')}/api/states",
                     headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    r.raise_for_status()
    return {s["entity_id"]: {"state": s.get("state"), "attributes": s.get("attributes") or {},
                             "last_changed": s.get("last_changed")}
            for s in r.json() if wanted(s.get("entity_id", ""))}


def _cleaned_on(s: dict, tz: ZoneInfo, year: int) -> datetime.date | None:
    """Local date a room was last cleaned: attribute `at` ("Mon Nov 9 13:32",
    no year) first, then the ISO state."""
    at = (s.get("attributes") or {}).get("at")
    if at:
        try:
            return datetime.datetime.strptime(f"{at} {year}", "%a %b %d %H:%M %Y").date()
        except ValueError:
            pass
    try:
        v = datetime.datetime.fromisoformat(str(s.get("state")))
    except ValueError:
        return None
    return (v.astimezone(tz) if v.tzinfo else v).date()


def _next_run(s: dict | None) -> datetime.datetime | None:
    if not s:
        return None
    try:
        return datetime.datetime.strptime(str(s.get("state")), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _consumable_name(eid: str, s: dict) -> str:
    name = (s.get("attributes") or {}).get("friendly_name") or eid
    name = re.sub(r"^(Mr|Miss)\.? Slave\s+", "", name)
    name = re.sub(r"\s+time left.*$", "", name, flags=re.I)
    return name.strip().lower() or "consumable"


def summary(states: dict[str, dict], now: datetime.datetime, tz: ZoneInfo) -> dict:
    """{rooms_total, rooms_today, rooms_unavailable, next_run: datetime|None, alerts: [str]}."""
    today = now.date()
    # HA keeps a `restored: true` placeholder for a room sensor whose YAML is gone (an old
    # id after a rename, until its registry entry is removed): not a room.
    room_ids = [eid for eid in states if ROOM_RE.match(eid)]
    rooms = [states[eid] for eid in room_ids if not (states[eid].get("attributes") or {}).get("restored")]
    today_n = sum(1 for s in rooms if _cleaned_on(s, tz, today.year) == today)
    alerts = []
    err = states.get(ERROR)
    if err and str(err.get("state") or "").strip().lower() not in _NO_ERROR:
        advice = (err.get("attributes") or {}).get("advice") or {}
        alerts.append(str(advice.get("title") or err.get("state")))
    for eid in sorted(states):
        if CONSUMABLE_RE.match(eid):
            try:
                left = float(states[eid].get("state"))
            except (TypeError, ValueError):
                continue
            if left < 0:
                alerts.append(f"{_consumable_name(eid, states[eid])} due")
    return {"rooms_total": len(rooms), "rooms_today": today_n,
            # room sensors exist but HA only restored them (e.g. mid-rename): say so, don't go blank
            "rooms_unavailable": bool(room_ids) and not rooms,
            "next_run": _next_run(states.get(NEXT_RUN)), "alerts": alerts}


def fmt_next(nr: datetime.datetime | None, today: datetime.date) -> str:
    if nr is None:
        return ""
    t = nr.strftime("%-I:%M %p").replace(":00 ", " ")
    if nr.date() == today:
        return f"today {t}"
    if nr.date() == today + datetime.timedelta(days=1):
        return f"tomorrow {t}"
    return f"{nr:%a} {t}"


def line_parts(v: dict, today: datetime.date) -> tuple[str, list[str]]:
    """("all 11 rooms cleaned today · next run tomorrow 8 AM", [alerts])."""
    bits = []
    tot, n = v["rooms_total"], v["rooms_today"]
    if tot:
        if n == tot:
            bits.append(f"all {tot} rooms cleaned today")
        elif n == 0:
            bits.append("no rooms cleaned today")
        else:
            bits.append(f"{n} of {tot} rooms cleaned today")
    elif v.get("rooms_unavailable"):
        bits.append("room data unavailable")
    nxt = fmt_next(v["next_run"], today)
    if nxt:
        bits.append(f"next run {nxt}")
    return " · ".join(bits), list(v["alerts"])
