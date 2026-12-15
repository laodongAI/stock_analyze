from datetime import datetime, timezone

from application.services.fusion_paper_workers import (
    FusionPaperWorkerService,
    _paper_timestamp_utc,
)


class _Gateway:
    pass


def test_worker_service_keeps_injected_gateway():
    gateway = _Gateway()
    service = FusionPaperWorkerService(gateway)

    assert service._gateway is gateway


def test_paper_timestamp_utc_normalizes_exchange_local_timestamp():
    stamp = _paper_timestamp_utc("2026-12-15 10:30:00")

    assert stamp == datetime(2026, 12, 15, 2, 30, tzinfo=timezone.utc)
