from api.v1.routers import quotes


def test_macro_selection_macd_uses_latest_completed_bar(monkeypatch):
    snapshots = {
        "110001": {
            "bars": [
                {"time": "2026-12-25 10:00:00", "dif": 0.2, "dea": 0.1},
                {"time": "2026-12-25 10:15:00", "dif": 1.2, "dea": 0.4},
            ],
            "as_of": "2026-12-25 10:15:00",
            "pending": "2026-12-25 10:30:00",
            "gap": None,
        },
        "113001": {
            "bars": [{"time": "2026-12-25 10:15:00", "dif": 0.3, "dea": 0.4}],
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": None,
        },
        "123001": {
            "bars": [{"time": "2026-12-25 10:15:00", "dif": 0.8, "dea": 0.2}],
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": "2026-12-25 09:45:00",
        },
        "127001": {
            "bars": [{"time": "2026-12-25 10:15:00", "dif": None, "dea": None}],
            "as_of": "2026-12-25 10:15:00",
            "pending": None,
            "gap": None,
        },
    }
    calls = []

    def query(asset, code, period):
        calls.append((asset, code, period))
        return snapshots[code]

    monkeypatch.setattr(quotes, "get_intraday_query", lambda: query)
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
