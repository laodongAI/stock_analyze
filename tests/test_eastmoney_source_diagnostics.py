"""东财 clist 列表节点诊断的隔离测试，不访问真实网络。"""
from stock_analysis import bonds


class FakeResponse:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": {"total": 1, "diff": [{
            "f12": "123001", "f14": "测试转债", "f2": 100,
            "f3": 1.2, "f5": 1000, "f6": 100000,
            "f232": "300001", "f234": "测试正股",
            "f229": 20, "f235": 18, "f236": 111, "f237": -2,
        }]}}


def test_diagnose_eastmoney_list_sources_checks_all_hosts_and_sanitizes_params(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {}), timeout))
        return FakeResponse()

    monkeypatch.setattr("stock_analysis.http.http_get", fake_get)
    result = bonds.diagnose_eastmoney_list_sources(timeout=1)

    assert len(calls) == 8
    assert result["summary"]["pushlogin.eastmoney.com"]["available_cases"] == 2
    assert all(row["ok"] for row in result["results"])
    assert all("cb" not in params and "wbp2u" not in params and "_" not in params
               for _, params, _ in calls)
    assert all(params["pn"] == "1" for _, params, _ in calls)
    assert any(params["fs"] == "m:1+b:MK0354" for _, params, _ in calls)
    assert any(params["fs"] == "b:MK0354" for _, params, _ in calls)
