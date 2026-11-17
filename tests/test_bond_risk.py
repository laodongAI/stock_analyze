from datetime import date

from stock_analysis.bond_risk import analyze_bond_risk


def _inputs():
    return (
        {"price": 112.0, "premium": 18.0, "stock_price": 12.0, "amount": 80_000_000},
        {"rating": "AAA", "pure_bond_value": 100.0, "redeem_trig_price": 15.0,
         "expire_date": "2029-01-01", "issue_scale": 8.0, "updated_at": "2026-11-17T09:00:00"},
    )


def test_risk_score_is_explainable_and_uses_known_fields():
    snapshot, terms = _inputs()
    result = analyze_bond_risk(snapshot, terms, as_of=date(2026, 11, 17))
    assert result["score"] is not None
    assert result["coverage"] == 1.0
    assert {f["name"] for f in result["factors"]} == {
        "信用资质", "债底保护", "转股估值", "强赎价格接近度", "到期期限", "当日流动性", "发行规模"
    }
    assert "不代表强赎条件已满足" in next(
        f["detail"] for f in result["factors"] if f["name"] == "强赎价格接近度"
    )


def test_missing_data_is_not_treated_as_low_risk():
    result = analyze_bond_risk({"price": 100}, {}, as_of=date(2026, 11, 17))
    assert result["coverage"] < 0.5
    assert result["level"] == "数据不足"
    assert result["score"] is None or result["score"] >= 0
    assert "信用评级" in result["missing_fields"]


def test_risk_score_increases_for_weak_credit_low_floor_and_near_redemption():
    safe_snapshot, safe_terms = _inputs()
    risky_snapshot = {**safe_snapshot, "price": 140, "premium": 65,
                      "stock_price": 15.2, "amount": 2_000_000}
    risky_terms = {**safe_terms, "rating": "A", "pure_bond_value": 90,
                   "redeem_trig_price": 15, "expire_date": "2027-01-01"}
    safe = analyze_bond_risk(safe_snapshot, safe_terms, as_of=date(2026, 11, 17))
    risky = analyze_bond_risk(risky_snapshot, risky_terms, as_of=date(2026, 11, 17))
    assert risky["score"] > safe["score"]
