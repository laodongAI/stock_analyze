# -*- coding: utf-8 -*-
"""实盘模拟每日绩效报告；只汇总已记录成交，不把缺失资金口径伪装成收益率。"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any

from . import fusion_live, store


def ensure_schema() -> None:
    conn = store.connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fusion_paper_daily_report (
            report_date TEXT PRIMARY KEY,
            generated_at TEXT NOT NULL,
            report_json TEXT NOT NULL
        )
    """)
    conn.commit()


def record_equity_snapshots() -> dict[str, Any]:
    """记录策略模拟账户权益快照；行情不完整的账户不写入虚假权益。"""
    ensure_schema()
    conn = store.connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fusion_paper_equity_snapshot (
            snapshot_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            strategy_version INTEGER NOT NULL,
            captured_at TEXT NOT NULL,
            initial_cash REAL NOT NULL,
            cash_balance REAL NOT NULL,
            market_value REAL NOT NULL,
            equity REAL NOT NULL,
            realized_pnl REAL NOT NULL,
            unrealized_pnl REAL NOT NULL,
            UNIQUE(account_id,captured_at)
        )
    """)
    conn.commit()
    from . import paper_methods
    accounts = paper_methods.list_accounts().get("accounts", [])
    captured_at = store._exchange_local_datetime().isoformat()
    saved = 0
    skipped = []
    for account in accounts:
        if account.get("equity") is None or account.get("market_value") is None:
            skipped.append(account.get("account_id"))
            continue
        snapshot_id = __import__("uuid").uuid5(
            __import__("uuid").NAMESPACE_URL,
            f"{account.get('account_id')}:{captured_at}",
        ).hex
        conn.execute(
            """INSERT OR IGNORE INTO fusion_paper_equity_snapshot
               (snapshot_id,account_id,strategy_id,strategy_version,captured_at,
                initial_cash,cash_balance,market_value,equity,realized_pnl,unrealized_pnl)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (snapshot_id, account["account_id"], account["strategy_id"],
             int(account["strategy_version"]), captured_at,
             float(account["initial_cash"]), float(account["cash_balance"]),
             float(account["market_value"]), float(account["equity"]),
             float(account.get("realized_pnl") or 0),
             float(account.get("unrealized_pnl") or 0)),
        )
        saved += 1
    conn.commit()
    return {"captured_at": captured_at, "saved_accounts": saved,
            "skipped_accounts": skipped, "account_count": len(accounts)}


def generate_daily_report(report_date: str | date | None = None,
                          capital_base: float | None = None) -> dict[str, Any]:
    """生成/更新单日报告；capital_base未明确配置时收益率保持null。"""
    ensure_schema()
    day = (date.fromisoformat(str(report_date)[:10]) if report_date
           else store._exchange_local_datetime().date())
    day_text = day.isoformat()
    conn = store.connect()
    events = conn.execute(
        """SELECT event_type,code,strategy_id,strategy_version,occurred_at,
                  price,quantity,pnl,reason,payload_json,market_regime
           FROM fusion_paper_event WHERE date(occurred_at,'+8 hours')=?
           ORDER BY occurred_at""",
        (day_text,),
    ).fetchall()
    exits = [row for row in events if row[0] == "exit" and row[7] is not None]
    reason_counts: dict[tuple[str, str], int] = {}
    for row in events:
        event_type = str(row[0])
        reason = str(row[8] or "").strip()
        if event_type in ("risk_reject", "no_fill", "signal", "risk_warning") and reason:
            key = (event_type, reason)
            reason_counts[key] = reason_counts.get(key, 0) + 1
    decision_reasons = [
        {"event_type": event_type, "reason": reason, "count": count}
        for (event_type, reason), count in sorted(
            reason_counts.items(), key=lambda item: item[1], reverse=True
        )[:20]
    ]
    realized = sum(float(row[7]) for row in exits)
    wins = sum(1 for row in exits if float(row[7]) > 0)
    losses = sum(1 for row in exits if float(row[7]) < 0)
    gross_profit = sum(float(row[7]) for row in exits if float(row[7]) > 0)
    gross_loss = abs(sum(float(row[7]) for row in exits if float(row[7]) < 0))
    winning_pnls = [float(row[7]) for row in exits if float(row[7]) > 0]
    losing_pnls = [float(row[7]) for row in exits if float(row[7]) < 0]
    cumulative_pnl = 0.0
    peak_pnl = 0.0
    max_realized_drawdown = 0.0
    for row in exits:
        cumulative_pnl += float(row[7])
        peak_pnl = max(peak_pnl, cumulative_pnl)
        max_realized_drawdown = max(max_realized_drawdown, peak_pnl - cumulative_pnl)

    fill_costs = conn.execute(
        """SELECT f.price,f.quantity,f.fee,f.slippage
           FROM fusion_paper_fill f
           JOIN fusion_paper_order o ON o.order_id=f.order_id
           WHERE date(f.bar_at,'+8 hours')=?""",
        (day_text,),
    ).fetchall()
    total_fees = sum(float(row[2] or 0) for row in fill_costs)
    estimated_slippage_cost = sum(
        abs(float(row[0]) * int(row[1]) * float(row[3] or 0))
        for row in fill_costs
    )
    by_bond: dict[str, float] = {}
    by_strategy: dict[str, dict[str, Any]] = {}
    by_strategy_regime: dict[str, dict[str, Any]] = {}
    for row in exits:
        code, strategy_id, version, pnl = str(row[1]), str(row[2]), int(row[3]), float(row[7])
        regime = str(row[10] or "unknown")
        by_bond[code] = by_bond.get(code, 0.0) + pnl
        key = f"{strategy_id}@{version}"
        item = by_strategy.setdefault(key, {"strategy_id": strategy_id,
            "strategy_version": version, "trades": 0, "realized_pnl": 0.0,
            "wins": 0, "losses": 0})
        item["trades"] += 1
        item["realized_pnl"] += pnl
        item["wins"] += int(pnl > 0)
        item["losses"] += int(pnl < 0)
        regime_key = f"{key}:{regime}"
        regime_item = by_strategy_regime.setdefault(regime_key, {
            "strategy_id": strategy_id, "strategy_version": version,
            "market_regime": regime, "trades": 0, "realized_pnl": 0.0,
            "wins": 0, "losses": 0,
        })
        regime_item["trades"] += 1
        regime_item["realized_pnl"] += pnl
        regime_item["wins"] += int(pnl > 0)
        regime_item["losses"] += int(pnl < 0)

    positions = fusion_live.list_paper_positions()["positions"]
    open_positions = [item for item in positions if item.get("status") == "open"]
    unrealized_values = [float(item["unrealized_pnl"]) for item in open_positions
                         if item.get("unrealized_pnl") is not None]
    unrealized = sum(unrealized_values) if len(unrealized_values) == len(open_positions) else None
    capital = float(capital_base) if capital_base is not None else None
    capital_source = "manual" if capital_base is not None else None
    if capital is None:
        try:
            from . import paper_methods
            active_accounts = []
            for item in paper_methods.list_accounts()["accounts"]:
                has_daily_activity = conn.execute(
                    """SELECT 1 FROM fusion_paper_event
                       WHERE strategy_id=? AND strategy_version=?
                         AND substr(occurred_at,1,10)=? LIMIT 1""",
                    (item["strategy_id"], item["strategy_version"], day_text),
                ).fetchone() is not None
                if item.get("enabled") or item.get("position_count", 0) > 0 or has_daily_activity:
                    active_accounts.append(item)
            active_capital = sum(float(item["initial_cash"]) for item in active_accounts)
            if active_capital > 0:
                capital = active_capital
                capital_source = "active_strategy_accounts"
        except Exception:
            capital = None
    if capital is not None and capital <= 0:
        raise ValueError("报告资金基数必须大于0")

    equity_curve: list[dict[str, Any]] = []
    account_equity_return_pct = None
    account_daily_return_pct = None
    account_max_drawdown = None
    account_max_drawdown_pct = None
    equity_snapshot_count = 0
    equity_coverage = 0.0
    try:
        snapshot_rows = conn.execute(
            """SELECT account_id,captured_at,initial_cash,equity
               FROM fusion_paper_equity_snapshot
               WHERE substr(captured_at,1,10)=?
               ORDER BY captured_at,account_id""",
            (day_text,),
        ).fetchall()
        equity_snapshot_count = len(snapshot_rows)
        grouped: dict[str, dict[str, Any]] = {}
        initial_by_account: dict[str, float] = {}
        for account_id, captured_at, initial_cash, equity in snapshot_rows:
            point = grouped.setdefault(str(captured_at), {"equity": 0.0, "accounts": set()})
            point["equity"] += float(equity)
            point["accounts"].add(str(account_id))
            initial_by_account[str(account_id)] = float(initial_cash)
        try:
            from . import paper_methods
            expected_accounts = len(paper_methods.list_accounts().get("accounts", []))
        except Exception:
            expected_accounts = 0
        if expected_accounts <= 0:
            expected_accounts = max((len(item["accounts"]) for item in grouped.values()), default=0)
        latest_stamp = max(grouped) if grouped else None
        latest_observed = len(grouped[latest_stamp]["accounts"]) if latest_stamp else 0
        equity_coverage = round(min(1.0, latest_observed / expected_accounts), 4) if expected_accounts else 0.0
        # 仅使用同一采样时点覆盖全部策略模拟账户的完整组合快照，避免缺失行情账户被当作零市值。
        complete_points = [
            (stamp, values) for stamp, values in sorted(grouped.items())
            if expected_accounts > 0 and len(values["accounts"]) == expected_accounts
        ]
        equity_curve = [
            {"captured_at": stamp, "equity": round(float(values["equity"]), 4),
             "account_count": len(values["accounts"])}
            for stamp, values in complete_points
        ]
        if equity_curve:
            initial_equity = sum(initial_by_account.values())
            latest_equity = float(equity_curve[-1]["equity"])
            if initial_equity > 0:
                account_equity_return_pct = round((latest_equity / initial_equity - 1) * 100, 4)
                previous_rows = conn.execute(
                    """SELECT s.account_id,s.equity
                       FROM fusion_paper_equity_snapshot s
                       WHERE substr(s.captured_at,1,10) < ?
                         AND s.captured_at=(
                           SELECT MAX(p.captured_at) FROM fusion_paper_equity_snapshot p
                           WHERE p.account_id=s.account_id AND substr(p.captured_at,1,10) < ?
                         )""",
                    (day_text, day_text),
                ).fetchall()
                previous_by_account = {str(row[0]): float(row[1]) for row in previous_rows}
                day_start_equity = sum(
                    previous_by_account.get(account_id, initial_cash)
                    for account_id, initial_cash in initial_by_account.items()
                )
                if day_start_equity > 0:
                    account_daily_return_pct = round((latest_equity / day_start_equity - 1) * 100, 4)
            peak_equity = 0.0
            max_dd = 0.0
            max_dd_pct = 0.0
            for point in equity_curve:
                current_equity = float(point["equity"])
                peak_equity = max(peak_equity, current_equity)
                drawdown = max(0.0, peak_equity - current_equity)
                drawdown_pct = drawdown / peak_equity * 100 if peak_equity > 0 else 0.0
                max_dd = max(max_dd, drawdown)
                max_dd_pct = max(max_dd_pct, drawdown_pct)
            account_max_drawdown = round(max_dd, 4)
            account_max_drawdown_pct = round(max_dd_pct, 4)
    except Exception:
        # 历史库尚未创建权益快照表或历史数据不存在时，明确返回不可用，不伪造权益曲线。
        equity_curve = []

    exchange_now = store._exchange_local_datetime()
    report_is_final = day < exchange_now.date() or (
        day == exchange_now.date() and (exchange_now.hour, exchange_now.minute) >= (15, 5))
    watchlist_review = None
    if report_is_final:
        try:
            run_row = conn.execute(
                """SELECT run_id FROM paper_monitor_watchlist_run
                   WHERE date(as_of,'+8 hours')=?
                   ORDER BY created_at DESC LIMIT 1""",
                (day_text,),
            ).fetchone()
            if run_row:
                from . import paper_watchlist
                watchlist_review = paper_watchlist.review_watchlist_run(
                    str(run_row[0]), candidate_limit=30
                )
        except Exception:
            # 复盘数据尚未积累或快照表不存在时不影响收益报告生成。
            watchlist_review = None
    report = {
        "report_date": day_text,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "is_final": report_is_final,
        "report_state": "final" if report_is_final else "provisional",
        "event_counts": {},
        "decision_reasons": decision_reasons,
        "watchlist_review": watchlist_review,
        "untraded_reasons": [item for item in decision_reasons
                             if item["event_type"] in ("risk_reject", "no_fill")],
        "trade_count": len(exits),
        "win_count": wins,
        "loss_count": losses,
        "win_rate": round(wins / len(exits), 4) if exits else None,
        "avg_trade_pnl": round(realized / len(exits), 4) if exits else None,
        "profit_loss_ratio": round(gross_profit / gross_loss, 4) if gross_loss > 0 else None,
        "average_win": round(sum(winning_pnls) / len(winning_pnls), 4) if winning_pnls else None,
        "average_loss": round(sum(losing_pnls) / len(losing_pnls), 4) if losing_pnls else None,
        "realized_intraday_max_drawdown": round(max_realized_drawdown, 4),
        "realized_intraday_max_drawdown_pct": (
            round(max_realized_drawdown / capital * 100, 4) if capital else None
        ),
        "fees_total": round(total_fees, 4),
        "estimated_slippage_cost": round(estimated_slippage_cost, 4),
        "fill_count": len(fill_costs),
        "realized_pnl": round(realized, 4),
        "unrealized_pnl": round(unrealized, 4) if unrealized is not None else None,
        "unrealized_complete": unrealized is not None,
        "capital_base": capital,
        "capital_base_source": capital_source,
        "return_pct": None,
        "realized_return_pct": round(realized / capital * 100, 4) if capital else None,
        "account_equity_return_pct": account_equity_return_pct,
        "account_daily_return_pct": account_daily_return_pct,
        "account_max_drawdown": account_max_drawdown,
        "account_max_drawdown_pct": account_max_drawdown_pct,
        "equity_snapshot_count": equity_snapshot_count,
        "equity_snapshot_coverage": equity_coverage,
        "equity_curve": equity_curve,
        "equity_data_quality": (
            "complete" if equity_curve and equity_coverage >= 1.0 else
            "partial" if equity_curve else "not_available"
        ),
        "return_note": (
            "旧字段return_pct保留为空；账户日收益率、累计权益收益率和最大回撤以完整权益快照计算，覆盖不完整时不作完整组合结论"
            if equity_curve else
            "账户权益快照尚未形成完整采样；已实现收益率需单独配置资金基数"
        ),
        "bond_contributions": [
            {"code": code, "realized_pnl": round(pnl, 4)}
            for code, pnl in sorted(by_bond.items(), key=lambda item: item[1], reverse=True)
        ],
        "strategy_versions": [
            {**item, "realized_pnl": round(item["realized_pnl"], 4),
             "win_rate": round(item["wins"] / item["trades"], 4) if item["trades"] else None}
            for item in sorted(by_strategy.values(),
                               key=lambda item: item["realized_pnl"], reverse=True)
        ],
        "strategy_regime_performance": [
            {**item, "realized_pnl": round(item["realized_pnl"], 4),
             "win_rate": round(item["wins"] / item["trades"], 4) if item["trades"] else None}
            for item in sorted(by_strategy_regime.values(),
                               key=lambda item: (item["strategy_id"], item["strategy_version"], item["market_regime"]))
        ],
        "open_positions": len(open_positions),
        "stale_open_quotes": sum(1 for item in open_positions if item.get("quote_stale")),
        "missing_open_quotes": sum(1 for item in open_positions if item.get("last_price") is None),
        "data_quality": ("no_open_positions" if not open_positions else
                         "complete" if unrealized is not None else "partial_open_quote"),
    }
    for row in events:
        report["event_counts"][str(row[0])] = report["event_counts"].get(str(row[0]), 0) + 1
    conn.execute(
        """INSERT OR REPLACE INTO fusion_paper_daily_report
           (report_date,generated_at,report_json) VALUES (?,?,?)""",
        (day_text, report["generated_at"], json.dumps(report, ensure_ascii=False, default=str)),
    )
    conn.commit()
    return report


def get_daily_report(report_date: str | date | None = None) -> dict[str, Any]:
    ensure_schema()
    day = str(report_date)[:10] if report_date else store._exchange_local_datetime().date().isoformat()
    row = store.connect().execute(
        "SELECT report_json FROM fusion_paper_daily_report WHERE report_date=?", (day,)
    ).fetchone()
    if row:
        try:
            saved = json.loads(row[0])
            if saved.get("is_final"):
                return saved
            generated_at = datetime.fromisoformat(str(saved.get("generated_at") or "").replace("Z", "+00:00"))
            if generated_at.tzinfo is None:
                generated_at = generated_at.replace(tzinfo=timezone.utc)
            age_seconds = (datetime.now(timezone.utc) - generated_at.astimezone(timezone.utc)).total_seconds()
            if 0 <= age_seconds < 60:
                return saved
        except (TypeError, ValueError):
            pass
    return generate_daily_report(day)


def generate_daily_report_if_missing(report_date: str | date) -> dict[str, Any]:
    ensure_schema()
    day = str(report_date)[:10]
    row = store.connect().execute(
        "SELECT report_json FROM fusion_paper_daily_report WHERE report_date=?", (day,)
    ).fetchone()
    if row:
        try:
            saved = json.loads(row[0])
            if saved.get("is_final"):
                return saved
        except (TypeError, ValueError):
            pass
    return generate_daily_report(day)


def list_daily_reports(limit: int = 30) -> dict[str, Any]:
    ensure_schema()
    limit = max(1, min(int(limit), 180))
    rows = store.connect().execute(
        "SELECT report_json FROM fusion_paper_daily_report ORDER BY report_date DESC LIMIT ?",
        (limit,),
    ).fetchall()
    reports = []
    for row in rows:
        try:
            reports.append(json.loads(row[0]))
        except (TypeError, ValueError):
            continue
    return {"reports": reports}
