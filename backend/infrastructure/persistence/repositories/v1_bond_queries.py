"""Read repositories for V1 bond search and historical bar coverage."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from typing import Callable


class SQLiteV1BondQueryRepository:
    """Read-only bond query adapter; calendar policy is supplied by the caller."""

    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        is_trading_day: Callable[[date], bool],
        is_calendar_loaded: Callable[[], bool],
        last_trading_day: Callable[[], date],
        row_to_dict: Callable[[tuple[str, ...], tuple], dict],
    ):
        self._connection_factory = connection_factory
        self.is_trading_day = is_trading_day
        self.is_calendar_loaded = is_calendar_loaded
        self.last_trading_day = last_trading_day
        self.row_to_dict = row_to_dict

    def _conn(self):
        return self._connection_factory()

    def bond_daily_coverage_range(
        self, start_date: str, end_date: str, status: str = "active",
        codes: list[str] | None = None,
    ) -> dict:
        """Check each expected trading date using only locally persisted bond bars."""
        status = (status or "active").strip().lower()
        if status not in ("active", "delisted", "all"):
            raise ValueError("标的状态仅支持 active、delisted、all")
        try:
            start = date.fromisoformat(str(start_date))
            end = date.fromisoformat(str(end_date))
        except (TypeError, ValueError) as exc:
            raise ValueError("回测区间必须使用 YYYY-MM-DD 日期") from exc
        if end < start:
            raise ValueError("回测结束日期不能早于开始日期")
        if (end - start).days > 3653:
            raise ValueError("单次覆盖检查区间不能超过 10 年")

        requested = []
        for code in (codes or []):
            value = str(code).strip()
            if not re.fullmatch(r"\d{6}", value):
                raise ValueError(f"非法转债代码：{value}")
            if value not in requested:
                requested.append(value)
        if len(requested) > 1000:
            raise ValueError("单次最多检查 1000 只转债")

        status_clause = "" if status == "all" else "WHERE status = ?"
        params = () if status == "all" else (status,)
        universe_sql = """
          WITH bond_rows AS (
            SELECT p.code,p.name,p.status FROM bond_profile p
            UNION ALL
            SELECT u.code,u.name,'active' FROM universe u
             LEFT JOIN bond_profile p ON p.code=u.code WHERE p.code IS NULL
          )
          SELECT code,name,status FROM bond_rows
        """
        eligible = self._conn().execute(
            universe_sql + " " + status_clause, params
        ).fetchall()
        eligible_map = {
            str(row[0]): {"code": str(row[0]), "name": row[1], "status": row[2]}
            for row in eligible
        }
        unknown = [code for code in requested if code not in eligible_map]
        selected = requested if requested else sorted(eligible_map)
        selected = [code for code in selected if code in eligible_map]
        if len(selected) > 1000:
            raise ValueError("当前标的池超过 1000 只，请先缩小范围")

        trading_days = []
        cursor = start
        while cursor <= end:
            if self.is_trading_day(cursor):
                trading_days.append(cursor.isoformat())
            cursor += timedelta(days=1)
        if not trading_days:
            raise ValueError("所选区间没有可检查的交易日")

        actual = {}
        for offset in range(0, len(selected), 500):
            chunk = selected[offset:offset + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn().execute(
                "SELECT code,date FROM daily_bar WHERE asset='bond' AND date>=? AND date<=? "
                f"AND code IN ({placeholders})",
                (start.isoformat(), end.isoformat(), *chunk),
            ).fetchall()
            for code, day in rows:
                actual.setdefault(str(code), set()).add(str(day))

        expected_set = set(trading_days)
        items = []
        for code in selected:
            days = actual.get(code, set()) & expected_set
            missing_days = [day for day in trading_days if day not in days]
            items.append({
                **eligible_map[code], "expected_bars": len(trading_days),
                "actual_bars": len(days), "missing_bars": len(missing_days),
                "first_bar_date": min(days) if days else None,
                "last_bar_date": max(days) if days else None,
                "complete": not missing_days, "missing_dates": missing_days[:30],
            })
        expected = len(selected) * len(trading_days)
        actual_count = sum(item["actual_bars"] for item in items)
        calendar_loaded = self.is_calendar_loaded()
        return {
            "status": status, "start_date": start.isoformat(),
            "end_date": end.isoformat(), "calendar_loaded": calendar_loaded,
            "calendar_note": None if calendar_loaded else
                "交易所日历未加载，当前按周末过滤工作日；节假日/调休口径可能不完整",
            "trading_days": len(trading_days), "total": len(selected),
            "expected_bars": expected, "actual_bars": actual_count,
            "missing_bars": max(0, expected - actual_count),
            "coverage_pct": round(actual_count / expected * 100, 2) if expected else 0.0,
            "complete_codes": sum(item["complete"] for item in items),
            "incomplete_codes": sum(not item["complete"] for item in items),
            "unknown_codes": unknown, "items": items,
        }

    def search_bond_profiles(
        self, q: str = "", status: str = "active",
        page: int = 1, page_size: int = 50,
    ) -> dict:
        q = (q or "").strip()
        status = (status or "active").strip().lower()
        if status not in ("active", "delisted", "all"):
            raise ValueError("标的状态仅支持 active、delisted、all")
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 100))
        clauses, params = [], []
        if status != "all":
            clauses.append("status = ?")
            params.append(status)
        if q:
            clauses.append("(code LIKE ? OR name LIKE ? OR stock_code LIKE ? OR stock_name LIKE ?)")
            like = f"%{q}%"
            params.extend([like] * 4)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        cte = """
          WITH bond_rows AS (
            SELECT p.code, COALESCE(NULLIF(p.name,''),u.name) AS name, p.status,
                   p.listing_date, p.delist_date, p.expire_date, p.rating,
                   p.issue_scale, p.coupon_ir, COALESCE(p.convert_price,u.convert_price) AS convert_price,
                   COALESCE(NULLIF(p.stock_code,''),u.stock_code) AS stock_code,
                   COALESCE(NULLIF(p.stock_name,''),u.stock_name) AS stock_name,
                   COALESCE(NULLIF(p.industry,''),u.industry) AS industry
              FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
            UNION ALL
            SELECT u.code, u.name, 'active', NULL, NULL, NULL, NULL,
                   NULL, NULL, u.convert_price, u.stock_code, u.stock_name, u.industry
              FROM universe u LEFT JOIN bond_profile p ON p.code=u.code
             WHERE p.code IS NULL
          )
        """
        connection = self._conn()
        total = connection.execute(
            cte + "SELECT COUNT(*) FROM bond_rows" + where, params
        ).fetchone()[0]
        rows = connection.execute(
            cte + "SELECT code,name,status,listing_date,delist_date,expire_date,rating,"
            "issue_scale,coupon_ir,convert_price,stock_code,stock_name,industry "
            "FROM bond_rows" + where +
            " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, "
            "COALESCE(listing_date,'') DESC, code LIMIT ? OFFSET ?",
            (*params, page_size, (page - 1) * page_size),
        ).fetchall()
        columns = (
            "code", "name", "status", "listing_date", "delist_date", "expire_date",
            "rating", "issue_scale", "coupon_ir", "convert_price",
            "stock_code", "stock_name", "industry",
        )
        return {
            "rows": [self.row_to_dict(columns, row) for row in rows],
            "total": int(total), "page": page, "page_size": page_size,
        }

    def bond_daily_coverage(self, status: str = "active") -> dict:
        status = (status or "active").strip().lower()
        if status not in ("active", "delisted", "all"):
            raise ValueError("标的状态仅支持 active、delisted、all")
        status_clause = "" if status == "all" else "WHERE status = ?"
        params = () if status == "all" else (status,)
        sql = f"""
          WITH bond_rows AS (
            SELECT p.code, COALESCE(NULLIF(p.name,''),u.name) AS name, p.status
              FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
            UNION ALL
            SELECT u.code, u.name, 'active'
              FROM universe u LEFT JOIN bond_profile p ON p.code=u.code
             WHERE p.code IS NULL
          ),
          coverage AS (
            SELECT code, COUNT(*) AS bars, MIN(date) AS first_bar_date, MAX(date) AS last_bar_date
              FROM daily_bar WHERE asset='bond' GROUP BY code
          )
          SELECT b.code,b.name,b.status,COALESCE(c.bars,0),c.first_bar_date,c.last_bar_date
            FROM bond_rows b LEFT JOIN coverage c ON c.code=b.code
            {status_clause}
           ORDER BY CASE b.status WHEN 'active' THEN 0 ELSE 1 END,b.code
        """
        rows = self._conn().execute(sql, params).fetchall()
        as_of = self.last_trading_day().isoformat()
        items = [{
            "code": code, "name": name, "status": bond_status,
            "bars": int(bars or 0), "first_bar_date": first_date,
            "last_bar_date": last_date, "has_data": bool(bars),
            "fresh": bool(last_date and str(last_date) >= as_of),
        } for code, name, bond_status, bars, first_date, last_date in rows]
        total = len(items)
        covered = sum(item["has_data"] for item in items)
        fresh = sum(item["fresh"] for item in items)
        return {
            "status": status, "as_of": as_of, "total": total,
            "covered": covered, "missing": total - covered,
            "fresh": fresh, "stale": covered - fresh,
            "coverage_pct": round(covered / total * 100, 2) if total else 0.0,
            "items": items,
        }


__all__ = ["SQLiteV1BondQueryRepository"]
