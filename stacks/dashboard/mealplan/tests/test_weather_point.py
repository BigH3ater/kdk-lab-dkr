"""The forecast point and label come from env (public repo: no coordinates in git)."""
import pytest

import app
import kitchen
from test_kitchen import _wx_week, home  # noqa: F401


def test_wx_url_from_env_values():
    url = app.wx_url("0.5", "-0.25")
    assert url.startswith("https://api.open-meteo.com/v1/forecast?latitude=0.5&longitude=-0.25&daily=")
    assert "forecast_days=7" in url


@pytest.mark.parametrize("lat,lon", [("", ""), ("0.0", ""), ("abc", "1"), ("91", "0"), ("0", "181")])
def test_wx_url_unset_or_invalid_is_none(lat, lon):
    assert app.wx_url(lat, lon) is None


def test_fetch_fails_closed_without_a_point(monkeypatch):
    monkeypatch.setattr(app, "WX_URL", None)
    called = []
    monkeypatch.setattr(app.requests, "get", lambda *a, **k: called.append(a))
    with pytest.raises(RuntimeError):
        app._wx_fetch()
    assert not called


def test_forecast_label_from_env(home, monkeypatch):
    app.WX_FEED.set(_wx_week())
    monkeypatch.setattr(kitchen, "WX_LABEL", "Example <Town>")
    html = home.get("/kitchen/weather").get_data(as_text=True)
    assert "Example &lt;Town&gt; · 7 days" in html
