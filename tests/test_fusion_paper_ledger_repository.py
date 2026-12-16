from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from stock_analysis import store


def test_fusion_paper_ledger_repository_initializes_v1_schema():
    FusionPaperLedgerRepository.ensure_schema()

    tables = {
        row[0]
        for row in store.connect().execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }

    assert "fusion_paper_order" in tables
    assert "fusion_paper_fill" in tables
    assert "fusion_paper_position" in tables
