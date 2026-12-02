import sqlite3

import pytest

from stock_analysis import paper_watchlist


def test_replace_watchlist_requires_exactly_ten_unique_codes():
    with pytest.raises(ValueError, match="恰好选择10只"):
        paper_watchlist.replace_watchlist(["123001"] * 9)


def test_replace_watchlist_persists_ten_codes(monkeypatch, tmp_path):
    db_path = tmp_path / "paper-watchlist.db"

    def connect():
        return sqlite3.connect(str(db_path))

    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    codes = [f"123{i:03d}" for i in range(10)]
    result = paper_watchlist.replace_watchlist(codes)
    assert result["configured"] is True
    assert result["codes"] == codes
    assert len(result["items"]) == 10


def test_replace_watchlist_rejects_duplicates():
    codes = [f"123{i:03d}" for i in range(9)] + ["123000"]
    with pytest.raises(ValueError, match="重复"):
        paper_watchlist.replace_watchlist(codes)
