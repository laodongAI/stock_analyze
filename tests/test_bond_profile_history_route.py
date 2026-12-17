from __future__ import annotations

from api.v1.routers import quotes


def test_bond_profile_history_uses_local_application_query(monkeypatch):
    class _Profiles:
        def as_of(self, code, as_of_date):
            return {"code": code, "observed_at": as_of_date}

        def history(self, code):
            return [{"code": code, "effective_date": "2026-12-01"}]

    monkeypatch.setattr(quotes, "get_bond_profile_query_service", lambda: _Profiles())
    history = quotes.bond_profile_history("123001")
    point_in_time = quotes.bond_profile_history("123001", "2026-12-01")

    assert history == {
        "ok": True,
        "history": [{"code": "123001", "effective_date": "2026-12-01"}],
    }
    assert point_in_time == {
        "ok": True, "profile": {"code": "123001", "observed_at": "2026-12-01"},
    }


def test_bond_profile_events_require_as_of_date_and_use_local_query(monkeypatch):
    class _Profiles:
        def events_as_of(self, code, as_of_date):
            return [{"code": code, "observed_before": as_of_date}]

    monkeypatch.setattr(quotes, "get_bond_profile_query_service", lambda: _Profiles())

    assert "请提供 as_of_date" in quotes.bond_profile_events("123001")["msg"]
    assert quotes.bond_profile_events("123001", "2026-12-01") == {
        "ok": True,
        "events": [{"code": "123001", "observed_before": "2026-12-01"}],
    }
