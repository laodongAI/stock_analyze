"""可转债预警扫描。

类别：
  结构类：放量突破 / 滞跌背离（15分钟信号）
  反弹类：15分钟反弹过前开（当前收盘价超过前一根15分钟开盘价）
  联动类：补涨预期 / 股债共振（比价表一次调用拿全市场正股涨幅）
  时段类：开盘冲高 / 高开回落 / 午盘冲高 / 尾盘拉升 / 尾盘砸盘（按最新交易日15分钟K线评估）
  开盘类：开盘上穿（首根先抑、10:30前放量上穿开盘价，仅交易时段刚发生时报警）
  坎位类：15分钟坎向上变 / 向下变（5分钟K线，坎前5分钟 vs 坎后5分钟方向翻转）

同一转债同一类型30分钟不重复报；坎位按节点时间去重。
"""
import hashlib
import json
import threading
from pathlib import Path
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pandas as pd

from . import docstore, store
from .bonds import (fetch_bond_kline, fetch_bond_minute, fetch_bond_spot,
                    fetch_comparison)
from .config import BOND_MINUTE_PARAMS
from .log import get_logger
from .opening import today_cross
from .signals import build_signals
from .store import is_trading_time

# 模块日志器
log = get_logger("alerts")


def _alert_snapshot_directory() -> Path:
    return Path(store.DB_PATH).resolve().parent / "alert_snapshots"


def _alert_snapshot_id_from_archive(value: str | None) -> str | None:
    try:
        payload = json.loads(value or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    snapshot_id = str(payload.get("_alert_snapshot_id") or "")
    return snapshot_id if len(snapshot_id) == 64 and all(c in "0123456789abcdef" for c in snapshot_id) else None


def _write_alert_snapshot(snapshot_id: str, snapshot: dict) -> None:
    directory = _alert_snapshot_directory()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{snapshot_id}.json"
    temporary = directory / f".{snapshot_id}.{threading.get_ident()}.tmp"
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(target)


def _cleanup_orphan_alert_snapshots(connection) -> None:
    directory = _alert_snapshot_directory()
    if not directory.exists():
        return
    rows = connection.execute("SELECT dedup_extra FROM recent_alert").fetchall()
    active = {
        snapshot_id for (archive_value,) in rows
        if (snapshot_id := _alert_snapshot_id_from_archive(archive_value))
    }
    for path in directory.glob("*.json"):
        if path.stem not in active:
            try:
                path.unlink()
            except OSError:
                log.warning("清理孤立预警快照失败：%s", path, exc_info=True)


def _alert_snapshot_frame(frame, limit: int = 240):
    """Serialize the exact point-in-time tail used by alert evaluation; never fetch current data here."""
    if frame is None or not hasattr(frame, "empty") or frame.empty:
        return []
    try:
        return json.loads(frame.tail(max(1, int(limit))).to_json(
            orient="records", date_format="iso", force_ascii=False,
        ))
    except Exception:
        log.warning("预警快照序列化行情窗口失败", exc_info=True)
        return []

TOP_N = 20
SCAN_INTERVAL = 60
# 扫描周期白名单（秒，用户可选）：前端「预警中心」下拉与 API 校验共用同一口径
SCAN_INTERVAL_CHOICES = (5, 10, 20, 30, 60)
DEDUP_MINUTES = 30
# 预警保留时长（小时，需求2 2026-12-01）：超过该时龄的历史预警由扫描循环
# 定时清理（SQLite recent_alert + 内存队列 + 去重表），与前端「日线/联动类
# 保留一天」口径统一；止损快照类靠前端按券折叠最新一条，不受影响。
# 可配置化（2026-12-01 用户确认）：持久化在 trade_config 键 alert_retention_hours，
# 默认 24 小时，允许范围 1~168（1小时~7天），清理线程每轮现读、改后下一轮生效。
ALERT_RETENTION_HOURS = 24
ALERT_RETENTION_CHOICES = (1, 6, 12, 24, 48, 72, 168)
KEY_ALERT_RETENTION = "alert_retention_hours"


def get_alert_retention_hours() -> int:
    """读取预警保留时长（小时）；未配置或非法值回退默认 24。"""
    try:
        from . import trading   # 延迟导入：配置读写走 trade_config 通用键值表
        value = int(trading.config_get(KEY_ALERT_RETENTION, ALERT_RETENTION_HOURS))
    except (TypeError, ValueError):
        return ALERT_RETENTION_HOURS
    return value if 1 <= value <= 168 else ALERT_RETENTION_HOURS


def set_alert_retention_hours(hours: int, engine=None) -> dict:
    """设置预警保留时长；传入运行中的 AlertEngine 时立即执行一轮清理。

    参数:
        hours: 保留小时数，仅允许 ALERT_RETENTION_CHOICES 档位。
        engine: 进程内唯一 AlertEngine 实例（server.state 持有）；None=只存配置，
            等清理线程下一轮（≤1小时）自动按新时长生效。
    返回:
        {ok, hours, removed, msg}。
    """
    hours = int(hours)
    if hours not in ALERT_RETENTION_CHOICES:
        raise ValueError(f"预警保留时长仅支持 {'/'.join(map(str, ALERT_RETENTION_CHOICES))} 小时")
    from . import trading
    trading.config_set(KEY_ALERT_RETENTION, hours)
    removed = engine._prune_old_alerts() if engine is not None else 0
    log.info("预警保留时长已设置为 %d 小时%s", hours,
             f"，立即清理 {removed} 条" if engine is not None else "（≤1小时内自动清理）")
    return {"ok": True, "hours": hours, "removed": removed,
            "msg": f"预警保留时长已设为 {hours} 小时"
                   + (f"，已清理 {removed} 条" if engine is not None else "")}
# 每轮扫描上限：持仓必扫 + 全市场轮转窗口，避免只盯成交额前20只而漏掉持仓
SCAN_POOL_SIZE = 40
ROTATE_STEP = 20
# 单只转债扫描超时：一只卡住不能拖死整轮
SCAN_BOND_TIMEOUT = 45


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
        if now.hour >= 23:
            # 跨天没有「下一个节点」可对齐，退回常规间隔；
            # 旧实现返回 now 会让 max(1.0, ...) 变成 1 秒空转，23:45 后刷爆 CPU
            return float(SCAN_INTERVAL)
        target = now.replace(hour=now.hour + 1, minute=0, second=10, microsecond=0)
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


def rebound_above_previous_open(df15: pd.DataFrame):
    """当前15分钟收盘价超过前一根15分钟开盘价时返回反弹预警。"""
    if len(df15) < 2:
        return None
    previous, current = df15.iloc[-2], df15.iloc[-1]
    previous_open = float(previous["open"])
    current_close = float(current["close"])
    if previous_open <= 0 or current_close <= previous_open:
        return None
    return ("15分钟反弹过前开",
            f"{current['datetime']:%H:%M} 收盘{current_close:.3f} "
            f"超过前一根15分钟开盘价{previous_open:.3f}"
            f"（{current_close / previous_open - 1:+.2%}）",
            f"{previous['datetime']:%Y-%m-%d %H:%M}")


class AlertEngine:
    def __init__(self):
        self.alerts = deque(maxlen=200)
        self.last_scan = None
        self.scanning = False
        self.error = None
        self._seen = {}
        self._lock = threading.Lock()
        # scanning 的 check-then-set 必须原子：手动触发接口与巡检线程会同时进入
        self._scan_lock = threading.Lock()
        self._thread = None
        self._stop_event = threading.Event()
        # 累计推送条数：deque 有 maxlen，不能用 len() 判断本轮是否有新预警
        self._pushed = 0
        # 去重状态与近期预警落 SQLite（审计 B11）：重启后不再重复推送、预警列表可恢复。
        # 审计 C14：恢复动作从构造函数挪到 start()，import/实例化不再连库
        self._restored = False
        # ---- 扫描健康度统计（/api/overview 展示；必须在构造时初始化，否则首轮扫描
        # 之前调用 scan_stats() 或扫描池轮转时会抛 AttributeError）----
        self._rotate = 0            # 全市场轮转窗口起点（每轮前进 ROTATE_STEP）
        self._scan_total = 0        # 本轮扫描标的总数
        self._scan_failed = 0       # 本轮扫描失败数
        self._pool_size = 0         # 本轮扫描池大小（持仓 + 轮转窗口）
        self._universe = 0          # 全市场转债只数
        self._held_scanned = 0      # 本轮扫描到的持仓只数
        # 自动扫描周期（秒，用户可选 5/10/20/30/60）：默认 60 保持 15 分钟节点对齐；
        # 选更短周期时改为均匀 N 秒轮询。构造时纯内存（审计 C14），持久化值在 start() 恢复。
        self.scan_interval = SCAN_INTERVAL

    # ---------------- SQLite 持久化（审计 B11） ----------------
    _PERSIST_SCHEMA = """
    CREATE TABLE IF NOT EXISTS alert_seen(
      key TEXT PRIMARY KEY, ts REAL);
    CREATE TABLE IF NOT EXISTS recent_alert(
      id INTEGER PRIMARY KEY AUTOINCREMENT, pushed_at TEXT, code TEXT,
      name TEXT, kind TEXT, detail TEXT, dedup_extra TEXT);
    """

    def _persist_db(self):
        conn = store.connect()
        conn.executescript(self._PERSIST_SCHEMA)
        conn.commit()
        return conn

    def _restore_state(self):
        """启动时恢复去重状态与近期预警（窗口外的旧 key 顺手清理）。

        注意：清理 DELETE 必须显式提交——python sqlite3 的 DML 会隐式开启事务，
        忘掉 commit 会让主线程从启动起持有一条永不提交的写事务，锁死整个库的
        所有其它写入（本机 2026-11-10 实测事故根因）。
        """
        try:
            conn = self._persist_db()
            horizon = time.time() - DEDUP_MINUTES * 60
            with conn:
                conn.execute("DELETE FROM alert_seen WHERE ts < ?", (horizon - 3600,))
            rows = conn.execute("SELECT key, ts FROM alert_seen WHERE ts >= ?",
                                (horizon,)).fetchall()
            for key_json, ts in rows:
                try:
                    self._seen[tuple(json.loads(key_json))] = ts
                except Exception:
                    continue
            # 恢复展示记录同样限 24 小时：前端口径「日线/联动类保留一天」，止损等
            # 安全类只在会话内不过期；跨重启的更旧记录不该复活成横幅/预警流条目
            # （否则每次重启都会把历史止损快照整批拉回首屏）。
            show_horizon = (datetime.now() - timedelta(hours=24)).strftime(
                "%Y-%m-%d %H:%M:%S")
            recent = conn.execute(
                "SELECT pushed_at, code, name, kind, detail, dedup_extra FROM recent_alert "
                "WHERE pushed_at >= ? ORDER BY id DESC LIMIT 200",
                (show_horizon,)).fetchall()
            for pushed_at, code, name, kind, detail, archive_value in reversed(recent):
                snapshot_id = _alert_snapshot_id_from_archive(archive_value)
                available = bool(snapshot_id and (_alert_snapshot_directory() / f"{snapshot_id}.json").is_file())
                self.alerts.append({"time": (pushed_at or "")[-8:], "ts": pushed_at,
                                    "code": code, "name": name, "kind": kind,
                                    "detail": detail, "snapshot_id": snapshot_id,
                                    "snapshot_status": "available" if available else "missing"})
            log.info("预警状态已恢复：去重 key %d 个，近期预警 %d 条", len(self._seen), len(recent))
        except Exception as exc:
            log.warning("预警状态恢复失败（以空表启动）：%s", exc)

    def _persist_push(self, key, now, record, dedup_extra, snapshot=None):
        """把一条推送写入 SQLite（best-effort：失败只记警告，不影响推送主链路）。"""
        archive_value = dedup_extra
        if snapshot is not None and record.get("snapshot_id"):
            try:
                _write_alert_snapshot(record["snapshot_id"], snapshot)
                archive_value = json.dumps({
                    "_alert_snapshot_id": record["snapshot_id"],
                    "dedup_extra": dedup_extra,
                }, ensure_ascii=False, separators=(",", ":"))
            except Exception as exc:
                log.warning("预警点时快照写入失败（保留预警本身）：%s", exc)
                record["snapshot_id"] = None
                record["snapshot_status"] = "missing"
        try:
            conn = self._persist_db()
            with conn:
                conn.execute("INSERT OR REPLACE INTO alert_seen(key, ts) VALUES (?,?)",
                             (json.dumps(list(key), ensure_ascii=False), now))
                conn.execute(
                    "INSERT INTO recent_alert(pushed_at, code, name, kind, detail, dedup_extra) "
                    "VALUES (?,?,?,?,?,?)",
                    (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), record["code"],
                     record["name"], record["kind"], record["detail"], archive_value))
                conn.execute("DELETE FROM recent_alert WHERE id NOT IN "
                             "(SELECT id FROM recent_alert ORDER BY id DESC LIMIT 500)")
            _cleanup_orphan_alert_snapshots(conn)
        except Exception as exc:
            log.warning("预警落 SQLite 失败（推送不受影响）：%s", exc)

    def start(self):
        """启动巡检线程；首次启动时先恢复持久化的去重状态与近期预警。

        审计 C14：状态恢复放在这里，保证「实例化」是纯内存操作。
        """
        if not self._restored:
            self._restored = True
            self._restore_state()
            self._restore_scan_interval()
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="alert-engine")
        self._thread.start()
        return True

    def stop(self, timeout: float = 10.0) -> bool:
        """停止周期巡检线程；正在执行的单轮扫描完成后退出。"""
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            self._thread = None
        return stopped

    def _restore_scan_interval(self):
        """从 trade_config 恢复用户选定的扫描周期（非法/缺失一律回退默认 60 秒）。"""
        try:
            from . import trading  # 延迟导入：避免 import 期耦合，与 config 存储同库
            saved = trading.config_get("scan_interval", SCAN_INTERVAL)
            if int(saved) in SCAN_INTERVAL_CHOICES:
                self.scan_interval = int(saved)
                log.info("扫描周期已恢复：%d 秒", self.scan_interval)
            else:
                log.warning("持久化的扫描周期 %r 不在白名单内，回退默认 %d 秒", saved, SCAN_INTERVAL)
        except Exception as exc:
            log.warning("恢复扫描周期失败（用默认 %d 秒）：%s", SCAN_INTERVAL, exc)

    def set_scan_interval(self, seconds: int) -> int:
        """设置自动扫描周期并持久化（白名单 5/10/20/30/60 秒，非法值抛 ValueError）。

        参数:
            seconds: 目标周期（秒）。
        返回:
            生效后的周期值。
        """
        seconds = int(seconds)
        if seconds not in SCAN_INTERVAL_CHOICES:
            raise ValueError(f"扫描周期必须是 {'/'.join(map(str, SCAN_INTERVAL_CHOICES))} 秒之一")
        from . import trading  # 延迟导入：配置读写走 trade_config 通用键值表
        self.scan_interval = seconds
        trading.config_set("scan_interval", seconds)
        log.info("扫描周期已切换：%d 秒（交易时段%s）",
                 seconds, "均匀轮询" if seconds < SCAN_INTERVAL else "保持15分钟节点对齐")
        return seconds

    def _prune_old_alerts(self) -> int:
        """需求2：定时清理超过保留时长（ALERT_RETENTION_HOURS）的历史预警。

        三层同步清理：
          - SQLite recent_alert：删除超龄行（表本身另有 500 行硬上限）；
          - 内存 deque：过滤 ts 超龄的记录（重启恢复/会话内推送都会进这里）；
          - 去重表 alert_seen：删除早已过窗的 key（原先只在启动时清一次）。

        返回:
            SQLite 删除行数（内存清理不计入，异常吞掉并记日志——清理绝不影响扫描）。
        """
        try:
            retention = get_alert_retention_hours()   # 每轮现读：改配置即时生效
            cutoff = (datetime.now() - timedelta(hours=retention)
                      ).strftime("%Y-%m-%d %H:%M:%S")
            conn = self._persist_db()
            with conn:   # with 事务保证 DELETE 提交（历史事故：漏 commit 锁库）
                cur = conn.execute("DELETE FROM recent_alert WHERE pushed_at < ?",
                                   (cutoff,))
                conn.execute("DELETE FROM alert_seen WHERE ts < ?",
                             (time.time() - DEDUP_MINUTES * 120,))
            _cleanup_orphan_alert_snapshots(conn)
            with self._lock:
                fresh = [r for r in self.alerts if str(r.get("ts") or "") >= cutoff]
                dropped_mem = len(self.alerts) - len(fresh)
                if dropped_mem:
                    self.alerts.clear()
                    self.alerts.extend(fresh)
            if cur.rowcount or dropped_mem:
                log.info("预警定时清理：SQLite 删除 %d 条、内存移除 %d 条（保留 %d 小时）",
                         cur.rowcount, dropped_mem, retention)
            return cur.rowcount
        except Exception as exc:
            log.warning("预警定时清理失败（忽略）：%s", exc)
            return 0

    def _loop(self):
        last_prune = 0.0
        while not self._stop_event.is_set():
            try:
                # 需求2：每小时一轮历史预警清理（远小于扫描频率开销，不抢盘中 IO）
                if time.time() - last_prune > 3600:
                    last_prune = time.time()
                    self._prune_old_alerts()
                # 非交易时段不再自动扫描（收盘后每 60 秒重推盘中旧信号毫无意义）；
                # 手动触发走 /api/scan -> start_scan_async，不受此闸门限制
                if is_trading_time():
                    self.scan_once()
            except Exception:
                self.error = traceback.format_exc(limit=3)
            # 等待策略：非交易时段常规 60 秒空转；交易时段默认 60 秒保持 15 分钟
            # 节点对齐（节点后 10 秒必扫命中率最高），用户选更短周期时改为均匀 N 秒轮询
            if not is_trading_time():
                wait_seconds = SCAN_INTERVAL
            elif self.scan_interval < SCAN_INTERVAL:
                wait_seconds = self.scan_interval
            else:
                wait_seconds = _next_node_wait()
            if self._stop_event.wait(wait_seconds):
                break

    def clear_alerts_for_closed_positions(self, held_codes: set[str]) -> int:
        """平仓自动清理（2026-12-01 用户报告）：不再持有的券，其止损预警自动消失。

        背景：止损条带按「每券最新一条止损」展示，24 小时保留期内即使已卖出，
        历史止损仍会挂在顶部误导决策（持仓为0还提示止损）。本方法把预警与
        「实际在持集合」对账：不在集合内的止损类预警从三层同步移除——
          - 内存 deque（列表/条带即时消失）；
          - SQLite recent_alert（重启不再复活）；
          - 去重表 _seen（日后重新买入并触发时可再次提醒，不被旧窗口压制）。
        只清「止损」类预警；拐点/信号类与持仓无关，绝不误删。

        参数:
            held_codes: 调用方校验过新鲜度的实际在持代码集合。
                空集=确实全部清仓（清空所有止损预警）；调用方负责在
                「无法判定」时不要调用本方法（见 em_sync.live_held_codes）。
        返回:
            内存中被移除的止损预警条数。
        """
        held = {str(c) for c in held_codes}
        removed = 0
        with self._lock:
            keep = [r for r in self.alerts
                    if "止损" not in str(r.get("kind") or "")
                    or str(r.get("code")) in held]
            removed = len(self.alerts) - len(keep)
            if removed:
                self.alerts.clear()
                self.alerts.extend(keep)
            # 去重 key 结构：(code, kind, dedup_extra)
            for key in list(self._seen):
                if "止损" in str(key[1]) and str(key[0]) not in held:
                    del self._seen[key]
        try:
            conn = self._persist_db()
            with conn:   # with 事务保证 DELETE 提交
                if held:
                    marks = ",".join("?" * len(held))
                    conn.execute(
                        f"DELETE FROM recent_alert "
                        f"WHERE kind LIKE '%止损%' AND code NOT IN ({marks})",
                        tuple(held))
                else:
                    conn.execute("DELETE FROM recent_alert WHERE kind LIKE '%止损%'")
                conn.execute("DELETE FROM alert_evidence WHERE alert_id NOT IN "
                             "(SELECT id FROM recent_alert)")
            _cleanup_orphan_alert_snapshots(conn)
        except Exception as exc:
            log.warning("平仓止损预警 SQLite 清理失败（内存已清）：%s", exc)
        if removed:
            log.info("平仓止损预警已自动清理：%d 条（当前在持 %d 只）", removed, len(held))
        return removed

    def push(self, code, name, kind, detail, dedup_extra="", snapshot=None):
        """推送一条预警（公开入口：扫描线程与止损监控共用，内部做原子去重）。"""
        key = (code, kind, dedup_extra)
        now = time.time()
        pushed_at = datetime.now()
        record = {"time": pushed_at.strftime("%H:%M:%S"),
                  # 完整时间戳（用户 2026-11-17 预警有效期）：前端按 kind 计算年龄，
                  # 短周期预警 30 分钟后自动过期隐藏；time 只是显示用，跨天不可算龄
                  "ts": pushed_at.isoformat(timespec="seconds"),
                  "code": code, "name": name, "kind": kind,
                  "detail": detail}
        if snapshot is not None:
            snapshot = dict(snapshot)
            snapshot["alert"] = {"code": code, "name": name, "kind": kind,
                                 "detail": detail, "dedup_extra": dedup_extra}
            encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), default=str)
            snapshot_id = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            record["snapshot_id"] = snapshot_id
            record["snapshot_status"] = "available"
        else:
            record["snapshot_id"] = None
            record["snapshot_status"] = "missing"
        with self._lock:
            # 去重判定与写入必须在同一把锁内：6 个扫描线程 + 止损线程会并发推送同一 (code, kind)
            if now - self._seen.get(key, 0) < DEDUP_MINUTES * 60:
                return
            self._seen[key] = now
            self.alerts.appendleft(record)
            self._pushed += 1
        # 持久化到 SQLite（重启恢复用，审计 B11）+ 归档到 MongoDB（best-effort）
        self._persist_push(key, now, record, dedup_extra, snapshot)
        docstore.insert_alert(dict(record, ts=datetime.now().isoformat(timespec="seconds")))

    def _opening_watch(self, code, name, df, comp, found):
        """开盘 15 分钟观察评估（用户 2026-11-20 规则）。

        9:45 首根 15 分钟 K 收线后评估「上行可能」，满足全部条件推观察预警
        （dedup_extra=当天日期，每券每天最多一条）：
          1. 首根 15 分钟 K 收红柱（收>开）；
          2. 盘中有下探后收回（最低<开盘，收盘站稳开盘上方）；
          3. 15 分钟 MACD 柱 > 0（红区）；
          4. 正股当日涨幅 > 0。
        显式排除冲高回落：从开盘起的冲高回吐过半不推；
        跌破开盘价（收阴）与 MACD 绿区与正向条件互斥，天然排除。
        """
        now = datetime.now()
        t = now.hour * 100 + now.minute
        if not (945 <= t < 1000):
            return
        s_chg = (comp or {}).get("stock_chg")
        try:
            if s_chg is None or pd.isna(s_chg) or float(s_chg) <= 0:
                return
            day_df = df[df["date"].dt.date == now.date()] if "date" in df.columns else df.iloc[0:0]
            if day_df.empty:
                return
            bar = day_df.iloc[0]
            o, c, h, l = (float(bar[k]) for k in ("open", "close", "high", "low"))
            if not (c > o and l < o and h > o):
                return
            if c < (h + o) / 2:   # 冲高回落：冲高部分回吐过半
                return
            from domains.market.indicators import macd
            hist = macd(df["close"])["hist"]
            if hist.empty or not (float(hist.iloc[-1]) > 0):
                return
        except Exception:
            return   # 观察信号尽力而为，任何字段异常都不应打断正常扫描
        dip = (o - l) / o * 100
        retrace = (h - c) / (h - o) * 100
        found.append((code, name, "开盘上行观察",
                      f"首根15分钟K 开{o:.2f} 收{c:.2f} 低{l:.2f}"
                      f"（下探{dip:.1f}%后收复） MACD红柱 正股{float(s_chg):+.2f}%"
                      f" 冲高回吐{retrace:.0f}%",
                      now.strftime("%Y-%m-%d")))

    def _scan_bond(self, row, comp_map, idx_daily=None):
        """扫描单只转债。

        idx_daily: (上证日线, 创业板日线)。必须与回测同口径传入，否则
        build_signals 的大盘日线 MACD 过滤被跳过，预警与回测的入场判据不一致。
        """
        code, name = row["code"], row["name"]
        found = []
        snapshot_frames = {}
        signal_evidence = {}
        trading = is_trading_time()
        sh, cyb = idx_daily if idx_daily else (None, None)
        if sh is not None: snapshot_frames["sh_daily"] = sh
        if cyb is not None: snapshot_frames["cyb_daily"] = cyb
        try:
            df = fetch_bond_kline(code, "15")   # 与图表同口径：5分钟沉淀重采样，历史更深信号更稳
            snapshot_frames["bond_15m"] = df
            if trading:
                rebound = rebound_above_previous_open(df)
                if rebound:
                    found.append((code, name, *rebound))
            if len(df) >= 40:
                from .bonds import fetch_index_kline as _fik
                try:
                    sh15 = _fik("000001", "15")     # 拐点信号的大盘同周期过滤
                    snapshot_frames["sh_15m"] = sh15
                except Exception as exc:
                    log.warning("%s 大盘15分钟过滤数据获取失败，本轮拐点信号不带大盘过滤：%s", code, exc)
                    sh15 = None
                sig = build_signals(df, BOND_MINUTE_PARAMS, sh, cyb, "any", index_min_df=sh15)
                last = sig.iloc[-1]
                signal_evidence = {
                    key: (bool(last.get(key)) if pd.notna(last.get(key)) else None)
                    for key in ("breakout", "stag_bull", "turn_up", "turn_dn")
                }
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
                self._opening_watch(code, name, df, comp_map.get(code), found)
                # 盘中形态与坎位是「时点信号」，收盘后再推等于把几小时前的旧事当新预警，
                # 会刷屏并掩盖真正的新信号；复盘需要时由图表页直接调用这两个函数
                if trading:
                    day_label = f"{df['date'].max():%m-%d}"
                    for kind, detail in intraday_patterns(df, day_label):
                        found.append((code, name, kind, detail, day_label))
                    oc = today_cross(df)
                    if oc and oc[1]["recent"]:
                        info = oc[1]
                        cur = row["trade"] / info["cross_close"] - 1
                        found.append((code, name, "开盘上穿",
                                      f"{info['time']}收盘上穿开盘价{info['open_px']:.2f} "
                                      f"放量{info['vol_ratio']:.1f}倍 现价较上穿点{cur:+.1%}", day_label))
        except Exception as exc:
            log.warning("扫描 %s 结构信号失败：%s", code, exc)
            self._scan_failed += 1
        try:
            if trading:
                df5 = fetch_bond_minute(code, "5")
                snapshot_frames["bond_5m"] = df5
                flip = boundary_flip(df5)
                if flip:
                    found.append((code, name, flip[0], flip[1], flip[1][:5]))
        except Exception as exc:
            log.warning("扫描 %s 坎位信号失败：%s", code, exc)
            self._scan_failed += 1
        # ---- 研究验证过的规律信号（docs/波动规律研究.md Q2/Q5，100 只样本）----
        # Q2：日线放量突破 20 日前高 → 次日 +1.11%/胜率64%；缩量突破 -1.99%/25%。
        # 量能是突破有效性的判别核心，缩量突破不提示。
        try:
            from .bonds import fetch_bond_daily
            dd = fetch_bond_daily(code)
            snapshot_frames["bond_daily"] = dd
            if len(dd) >= 25:
                prev_high = dd["high"].rolling(20).max().shift(1)
                vol_ma = dd["volume"].rolling(20).mean()
                brk = (dd["close"] > prev_high) & (dd["close"].shift(1) <= prev_high.shift(1))
                if bool(brk.iloc[-1]) and bool(dd["volume"].iloc[-1] > vol_ma.iloc[-1] * 1.3):
                    found.append((code, name, "日线放量破前高",
                                  f"收盘{dd['close'].iloc[-1]:.3f} 放量突破20日高点"
                                  f"{prev_high.iloc[-1]:.3f}（历史次日+1.1%/胜率64%），"
                                  "次日早盘回踩即观察买点；缩量突破未验证不提示", ""))
        except Exception as exc:
            log.debug("%s 日线破前高检查失败：%s", code, exc)
        # Q5：15 分钟天量长上影（上影≥40%实体）→ 下一根回调概率 59%（t=-1.99 显著）。
        # 只在盘中提示，作为短线止盈/不追高依据。
        try:
            df15 = fetch_bond_kline(code, "15")
            snapshot_frames["bond_15m_q5"] = df15
            if len(df15) >= 25 and trading:
                b = df15.iloc[-2] if len(df15) > 1 else None   # 最近一根已完成 bar
                cur = df15.iloc[-1]
                vol_ma = df15["volume"].rolling(20, min_periods=10).mean()
                if b is not None and b["volume"] >= vol_ma.iloc[-3] * 1.5:
                    body_top = max(b["open"], b["close"])
                    rng = b["high"] - min(b["open"], b["close"])
                    shadow = (b["high"] - body_top) / rng if rng > 0 else 0
                    if shadow >= 0.4 and cur["close"] < b["close"]:
                        found.append((code, name, "15分钟天量上影",
                                      f"{b['datetime']:%H:%M} 天量阳线长上影（上影占{shadow:.0%}）"
                                      "且已回落——历史下一根回调概率59%，勿追高、持仓可止盈", ""))
        except Exception as exc:
            log.debug("%s 15分钟天量检查失败：%s", code, exc)
        comp = comp_map.get(code)
        if comp is not None and pd.notna(comp.get("stock_chg")):
            b_chg = float(row["changepercent"])
            s_chg = float(comp["stock_chg"])
            if s_chg >= 1.0 and b_chg <= s_chg - 2.0:
                found.append((code, name, "补涨预期",
                              f"正股{comp['stock_name']}涨{s_chg:.2f}% 转债仅涨{b_chg:.2f}% "
                              f"溢价率{comp['premium']:.1f}%", ""))
            elif s_chg >= 1.0 and b_chg >= 1.0:
                found.append((code, name, "股债共振",
                              f"正股涨{s_chg:.2f}% 转债涨{b_chg:.2f}% 同向走强", ""))
        if not found:
            return found
        quote_fields = ("code", "name", "trade", "changepercent", "amount", "volume",
                        "open", "high", "low", "price")
        quote = {key: row.get(key) for key in quote_fields if key in row}
        try:
            quote = json.loads(pd.Series(quote).to_json(force_ascii=False))
        except Exception:
            quote = {"code": code, "name": name}
        comparison = comp_map.get(code) or {}
        try:
            comparison = json.loads(pd.Series(comparison).to_json(force_ascii=False))
        except Exception:
            comparison = {}
        frames = {}
        for frame_name, frame in snapshot_frames.items():
            limit = 120 if "daily" in frame_name else 240
            frames[frame_name] = _alert_snapshot_frame(frame, limit)
        source_as_of = None
        try:
            latest = snapshot_frames.get("bond_15m")
            if latest is not None and not latest.empty:
                time_column = "datetime" if "datetime" in latest.columns else "date"
                if time_column in latest.columns:
                    source_as_of = pd.Timestamp(latest[time_column].iloc[-1]).isoformat()
        except Exception:
            source_as_of = None
        snapshot = {
            "schema_version": 1,
            "snapshot_type": "alert_input_context",
            "replay_capability": "context_only",
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "source_as_of": source_as_of,
            "code": code,
            "quote": quote,
            "comparison": comparison,
            "source_frames": frames,
            "signal_evidence": signal_evidence,
            "frame_row_counts": {key: len(value) for key, value in frames.items()},
            "limitations": [
                "保存预警生成时可获得的行情窗口和判定字段，不读取当前行情补造历史。",
                "当前快照是上下文回看证据，不代表完整策略代码/全部历史输入的确定性重执行。",
                "缺失的行情周期保留为空数组，不以当前行情替代。",
            ],
        }
        return [tuple(item) + (snapshot,) for item in found]

    def _holdings_codes(self) -> set:
        """真实持仓代码：必须每轮必扫，不能被成交额排名挤掉。"""
        try:
            from .trading import manager
            return {p["code"] for p in manager.list_positions("live") if p["num"] > 0}
        except Exception as exc:
            log.warning("读取持仓失败，本轮扫描不含持仓优先：%s", exc)
            return set()

    def _scan_pool(self, spot: pd.DataFrame):
        """构造扫描池：持仓优先 + 全市场轮转窗口。

        旧实现固定 head(20)，覆盖率仅 6%，持仓不在成交额前20就完全不被监控。
        现在持仓必进，剩余名额按成交额排序后滑动轮转，多轮覆盖全市场。

        返回:
            (池 DataFrame, 全市场只数, 持仓命中只数)。
        """
        total = int(len(spot))
        held_codes = self._holdings_codes()
        held = spot[spot["code"].isin(held_codes)]
        rest = spot[~spot["code"].isin(held_codes)]
        quota = max(0, SCAN_POOL_SIZE - len(held))
        if len(rest) <= quota:
            window = rest
        else:
            start = self._rotate % len(rest)
            # 环形取窗：尾段不足时从头补齐，保证每轮名额用满
            window = pd.concat([rest.iloc[start:], rest.iloc[:start]]).head(quota)
            self._rotate = (self._rotate + ROTATE_STEP) % len(rest)
        pool = pd.concat([held, window]).drop_duplicates(subset="code")
        return pool, total, int(len(held))

    def scan_stats(self) -> dict:
        """本轮扫描的健康度（供 /api/overview 展示，失败不再静默）。"""
        with self._lock:
            return {"total": self._scan_total, "failed": self._scan_failed,
                    "pool_size": self._pool_size, "universe": self._universe,
                    "holdings_scanned": self._held_scanned,
                    "last_scan": self.last_scan, "scanning": self.scanning,
                    "error": self.error}

    def try_begin_scan(self) -> bool:
        """原子占用扫描标志；已被占用返回 False（供手动触发接口做 CAS）。"""
        with self._scan_lock:
            if self.scanning:
                return False
            self.scanning = True
            return True

    def start_scan_async(self) -> bool:
        """原子占位后在后台线程扫描，避免接口先判 scanning 再起线程的竞态。"""
        if not self.try_begin_scan():
            return False
        threading.Thread(target=self._scan_locked, daemon=True, name="alert-scan").start()
        return True

    def scan_once(self):
        if not self.try_begin_scan():
            return
        self._scan_locked()

    def _scan_locked(self):
        """执行一轮扫描（调用方必须已持有 scanning 标志）。"""
        started = time.time()
        pushed_before = self._pushed
        failed = 0
        try:
            spot = fetch_bond_spot()
            pool, universe, held_n = self._scan_pool(spot)
            try:
                comp_map = fetch_comparison().set_index("code").to_dict("index")
            except Exception as exc:
                log.warning("比价表获取失败，本轮跳过股债联动类预警：%s", exc)
                comp_map = {}
            # 大盘日线每轮取一次，传给所有标的，保证与回测的大盘过滤同口径
            try:
                from .bonds import fetch_index_daily
                idx_daily = (fetch_index_daily("000001"), fetch_index_daily("399006"))
            except Exception as exc:
                log.warning("大盘日线获取失败，本轮预警不带大盘日线过滤（与回测口径出现偏差）：%s", exc)
                idx_daily = None
            with ThreadPoolExecutor(max_workers=6) as pool_exec:
                futs = {pool_exec.submit(self._scan_bond, r, comp_map, idx_daily): str(r["code"])
                        for _, r in pool.iterrows()}
                for fut, code in futs.items():
                    try:
                        items = fut.result(timeout=SCAN_BOND_TIMEOUT)
                    except Exception as exc:
                        failed += 1
                        log.warning("扫描 %s 超时或异常，已跳过：%s", code, exc)
                        continue
                    for item in items:
                        self.push(*item)
            self.last_scan = datetime.now().strftime("%H:%M:%S")
            with self._lock:
                self._scan_total = int(len(pool))
                self._scan_failed = failed
                self._pool_size = int(len(pool))
                self._universe = universe
                self._held_scanned = held_n
            # 失败率过高时不能报「一切正常」：数据源挂了却显示绿灯是最危险的静默故障
            if failed and failed >= max(1, len(pool) // 2):
                self.error = f"本轮 {len(pool)} 只中 {failed} 只扫描失败，预警可能不完整，请检查数据源"
                log.error(self.error)
            else:
                self.error = None
            new_alerts = self._pushed - pushed_before
            if new_alerts > 0:
                docstore.insert_scan_snapshot({
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "scanned": int(len(pool)),
                    "universe": universe,
                    "holdings_scanned": held_n,
                    "failed": failed,
                    "new_alerts": int(new_alerts),
                    "duration_ms": int((time.time() - started) * 1000),
                })
        finally:
            with self._scan_lock:
                self.scanning = False

    def list_alerts(self):
        with self._lock:
            return list(self.alerts)
