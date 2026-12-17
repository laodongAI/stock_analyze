from __future__ import annotations

from api.v1.routers import quotes


def test_bond_profile_history_uses_local_application_query(monkeypatch):
    class _Profiles:
        def history(self, code, limit):
            assert code == "123001"
            assert limit == 2
            return [{"code": code, "effective_date": "2026-12-01"}]

    monkeypatch.setattr(quotes, "get_bond_profile_query_service", lambda: _Profiles())
    result = quotes.bond_profile_history("123001", 2)

    assert result == {
        "code": "123001",
        "history": [{"code": "123001", "effective_date": "2026-12-01"}],
        "count": 1,
    }
