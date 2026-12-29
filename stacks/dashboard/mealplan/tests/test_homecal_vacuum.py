"""Calendar expansion (recurring series, exceptions, all-day spans, time zones)
and the vacuum line built from Home Assistant states."""
import datetime
from zoneinfo import ZoneInfo

import pytest

import homecal
import vacuum
from test_kitchen import HA_STATES, ICS, NOW

TZ = ZoneInfo("America/Chicago")
MON = datetime.date(2026, 11, 9)


@pytest.fixture(scope="module")
def events():
    return homecal.expand(ICS, MON, 21, TZ)          # Nov 9 .. Nov 29


def _titles(events, day):
    return [homecal.label(e, day) for e in homecal.on_day(events, day)]


def test_weekly_all_day_series_expands_with_exdate(events):
    thursdays = [e["start"] for e in events if e["title"] == "Trash and recycling"]
    # the series began in October; Nov 19 is an EXDATE
    assert thursdays == [datetime.date(2026, 11, 12), datetime.date(2026, 11, 26)]


def test_timed_series_and_moved_occurrence(events):
    assert _titles(events, MON) == ["4 PM Piano lesson", "8 PM Late call"]
    assert _titles(events, MON + datetime.timedelta(days=7)) == ["6 PM Piano lesson (moved)"]


def test_multi_day_all_day_event_shows_each_day(events):
    assert "Trip" in _titles(events, datetime.date(2026, 11, 11))          # first day: plain title
    assert "Trip (until Fri)" in _titles(events, datetime.date(2026, 11, 12))
    assert "Trip (last day)" in _titles(events, datetime.date(2026, 11, 13))
    assert not any("Trip" in t for t in _titles(events, datetime.date(2026, 11, 14)))  # DTEND is exclusive


# A timed on-call week (live: "Jacob On Call", Nov 5 08:00 -> Nov 13 08:00), a
# timed event across midnight, and one ending exactly at midnight.
SPANS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:oncall@test
DTSTART;TZID=America/Chicago:20261105T080000
DTEND;TZID=America/Chicago:20261113T080000
SUMMARY:Jacob On Call
END:VEVENT
BEGIN:VEVENT
UID:night@test
DTSTART;TZID=America/Chicago:20261110T220000
DTEND;TZID=America/Chicago:20261111T013000
SUMMARY:Night shift
END:VEVENT
BEGIN:VEVENT
UID:midnight@test
DTSTART;TZID=America/Chicago:20261110T200000
DTEND;TZID=America/Chicago:20261111T000000
SUMMARY:Movie
END:VEVENT
BEGIN:VEVENT
UID:class@test
DTSTART;TZID=America/Chicago:20261110T180000
DTEND;TZID=America/Chicago:20261110T190000
SUMMARY:Manners Class
END:VEVENT
BEGIN:VEVENT
UID:long@test
DTSTART;VALUE=DATE:20261109
DTEND;VALUE=DATE:20261201
SUMMARY:Holiday lights up
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture(scope="module")
def spans():
    return homecal.expand(SPANS, MON, 21, TZ)


def test_multi_day_timed_event_shows_every_day_it_runs(spans):
    # it began before the window (Nov 5) and still shows on each day until it ends
    for d in (9, 10, 11, 12, 13):
        assert any(t.startswith("Jacob On Call") for t in _titles(spans, datetime.date(2026, 11, d))), d
    assert "Jacob On Call (until Fri)" in _titles(spans, datetime.date(2026, 11, 10))
    assert "Jacob On Call (until 8 AM)" in _titles(spans, datetime.date(2026, 11, 13))
    assert not any("Jacob" in t for t in _titles(spans, datetime.date(2026, 11, 14)))


def test_timed_event_across_midnight_shows_on_both_days(spans):
    assert "10 PM Night shift" in _titles(spans, datetime.date(2026, 11, 10))
    assert "Night shift (until 1:30 AM)" in _titles(spans, datetime.date(2026, 11, 11))
    # ending at exactly midnight does not spill into the next day
    assert "8 PM Movie" in _titles(spans, datetime.date(2026, 11, 10))
    assert not any("Movie" in t for t in _titles(spans, datetime.date(2026, 11, 11)))


def test_days_own_events_come_before_carried_over_ones(spans):
    assert _titles(spans, datetime.date(2026, 11, 10)) == [
        "6 PM Manners Class", "8 PM Movie", "10 PM Night shift",
        "Holiday lights up (until Nov 30)", "Jacob On Call (until Fri)"]
    # the night view picks the day's own first timed event, not a carried one
    assert homecal.first_event(spans, datetime.date(2026, 11, 10)) == "6 PM Manners Class"
    assert homecal.first_event(spans, datetime.date(2026, 11, 12)) == "Holiday lights up (until Nov 30)"
    assert homecal.label(spans[0]) == "8 AM Jacob On Call"                  # no day: plain label


def test_utc_event_lands_on_its_chicago_day(events):
    # 2026-11-10 02:00Z = Mon Nov 9, 8 PM in Chicago
    assert "8 PM Late call" in _titles(events, MON)
    assert all("Late call" not in t for t in _titles(events, MON + datetime.timedelta(days=1)))


def test_all_day_first_then_by_time(events):
    thu = _titles(events, datetime.date(2026, 11, 12))     # Thursday: trash (all-day) + trip (day 2)
    assert thu == ["Trash and recycling", "Trip (until Fri)"]
    assert _titles(events, datetime.date(2026, 11, 10)) == ["9:30 AM Vet <Bear>"]


def test_first_event_for_the_night_view(events):
    assert homecal.first_event(events, datetime.date(2026, 11, 10)) == "9:30 AM Vet <Bear>"
    assert homecal.first_event(events, datetime.date(2026, 11, 12)) == "Trash and recycling"
    assert homecal.first_event(events, datetime.date(2026, 11, 15)) == ""          # a Sunday, nothing on


def test_fetch_error_never_carries_the_url(monkeypatch):
    def boom(url, timeout):
        raise ConnectionError(f"cannot reach {url}")
    monkeypatch.setattr(homecal.requests, "get", boom)
    with pytest.raises(RuntimeError) as e:
        homecal.fetch_ics("https://calendar.example/secret-token.ics")
    assert "secret-token" not in str(e.value) and "ConnectionError" in str(e.value)
    with pytest.raises(RuntimeError):
        homecal.fetch_ics("")


@pytest.mark.parametrize("hdr", [
    b"X-WR-TIMEZONE:America/Chicago",
    # repeated X-WR-TIMEZONE: x-wr-timezone 2.x raised ZoneInfoNotFoundError on
    # the list value and the whole calendar went "unavailable"; 3.x uses a
    # repeated value and ignores conflicting ones
    b"X-WR-TIMEZONE:America/Chicago\nX-WR-TIMEZONE:America/Chicago",
    b"X-WR-TIMEZONE:America/Chicago\nX-WR-TIMEZONE:Europe/Berlin",
])
def test_x_wr_timezone_header_does_not_change_or_break_expansion(events, hdr):
    feed = ICS.replace(b"PRODID:-//test//EN", b"PRODID:-//test//EN\n" + hdr, 1)
    assert feed != ICS
    assert homecal.expand(feed, MON, 21, TZ) == events


def test_x_wr_timezone_places_floating_times_in_the_header_zone():
    # a floating 09:00 in a feed that declares New York is 8 AM in Chicago
    feed = (b"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n"
            b"X-WR-TIMEZONE:America/New_York\nBEGIN:VEVENT\nUID:float@test\n"
            b"DTSTART:20261110T090000\nDTEND:20261110T100000\nSUMMARY:Floating\n"
            b"END:VEVENT\nEND:VCALENDAR\n")
    assert _titles(homecal.expand(feed, MON, 7, TZ), datetime.date(2026, 11, 10)) == ["8 AM Floating"]


def test_broken_series_is_skipped():
    bad = ICS.replace(b"RRULE:FREQ=WEEKLY;BYDAY=MO", b"RRULE:FREQ=WEEKLY;BYDAY=XX")
    got = homecal.expand(bad, MON, 7, TZ)
    assert any(e["title"] == "Vet <Bear>" for e in got)


# ---- vacuum ---------------------------------------------------------------------
def test_vacuum_summary_and_line():
    v = vacuum.summary(HA_STATES, NOW, TZ)
    assert (v["rooms_total"], v["rooms_today"]) == (3, 2)
    assert v["next_run"] == datetime.datetime(2026, 11, 10, 8, 30)
    assert v["alerts"] == ["side brush due"]          # no water-tank alert (vacuum only)
    text, alerts = vacuum.line_parts(v, MON)
    assert text == "2 of 3 rooms cleaned today · next run tomorrow 8:30 AM"


def test_vacuum_all_rooms_and_no_alerts():
    st = {k: v for k, v in HA_STATES.items() if "garage" not in k}
    st["sensor.miss_slave_side_brush_time_left"] = {"state": "100", "attributes": {}}
    st["input_datetime.rr_next_run"] = {"state": "2026-11-11 10:00:00", "attributes": {}}
    v = vacuum.summary(st, NOW, TZ)
    assert vacuum.line_parts(v, MON) == ("all 2 rooms cleaned today · next run Wed 10 AM", [])


def test_vacuum_error_and_room_from_state_when_no_at():
    st = {"sensor.rr_room_kitchen_cleaned": {"state": "2026-11-09T19:32:13+00:00", "attributes": {}},
          "sensor.rr_vacuum_error": {"state": "brush jammed", "attributes": {"advice": {"title": "Clear the main brush"}}},
          "sensor.miss_slave_dock_strainer_time_left": {"state": "unavailable", "attributes": {}}}
    v = vacuum.summary(st, NOW, TZ)
    assert v["rooms_today"] == 1 and v["alerts"] == ["Clear the main brush"] and v["next_run"] is None


def test_vacuum_orphaned_room_sensor_is_not_counted():
    """2026-12-11 rename: until `helpers cleanup` removes it, an old room sensor shows up
    as HA's restored placeholder (unavailable, restored: true); it is not a 12th room."""
    st = {"sensor.rr_room_kitchen_cleaned": {"state": "2026-11-09T19:32:13+00:00", "attributes": {}},
          "sensor.rr_room_bathroom_x_cleaned": {"state": "unavailable", "attributes": {"restored": True}}}
    v = vacuum.summary(st, NOW, TZ)
    assert v["rooms_total"] == 1 and v["rooms_today"] == 1


def test_vacuum_only_restored_room_sensors_still_show_a_line():
    st = {"sensor.rr_room_bathroom_x_cleaned": {"state": "unavailable", "attributes": {"restored": True}},
          "input_datetime.rr_next_run": {"state": "2026-11-11 10:00:00", "attributes": {}}}
    v = vacuum.summary(st, NOW, TZ)
    assert v["rooms_total"] == 0 and v["rooms_unavailable"]
    assert vacuum.line_parts(v, MON) == ("room data unavailable · next run Wed 10 AM", [])
    # no room sensors at all: nothing about rooms, as before
    v = vacuum.summary({}, NOW, TZ)
    assert not v["rooms_unavailable"] and vacuum.line_parts(v, MON) == ("", [])


def test_vacuum_entity_filter():
    assert vacuum.wanted("sensor.rr_room_hallway_cleaned")
    assert vacuum.wanted("sensor.miss_slave_filter_time_left")
    assert not vacuum.wanted("sensor.miss_slave_battery")
    # Mr Slave no longer cleans the main floor; the water sensors are not read
    assert not vacuum.wanted("sensor.mr_slave_filter_time_left")
    assert not vacuum.wanted("binary_sensor.miss_slave_water_shortage")
    assert not vacuum.wanted("sensor.miss_slave_dock_dock_error")
    assert not vacuum.wanted("light.kitchen")


def test_fetch_states_requires_token():
    with pytest.raises(RuntimeError):
        vacuum.fetch_states("http://ha.example:8123", "")


# ---- no water-tank alert (2026-12-06: Miss Slave, vacuum only) ------------------
def test_no_water_alert_even_when_dock_reports_water_empty():
    st = {"binary_sensor.miss_slave_water_shortage": {"state": "on", "attributes": {}},
          "sensor.miss_slave_dock_dock_error": {"state": "water_empty", "attributes": {}}}
    assert vacuum.summary(st, NOW, TZ)["alerts"] == []
    assert not hasattr(vacuum, "water_empty")


def test_fetch_states_keeps_last_changed(monkeypatch):
    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"entity_id": ERR, "state": "no error", "attributes": {}, "last_changed": "2026-11-10T01:45:00+00:00"},
                    {"entity_id": NXT, "state": "2026-11-10 08:00:00", "attributes": {}, "last_changed": "x"},
                    {"entity_id": "binary_sensor.miss_slave_water_shortage", "state": "on"},
                    {"entity_id": "light.kitchen", "state": "on"}]
    ERR, NXT = "sensor.rr_vacuum_error", "input_datetime.rr_next_run"
    monkeypatch.setattr(vacuum.requests, "get", lambda *a, **k: R())
    got = vacuum.fetch_states("http://ha", "tok")
    assert set(got) == {ERR, NXT} and got[ERR]["last_changed"] == "2026-11-10T01:45:00+00:00"
