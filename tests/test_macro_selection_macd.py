from api.v1.routers import quotes


def test_macro_selection_macd_uses_latest_completed_bar(monkeypatch):
    snapshots = {
        "110001": {
            "dif": 1.2, "dea": 0.4,
            "bar_time": "2026-12-25 10:15:00",
            "as_of": "2026-12-25 10:15:00",
            "pending": "2026-12-25 10:30:00",
            "gap": None,
        },
        "113001": {
            "dif": 0.3, "dea": 0.4,
            "bar_time": "2026-12-25 10:15:00",
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": None,
        },
        "123001": {
            "dif": 0.8, "dea": 0.2,
            "bar_time": "2026-12-25 10:15:00",
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": "2026-12-25 09:45:00",
        },
        "127001": {
            "dif": None, "dea": None,
            "bar_time": "2026-12-25 10:15:00",
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": None,
        },
    }
    calls = []

    def query(asset, code, period):
        calls.append((asset, code, period))
        return snapshots[code]

    monkeypatch.setattr(quotes, "get_intraday_macd_query", lambda: query)
    monkeypatch.setattr(quotes, "code_error", lambda code: None)

    result = quotes.macro_select_macd({
        "codes": ["110001", "113001", "123001", "127001"],
        "period": "15",
    })

    assert result["ok"] is True
    assert result["basis"] == "closed_bar"
    assert result["matched_count"] == 1
    items = {item["code"]: item for item in result["items"]}
    assert items["110001"]["eligible"] is True
    assert items["110001"]["bar_time"] == "2026-12-25 10:15:00"
    assert items["110001"]["pending"] == "2026-12-25 10:30:00"
    assert items["113001"]["eligible"] is False
    assert items["123001"]["eligible"] is False
    assert items["123001"]["status"] == "degraded"
    assert items["127001"]["status"] == "unavailable"
    assert calls == [
        ("bond", "110001", "15"),
        ("bond", "113001", "15"),
        ("bond", "123001", "15"),
        ("bond", "127001", "15"),
    ]


def test_macro_selection_macd_rejects_unsupported_period(monkeypatch):
    result = quotes.macro_select_macd({"codes": ["110001"], "period": "daily"})
    assert getattr(result, "status_code", None) == 400 or "仅支持" in str(result.body)

def test_intraday_macd_inputs_uses_only_closed_bar_reader(monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime

    from infrastructure.repositories import intraday_reader

    bars = [{
        "time": "2026-12-25 10:15:00",
        "dif": 1.2,
        "dea": 0.4,
    }]
    enriched = []
    monkeypatch.setattr(intraday_reader, "snapshot", lambda _market: nullcontext(object()))
    monkeypatch.setattr(
        intraday_reader,
        "_closed_bars",
        lambda _db, asset, code, period, _clock: (bars, None, "2026-12-25 10:30:00"),
    )
    monkeypatch.setattr(
        intraday_reader,
        "_enrich",
        lambda source, period: enriched.append((source, period)),
    )

    reader = type("Reader", (), {"market": object()})()
    result = intraday_reader.intraday_macd_inputs(
        reader, "bond", "110001", "15",
        now=datetime(2026, 12, 25, 10, 31, tzinfo=intraday_reader.SHANGHAI),
    )

    assert result["basis"] == "closed_bar"
    assert result["bar_time"] == "2026-12-25 10:15:00"
    assert result["dif"] == 1.2
    assert result["dea"] == 0.4
    assert result["pending"] == "2026-12-25 10:30:00"
    assert enriched == [(bars, 15)]
