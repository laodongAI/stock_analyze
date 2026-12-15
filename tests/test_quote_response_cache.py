from application.services.quote_response_cache import QuoteResponseCacheService


class _Cache:
    def __init__(self, value=None, age=0, trading=True):
        self.value = value
        self.current_age = age
        self.trading = trading
        self.puts = []

    def is_trading_time(self):
        return self.trading

    def get(self, key):
        return self.value

    def age(self, key):
        return self.current_age

    def put(self, key, value, ttl):
        self.puts.append((key, value, ttl))
        self.value = value

    def get_or_build(self, key, ttl, builder):
        value = self.get(key)
        if value is not None:
            return value
        value = builder()
        self.put(key, value, ttl)
        return value


def test_swr_returns_stale_payload_and_schedules_only_one_refresh():
    cache = _Cache({"version": 1}, age=20)
    service = QuoteResponseCacheService(cache)
    scheduled = []
    service._schedule_refresh = lambda key, builder, ttl: scheduled.append((key, ttl))
    result = service.get_or_build_stale_while_revalidate(
        "quad", lambda: {"version": 2},
        fresh_ttl_seconds=10, stale_limit_seconds=120,
    )
    assert result == {"version": 1}
    assert scheduled == [("quad", 10)]


def test_swr_rebuilds_synchronously_after_stale_limit():
    cache = _Cache({"version": 1}, age=180)
    service = QuoteResponseCacheService(cache)
    result = service.get_or_build_stale_while_revalidate(
        "quad", lambda: {"version": 2},
        fresh_ttl_seconds=10, stale_limit_seconds=120,
    )
    assert result == {"version": 2}
    assert cache.puts[-1] == ("quad", {"version": 2}, 10)


def test_non_trading_hours_keep_cache_payload_without_background_refresh():
    cache = _Cache({"version": 1}, age=500, trading=False)
    service = QuoteResponseCacheService(cache)
    service._schedule_refresh = lambda *args: (_ for _ in ()).throw(AssertionError("must not refresh"))
    result = service.get_or_build_stale_while_revalidate(
        "quad", lambda: {"version": 2},
        fresh_ttl_seconds=10, stale_limit_seconds=120,
    )
    assert result == {"version": 1}
