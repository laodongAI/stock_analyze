from infrastructure.cache.path_scoped import is_path_scoped_cache_fresh


def test_path_scoped_cache_requires_matching_database_identity():
    entry = (100.0, {"bonds": 3})
    assert is_path_scoped_cache_fresh(
        entry, "first.db", "first.db", now=110.0, ttl_seconds=30,
    )
    assert not is_path_scoped_cache_fresh(
        entry, "first.db", "second.db", now=110.0, ttl_seconds=30,
    )


def test_path_scoped_cache_uses_inclusive_expiry_and_rejects_future_timestamp():
    entry = (100.0, {})
    assert not is_path_scoped_cache_fresh(
        entry, "store.db", "store.db", now=130.0, ttl_seconds=30,
    )
    assert not is_path_scoped_cache_fresh(
        (101.0, {}), "store.db", "store.db", now=100.0, ttl_seconds=30,
    )


def test_path_scoped_cache_does_not_treat_empty_payload_as_cache_miss():
    entry = (100.0, {})
    assert is_path_scoped_cache_fresh(
        entry, "store.db", "store.db", now=101.0, ttl_seconds=30,
    )
