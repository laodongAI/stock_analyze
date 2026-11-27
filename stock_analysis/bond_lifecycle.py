"""可转债生命周期风险规则与交易门禁。

只对有来源证据的事实执行硬阻断；公告/事件覆盖不足必须显式返回，
不能把缺少事件记录解释为没有风险。规则不推断强赎累计交易日条件。
"""
from datetime import date, datetime


ACTIVE_STATUSES = {
    "active", "announced", "pending", "in_progress", "effective", "confirmed", "suspended",
    "已公告", "待实施", "实施中", "已生效", "进行中", "确认", "停牌",
}
INACTIVE_STATUSES = {
    "completed", "terminated", "cancelled", "canceled", "revoked", "not_redeem",
    "已完成", "已终止", "已取消", "已撤销", "不强赎", "暂不强赎",
}
EVENT_LABELS = {
    "forced_redemption": "强赎", "强赎": "强赎", "强制赎回": "强赎",
    "redeem": "赎回",
    "redemption": "赎回",
    "resale": "回售", "回售": "回售",
    "put": "回售",
    "maturity": "到期",
    "delist": "摘牌",
    "suspension": "停牌", "停牌": "停牌",
    "resumption": "复牌", "复牌": "复牌",
    "rating": "信用评级",
}


def _as_date(value):
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _status(value):
    return str(value or "").strip().lower().replace(" ", "_")


def evaluate_bond_lifecycle(profile=None, terms=None, events=None, as_of=None, event_feed_complete=False):
    """返回可解释生命周期状态；profile/terms/events 均为已观测数据。"""
    profile = profile or {}
    terms = terms or {}
    events = events or []
    today = as_of or date.today()
    alerts, blockers, sell_blockers, missing, evidence = [], [], [], [], []

    status = str(profile.get("status") or "").strip().lower()
    listing = _as_date(profile.get("listing_date"))
    delist = _as_date(profile.get("delist_date"))
    expiry = _as_date(terms.get("expire_date") or profile.get("expire_date"))

    if not profile:
        missing.append("可转债基础档案")
        blockers.append("缺少可验证的证券基础档案，禁止实盘买入")
    else:
        evidence.append("bond_profile")
        if status == "delisted" or (delist and delist <= today):
            blockers.append("证券档案已标记退市/摘牌，禁止交易")
            sell_blockers.append("证券档案已标记退市/摘牌，禁止交易")
        elif status not in ("active", "delisted"):
            missing.append("证券存续状态")
        if listing and listing > today:
            blockers.append(f"证券尚未上市（上市日期 {listing.isoformat()}）")
            sell_blockers.append(f"证券尚未上市（上市日期 {listing.isoformat()}）")
        elif not listing:
            missing.append("上市日期")

    if expiry:
        evidence.append("expire_date")
        days = (expiry - today).days
        if days < 0:
            blockers.append(f"已超过债券到期日 {expiry.isoformat()}，需核实兑付/摘牌状态")
            sell_blockers.append(f"已超过债券到期日 {expiry.isoformat()}，需核实兑付/摘牌状态")
        elif days <= 30:
            alerts.append({"level": "critical", "code": "maturity_30d",
                           "message": f"距离到期仅 {days} 天（{expiry.isoformat()}）"})
        elif days <= 90:
            alerts.append({"level": "high", "code": "maturity_90d",
                           "message": f"距离到期 {days} 天（{expiry.isoformat()}）"})
    else:
        missing.append("债券到期日")

    # redeem_notice_date 可能是“不强赎承诺”公告，不能据此推断强赎已生效。
    notice = _as_date(terms.get("redeem_notice_date"))
    if notice:
        alerts.append({"level": "review", "code": "redeem_notice",
                       "message": f"条款数据存在赎回相关公告日 {notice.isoformat()}，需核对公告原文"})
        evidence.append("redeem_notice_date")

    if event_feed_complete:
        evidence.append("bond_profile_event_history")
        if not events:
            alerts.append({"level": "info", "code": "no_current_events",
                           "message": "公告事件源已确认覆盖完整，当前未检出有效事件"})
    else:
        missing.append("交易所公告事件历史完整性（强赎/回售/停复牌/最后交易日）")
        alerts.append({"level": "review", "code": "event_feed_incomplete",
                       "message": "公告事件采集尚未声明覆盖完整；即使当前没有事件记录，也不能据此认定无风险"})

    for event in events:
        event_type = _status(event.get("event_type"))
        event_status = _status(event.get("event_status"))
        label = EVENT_LABELS.get(event_type, event_type or "未知事件")
        effective = _as_date(event.get("effective_date"))
        last_trade = _as_date(event.get("last_trade_date"))
        redemption = _as_date(event.get("redemption_date"))
        active = event_status in ACTIVE_STATUSES
        inactive = event_status in INACTIVE_STATUSES

        if not event_status:
            alerts.append({"level": "review", "code": "event_status_unknown",
                           "message": f"{label}事件状态未知，需人工核对公告"})
            if event_type in ("forced_redemption", "redeem", "redemption", "delist", "maturity", "suspension"):
                blockers.append(f"存在状态未知的{label}关键事件，核验前禁止新增买入")
        elif not active and not inactive:
            alerts.append({"level": "review", "code": "event_status_unrecognized",
                           "message": f"{label}事件状态“{event.get('event_status')}”无法识别，未自动判定"})
            if event_type in ("forced_redemption", "redeem", "redemption", "delist", "maturity", "suspension"):
                blockers.append(f"存在状态无法识别的{label}关键事件，核验前禁止新增买入")

        if inactive:
            continue
        if event_type in ("forced_redemption", "redeem", "redemption") and active:
            when = last_trade or effective or redemption
            if when and when > today:
                blockers.append(f"{label}事件处于有效/待执行状态，最后交易/生效日期 {when.isoformat()}；禁止新增买入")
            elif when == today:
                blockers.append(f"{label}事件进入最后交易/生效日期 {when.isoformat()}；禁止新增买入")
            elif when and when < today:
                blockers.append(f"{label}最后交易/生效日期 {when.isoformat()} 已过，禁止继续交易")
                sell_blockers.append(f"{label}最后交易/生效日期 {when.isoformat()} 已过，禁止继续交易")
            else:
                blockers.append(f"有效{label}事件缺少最后交易/生效/赎回日期，核验前禁止新增买入")
                alerts.append({"level": "high", "code": "redemption_event",
                               "message": f"存在{label}事件记录，日期或状态需核验"})
        if event_type in ("delist", "maturity") and active:
            blockers.append(f"存在有效的{label}事件，禁止交易")
            sell_blockers.append(f"存在有效的{label}事件，禁止交易")
        if event_type == "suspension" and active:
            blockers.append("存在有效停牌事件，禁止下单")
            sell_blockers.append("存在有效停牌事件，禁止下单")
        if event_type == "resale" and active:
            when = effective or last_trade or redemption
            alerts.append({"level": "high", "code": "resale_event",
                           "message": f"存在回售事件，相关日期 {when.isoformat() if when else '未知'}；请核对回售申报期和条款"})
        if event_type == "rating" and active:
            alerts.append({"level": "high", "code": "rating_event",
                           "message": "存在信用评级事件，需核对评级结果及展望"})

    unique_blockers = list(dict.fromkeys(blockers))
    coverage_total = 4
    coverage_known = len(evidence)
    coverage = round(min(coverage_known / coverage_total, 1.0), 2)
    hard_block = bool(unique_blockers)
    return {
        "code": str(profile.get("code") or terms.get("code") or ""),
        "as_of": today.isoformat(),
        "status": "blocked" if hard_block else ("review_required" if missing or alerts else "clear"),
        "hard_block": hard_block,
        "block_buy": (
            hard_block or not event_feed_complete
            or any(item in missing for item in ("证券存续状态", "上市日期", "债券到期日"))
        ),
        "block_sell": bool(sell_blockers),
        "coverage": coverage,
        "evidence_sources": evidence,
        "missing_fields": missing,
        "blockers": unique_blockers,
        "alerts": alerts,
        "event_count": len(events),
        "event_feed_complete": bool(event_feed_complete),
        "warnings": [
            "规则只依据已观测档案和公告记录；没有事件记录不代表没有风险。",
            "强赎价格触发比例不等于交易所累计交易日条件已满足。",
            "回售、赎回和停复牌的最终状态应以交易所及发行人正式公告为准。",
        ],
    }


def load_bond_lifecycle(code, as_of=None):
    """从项目 SQLite 读取已观测档案、条款和事件，再执行纯规则分析。"""
    from . import store

    conn = store.connect()
    profile = {}
    terms = {}
    events = []
    try:
        profile_cols = {row[1] for row in conn.execute("PRAGMA table_info(bond_profile)")}
        if profile_cols:
            cursor = conn.execute("SELECT * FROM bond_profile WHERE code=?", (code,))
            row = cursor.fetchone()
            if row:
                profile = dict(zip([column[0] for column in cursor.description], row))
        term_cols = {row[1] for row in conn.execute("PRAGMA table_info(bond_terms)")}
        if term_cols:
            cursor = conn.execute("SELECT * FROM bond_terms WHERE code=?", (code,))
            row = cursor.fetchone()
            if row:
                terms = dict(zip([column[0] for column in cursor.description], row))
        event_cols = {row[1] for row in conn.execute(
            "PRAGMA table_info(bond_profile_event_history)")}
        if event_cols:
            rows = conn.execute(
                """SELECT event_type,event_status,announced_date,effective_date,
                          last_trade_date,redemption_date,observed_at,source,raw_json
                   FROM bond_profile_event_history
                   WHERE code=? ORDER BY observed_at DESC,id DESC LIMIT 100""",
                (code,),
            ).fetchall()
            names = ("event_type", "event_status", "announced_date", "effective_date",
                     "last_trade_date", "redemption_date", "observed_at", "source", "raw_json")
            # Keep the newest observation per event type/status to avoid duplicate alerts.
            seen = set()
            for row in rows:
                item = dict(zip(names, row))
                key = (item["event_type"], item["event_status"])
                if key not in seen:
                    seen.add(key)
                    events.append(item)
    except Exception:
        # Missing tables are represented as missing evidence, never as a clean bill of health.
        pass
    return evaluate_bond_lifecycle(profile, terms, events, as_of=as_of)
