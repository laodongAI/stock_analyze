from __future__ import annotations

import pandas as pd

from infrastructure.market_data.normalization import normalize_ohlc


def test_normalize_ohlc_maps_chinese_columns_converts_types_and_deduplicates():
    frame = pd.DataFrame({
        "时间": ["2026-12-14 09:35", "2026-12-14 09:35", "2026-12-14 09:40"],
        "开盘": ["10", "10.1", "11"], "收盘": ["10.5", "10.6", "11.5"],
        "最高": ["11", "11.1", "12"], "最低": ["9", "9.1", "10"],
        "成交量": ["100", "120", "200"], "成交额": ["1000", "1200", "2200"],
    })

    result = normalize_ohlc(frame, "datetime")

    assert result["datetime"].tolist() == [
        pd.Timestamp("2026-12-14 09:35"), pd.Timestamp("2026-12-14 09:40")
    ]
    assert result.iloc[0]["open"] == 10.1
    assert result.iloc[0]["volume"] == 120
    assert "amount" not in result.columns


def test_legacy_data_normalizer_delegates_to_shared_infrastructure():
    from stock_analysis import data

    frame = pd.DataFrame({
        "日期": ["2026-12-14"], "开盘": ["10"], "收盘": ["11"],
        "最高": ["12"], "最低": ["9"], "成交量": ["100"],
    })
    assert data.normalize_ohlc(frame, "date").equals(
        normalize_ohlc(frame, "date")
    )
