# -*- coding: utf-8 -*-
"""新浪备用源（sina_source）与东财→新浪回退链回归。

背景：2026-11-24 东财对本机 IP 限流后持续拒绝连接（静默 16 小时未解封），实时行情与
K 线同时失明。新浪作为另一家数据源接管。两个源的成交量口径不同，换算规则一旦写错，
所有「放量」类信号都会静默失真——本文件用当日实测核出的真实数字把规则锁死。
"""
import json
import threading

import pandas as pd
import pytest
import requests

from stock_analysis import bonds, sina_source as s, source_guard as guard, store

EAST, SINA = guard.EAST_HIS, guard.SINA
RESET = requests.exceptions.ConnectionError(
    "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")


class Resp:
    def __init__(self, text: str, encode: str = "utf-8"):
        self.content = text.encode(encode)

    def raise_for_status(self):
        pass


@pytest.fixture
def http(monkeypatch):
    """替换共享 HTTP 客户端：按 URL 关键字路由到假响应，并记录请求。"""
    calls, routes = [], {}

    def fake_get(url, params=None, headers=None, timeout=15.0):
        calls.append((url, dict(params or {})))
        for key, value in routes.items():
            if key in url:
                if callable(value):                      # 也支持按请求参数生成响应
                    value = value(url, params or {})
                if isinstance(value, Exception):
                    raise value
                return Resp(*value) if isinstance(value, tuple) else Resp(value)
        raise AssertionError(f"未预置的请求：{url}")

    monkeypatch.setattr("stock_analysis.http.http_get", fake_get)
    yield routes, calls


def jsonp(obj):
    return "var _x=(" + (obj if isinstance(obj, str) else json.dumps(obj)) + ");"


# ---------------- 单位换算：用 2026-11-25 实测数字锁死 ----------------

def test_volume_divisor_rules():
    # 新浪 K 线接口：转债深市张、沪市手；列表接口：转债沪深均为张；正股/指数为股
    assert s.volume_divisor("bond", "sz127080") == 10.0
    assert s.volume_divisor("bond", "sh118062") == 1.0
    assert s.volume_divisor("stock", "sz002988") == 100.0
    assert s.volume_divisor("index", "sh000001") == 100.0


def test_bond_kline_volume_matches_local_eastmoney():
    # 沪市 118062 与深市 127080 的同一批 bar：新浪原始量 vs 本地东财沉淀（手）
    sh = pd.DataFrame({"volume": [4720.0, 3683.0, 2366.0]})
    assert s.to_em_volume(sh, "bond", "sh118062")["volume"].tolist() == [4720.0, 3683.0, 2366.0]
    sz = pd.DataFrame({"volume": [30110.0, 22790.0, 21730.0]})
    assert s.to_em_volume(sz, "bond", "sz127080")["volume"].tolist() == [3011.0, 2279.0, 2173.0]


def test_whole_day_totals_agree_across_sources():
    # 2026-11-24 全天成交量（手）：换算后的新浪 K 线合计，与本地东财、新浪批量报价三方一致
    kline_sh = pd.DataFrame({"volume": [374243.0]})
    kline_sz = pd.DataFrame({"volume": [1330950.0]})
    assert s.to_em_volume(kline_sh, "bond", "sh118062")["volume"].iloc[0] == 374243.0
    assert s.to_em_volume(kline_sz, "bond", "sz127080")["volume"].iloc[0] == 133095.0


def test_index_volume_matches_local_eastmoney_exactly():
    # 上证指数 2026-11-24 14:45 / 14:50 两根 5 分钟线，本地东财沉淀与新浪换算后逐一相等
    raw = pd.DataFrame({"volume": [488863700.0, 464176200.0]})
    assert s.to_em_volume(raw, "index", "sh000001")["volume"].tolist() == [4888637.0, 4641762.0]


def test_symbols():
    assert s.bond_symbol("127080") == "sz127080" and s.bond_symbol("118062") == "sh118062"
    assert s.stock_symbol("600000") == "sh600000" and s.stock_symbol("002988") == "sz002988"
    assert s.stock_symbol("688003") == "sh688003" and s.stock_symbol("830799") == "bj830799"


# ---------------- K 线 ----------------

def test_kline_parses_jsonp_and_sorts(http):
    bars = [{"day": "2026-11-24 14:55:00", "open": "146.9", "high": "147.0", "low": "146.5",
             "close": "146.8", "volume": "3683", "amount": "541000.0"},
            {"day": "2026-11-24 15:00:00", "open": "146.9", "high": "147.1", "low": "146.6",
             "close": "146.8", "volume": "2366", "amount": "347583.4"}]
    http[0]["CN_MarketDataService.getKLineData"] = jsonp(bars)
    df = s.kline("sh118062", 5, 50)
    assert "datetime" in df.columns
    assert df["datetime"].is_monotonic_increasing and len(df) == 2
    assert df["volume"].dtype.kind in "if" and df["volume"].iloc[-1] == 2366.0
    url, params = http[1][0]
    assert params == {"symbol": "sh118062", "scale": "5", "ma": "no", "datalen": "50"}


def test_kline_datalen_is_capped_at_sina_limit(http):
    http[0]["CN_MarketDataService.getKLineData"] = jsonp([{
        "day": "2026-11-24 15:00:00", "open": "1", "high": "1", "low": "1", "close": "1",
        "volume": "1", "amount": "1"}])
    s.kline("sz127080", 5, 5000)
    assert http[1][0][1]["datalen"] == str(s.MAX_DATALEN) == "1970"


def test_kline_null_raises_value_error(http):
    http[0]["CN_MarketDataService.getKLineData"] = jsonp("null")
    with pytest.raises(ValueError):
        s.kline("sz127080", 5, 10)


def test_minute_window_slices_by_date_and_converts_volume(http, monkeypatch):
    day = pd.Timestamp("2026-11-24")
    bars = [{"day": (day + pd.Timedelta(days=n)).strftime("%Y-%m-%d 15:00:00"), "open": "200",
             "high": "201", "low": "199", "close": "200", "volume": "1000", "amount": "200000"}
            for n in (-3, -1, 0)]
    http[0]["CN_MarketDataService.getKLineData"] = jsonp(bars)
    monkeypatch.setattr(s, "bars_needed", lambda p, beg: 60)
    df = s.minute_window("bond", "sz127080", 5, "20261123")
    assert len(df) == 2 and df["datetime"].min() == pd.Timestamp("2026-11-23 15:00:00")
    assert df["volume"].tolist() == [100.0, 100.0]          # 深市张 → 手


def test_minute_window_full_history_uses_max_datalen(http):
    http[0]["CN_MarketDataService.getKLineData"] = jsonp([{
        "day": "2026-11-24 15:00:00", "open": "1", "high": "1", "low": "1", "close": "1",
        "volume": "10", "amount": "10"}])
    s.minute_window("bond", "sh118062", 5, "0")
    assert http[1][0][1]["datalen"] == "1970"


def test_daily_converts_volume_and_renames_date(http):
    http[0]["CN_MarketDataService.getKLineData"] = jsonp([{
        "day": "2026-11-24", "open": "27", "high": "28", "low": "26", "close": "27.15",
        "volume": "5487855", "amount": "148884466.5"}])
    df = s.daily("sz002988", "stock")
    assert "date" in df.columns and df["date"].iloc[0] == pd.Timestamp("2026-11-24")
    assert df["volume"].iloc[0] == pytest.approx(54878.55)   # 股 → 手
    assert http[1][0][1]["scale"] == "240"


# ---------------- 实时报价 ----------------

def hq_line(sym, name, open_, prev, price, high, low, volume, amount):
    """构造一条新浪 hq 报价行（32 个字段，与真实格式一致）。"""
    f = ["0"] * 32
    f[0:10] = [name, str(open_), str(prev), str(price), str(high), str(low), "0", "0",
               str(volume), str(amount)]
    f[30], f[31] = "2026-11-25", "09:05:00"
    return f'var hq_str_{sym}="{",".join(f)}";'


def test_quotes_pre_open_falls_back_to_previous_close(http):
    # 9 点后开盘前：新浪把现价置 0、昨收照常给。不能当作"无报价"丢掉，否则整张比价表为空
    http[0]["hq.sinajs.cn"] = (hq_line("sz127080", "声迅转债", 0, 207.094, 0, 0, 0, 0, 0), "gbk")
    q = s.quotes(["sz127080"])["sz127080"]
    assert q["price"] == 207.094 and q["prev_close"] == 207.094
    assert q["chg_pct"] == 0.0 and q["pre_open"] is True


def test_bond_quotes_detects_volume_unit_per_exchange(http):
    # 沪市样例的 额/(量×价)=10 → 原量已是手；深市样例 =1 → 原量是张。各自换算成系统口径的手
    body = ""
    for i, (sym, price) in enumerate([("sh118062", 146.843), ("sh113704", 159.819), ("sh113001", 120.0),
                                      ("sh113002", 121.0), ("sh113003", 122.0)]):
        vol = 1000 + i
        body += hq_line(sym, f"沪{i}", price, price, price, price, price, vol, vol * price * 10)
    for i, (sym, price) in enumerate([("sz127080", 207.094), ("sz123291", 133.2), ("sz123001", 110.0),
                                      ("sz123002", 111.0), ("sz123003", 112.0)]):
        vol = 10000 + i
        body += hq_line(sym, f"深{i}", price, price, price, price, price, vol, vol * price)
    http[0]["hq.sinajs.cn"] = (body, "gbk")
    codes = ["118062", "113704", "113001", "113002", "113003",
             "127080", "123291", "123001", "123002", "123003"]
    vol = s.bond_quotes(codes).set_index("code")["volume"]
    assert [vol[c] for c in ("118062", "113704", "113001")] == [1000.0, 1001.0, 1002.0]  # 沪市：手，不变
    assert [vol[c] for c in ("127080", "123291", "123001")] == [1000.0, 1000.1, 1000.2]  # 深市：张 → 手
    assert http[1][0][0].endswith("list=" + ",".join(s.bond_symbol(c) for c in codes))


def test_bond_quotes_pre_open_shows_previous_close(http):
    body = (hq_line("sh118062", "天准转债", 0, 146.843, 0, 0, 0, 0, 0)
            + hq_line("sz127080", "声迅转债", 0, 207.094, 0, 0, 0, 0, 0))
    http[0]["hq.sinajs.cn"] = (body, "gbk")
    df = s.bond_quotes(["127080", "118062"]).set_index("code")
    assert df["price"].to_dict() == {"118062": 146.843, "127080": 207.094}   # 开盘前显示昨收
    assert (df["volume"] == 0).all() and (df["chg_pct"] == 0).all()


def test_bond_quotes_without_codes_makes_no_request(http):
    assert s.bond_quotes([]).empty and http[1] == []


def test_stock_quotes_parses_batch(http):
    body = ('var hq_str_sz002988="豪美新材,26.020,25.480,27.150,27.970,26.020,27.140,27.150,'
            '5487855,148884466.500,1700,27.140,1100,27.120,8300,27.110,900,27.010,4300,27.000,'
            '0,0,0,0,0,0,0,0,0,0,0,2026-11-24,15:00:00,00";'
            'var hq_str_sh600000="";'
            + hq_line("sz300001", "停牌股", 0, 10.0, 0, 0, 0, 0, 0))
    http[0]["hq.sinajs.cn"] = (body, "gbk")
    got = s.stock_quotes(["002988", "600000", "300001"])
    assert list(got) == ["002988", "300001"]               # 空串的不出现；停牌股以昨收显示
    assert got["002988"]["price"] == 27.15 and got["002988"]["name"] == "豪美新材"
    assert got["002988"]["chg_pct"] == pytest.approx(6.556, abs=0.01)
    assert got["300001"] == {"name": "停牌股", "price": 10.0, "prev_close": 10.0, "chg_pct": 0.0}
    assert http[1][0][0].endswith("list=sz002988,sh600000,sz300001")


def test_index_quotes_parses_compact_format(http):
    body = ('var hq_str_s_sh000001="上证指数,3548.3694,9.4214,0.27,4935262,77186101";'
            'var hq_str_s_sz399006="创业板指,2278.99,-1.210,-0.05,33215297,20038894";')
    http[0]["hq.sinajs.cn"] = (body, "gbk")
    got = s.index_quotes(["sh000001", "sz399006"])
    assert got["sh000001"] == {"name": "上证指数", "price": 3548.3694, "chg_pct": 0.27}
    assert got["sz399006"]["chg_pct"] == -0.05


def test_sina_failures_trip_only_the_sina_breaker(http):
    http[0]["CN_MarketDataService.getKLineData"] = RESET
    for _ in range(guard.TRIP_THRESHOLD):
        with pytest.raises(requests.exceptions.ConnectionError):
            s.kline("sz127080", 5, 10)
    assert guard.status()[SINA]["state"] == "open"
    assert guard.status().get(EAST, {}).get("state", "closed") == "closed"   # 东财不受连累
    with pytest.raises(guard.SourceCooldownError):
        s.kline("sz127080", 5, 10)
    assert len(http[1]) == guard.TRIP_THRESHOLD            # 熔断后一个请求都不发


def test_sina_requests_pass_priority(http):
    """新浪自己也被真实限流过时：恢复后低速放量，批量任务让位、实时行情优先。"""
    http[0]["CN_MarketDataService.getKLineData"] = jsonp([{
        "day": "2026-11-24 15:00:00", "open": "1", "high": "1", "low": "1", "close": "1",
        "volume": "10", "amount": "10"}])
    for _ in range(guard.TRIP_THRESHOLD):                   # 熔断
        guard.after_request(SINA, exc=RESET)
    guard._sources[SINA].open_until = 0                      # 冷却已过
    guard.before_request(SINA)                               # 探针成功 → 恢复，进入渐进放量
    guard.after_request(SINA)
    assert guard.constrained(SINA)
    guard._sources[SINA].tokens = 1.0                        # 回补一秒额度
    guard.before_request(SINA, guard.CRITICAL)               # 实时行情用掉唯一额度
    with pytest.raises(guard.SourceBusyError):
        s.kline("sz127080", 5, 10, priority=guard.BULK)     # 批量任务让位，不发请求
    assert http[1] == []


# ---------------- 东财 → 新浪 回退链 ----------------

def _frame():
    return pd.DataFrame({"datetime": pd.to_datetime(["2026-11-24 15:00:00"]), "open": [146.9],
                         "high": [147.1], "low": [146.6], "close": [146.8], "volume": [236.6]})


def test_bond_minute_uses_sina_when_eastmoney_unavailable(monkeypatch):
    ak_calls, sina_calls = [], []
    monkeypatch.setattr(bonds, "em_kline",
                        lambda *a, **k: (_ for _ in ()).throw(guard.SourceCooldownError(EAST, 30)))
    monkeypatch.setattr(bonds, "_ak_bond_api", lambda *a: (lambda **k: ak_calls.append(k)))
    monkeypatch.setattr(s, "minute_window",
                        lambda asset, sym, p, beg, end: sina_calls.append((asset, sym, p, beg, end)) or _frame())
    monkeypatch.setattr(bonds, "accumulate_minute",
                        lambda asset, code, period, window, volume_metadata=None:
                        (window("20261124", "20261124"), volume_metadata)[0])
    bonds.fetch_bond_minute("127080", "5")
    assert ak_calls == []                                  # 不再打东财的 akshare 接口（同一批服务器）
    assert sina_calls == [("bond", "sz127080", 5, "20261124", "20261124")]


def test_bond_minute_records_sina_as_volume_source(monkeypatch):
    captured = {}

    def fake_accumulate(asset, code, period, window, volume_metadata=None):
        df = window("20261124", "20261124")
        captured.update(volume_metadata or {})
        return df

    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(bonds, "retry_call",
                        lambda fn, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(s, "minute_window", lambda *a, **k: _frame())
    monkeypatch.setattr(bonds, "accumulate_minute", fake_accumulate)
    bonds.fetch_bond_minute("127080", "5")
    assert captured == {"source": "sina_kline", "unit": "手", "mode": "per_bar", "period": "5"}
    assert store.validate_minute_volume_metadata(captured, "5")["trusted"] is True


def test_bond_minute_still_tries_akshare_eastmoney_first_on_other_errors(monkeypatch):
    order = []
    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: (_ for _ in ()).throw(ValueError("no data")))
    monkeypatch.setattr(bonds, "_ak_bond_api", lambda *a: (lambda **k: order.append("ak_em") or _frame()))
    monkeypatch.setattr(bonds, "retry_call", lambda fn, **k: fn())
    monkeypatch.setattr(s, "minute_window", lambda *a, **k: order.append("sina") or _frame())
    monkeypatch.setattr(bonds, "accumulate_minute",
                        lambda asset, code, period, window, **k: window("20261124", "20261124"))
    bonds.fetch_bond_minute("127080", "5")
    assert order == ["ak_em"]                              # 原有回退顺序不变



def test_bond_minute_empty_primary_and_akshare_results_fall_back_to_sina(monkeypatch):
    captured = {}

    def fake_accumulate(asset, code, period, window, volume_metadata=None):
        result = window("20261124", "20261124")
        captured.update(volume_metadata or {})
        return result

    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(bonds, "_ak_bond_api",
                        lambda *a: (lambda **k: pd.DataFrame()))
    monkeypatch.setattr(bonds, "retry_call", lambda fn, **k: fn())
    monkeypatch.setattr(s, "minute_window", lambda *a, **k: _frame())
    monkeypatch.setattr(bonds, "accumulate_minute", fake_accumulate)

    result = bonds.fetch_bond_minute("127080", "5")
    assert len(result) == 1
    assert captured == {"source": "sina_kline", "unit": "手",
                        "mode": "per_bar", "period": "5"}


def test_stock_and_index_minute_fall_back_to_sina(monkeypatch):
    from stock_analysis import data

    calls = []
    monkeypatch.setattr(s, "minute_window",
                        lambda asset, sym, p, beg, end: calls.append((asset, sym, p)) or _frame())
    service = data._get_stock_market_data_service()
    monkeypatch.setattr(service.providers["eastmoney"], "minute_window",
                        lambda *a, **kw: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(service, "accumulate_minute",
                        lambda asset, code, period, window, **k: window("20261124", "20261124"))
    monkeypatch.setattr(bonds, "accumulate_minute",
                        lambda asset, code, period, window, **k: window("20261124", "20261124"))
    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(bonds, "em_trends", lambda *a, **k: (_ for _ in ()).throw(RESET))
    data.fetch_minute("002988", "5")
    data.fetch_minute("688003", "1")
    bonds.fetch_index_minute("000001", "5")
    bonds.fetch_index_minute("399006", "1")
    assert calls == [("stock", "sz002988", 5), ("stock", "sh688003", 1),
                     ("index", "sh000001", 5), ("index", "sz399006", 1)]


def test_stock_daily_falls_back_to_sina_with_adjusted_prices(monkeypatch):
    from stock_analysis import data

    raw = pd.DataFrame({"date": ["2026-11-24"], "开盘": [26.02], "收盘": [27.15], "最高": [27.97],
                        "最低": [26.02], "成交量": [5487855]})
    from infrastructure.market_data.providers.akshare_daily import AkShareDailyProvider
    ak_calls = []

    class Ak:
        stock_zh_a_hist_sina = staticmethod(lambda **k: ak_calls.append(k) or raw)

    service = data._get_daily_market_data_service()
    provider = AkShareDailyProvider(Ak)
    monkeypatch.setattr(service, "retry_call", lambda f, **kw: f())
    monkeypatch.setattr(service, "eastmoney_stock_daily", lambda code: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(service, "sina_stock_daily",
                        lambda code: provider.fetch_sina_stock_daily(code, s.stock_symbol))
    monkeypatch.setattr(service, "tencent_stock_daily", lambda code: pytest.fail("unexpected fallback"))
    df = data._stock_daily("002988")
    assert ak_calls == [{"symbol": "sz002988", "adjust": "qfq"}]
    assert df["volume"].iloc[0] == pytest.approx(54878.55)   # 股 → 手


def test_comparison_rebuilt_from_sina_when_eastmoney_down(monkeypatch):
    codes = ("123291", "127080")
    with store.connect() as c:                              # 临时库里放两只券的转股价与正股映射
        previous = c.execute("SELECT payload, updated_at FROM snapshot WHERE name='bond_comparison'").fetchone()
        for code, name, stock, stock_name, cp in (("123291", "佐力转债", "300181", "佐力药业", 13.13),
                                                  ("127080", "声迅转债", "003004", "声迅股份", 28.94)):
            c.execute("INSERT OR REPLACE INTO universe VALUES (?,?,?,?,?,?,?)",
                      (code, name, stock, stock_name, None, cp, "2026-11-25T09:00:00"))
        c.commit()
    spot = pd.DataFrame({"code": ["123291", "127080"], "name": ["佐力转债", "声迅转债"],
                         "price": [133.2, 207.094], "chg_pct": [0.978, 3.498],
                         "open": [132.503, 205.0], "high": [133.902, 211.99], "low": [131.303, 205.0],
                         "volume": [150705.0, 133095.0], "amount": [2.0e8, 2.78e8]})
    quotes = {"300181": {"name": "佐力药业", "price": 12.95, "prev_close": 13.09, "chg_pct": -1.07},
              "003004": {"name": "声迅股份", "price": 38.42, "prev_close": 38.34, "chg_pct": 0.209}}
    priorities, asked = [], []
    monkeypatch.setattr(s, "bond_quotes", lambda codes, priority=None: (
        priorities.append(priority) or asked.append(list(codes)) or spot))
    monkeypatch.setattr(s, "stock_quotes",
                        lambda codes, priority=None: priorities.append(priority) or quotes)
    monkeypatch.setattr(bonds, "MIN_COMPARISON_ROWS", 1)                # 用例只放了两只券
    monkeypatch.setattr(bonds, "em_get_json", lambda *a, **k: (_ for _ in ()).throw(
        guard.SourceCooldownError(guard.EAST_LIST, 60)))
    monkeypatch.setattr(bonds, "_ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(bonds, "is_trading_time", lambda now=None: True)
    monkeypatch.setattr(bonds, "_last_good_comp", None)
    monkeypatch.setattr(bonds, "_last_good_comp_at", 0.0)
    monkeypatch.setattr(bonds, "_comp_net_ok_at", 0.0)
    try:
        df = bonds.fetch_comparison(force=True)
    finally:                                                # 共享临时库：还原本用例动过的行
        with store.connect() as c:
            c.executemany("DELETE FROM universe WHERE code=?", [(k,) for k in codes])
            c.execute("DELETE FROM snapshot WHERE name='bond_comparison'")
            if previous:
                c.execute("INSERT INTO snapshot VALUES ('bond_comparison',?,?)", previous)
            c.commit()
    assert priorities == [guard.CRITICAL, guard.CRITICAL]  # 实时行情总入口：最高优先
    assert sorted(asked[0]) == ["123291", "127080"]        # 由系统自己的转债清单驱动
    assert len(df) == 2
    row = df.set_index("code").loc["123291"]
    assert row["stock_price"] == 12.95 and row["stock_chg"] == -1.07
    assert row["convert_value"] == pytest.approx(100 / 13.13 * 12.95)       # ≈ 98.63
    assert row["premium"] == pytest.approx((133.2 / (100 / 13.13 * 12.95) - 1) * 100)  # ≈ 35.05%
    assert row["volume"] == 150705.0                                        # 手
    assert bonds.comparison_last_ok_age() is not None                        # 计为一次真实网络成功
    assert set(df["stock_name"]) == {"佐力药业", "声迅股份"}                  # 正股映射来自转债清单


def test_comparison_prefers_sina_over_stale_copy_then_falls_back(monkeypatch):
    monkeypatch.setattr(bonds, "_last_good_comp", pd.DataFrame({"code": ["x"], "price": [1.0]}))
    monkeypatch.setattr(bonds, "_last_good_comp_at", bonds.time.monotonic())
    monkeypatch.setattr(bonds, "em_get_json", lambda *a, **k: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(s, "bond_quotes", lambda codes, priority=None: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(s, "stock_quotes", lambda codes, priority=None: {})
    monkeypatch.setattr(bonds, "_ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(bonds, "is_trading_time", lambda now=None: True)
    df = bonds.fetch_comparison(force=True)                 # 两家都不可用 → 退到 10 分钟内的成功副本
    assert list(df["code"]) == ["x"]


def test_degenerate_rebuild_is_refused_and_not_saved(monkeypatch):
    """2026-11-25 实测：一次只重建出 2 行的结果被存成快照，整张比价表随之变成 2 行。"""
    spot = pd.DataFrame({"code": ["110072"], "name": ["广汇转债"], "price": [44.267], "chg_pct": [0.0],
                         "open": [0.0], "high": [0.0], "low": [0.0], "volume": [0.0], "amount": [0.0]})
    saved = []
    monkeypatch.setattr(s, "bond_quotes", lambda codes, priority=None: spot)
    monkeypatch.setattr(s, "stock_quotes", lambda codes, priority=None: {})
    monkeypatch.setattr(store, "save_snapshot", lambda name, df: saved.append(len(df)))
    monkeypatch.setattr(bonds, "_last_good_comp", None)
    monkeypatch.setattr(bonds, "_last_good_comp_at", 0.0)
    monkeypatch.setattr(bonds, "_comp_net_ok_at", 0.0)
    with store.connect() as c:
        c.execute("INSERT OR REPLACE INTO universe VALUES (?,?,?,?,?,?,?)",
                  ("110072", "广汇转债", "", "", None, None, "2026-11-25T09:00:00"))
        c.commit()
    try:
        with pytest.raises(ValueError, match="拒绝落库"):
            bonds._fetch_sina_comparison()
    finally:
        with store.connect() as c:
            c.execute("DELETE FROM universe WHERE code='110072'")
            c.commit()
    assert saved == [] and bonds.comparison_last_ok_age() is None


def test_indices_spot_falls_back_to_sina(monkeypatch):
    # The service is a cached singleton; reset it so the patched provider is injected.
    monkeypatch.setattr(bonds, "_index_realtime_quote_service", None)
    monkeypatch.setattr(bonds, "em_get_json", lambda *a, **k: (_ for _ in ()).throw(RESET))
    monkeypatch.setattr(s, "index_quotes", lambda syms, priority=None: {
        "sh000001": {"name": "上证指数", "price": 3548.3694, "chg_pct": 0.27}})
    monkeypatch.setattr(bonds, "_ttl", lambda key, seconds, fn, **kw: fn())
    assert bonds.fetch_indices_spot() == [
        {"code": "000001", "name": "上证指数", "price": 3548.3694, "chg_pct": 0.27}]


# ---------------- 比价快照新鲜度判据 ----------------

def _fixed_clock(monkeypatch, now, trading_day=True, last_trading_day=None):
    import datetime as dt

    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(bonds, "datetime", FakeDT)
    monkeypatch.setattr(store, "is_trading_day", lambda d: trading_day)
    monkeypatch.setattr(store, "last_trading_day",
                        lambda now=None: last_trading_day or now.date())


def _snapshot(monkeypatch, updated_at):
    frame = pd.DataFrame({"code": ["127080"], "price": [1.0]}) if updated_at else pd.DataFrame()
    monkeypatch.setattr(store, "load_snapshot", lambda name: (frame, updated_at))


def test_snapshot_without_record_is_not_current(monkeypatch):
    import datetime as dt
    _fixed_clock(monkeypatch, dt.datetime(2026, 11, 25, 8, 58))
    _snapshot(monkeypatch, None)
    assert bonds._snapshot_is_current() is False


def test_lunch_break_snapshot_from_previous_day_is_stale(monkeypatch):
    # 2026-11-24 12:37 的真实场景：快照还是前一天收盘后的，当天上午的行情根本没采到
    import datetime as dt
    _fixed_clock(monkeypatch, dt.datetime(2026, 11, 24, 12, 37), last_trading_day=dt.date(2026, 11, 23))
    _snapshot(monkeypatch, "2026-11-23T22:52:50")
    assert bonds._snapshot_is_current() is False
    _snapshot(monkeypatch, "2026-11-24T11:30:03")             # 上午收盘后的快照：午休期间这就是最新行情
    assert bonds._snapshot_is_current() is True


def test_pre_open_requires_last_close_snapshot(monkeypatch):
    import datetime as dt
    _fixed_clock(monkeypatch, dt.datetime(2026, 11, 25, 8, 58), last_trading_day=dt.date(2026, 11, 24))
    _snapshot(monkeypatch, "2026-11-24T13:54:07")             # 盘中停机留下的旧快照
    assert bonds._snapshot_is_current() is False
    _snapshot(monkeypatch, "2026-11-24T15:00:02")
    assert bonds._snapshot_is_current() is True


def test_weekend_accepts_friday_close(monkeypatch):
    import datetime as dt
    _fixed_clock(monkeypatch, dt.datetime(2026, 11, 28, 10, 0), trading_day=False,
                 last_trading_day=dt.date(2026, 11, 27))
    _snapshot(monkeypatch, "2026-11-27T15:00:05")
    assert bonds._snapshot_is_current() is True


def test_offhours_stale_snapshot_triggers_real_fetch(monkeypatch):
    local = pd.DataFrame({"code": ["x"], "price": [206.0]})
    monkeypatch.setattr(bonds, "_local_comparison", lambda: local)
    monkeypatch.setattr(bonds, "_snapshot_is_current", lambda: False)
    monkeypatch.setattr(bonds, "is_trading_time", lambda now=None: False)
    monkeypatch.setattr(store, "ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(bonds, "MIN_COMPARISON_ROWS", 1)
    monkeypatch.setattr(bonds, "_last_good_comp", None)
    monkeypatch.setattr(bonds, "_last_good_comp_at", 0.0)
    monkeypatch.setattr(bonds, "_comp_net_ok_at", 0.0)
    rebuilt = pd.DataFrame({"code": ["127080"], "price": [207.094]})
    monkeypatch.setattr(bonds, "em_get_json", lambda *a, **k: (_ for _ in ()).throw(
        guard.SourceCooldownError(guard.EAST_LIST, 60)))
    monkeypatch.setattr(bonds, "_fetch_sina_comparison", lambda: rebuilt)
    assert bonds.fetch_comparison()["price"].iloc[0] == 207.094   # 不再把 13:54 的旧价当现价


def test_offhours_current_snapshot_is_served_without_network(monkeypatch):
    local = pd.DataFrame({"code": ["x"], "price": [207.094]})
    monkeypatch.setattr(bonds, "_local_comparison", lambda: local)
    monkeypatch.setattr(bonds, "_snapshot_is_current", lambda: True)
    monkeypatch.setattr(bonds, "is_trading_time", lambda now=None: False)
    monkeypatch.setattr(store, "ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(bonds, "MIN_COMPARISON_ROWS", 1)

    def no_network(*a, **k):
        pytest.fail("快照已是最新，不应走网络")

    monkeypatch.setattr(bonds, "em_get_json", no_network)
    assert bonds.fetch_comparison() is local



def test_incomplete_eastmoney_comparison_does_not_overwrite_snapshot(monkeypatch):
    saved = []
    monkeypatch.setattr(bonds, "MIN_COMPARISON_ROWS", 50)
    monkeypatch.setattr(bonds, "_ttl", lambda key, seconds, fn, **kwargs: fn())
    monkeypatch.setattr(bonds, "is_trading_time", lambda now=None: True)
    monkeypatch.setattr(bonds, "_last_good_comp", None)
    monkeypatch.setattr(bonds, "_last_good_comp_at", 0.0)
    monkeypatch.setattr(bonds, "_comp_net_ok_at", 0.0)
    monkeypatch.setattr(bonds, "_local_comparison", pd.DataFrame)
    monkeypatch.setattr(bonds, "_freshen_if_stale", lambda frame: frame)
    monkeypatch.setattr(bonds, "_fetch_sina_comparison",
                        lambda: (_ for _ in ()).throw(RuntimeError("sina unavailable")))
    monkeypatch.setattr(store, "save_universe", lambda frame: saved.append("universe"))
    monkeypatch.setattr(store, "save_snapshot", lambda name, frame: saved.append("snapshot"))

    def fake_em_get_json(path, params, **kwargs):
        row = {"f12": "127080", "f14": "测试转债", "f2": "100", "f3": "0",
               "f5": "1", "f6": "100", "f15": "100", "f16": "100", "f17": "100",
               "f229": "10", "f230": "0", "f232": "600000", "f234": "测试正股",
               "f235": "10", "f236": "100", "f237": "0"}
        return {"data": {"diff": [row] if params["pn"] == "1" else []}}

    monkeypatch.setattr(bonds, "em_get_json", fake_em_get_json)
    with pytest.raises(ValueError, match="最低要求 50"):
        bonds.fetch_comparison(force=True)
    assert saved == []
