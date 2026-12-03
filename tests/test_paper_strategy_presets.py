from stock_analysis import paper_strategy_presets, strategy_fusion


def test_builtin_research_presets_are_valid_and_have_risk_controls():
    assert len(paper_strategy_presets.PRESETS) >= 5
    ids = set()
    for preset in paper_strategy_presets.PRESETS:
        assert preset["strategy_id"] not in ids
        ids.add(preset["strategy_id"])
        strategy_fusion.validate_fusion_config(preset["config"])
        execution = preset["execution"]
        assert 0 < execution["stop_loss_pct"] <= 0.5
        assert execution["paper_quantity"] >= 50
        assert execution["intraday_only"] is True
