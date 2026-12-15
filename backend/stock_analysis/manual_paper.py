# -*- coding: utf-8 -*-
"""独立手动模拟账户的委托、冻结资金和本地Bar撮合。"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
import pandas as pd

from . import store
from .fusion_live import ensure_schema, _finite
from .config import BOND_COST
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository


def _aware(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("Asia/Shanghai") if stamp.tzinfo is None else stamp


def list_orders(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual order queries."""
    return ManualPaperLedgerRepository.list_orders(account_id, limit)


def create_order(account_id: str, code: str, side: str, limit_price: float,
                 quantity: int, signal_at: str, expires_at: str, reason: str = "",
                 stop_price: float | None = None) -> dict:
    """Compatibility entry point for the atomic Infrastructure order reservation."""
    return ManualPaperLedgerRepository.create_order(
        account_id, code, side, limit_price, quantity, signal_at, expires_at,
        reason, stop_price,
    )


def cancel_order(order_id: str) -> dict:
    """Compatibility entry point for Repository-backed cancel and cash release."""
    return ManualPaperLedgerRepository.cancel_order(order_id)


def match_pending(account_id: str | None = None, period: str = "15",
                  max_participation: float = 0.05) -> dict:
    """只从本地沉淀Bar撮合；不接受前端传入行情，严格禁止信号Bar成交。"""
    ensure_schema()
    if period not in ("1","5","15"): raise ValueError("撮合周期仅支持1/5/15分钟")
    participation=_finite(max_participation,"成交量参与率",0.0001)
    if participation>0.2: raise ValueError("成交量参与率不能超过20%")
    conn=store.connect()
    # 先处理已存在的保护止损，确保触发止损优先于同一轮普通卖单撮合。
    stop_before=_match_stop_losses(conn,period,participation)
    sql="""SELECT order_id,account_id,code,side,limit_price,requested_quantity,
        filled_quantity,reserved_cash,reserved_quantity,signal_at,expires_at,stop_price
        FROM fusion_manual_order WHERE status IN ('pending','partial')"""
    args=[]
    if account_id: sql+=" AND account_id=?"; args.append(account_id)
    orders=conn.execute(sql+" ORDER BY signal_at",args).fetchall()
    fills=[]; no_fill=[]; expired=[]
    for row in orders:
        oid,aid,code,side,limit,requested,filled,reserve,reserve_qty,signal_at,expires_at,stop_price=row
        signal_ts,expiry_ts=_aware(signal_at),_aware(expires_at)
        if pd.Timestamp.now(tz="UTC")>expiry_ts.tz_convert("UTC"):
            cancel_order(oid)
            conn.execute("UPDATE fusion_manual_order SET status='expired' WHERE order_id=?",(oid,)); conn.commit()
            expired.append(oid); continue
        bars=store.load_minute("bond",str(code),period)
        if bars is None or bars.empty:
            no_fill.append({"order_id":oid,"reason":"本地没有可用分钟Bar"}); continue
        times=pd.to_datetime(bars["datetime"])
        if times.dt.tz is None: times=times.dt.tz_localize("Asia/Shanghai")
        last=conn.execute("SELECT MAX(bar_at) FROM fusion_manual_fill WHERE order_id=?",(oid,)).fetchone()[0]
        cursor=_aware(last) if last else signal_ts
        mask=(times>cursor)&(times<=expiry_ts)
        remaining=int(requested)-int(filled)
        for idx,bar in bars.loc[mask].iterrows():
            bar_ts=_aware(bar["datetime"])
            if bar_ts<=signal_ts: continue
            # 买入已部分成交后，若后续Bar先触及保护价，不允许继续补买；
            # 交由止损撮合器处理该Bar，避免历史顺序上“先止损、后继续买入”。
            if side=="BUY" and int(filled)>0 and stop_price is not None and float(bar["low"])<=float(stop_price):
                no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),
                                "reason":"部分买入后已触及保护止损，停止剩余买入"})
                break
            metadata={k:bar.get(k) for k in ("volume_source","volume_unit","volume_mode","volume_period")}
            trusted=store.validate_minute_volume_metadata(metadata,period)
            if not trusted.get("trusted"):
                no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),"reason":trusted.get("reason","成交量口径不可信")}); continue
            volume=_finite(bar.get("volume"),"Bar成交量")
            cap=int(volume*participation)*10
            qty=min(remaining,cap)//10*10
            if qty<10: continue
            op,hi,lo=float(bar["open"]),float(bar["high"]),float(bar["low"])
            if side=="BUY":
                if lo>float(limit): continue
                base_px=min(op,float(limit))
                px=min(base_px*(1+BOND_COST.slippage),float(limit))
            else:
                if hi<float(limit): continue
                base_px=max(op,float(limit))
                px=max(base_px*(1-BOND_COST.slippage),float(limit))
            gross=px*qty
            fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
            now=datetime.now(timezone.utc).isoformat()
            fill_id=uuid.uuid4().hex
            try:
                conn.execute("BEGIN IMMEDIATE")
                current=conn.execute("SELECT filled_quantity,reserved_cash,reserved_quantity,status FROM fusion_manual_order WHERE order_id=?",(oid,)).fetchone()
                if not current or current[3] not in ("pending","partial"): conn.rollback(); break
                old_filled,old_reserve,old_res_qty,_=current
                left=int(requested)-int(old_filled); qty=min(qty,left)//10*10
                if qty<10: conn.rollback(); break
                gross=px*qty; fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
                if side=="BUY":
                    reserve_part=float(old_reserve)*qty/max(left,1); actual=gross+fee
                    if actual>reserve_part+0.02:
                        conn.rollback(); no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),"reason":"冻结资金不足以覆盖成交"}); break
                    conn.execute("""UPDATE fusion_manual_account SET frozen_cash=MAX(0,frozen_cash-?),
                        available_cash=available_cash+?-?,updated_at=? WHERE account_id=?""",(reserve_part,reserve_part,actual,now,aid))
                    pos=conn.execute("SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",(aid,code)).fetchone()
                    if pos:
                        pid,pqty,avg,old_fee=pos; new_qty=int(pqty)+qty
                        new_avg=(float(avg)*int(pqty)+px*qty)/new_qty
                        conn.execute("UPDATE fusion_manual_position SET quantity=?,average_cost=?,entry_fee=entry_fee+?,last_price=?,updated_at=? WHERE position_id=?",(new_qty,new_avg,fee,px,now,pid))
                    else:
                        pid=uuid.uuid4().hex
                        conn.execute("""INSERT INTO fusion_manual_position
                            (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,realized_pnl,opened_at,updated_at)
                            VALUES (?,?,?,?,?,?,?,0,?,?)""",(pid,aid,code,qty,px,fee,px,bar_ts.isoformat(),now))
                    stop_price_row=conn.execute(
                        "SELECT stop_price FROM fusion_manual_order WHERE order_id=?", (oid,)
                    ).fetchone()
                    if stop_price_row and stop_price_row[0] is not None:
                        stop_row=conn.execute(
                            "SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id=?", (oid,)
                        ).fetchone()
                        if stop_row:
                            conn.execute("""UPDATE fusion_manual_stop SET requested_quantity=requested_quantity+?,
                                last_checked_at=?,updated_at=? WHERE stop_id=?""",
                                (qty,bar_ts.isoformat(),now,stop_row[0]))
                        else:
                            conn.execute("""INSERT INTO fusion_manual_stop
                                (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                                 filled_quantity,status,last_checked_at,created_at,updated_at)
                                VALUES (?,?,?,?,?,?,0,'active',?,?,?)""",
                                (uuid.uuid4().hex,oid,aid,code,float(stop_price_row[0]),qty,bar_ts.isoformat(),now,now))
                else:
                    pos=conn.execute("SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",(aid,code)).fetchone()
                    if not pos or int(pos[1])<qty:
                        conn.rollback(); no_fill.append({"order_id":oid,"reason":"持仓不足，拒绝卖出成交"}); break
                    pid,pqty,avg,entry_fee=pos; allocated=float(entry_fee)*qty/int(pqty)
                    pnl=gross-fee-float(avg)*qty-allocated
                    conn.execute("UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?",(qty,allocated,px,pnl,now,pid))
                    conn.execute("UPDATE fusion_manual_account SET available_cash=available_cash+?,realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?",(gross-fee,pnl,now,aid))
                    # Stop protection quantities are reduced FIFO in the same sell-fill transaction.
                    from infrastructure.repositories.manual_paper_stop_protection import (
                        ManualPaperStopProtectionRepository,
                    )
                    ManualPaperStopProtectionRepository().reduce_active_stops_fifo(
                        conn, aid, code, qty, now
                    )
                conn.execute("""INSERT INTO fusion_manual_fill
                    (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
                    VALUES (?,?,?,?,?,?,?,?)""",(fill_id,oid,bar_ts.isoformat(),px,qty,fee,BOND_COST.slippage,now))
                new_filled=int(old_filled)+qty
                new_reserve=max(0.0,float(old_reserve)-(reserve_part if side=="BUY" else 0.0))
                new_res_qty=max(0,int(old_res_qty)-(qty if side=="SELL" else 0))
                status="filled" if new_filled>=int(requested) else "partial"
                conn.execute("""UPDATE fusion_manual_order SET filled_quantity=?,reserved_cash=?,
                    reserved_quantity=?,status=?,updated_at=? WHERE order_id=?""",(new_filled,new_reserve,new_res_qty,status,now,oid))
                conn.commit()
                fills.append({"order_id":oid,"fill_id":fill_id,"code":code,"side":side,
                    "bar_at":bar_ts.isoformat(),"price":px,"quantity":qty,"fee":fee})
                filled=new_filled
                remaining=int(requested)-new_filled
                if remaining<=0: break
            except Exception:
                conn.rollback(); raise
    stop_after=_match_stop_losses(conn,period,participation)
    stop_result={
        "fills":stop_before["fills"]+stop_after["fills"],
        "triggered":stop_before["triggered"]+stop_after["triggered"],
        "warnings":stop_before["warnings"]+stop_after["warnings"],
        "filled_count":stop_before["filled_count"]+stop_after["filled_count"],
        "triggered_count":stop_before["triggered_count"]+stop_after["triggered_count"],
    }
    return {"fills":fills,"stop_loss":stop_result,"no_fill":no_fill,"expired":expired,
            "filled_count":len(fills),"expired_count":len(expired),
            "stop_filled_count":stop_result["filled_count"]}


def _match_stop_losses(conn, period: str, participation: float) -> dict:
    """监控买入成交后的保护止损；触价后按本地Bar与成交量上限模拟卖出。"""
    stops=conn.execute(
        """SELECT stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                  filled_quantity,status,last_checked_at
           FROM fusion_manual_stop WHERE status IN ('active','triggered')
           ORDER BY created_at"""
    ).fetchall()
    stop_fills=[]; triggered=[]; warnings=[]
    for row in stops:
        stop_id,parent_id,aid,code,stop_price,requested,filled,status,last_checked=row
        bars=store.load_minute("bond",str(code),period)
        if bars is None or bars.empty:
            warnings.append({"stop_id":stop_id,"reason":"本地无分钟Bar，止损无法判断"})
            continue
        times=pd.to_datetime(bars["datetime"])
        if times.dt.tz is None:
            times=times.dt.tz_localize("Asia/Shanghai")
        cursor=_aware(last_checked) if last_checked else None
        candidates=bars.loc[times>cursor] if cursor is not None else bars
        for _,bar in candidates.iterrows():
            bar_ts=_aware(bar["datetime"])
            op=float(bar["open"]); lo=float(bar["low"])
            is_triggered=status=="triggered" or lo<=float(stop_price)
            if not is_triggered:
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            if status!="triggered":
                status="triggered"
                triggered.append({"stop_id":stop_id,"code":code,"stop_price":float(stop_price),
                                  "triggered_at":bar_ts.isoformat()})
                # 止损优先于尚未成交的普通卖单，释放其冻结数量，防止重复卖出。
                pending=conn.execute(
                    """SELECT order_id,reserved_quantity FROM fusion_manual_order
                       WHERE account_id=? AND code=? AND side='SELL' AND status IN ('pending','partial')""",
                    (aid,code),
                ).fetchall()
                for order_id,reserved in pending:
                    conn.execute(
                        "UPDATE fusion_manual_order SET status='cancelled',reserved_quantity=0,updated_at=? WHERE order_id=?",
                        (datetime.now(timezone.utc).isoformat(),order_id),
                    )
                conn.execute(
                    "UPDATE fusion_manual_stop SET status='triggered',triggered_at=?,last_checked_at=?,updated_at=? WHERE stop_id=?",
                    (bar_ts.isoformat(),bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id),
                )
                conn.commit()
            # 保护止损触发后，撤销关联买单尚未成交的余量并释放冻结资金。
            parent=conn.execute(
                "SELECT side,status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
                (parent_id,),
            ).fetchone()
            if parent and parent[0]=="BUY" and parent[1] in ("pending","partial"):
                release=max(0.0,float(parent[2] or 0))
                now_cancel=datetime.now(timezone.utc).isoformat()
                if release>0:
                    conn.execute(
                        """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                           frozen_cash=MAX(0,frozen_cash-?),updated_at=? WHERE account_id=?""",
                        (release,release,now_cancel,aid),
                    )
                conn.execute(
                    """UPDATE fusion_manual_order SET status='cancelled',reserved_cash=0,
                       updated_at=? WHERE order_id=?""",
                    (now_cancel,parent_id),
                )
                conn.commit()
            metadata={k:bar.get(k) for k in ("volume_source","volume_unit","volume_mode","volume_period")}
            trusted=store.validate_minute_volume_metadata(metadata,period)
            if not trusted.get("trusted"):
                warnings.append({"stop_id":stop_id,"bar_at":bar_ts.isoformat(),
                                 "reason":trusted.get("reason","成交量口径不可信")})
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            volume=_finite(bar.get("volume"),"止损Bar成交量")
            cap=int(volume*participation)*10
            position=conn.execute(
                "SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",
                (aid,code),
            ).fetchone()
            if not position or int(position[1])<=0:
                conn.execute("UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                break
            available=int(position[1])
            qty=min(int(requested)-int(filled),cap,available)//10*10
            if qty<10:
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            # 跳空低开按开盘价止损；普通跌破按止损价，另扣除不利滑点。
            base_px=min(op,float(stop_price))
            px=max(0.001,base_px*(1-BOND_COST.slippage))
            gross=px*qty
            fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
            now=datetime.now(timezone.utc).isoformat()
            pid,pqty,avg,entry_fee=position
            allocated=float(entry_fee)*qty/int(pqty)
            pnl=gross-fee-float(avg)*qty-allocated
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,
                       last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                    (qty,allocated,px,pnl,now,pid),
                )
                conn.execute(
                    "UPDATE fusion_manual_account SET available_cash=available_cash+?,realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?",
                    (gross-fee,pnl,now,aid),
                )
                conn.execute(
                    """INSERT INTO fusion_manual_stop_fill
                       (fill_id,stop_id,bar_at,price,quantity,fee,slippage,created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (uuid.uuid4().hex,stop_id,bar_ts.isoformat(),px,qty,fee,BOND_COST.slippage,now),
                )
                new_filled=int(filled)+qty
                new_status="filled" if new_filled>=int(requested) else "triggered"
                conn.execute(
                    """UPDATE fusion_manual_stop SET filled_quantity=?,status=?,last_checked_at=?,updated_at=?
                       WHERE stop_id=?""",
                    (new_filled,new_status,bar_ts.isoformat(),now,stop_id),
                )
                conn.commit()
                filled=new_filled; status=new_status; last_checked=bar_ts.isoformat()
                stop_fills.append({"stop_id":stop_id,"parent_order_id":parent_id,"code":code,
                    "side":"SELL","bar_at":bar_ts.isoformat(),"price":px,"quantity":qty,
                    "fee":fee,"stop_loss":True})
                if status=="filled": break
            except Exception:
                conn.rollback()
                raise
    return {"fills":stop_fills,"triggered":triggered,"warnings":warnings,
            "filled_count":len(stop_fills),"triggered_count":len(triggered)}


def list_fills(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual fill queries."""
    return ManualPaperLedgerRepository.list_fills(account_id, limit)
