from datetime import date, datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import replay_migrated_kdj as replay


def manifest(db):
    db.executescript("""
        CREATE TABLE v1_migration_manifest(source_family,source_id,source_version,target_json);
        CREATE TABLE strategy_suite_versions(suite_id,version,bindings_json,dependency_json,content_hash);
        CREATE TABLE strategy_versions(asset_id,version,expression_json,metadata_json,dependency_json,content_hash);
    """)
    rule = {"source": {"strategy_id": "rs_node_kdj", "version": 1}, "entry_style": "kdj_node",
            "parameters": {"gate_mode": "red", "require_stock_entry": False}}
    entry = {"expression": {}, "metadata": {"native_contract": rule}, "dependencies": []}
    assets = {"buy": {"asset_id": "b", "version": 1, "content_hash": replay.content_hash(entry)}}
    suite = {"bindings": assets, "dependencies": []}
    target = {"suite_id": "s", "suite_version": 1, "assets": assets, "suite_hash": replay.content_hash(suite)}
    db.execute("INSERT INTO v1_migration_manifest VALUES('strategy_set_store','rs_node_kdj',1,?)",
               (json.dumps(target),))
    db.execute("INSERT INTO strategy_suite_versions VALUES('s',1,?,'[]',?)",
               (json.dumps(assets), target["suite_hash"]))
    db.execute("INSERT INTO strategy_versions VALUES('b',1,'{}',?,'[]',?)",
               (json.dumps(entry["metadata"]), assets["buy"]["content_hash"]))


@pytest.mark.parametrize("tamper", [
    "UPDATE strategy_versions SET expression_json='null'",
    "UPDATE strategy_suite_versions SET dependency_json='null'",
    "UPDATE v1_migration_manifest SET target_json=json_set(target_json,'$.assets.buy.version',2)",
    "DELETE FROM v1_migration_manifest",
])
def test_replay_refuses_tampered_or_missing_migration(tamper):
    db = sqlite3.connect(":memory:")
    manifest(db)
    assert set(replay.contracts(db)) == {"1"}
    db.execute(tamper)
    with pytest.raises(ValueError):
        replay.contracts(db)
    db.close()


def test_scoring_sees_only_closed_history_and_checks_next_bar_after_decision(monkeypatch):
    days = [date(2026, 12, day) for day in (11, 14, 15, 16)]
    bars = [SimpleNamespace(timestamp=datetime.fromisoformat(t).replace(tzinfo=replay.EXCHANGE_TZ))
            for day in days for t in replay.slots(day, 5)]
    observed = []

    class Adapter:
        def load(self, **params):
            return SimpleNamespace(bars=bars)

        def execution_bars(self, *, start, as_of, **params):
            assert observed[-1] < start == as_of
            return [SimpleNamespace(timestamp=start, volume_trusted=True,
                                    status_trusted=False, limits_trusted=False)]

    def features(bond, index):
        assert bond[-1].timestamp == index[-1].timestamp
        observed.append(bond[-1].timestamp)
        return {"__meta__": {"source_revision": str(len(bond))}}

    monkeypatch.setattr(replay, "features", features)
    monkeypatch.setattr(replay, "evaluate_entry_state", lambda rule, f, state:
                        {"action": "BUY", "reason_code": "candidate"})
    args = (Adapter(), {"1": ({}, "hash")}, days, ["111012"], "399006")
    report = replay._score(*args)
    assert observed == [b.timestamp for b in bars[-48:]]
    assert report["execution_enabled"] is False
    assert report["execution_evidence"] == dict(candidate_bars=47, volume_trusted=47,
                                                status_trusted=0, limits_trusted=0, no_next_bar=1)
    assert replay._score(*args) == report
    bars.pop(2)
    with pytest.raises(ValueError, match="incomplete"):
        replay._score(*args)


def test_archive_replay_never_requires_collector(tmp_path, monkeypatch, capsys):
    import sys
    from scripts import check_rs_replay as rs

    for name in ("strategy_v2.db", "history_v2.db", "market_v2.db"):
        sqlite3.connect(tmp_path / name).close()
    monkeypatch.setattr(sys, "argv", ["check", str(tmp_path), "--archive-only"])
    monkeypatch.setattr(rs, "compare_history", lambda *args: {"record": {"payload_equal": True}})
    monkeypatch.setattr(rs, "replay", lambda *args: {"execution_enabled": False})
    rs.main()
    report = json.loads(capsys.readouterr().out)
    assert report["history"]["record"]["archive_equal"] is None
    assert not (tmp_path / "store.db").exists()
    monkeypatch.setattr(rs, "compare_history", lambda *args: {"record": {"payload_equal": False}})
    with pytest.raises(ValueError, match="archive"):
        rs.main()
