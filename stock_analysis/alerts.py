"""可转债预警扫描。

类别：
  结构类：放量突破 / 滞跌背离（15分钟信号）
  联动类：补涨预期 / 股债共振（比价表一次调用拿全市场正股涨幅）
  时段类：开盘冲高 / 高开回落 / 午盘冲高 / 尾盘拉升 / 尾盘砸盘（按最新交易日15分钟K线评估）
  开盘类：开盘上穿（首根先抑、10:30前放量上穿开盘价，仅交易时段刚发生时报警）
  坎位类：15分钟坎向上变 / 向下变（5分钟K线，坎前5分钟 vs 坎后5分钟方向翻转）

同一转债同一类型30分钟不重复报；坎位按节点时间去重。
"""
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pandas as pd

from . import docstore
from .bonds import (fetch_bond_kline, fetch_bond_minute, fetch_bond_spot,
                    fetch_comparison, is_trading_time)
from .config import BOND_MINUTE_PARAMS
from .log import get_logger
from .opening import today_cross
from .signals import build_signals

# 模块日志器
log = get_logger("alerts")

TOP_N = 20
SCAN_INTERVAL = 60
DEDUP_MINUTES = 30


def _next_node_wait(now=None) -> float:
    """距下一个 15 分钟节点（xx:00/15/30/45）后 10 秒的等待秒数。

    实证（本地沉淀数据）：15分钟bar的首根5分钟波动最大（节点效应），
    MACD 谷底翻转 39.5% 发生在节点后 0-5 分钟——节点后立即扫描命中率最高。
    """
    from datetime import datetime as _dt
    now = now or _dt.now()
    minute = now.minute
    next_node = (minute // 15 + 1) * 15
    if next_node >= 60:
        target = now.replace(hour=now.hour + 1, minute=0, second=10, microsecond=0) \
            if now.hour < 23 else now
    else:
        target = now.replace(minute=next_node, second=10, microsecond=0)
    return max(1.0, (target - now).total_seconds())


def intraday_patterns(df15: pd.DataFrame, day_label: str):
    """时段规律：基于最新交易日的15分钟K线，非交易时段也能复盘当日模式。"""
    out = []
    day = df15[df15["date"] == df15["date"].max()]
    if len(day) < 8:
        return out
    t = day["datetime"].dt.hour * 100 + day["datetime"].dt.minute
    o0 = day["open"].iloc[0]
    morning = day[t <= 1000]
    if len(morning) >= 2:
        r = morning["close"].iloc[-1] / o0 - 1
        if r >= 0.02:
            out.append(("开盘冲高", f"{day_label} 开盘至10:00涨{r:.1%}"))
        prev = df15[df15["date"] < day["date"].max()]
        if len(prev) and o0 / prev["close"].iloc[-1] - 1 >= 0.01 and r <= 0:
            out.append(("高开回落", f"{day_label} 高开{o0 / prev['close'].iloc[-1] - 1:.1%}后回落转负"))
    noon = day[(t > 1300) & (t <= 1330)]
    if len(noon) >= 1:
        r = noon["close"].iloc[-1] / noon["open"].iloc[0] - 1
        if r >= 0.015:
            out.append(("午盘冲高", f"{day_label} 13:00-13:30涨{r:.1%}"))
    tail = day[t > 1430]
    if len(tail) >= 1:
        r = tail["close"].iloc[-1] / tail["open"].iloc[0] - 1
        if r >= 0.01:
            out.append(("尾盘拉升", f"{day_label} 14:30后涨{r:.1%}"))
        elif r <= -0.01:
            out.append(("尾盘砸盘", f"{day_label} 14:30后跌{r:.1%}"))
    return out


def boundary_flip(df5: pd.DataFrame):
    """15分钟坎：节点前5分钟K线与后5分钟K线方向翻转（两边各5分钟）。"""
    day = df5[df5["date"] == df5["date"].max()]
    if len(day) < 10:
        return None
    day = day.set_index("datetime")
    rets = (day["close"] / day["open"] - 1)
    for ts in reversed(rets.index):
        if ts.minute % 15 != 0:
            continue
        after_ts = ts + pd.Timedelta(minutes=5)
        if after_ts not in rets.index:
            continue
        r_before, r_after = rets.loc[ts], rets.loc[after_ts]
        if r_before <= -0.002 and r_after >= 0.002:
            return ("15坎向上变", f"{ts:%H:%M}坎 前5分钟{r_before:.2%}→后5分钟{r_after:+.2%}")
        if r_before >= 0.002 and r_after <= -0.002:
            return ("15坎向下变", f"{ts:%H:%M}坎 前5分钟{r_before:+.2%}→后5分钟{r_after:.2%}")
        return None  # 只检查最近一个已完成的坎
    return None


class AlertEngine:
    def __init__(self):
        self.alerts = deque(maxlen=200)
        self.last_scan = None
        self.scanning = False
        self.error = None
        self._seen = {}
        self._lock = threading.Lock()
        self._thread = None
        # 累计推送条数：deque 有 maxlen，不能用 len() 判断本轮是否有新预警
        self._pushed = 0

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _loop(self):
        while True:
            try:
                self.scan_once()
            except Exception:
                self.error = traceback.format_exc(limit=3)
            # 交易时段：对齐 15 分钟节点（节点后 10 秒必扫）；非交易时段常规 60 秒
            time.sleep(_next_node_wait() if is_trading_time() else SCAN_INTERVAL)

    def _push(self, code, name, kind, detail, dedup_extra=""):
        key = (code, kind, dedup_extra)
        now = time.time()
        if now - self._seen.get(key, 0) < DEDUP_MINUTES * 60:
            return
        self._seen[key] = now
        record = {"time": datetime.now().strftime("%H:%M:%S"),
                  "code": code, "name": name, "kind": kind,
                  "detail": detail}
        with self._lock:
            self.alerts.appendleft(record)
            self._pushed += 1
        # 归档到 MongoDB（best-effort，写入失败只记警告，不影响预警推送）
        docstore.insert_alert(dict(record, ts=datetime.now().isoformat(timespec="seconds")))

    def _scan_bond(self, row, comp_map):
        code, name = row["code"], row["name"]
        found = []
        try:
            df = fetch_bond_kline(code, "15")   # 与图表同口径：5分钟沉淀重采样，历史更深信号更稳
            if len(df) >= 40:
                from .bonds import fetch_index_kline as _fik
                try:
                    sh15 = _fik("000001", "15")     # 拐点信号的大盘同周期过滤
                except Exception:
                    sh15 = None
                sig = build_signals(df, BOND_MINUTE_PARAMS, index_min_df=sh15)
                last = sig.iloc[-1]
                if bool(last["breakout"]):
                    found.append((code, name, "放量突破",
                                  f"现价{row['trade']:.2f} 涨{row['changepercent']:.2f}% 突破近32根高点", ""))
                if bool(last["stag_bull"]):
                    found.append((code, name, "滞跌背离",
                                  f"现价{row['trade']:.2f} 价格横盘但MACD/KDJ向上翻转", ""))
                if bool(last.get("turn_up", False)):
                    found.append((code, name, "底部拐点",
                                  f"现价{row['trade']:.2f} MACD柱谷底翻转+KDJ低位金叉+RSI回升"
                                  f"{'（大盘15分钟同向）' if sh15 is not None else ''}", ""))
                if bool(last.get("turn_dn", False)):
                    found.append((code, name, "高位拐点",
                                  f"现价{row['trade']:.2f} MACD柱峰顶翻转+KDJ高位死叉+RSI回落 考虑减仓", ""))
                day_label = f"{df['date'].max():%m-%d}"
                for kind, detail in intraday_patterns(df, day_label):
                    found.append((code, name, kind, detail, day_label))
                if is_trading_time():
                    oc = today_cross(df)
                    if oc and oc[1]["recent"]:
                        info = oc[1]
                        cur = row["trade"] / info["cross_close"] - 1
                        found.append((code, name, "开盘上穿",
                                      f"{info['time']}收盘上穿开盘价{info['open_px']:.2f} "
                                      f"放量{info['vol_ratio']:.1f}倍 现价较上穿点{cur:+.1%}", day_label))
        except Exception:
            pass
        try:
            df5 = fetch_bond_minute(code, "5")
            flip = boundary_flip(df5)
            if flip:
                found.append((code, name, flip[0], flip[1], flip[1][:5]))
        except Exception:
            pass
        comp = comp_map.get(code)
        if comp is not None and pd.notna(comp.get("stock_chg")):
            b_chg = float(row["changepercent"])
            s_chg = float(comp["stock_chg"])
            if s_chg >= 1.0 and b_chg <= s_chg - 2.0:
                found.append((code, name, "补涨预期",
                              f"正股{comp['stock_name']}涨{s_chg:.2f}% 转债仅涨{b_chg:.2f}% 溢价率{comp['premium']:.1f}%", ""))
            elif s_chg >= 1.0 and b_chg >= 1.0:
                found.append((code, name, "股债共振",
                              f"正股涨{s_chg:.2f}% 转债涨{b_chg:.2f}% 同向走强", ""))
        return found

    def scan_once(self):
        if self.scanning:
            return
        self.scanning = True
        started = time.time()
        pushed_before = self._pushed
        try:
            spot = fetch_bond_spot().head(TOP_N)
            try:
                comp_map = fetch_comparison().set_index("code").to_dict("index")
            except Exception:
                comp_map = {}
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(self._scan_bond, r, comp_map) for _, r in spot.iterrows()]
                for fut in futs:
                    for item in fut.result():
                        self._push(*item)
            self.last_scan = datetime.now().strftime("%H:%M:%S")
            self.error = None
            # 仅在有新预警时归档扫描快照，避免每 60 秒写一条无意义的文档
            new_alerts = self._pushed - pushed_before
            if new_alerts > 0:
                docstore.insert_scan_snapshot({
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "scanned": int(len(spot)),
                    "new_alerts": int(new_alerts),
                    "duration_ms": int((time.time() - started) * 1000),
                })
        finally:
            self.scanning = False

    def list_alerts(self):
        with self._lock:
            return list(self.alerts)