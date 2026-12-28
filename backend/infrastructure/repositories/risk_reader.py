"""Pinned, read-only ledger views. Do not initialize databases on a risk query."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from application.services.risk_advisor import RiskAccountNotFound
from domains.market.bond_event_dates import split_historical_events
from backend.strategy_v2.application.errors import BuyReservationError
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from stock_analysis import em_sync


@contextmanager
def snapshot(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield db


def rows(db, sql, *args):
    return [dict(row) for row in db.execute(sql, args)]


class RiskReader:
    def __init__(self, store, strategy, market):
        self.store, self.strategy, self.market = store, strategy, market

    def accounts(self):
        accounts, unavailable = [], []
        for ledger, path, query in (
            ("live_account", self.store, "SELECT 'eastmoney', '东方财富' FROM em_account LIMIT 1"),
            ("manual_paper", self.store, "SELECT account_id,account_name FROM fusion_manual_account ORDER BY created_at DESC"),
            ("v2_paper", self.strategy, "SELECT account_id,name FROM paper_accounts ORDER BY created_at DESC"),
        ):
            try:
                with snapshot(path) as db:
                    accounts.extend({"ledger_type": ledger, "account_id": key, "name": name}
                                    for key, name in db.execute(query))
            except sqlite3.Error:
                unavailable.append(ledger)
        return {"accounts": accounts, "unavailable": unavailable}

    def read(self, ledger, account_id, target=None):
        path = self.strategy if ledger == "v2_paper" else self.store
        with snapshot(path) as db:
            data = {"live_account": self._live, "manual_paper": self._manual,
                    "v2_paper": self._v2}[ledger](db, account_id)
        codes = {p["code"] for p in data["positions"] + data["orders"]}
        if target:
            codes.add(target)
        data["market"] = self._market(codes)
        return data

    @staticmethod
    def _live(db, key):
        account = em_sync.latest_account(connection=db)
        if key != "eastmoney" or not account:
            raise RiskAccountNotFound
        positions = [
            dict(code=p["code"], name=p["name"], quantity=p["num"], cost=p["cost"],
                 mark=p["last"], as_of=p["updated_at"], available=p["avail"])
            for p in em_sync.list_positions(connection=db) if p["num"] != 0
        ]
        return dict(account=account, positions=positions, orders=[])

    @staticmethod
    def _manual(db, key):
        account = db.execute("""SELECT available_cash,frozen_cash,updated_at,status
            FROM fusion_manual_account WHERE account_id=?""", (key,)).fetchone()
        if not account:
            raise RiskAccountNotFound
        positions = rows(db, """SELECT code,quantity,average_cost cost,last_price mark,updated_at as_of
            FROM fusion_manual_position WHERE account_id=? AND quantity<>0 ORDER BY code""", key)
        order_table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_manual_order'"
        ).fetchone() is not None
        order_columns = (
            {row[1] for row in db.execute("PRAGMA table_info(fusion_manual_order)")}
            if order_table_exists else set()
        )
        reserved_quantity_expr = (
            "reserved_quantity" if "reserved_quantity" in order_columns
            else "NULL AS reserved_quantity"
        )
        orders = rows(db, f"""SELECT code,side,limit_price,stop_price,requested_quantity,filled_quantity,
            requested_quantity-filled_quantity remaining,reserved_cash,{reserved_quantity_expr},status,updated_at
            FROM fusion_manual_order WHERE account_id=? AND
            (status IS NULL OR status NOT IN ('filled','cancelled','expired','rejected')
             OR reserved_cash IS NULL OR ABS(reserved_cash)>0.000001) ORDER BY created_at""", key) if order_table_exists else []
        # Only active SELL orders freeze shares. If the schema lacks reservation
        # evidence, do not silently treat a missing reservation as zero.
        active_sell_orders = {}
        for order in orders:
            if (order.get("side") == "SELL"
                    and order.get("status") in {"pending", "partial"}):
                active_sell_orders.setdefault(order["code"], []).append(order.get("reserved_quantity"))
        for position in positions:
            reservations = active_sell_orders.get(position["code"], [])
            if not order_table_exists:
                available = None
            elif not reservations:
                available = int(position["quantity"])
            elif all(value is not None for value in reservations):
                reserved = sum(int(value or 0) for value in reservations)
                available = max(0, int(position["quantity"]) - reserved)
            else:
                available = None
            position["available"] = available
            position["frozen_quantity"] = (
                int(position["quantity"]) - available if available is not None else None
            )
        stops = {}
        stop_table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_manual_stop'"
        ).fetchone() is not None
        if stop_table_exists:
            join_order = (
                "LEFT JOIN fusion_manual_order o ON o.order_id=s.parent_order_id "
                "AND o.account_id=s.account_id AND o.code=s.code AND o.side='BUY'"
                if order_table_exists else
                "LEFT JOIN (SELECT NULL order_id,NULL limit_price,NULL filled_quantity) o "
                "ON o.order_id=s.parent_order_id"
            )
            stop_sql = f"""SELECT s.code,s.status,s.requested_quantity,s.filled_quantity,
                s.stop_price,o.limit_price,o.filled_quantity
                FROM fusion_manual_stop s {join_order}
                WHERE s.account_id=? AND (s.status IS NULL OR s.status NOT IN ('filled','cancelled'))"""
            for row in db.execute(stop_sql, (key,)):
                stops.setdefault(row[0], []).append(row[1:])
        return dict(account=dict(account), positions=positions, orders=orders, stops=stops)

    @staticmethod
    def _v2(db, key):
        account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (key,)).fetchone()
        if not account:
            raise RiskAccountNotFound
        positions = rows(db, """SELECT symbol code,quantity,average_price cost,
            quantity-frozen_quantity available FROM paper_positions
            WHERE account_id=? AND quantity<>0 ORDER BY symbol""", key)
        orders = rows(db, """SELECT symbol code,side,limit_price,remaining_quantity remaining,
            reserved_cash,status,created_at FROM paper_orders WHERE account_id=?
            AND (status NOT IN ('cancelled','expired','filled') OR reserved_cash<>0)
            ORDER BY created_at""", key)
        try:
            reserves = SQLitePaperAccountRepository._buy_reservations(db, account)
        except BuyReservationError as exc:
            raise ValueError(str(exc)) from exc
        return dict(account=dict(account), positions=positions, orders=orders, reserves=reserves)

    def _market(self, codes):
        # Missing partitions must not hide the other evidence or the account itself.
        result = {code: {} for code in sorted(codes)}
        if not codes:
            return result
        for path, section, sql in (
            (self.market, "tick", """SELECT ts,price,name,trading_status,market_phase,best_bid,best_ask
                FROM market_tick WHERE code=? ORDER BY ts DESC LIMIT 1"""),
            (self.store, "profile", """SELECT name,stock_code,expire_date,updated_at
                FROM bond_profile WHERE code=?"""),
            (self.store, "events", """SELECT event_type,event_status,announced_date,effective_date,
                last_trade_date,redemption_date,observed_at,source FROM bond_profile_event_history
                WHERE code=? ORDER BY observed_at DESC,id DESC LIMIT 3"""),
        ):
            try:
                with snapshot(path) as db:
                    if section == "tick":
                        tick_columns = {r[1] for r in db.execute("PRAGMA table_info(market_tick)")}
                        optional_tick_fields = (
                            "chg_pct", "best_bid_size", "best_ask_size", "available_notional",
                        )
                        present = [field for field in optional_tick_fields if field in tick_columns]
                        if present:
                            sql = sql.replace("ts,price", "ts," + ",".join(present) + ",price")
                    if section == "profile" and any(r[1] == "industry" for r in db.execute("PRAGMA table_info(bond_profile)")):
                        sql = sql.replace("name,stock_code,expire_date", "name,stock_code,industry,expire_date")
                    if section == "events" and any(r[1] == "raw_json" for r in db.execute(
                            "PRAGMA table_info(bond_profile_event_history)")):
                        sql = sql.replace("observed_at,source", "observed_at,source,raw_json")
                    for code in result:
                        records = rows(db, sql, code)
                        result[code][section] = (split_historical_events(records) if section == "events"
                                                else next(iter(records), None))
            except sqlite3.Error:
                continue
        return result
