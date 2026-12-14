from __future__ import annotations

import pandas as pd
import pytest

from domains.bonds.minute_validation import validate_minute_source_frame
from domains.bonds.market_features import calculate_price_velocity
from domains.bonds.sector_matching import (
    longest_common_substring_length,
    match_sector,
)


def test_sector_matching_uses_alias_exact_and_contiguous_similarity_rules():
    boards = ["银行", "证券", "保险", "软件开发", "专用设备", "电力设备"]
    assert match_sector("货币金融服务", boards) == "银行"
    assert match_sector("制造业-专用设备制造业", boards) == "专用设备"
    assert longest_common_substring_length("电力设备制造", "电力设备") == 4
    assert match_sector("制造业-电力设备制造", boards) == "电力设备"
    assert match_sector("未知", boards) is None
    assert match_sector("其他行业", ["银行", "证券"]) is None


def _normalizer(frame, column):
    result = frame.copy()
    result[column] = pd.to_datetime(result[column])
    return result


def _bars():
    return pd.DataFrame({
        "datetime": [
            "2026-12-14 09:31:00",
            "2026-12-14 09:31:00",
            "2026-12-14 09:32:00",
            "2026-12-15 09:31:00",
        ],
        "open": [100, 100, 101, 102],
        "high": [101, 101, 102, 103],
        "low": [99, 99, 100, 101],
        "close": [100.5, 100.5, 101.5, 102.5],
        "volume": [10, 10, 20, 30],
    })


def test_minute_source_validation_filters_window_deduplicates_and_sorts():
    result = validate_minute_source_frame(
        _bars(), "fixture", "20261214", "20261214", _normalizer,
    )
    assert result["datetime"].dt.strftime("%H:%M:%S").tolist() == [
        "09:31:00", "09:32:00",
    ]
    assert result["volume"].tolist() == [10, 20]


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (None, "空分钟线"),
        (pd.DataFrame(), "空分钟线"),
        (pd.DataFrame({"datetime": ["2026-12-14 09:31"]}), "字段不完整"),
    ],
)
def test_minute_source_validation_rejects_empty_or_incomplete_frames(frame, message):
    with pytest.raises(ValueError, match=message):
        validate_minute_source_frame(
            frame, "fixture", "0", "20500000", _normalizer,
        )


def test_minute_source_validation_rejects_invalid_ohlc_and_negative_volume():
    invalid = _bars().iloc[[0]].copy()
    invalid.loc[:, "high"] = 98
    with pytest.raises(ValueError, match="OHLC/成交量异常"):
        validate_minute_source_frame(
            invalid, "fixture", "0", "20500000", _normalizer,
        )

    negative = _bars().iloc[[0]].copy()
    negative.loc[:, "volume"] = -1
    with pytest.raises(ValueError, match="OHLC/成交量异常"):
        validate_minute_source_frame(
            negative, "fixture", "0", "20500000", _normalizer,
        )


def test_minute_source_validation_rejects_data_outside_requested_window():
    with pytest.raises(ValueError, match="请求日期窗口内无分钟线"):
        validate_minute_source_frame(
            _bars().iloc[[3]], "fixture", "20261214", "20261214",
            _normalizer,
        )



def test_price_velocity_uses_last_snapshot_at_or_before_target_time():
    history = [
        (100.0, {"123001": 100.0}),
        (130.0, {"123001": 101.0}),
        (160.0, {"123001": 102.0}),
        (220.0, {"123001": 103.5}),
    ]
    assert calculate_price_velocity(history, "123001", minutes=1) == 1.471
    assert calculate_price_velocity(history[:1], "123001") is None
    assert calculate_price_velocity(history, "missing") is None
    assert calculate_price_velocity(
        [(100.0, {"123001": 0.0}), (220.0, {"123001": 103.5})],
        "123001",
    ) is None
