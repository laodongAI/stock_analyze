"""SQLite repository for V1 bond profile and observed event history.

The repository owns SQL persistence only. It deliberately preserves the legacy
schema, observed-at semantics, immutable history behavior and transaction scopes.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Callable

import sqlite3


class SQLiteV1BondProfileRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def upsert_bond_profiles(self, rows: list[dict]) -> None:
        """批量 UPSERT 转债档案（sync_bond_profiles 用）：新增即插入，已存在则
        更新档案字段——industry 不被覆盖（板块同步独立维护）。"""
        import datetime as _dt
        now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            for r in rows:
                c.execute("""
                  INSERT INTO bond_profile(code, name, status, listing_date, delist_date,
                    expire_date, rating, issue_scale, coupon_ir, convert_price,
                    stock_code, stock_name, industry, updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,COALESCE(
                    (SELECT industry FROM bond_profile WHERE code=?), NULL), ?)
                  ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name, status=excluded.status,
                    listing_date=excluded.listing_date, delist_date=excluded.delist_date,
                    expire_date=excluded.expire_date, rating=excluded.rating,
                    issue_scale=excluded.issue_scale, coupon_ir=excluded.coupon_ir,
                    convert_price=excluded.convert_price,
                    stock_code=excluded.stock_code, stock_name=excluded.stock_name,
                    updated_at=excluded.updated_at""",
                    (r["code"], r["name"], r["status"], r["listing_date"], r["delist_date"],
                     r["expire_date"], r["rating"], r["issue_scale"], r["coupon_ir"],
                     r["convert_price"], r["stock_code"], r["stock_name"],
                     r["code"], now))
                # 同步源只证明 observed_at 时刻系统看到了这些值；不推断更早的生效日期。
                profile = {
                    "code": str(r["code"]), "name": r.get("name"),
                    "status": r.get("status") or "active",
                    "listing_date": r.get("listing_date"), "delist_date": r.get("delist_date"),
                    "expire_date": r.get("expire_date"), "rating": r.get("rating"),
                    "issue_scale": r.get("issue_scale"), "coupon_ir": r.get("coupon_ir"),
                    "convert_price": r.get("convert_price"),
                    "stock_code": r.get("stock_code"), "stock_name": r.get("stock_name"),
                }
                encoded = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                import hashlib as _hashlib
                fingerprint = _hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                previous = c.execute(
                    "SELECT profile_json FROM bond_profile_history WHERE code=? "
                    "ORDER BY observed_at DESC,id DESC LIMIT 1", (profile["code"],)
                ).fetchone()
                if not previous or previous[0] != encoded:
                    previous_profile = json.loads(previous[0]) if previous else {}
                    changed = sorted(k for k, value in profile.items()
                                     if previous_profile.get(k) != value)
                    c.execute(
                        """INSERT OR IGNORE INTO bond_profile_history
                           (code,observed_at,source,profile_json,change_fields_json,fingerprint)
                           VALUES(?,?,?,?,?,?)""",
                        (profile["code"], now, "eastmoney_profile_sync", encoded,
                         json.dumps(changed, ensure_ascii=False), fingerprint),
                    )
    
    
    
    def get_current_bond_profile(self, code: str) -> dict | None:
        with self._conn() as connection:
            row = connection.execute(
                "SELECT name,status,stock_code,listing_date FROM bond_profile WHERE code=?",
                (str(code).zfill(6),),
            ).fetchone()
        if row is None:
            return None
        return {
            "name": row[0], "status": row[1],
            "stock_code": row[2], "listing_date": row[3],
        }

    def get_bond_profile_history(self, code: str, limit: int = 100) -> list[dict]:
        """返回实际观测到的档案版本；不补造历史记录。"""
        code = str(code).strip()
        if not code.isdigit() or len(code) != 6:
            raise ValueError("转债代码必须是6位数字")
        limit = max(1, min(int(limit), 500))
        rows = self._conn().execute(
            """SELECT observed_at,source,profile_json,change_fields_json
               FROM bond_profile_history WHERE code=?
               ORDER BY observed_at DESC,id DESC LIMIT ?""", (code, limit)
        ).fetchall()
        return [{"observed_at": row[0], "source": row[1],
                 "profile": json.loads(row[2]), "change_fields": json.loads(row[3])}
                for row in rows]
    
    
    def get_bond_profile_as_of(self, code: str, as_of_date: str) -> dict | None:
        """按系统观测时间返回历史档案。无历史版本时返回 None，不回退当前档案。"""
        code = str(code).strip()
        try:
            cutoff = date.fromisoformat(str(as_of_date)).isoformat() + " 23:59:59"
        except ValueError as exc:
            raise ValueError("历史日期必须使用 YYYY-MM-DD") from exc
        row = self._conn().execute(
            """SELECT observed_at,source,profile_json FROM bond_profile_history
               WHERE code=? AND observed_at<=? ORDER BY observed_at DESC,id DESC LIMIT 1""",
            (code, cutoff),
        ).fetchone()
        if not row:
            return None
        profile = json.loads(row[2])
        listing, delist = profile.get("listing_date"), profile.get("delist_date")
        if listing and listing > as_of_date:
            profile["historical_status"] = "not_listed"
        elif delist and delist <= as_of_date:
            profile["historical_status"] = "delisted"
        else:
            profile["historical_status"] = "active"
        return {"code": code, "as_of_date": as_of_date, "observed_at": row[0],
                "source": row[1], "profile": profile,
                "historical_status": profile["historical_status"],
                "historical_evidence": "observed_version"}
    
    
    def upsert_bond_profile_events(self, rows: list[dict], source: str) -> int:
        """写入强赎/赎回/回售事件公告版本；公告日期和生效日期不可混用。"""
        allowed = {"call", "redemption", "put", "resale"}
        inserted = 0
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            for item in rows:
                code = str(item.get("code") or "").strip()
                event_type = str(item.get("event_type") or "").strip().lower()
                if len(code) != 6 or not code.isdigit() or event_type not in allowed:
                    raise ValueError("事件代码或事件类型不合法")
                raw = item.get("raw") or {}
                c.execute(
                    """INSERT OR IGNORE INTO bond_profile_event_history
                       (code,event_type,event_status,announced_date,effective_date,
                        last_trade_date,redemption_date,observed_at,source,raw_json)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (code,event_type,item.get("event_status"),item.get("announced_date"),
                     item.get("effective_date"),item.get("last_trade_date"),
                     item.get("redemption_date"),now,str(source)[:120],
                     json.dumps(raw,ensure_ascii=False,sort_keys=True)),
                )
                inserted += c.execute("SELECT changes()").fetchone()[0]
        return inserted
    
    
    def get_bond_profile_events_as_of(self, code: str, as_of_date: str) -> list[dict]:
        """仅返回 as-of 当日之前已被系统观测到的事件公告版本。"""
        cutoff = date.fromisoformat(str(as_of_date)).isoformat() + " 23:59:59"
        rows = self._conn().execute(
            """SELECT event_type,event_status,announced_date,effective_date,
                      last_trade_date,redemption_date,observed_at,source,raw_json
               FROM bond_profile_event_history
               WHERE code=? AND observed_at<=? ORDER BY observed_at,id""",
            (str(code).strip(),cutoff),
        ).fetchall()
        return [{"event_type":r[0],"event_status":r[1],"announced_date":r[2],
                 "effective_date":r[3],"last_trade_date":r[4],"redemption_date":r[5],
                 "observed_at":r[6],"source":r[7],"raw":json.loads(r[8])} for r in rows]
    
    
    def update_profile_industry(self, stock_code: str, industry: str) -> None:
        """正股行业落档案表（sync_stock_industries 用）。"""
        with self._conn() as c:
            c.execute("UPDATE bond_profile SET industry=? WHERE stock_code=?",
                      (industry, stock_code))
    
    
    def upsert_industry_bulk(self, stock_industry: dict[str, str]) -> None:
        """行业映射批量落档案表（sync_stock_industries 尾部）：一次事务全量更新。"""
        with self._conn() as c:
            c.executemany(
                "UPDATE bond_profile SET industry=? WHERE stock_code=?",
                [(ind, str(code).zfill(6)) for code, ind in stock_industry.items()])
    
    
    def load_profile_industry_map(self, ) -> dict[str, str]:
        """{转债代码: 行业}（/api/bonds 板块过滤与列显示）。"""
        rows = self._conn().execute(
            "SELECT code, industry FROM bond_profile WHERE industry IS NOT NULL AND industry!=''"
        ).fetchall()
        return {r[0]: r[1] for r in rows}
    
    
    def profile_stats(self, ) -> dict:
        """档案库统计（运维/日志用）。"""
        c = self._conn()
        total = c.execute("SELECT COUNT(*) FROM bond_profile").fetchone()[0]
        active = c.execute("SELECT COUNT(*) FROM bond_profile WHERE status='active'").fetchone()[0]
        ind = c.execute(
            "SELECT COUNT(*) FROM bond_profile WHERE industry IS NOT NULL AND industry!=''"
        ).fetchone()[0]
        return {"total": total, "active": active, "delisted": total - active, "with_industry": ind}
