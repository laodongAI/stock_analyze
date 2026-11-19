"""东财 ulist 字段诊断：只使用 mock HTTP，不访问真实行情网络。"""
import pytest

from stock_analysis.bonds import diagnose_eastmoney_ulist_fields


class FakeResponse:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": {"total": 2, "diff": [
            {"f12": "123001", "f14": "样本转债", "f2": "123.450", "f31": "123.44", "f32": "123.46"},
            {"f12": "110001", "f14": "另一转债", "f2": "100.120", "f31": "100.11", "f32": "100.13"},
        ]}}


def test_ulist_diagnostics_compares_parameter_matrix_and_preserves_raw_values(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {}), timeout))
        return FakeResponse()

    monkeypatch.setattr("stock_analysis.http.http_get", fake_get)
    result = diagnose_eastmoney_ulist_fields(["0.123001", "1.110001"], timeout=1)

    ulist_calls = [call for call in calls if call[0].endswith("/api/qt/ulist/get")]
    assert len(ulist_calls) == 8
    assert len(result["results"]) == 8
    assert all(row["ok"] and row["records"] == 2 for row in result["results"])
    assert {params["invt"] for _, params, _ in ulist_calls} == {"2", "3"}
    assert {params["fltt"] for _, params, _ in ulist_calls} == {"1", "2"}
    assert {params["ut"] for _, params, _ in ulist_calls} == {
        "bd1d9ddb04089700cf9c27f6f7426281", "fa5fd1943c7b386f172d6893dbfba10b"
    }
    assert all(params["pz"] == "2" and params["pi"] == "0" for _, params, _ in ulist_calls)
    assert all("cb" not in params and "wbp2u" not in params and "_" not in params
               for _, params, _ in ulist_calls)
    first = result["results"][0]
    assert first["raw_samples"][0]["f2"] == "123.450"
    assert first["field_stats"]["f2"]["non_null"] == 2
    assert first["field_stats"]["f31"]["numeric_min"] == 100.11
    assert result["clist_cross_check"]["matched"] == 2
    assert result["clist_cross_check"]["items"][0]["ulist_minus_clist"]["f2"] == 0


@pytest.mark.parametrize("secids", [["11.123001"], ["0.123001;1.110001"], [f"0.{i:06d}" for i in range(100000, 100031)]])
def test_ulist_diagnostics_rejects_invalid_or_oversized_secids(secids):
    with pytest.raises(ValueError):
        diagnose_eastmoney_ulist_fields(secids)
