from application.services.selection_snapshot_history import SelectionSnapshotHistoryService


class _Repository:
    def save_selection_snapshot(self, *args):
        return True

    def list_selection_snapshots(self, *args):
        return [{"snapshot_date": "2026-12-15", "profile": "adaptive"}]


def test_selection_snapshot_history_service_preserves_point_in_time_api():
    service = SelectionSnapshotHistoryService(_Repository())
    assert service.save(
        snapshot_date="2026-12-15", profile="adaptive",
        capture_phase="post_close", captured_at="2026-12-15T15:01:00",
        source_as_of="2026-12-15T15:00:00", macro={}, weights={}, rows=[{"code": "123001"}],
    ) is True
    rows = service.list(start_date="2026-12-15", profile="adaptive", limit=10)
    assert rows[0]["snapshot_date"] == "2026-12-15"
