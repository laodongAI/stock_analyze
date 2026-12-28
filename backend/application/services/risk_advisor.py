"""Read-only diagnostics. A report is never an order admission or a guard transition."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from domains.trading.account_risk import assess_account
from domains.trading.manual_paper_risk import assess_manual_buy_risk, manual_reservations
from domains.trading.order_risk import as_decimal

SHANGHAI = timezone(timedelta(hours=8))
PRIORITY = ("ALLOW", "WARN", "CONFIRM", "BLOCK", "DATA_UNAVAILABLE", "SUSPEND")
MAX_AGE_SECONDS = 180


def fresh(value, now):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=SHANGHAI)
        return 0 <= (now - stamp).total_seconds() <= MAX_AGE_SECONDS
    except (TypeError, ValueError):
        return False


class RiskAccountNotFound(LookupError):
    """The explicit ledger does not contain this account."""


class RiskAdvisor:
    def __init__(self, reader, commission, slippage, market_health=None):
        self.reader = reader
        self.market_health = market_health
        self.cost = dict(commission_rate=commission, slippage_rate=slippage)

    def assess(self, ledger, key, intent=None):
        if intent and ledger != "manual_paper":
            raise ValueError("仅手动模拟账户支持买入试算")
        target = intent["code"] if intent else None
        data = self.reader.read(ledger, key, target)
        now = datetime.now(SHANGHAI)
        account, positions, orders = data["account"], data["positions"], data["orders"]
        results = []

        def issue(rule, reason, action, source, actual=None, threshold=None, code=None,
                  decision="DATA_UNAVAILABLE", as_of=None):
            results.append(dict(rule_id=rule, decision=decision, reason=reason, action=action,
                                source=source, actual=actual, threshold=threshold, code=code, as_of=as_of))

        health_snapshot = self.market_health.snapshot() if self.market_health else None
        health_components = {
            row["component_id"]: row["status"]
            for row in (health_snapshot or {}).get("components", [])
        }
        required_health = ("index_399006_15m", "index_399006_daily", "market_tick")
        market_data_blocked = any(
            health_components.get(component) != "HEALTHY"
            for component in required_health
        )
        if market_data_blocked:
            issue(
                "MARKET_DATA_HEALTH",
                "创业板指数15分钟/日线或全市场实时行情链路未通过健康门禁，禁止新增风险",
                "检查数据源、Bar完成状态和异常日志；恢复并补数后重新评估",
                "market_data_health",
                {key: health_components.get(key, "UNKNOWN") for key in required_health},
                "15m与daily均为HEALTHY",
                decision="DATA_UNAVAILABLE",
            )

        live = ledger == "live_account"
        manual = ledger == "manual_paper"
        self._check_market(data["market"], now, issue)
        held = Decimal(0)
        for p in positions:
            code = p["code"]
            info = data["market"][code]
            tick = info.get("tick") or {}
            profile = info.get("profile") or {}
            p["name"] = profile.get("name") or tick.get("name") or p.get("name")
            p["stock_code"] = profile.get("stock_code")
            p["industry"] = profile.get("industry")
            p["profile_as_of"] = profile.get("updated_at")
            if ledger == "v2_paper":
                p.update(mark=tick.get("price"), as_of=tick.get("ts"))
            if type(p["quantity"]) is not int or p["quantity"] <= 0:
                raise ValueError("持仓数量异常")
            if not fresh(p.get("as_of"), now):
                issue("POSITION_TIME", "持仓估值时间过旧、缺失或异常", "刷新持仓和价格后再评估",
                      ledger, p.get("as_of"), "不超过 180 秒", code, as_of=p.get("as_of"))
            try:
                mark = as_decimal(p.get("mark"), "估值")
                if mark <= 0:
                    raise ValueError
                p["value"] = float(mark * p["quantity"])
                if held is not None:
                    held += mark * p["quantity"]
            except ValueError:
                held = None
                p.update(mark=None, value=None)
                issue("MARK", "缺少有效估值", "补齐持仓价格，不能用成本价替代", ledger, code=code)
            if not manual:
                issue("STOP_UNKNOWN", "没有可核验的止损保护记录", "核对原委托和剩余保护数量",
                      ledger, code=code)

        trial = None
        if live:
            as_of = account["ts"]
            equity = as_decimal(account["total"], "总资产")
            available = as_decimal(account["avail"], "可用资金")
            value = as_decimal(account["market_value"], "持仓市值")
            if equity <= 0 or min(available, value) < 0:
                raise ValueError("券商资金快照异常")
            if not fresh(as_of, now):
                issue("ACCOUNT_TIME", "券商资金快照已过期或时间异常", "前往东方财富同步后刷新",
                      "em_account", as_of, "不超过 180 秒", as_of=as_of)
            if (held is None or abs(value - held) > Decimal("0.01")
                    or any(p["as_of"] != as_of for p in positions)):
                issue("BROKER_RECONCILIATION", "持仓明细和资金快照未对齐", "核对市值及同步批次",
                      "em_position / em_account", str(held) if held is not None else None, str(value))
            issue("BROKER_ORDERS", "券商在途委托与冻结金额未核实", "在券商客户端核对未成交委托",
                  "em_account", as_of=as_of)
            frozen = exposure = None
        else:
            as_of = account.get("updated_at") if manual else now.isoformat()
            frozen = as_decimal(account["frozen_cash"], "冻结资金")
            available = (as_decimal(account["available_cash"], "可用资金") if manual
                         else as_decimal(account["cash"], "账户资金") - frozen)
            value = held
            reserves = data.get("reserves", {})
            if manual:
                for order in orders:
                    if order["side"] == "BUY":
                        symbol = order["code"]
                        reserves[symbol] = reserves.get(symbol, Decimal(0)) + as_decimal(
                            order["reserved_cash"], "订单预留")
            equity = exposure = None
            try:
                summary = assess_account(
                    cash=account["available_cash"] if manual else account["cash"],
                    cash_includes_frozen=not manual, frozen_cash=frozen, reservations=reserves,
                    position_value=value, symbol_value=0, symbol="portfolio")
                equity, exposure, available = summary.equity, summary.total_exposure, summary.available_cash
            except ValueError as exc:
                issue("BALANCE", str(exc), "核对估值、冻结和在途买单", ledger)
            if manual:
                trial = self._manual_checks(data, intent, issue)

        for p in positions:
            p["weight_pct"] = (p["value"] * 100 / float(equity)
                               if equity and p["value"] is not None else None)
            # Backward-compatible alias; both fields are percentage points (77.62 means 77.62%).
            p["weight"] = p["weight_pct"]
            # Canonical position P/L and protective distance are calculated server-side.
            mark = None
            try:
                mark = as_decimal(p.get("mark"), "估值")
                cost = as_decimal(p.get("cost"), "成本")
                quantity = Decimal(p["quantity"])
                if mark <= 0 or cost <= 0:
                    raise ValueError("无有效估值或成本")
                p["unrealized_pnl_amount"] = float((mark - cost) * quantity)
                p["unrealized_pnl_pct"] = float((mark / cost - Decimal(1)) * 100)
            except (ValueError, TypeError):
                p["unrealized_pnl_amount"] = None
                p["unrealized_pnl_pct"] = None
            try:
                stops = [as_decimal(value, "保护价") for value in (p.get("stops") or [])]
                p["stop_distance_pct"] = (
                    float((mark - max(stops)) * 100 / mark)
                    if stops and mark is not None and mark > 0 else None
                )
            except (ValueError, TypeError):
                p["stop_distance_pct"] = None
        positions.sort(key=lambda p: p["value"] or 0, reverse=True)

        # Aggregate convertible-bond exposure by underlying stock and industry.
        # These are bond market-value exposures, not look-through equity exposures.
        known_value = sum(Decimal(str(p["value"])) for p in positions if p.get("value") is not None)
        stock_groups, industry_groups = {}, {}
        unmapped_stock_value = Decimal(0)
        unmapped_industry_value = Decimal(0)
        unknown_value_count = sum(1 for p in positions if p.get("value") is None)
        for p in positions:
            amount = Decimal(str(p["value"])) if p.get("value") is not None else None
            if amount is None:
                continue
            stock_code = str(p.get("stock_code") or "").strip()
            industry = str(p.get("industry") or "").strip()
            if stock_code:
                group = stock_groups.setdefault(stock_code, {
                    "stock_code": stock_code, "industry": industry or None,
                    "value": Decimal(0), "bond_codes": [], "profile_as_of": p.get("profile_as_of"),
                    "mapping_conflict": False,
                })
                group["value"] += amount
                group["bond_codes"].append(p["code"])
                if industry and group["industry"] and industry != group["industry"]:
                    group["mapping_conflict"] = True
                elif industry and not group["industry"]:
                    group["industry"] = industry
                if not group["profile_as_of"] or (p.get("profile_as_of") and p["profile_as_of"] > group["profile_as_of"]):
                    group["profile_as_of"] = p.get("profile_as_of")
            else:
                unmapped_stock_value += amount
            if industry:
                group = industry_groups.setdefault(industry, {
                    "industry": industry, "value": Decimal(0), "stock_codes": [], "bond_codes": [],
                })
                group["value"] += amount
                if stock_code and stock_code not in group["stock_codes"]:
                    group["stock_codes"].append(stock_code)
                group["bond_codes"].append(p["code"])
            else:
                unmapped_industry_value += amount

        def exposure_rows(groups, key):
            output = []
            for group in groups.values():
                row = {**group, "value": float(group["value"]),
                       "weight_pct": float(group["value"] * 100 / equity)
                       if equity and group["value"] is not None else None}
                row[key] = group[key]
                output.append(row)
            return sorted(output, key=lambda row: row["value"], reverse=True)

        stock_mapping_conflict = any(group["mapping_conflict"] for group in stock_groups.values())
        stock_coverage = (float((known_value - unmapped_stock_value) * 100 / known_value)
                          if known_value > 0 else (100.0 if not positions else None))
        industry_coverage = (float((known_value - unmapped_industry_value) * 100 / known_value)
                             if known_value > 0 else (100.0 if not positions else None))
        risk_dimensions = {
            "basis": "convertible_bond_market_value_grouped_by_current_underlying_profile",
            "as_of": now.isoformat(),
            "stock": {
                "status": "UNKNOWN" if unknown_value_count else ("PARTIAL" if unmapped_stock_value or stock_mapping_conflict else "COMPLETE"),
                "coverage_pct": stock_coverage,
                "mapped_value": float(known_value - unmapped_stock_value),
                "unmapped_value": float(unmapped_stock_value),
                "groups": exposure_rows(stock_groups, "stock_code"),
            },
            "industry": {
                "status": "UNKNOWN" if unknown_value_count else ("PARTIAL" if unmapped_industry_value else "COMPLETE"),
                "coverage_pct": industry_coverage,
                "mapped_value": float(known_value - unmapped_industry_value),
                "unmapped_value": float(unmapped_industry_value),
                "groups": exposure_rows(industry_groups, "industry"),
            },
            "unknown_value_positions": unknown_value_count,
        }
        if positions and (unmapped_stock_value > 0 or unmapped_industry_value > 0
                           or unknown_value_count or stock_mapping_conflict):
            issue("UNDERLYING_MAPPING", "部分持仓缺少可核验的正股/行业映射，或同一正股映射存在冲突",
                  "补齐转债正股代码和行业档案；未知或冲突部分不得视为分散风险",
                  "bond_profile", {
                      "unmapped_stock_value": float(unmapped_stock_value),
                      "unmapped_industry_value": float(unmapped_industry_value),
                      "unknown_value_positions": unknown_value_count,
                      "stock_mapping_conflict": stock_mapping_conflict,
                  }, "全部有效持仓映射完整且无冲突", decision="DATA_UNAVAILABLE")

        if not results:
            issue("SCOPE", "本次只核对账本余额和预留", "输入标的进行买入试算，交易资格仍需单独核验"
                  if manual else "运行策略前核对行情及执行状态", ledger, decision="WARN")
        results.sort(key=lambda r: -PRIORITY.index(r["decision"]))
        return dict(assessment_id=uuid4().hex, ledger_type=ledger, account_id=key,
                    assessed_at=now.isoformat(), as_of=as_of, decision=results[0]["decision"],
                    execution_authorized=False, guard=None, rule_results=results,
                    entry_permission="BLOCKED_DATA" if market_data_blocked else "NOT_GRANTED",
                    market_data_health=health_snapshot,
                    metrics=dict(equity=equity, available_cash=available, frozen_cash=frozen,
                                 position_value=value, exposure=exposure, day_pnl=account.get("day_pnl"),
                                 stock_mapping_coverage_pct=stock_coverage,
                                 industry_mapping_coverage_pct=industry_coverage),
                    risk_dimensions=risk_dimensions,
                    positions=positions, orders=None if live else orders, market=data["market"], trial=trial)

    @staticmethod
    def _check_market(market, now, issue):
        for code, info in market.items():
            tick = info.get("tick") or {}
            ts = tick.get("ts")
            if not fresh(ts, now):
                issue("QUOTE_TIME", "行情缺失、过期或时间异常", "更新行情后重算", "market_tick",
                      ts, "不超过 180 秒", code, as_of=ts)
            missing = [label for field, label in (("trading_status", "交易状态"), ("market_phase", "交易阶段"))
                       if not tick.get(field)]
            issue("MARKET_STATUS", "缺少" + "、".join(missing) if missing else "交易状态来源未验证",
                  "核对可信行情源和停复牌记录", "market_tick",
                  [tick.get("trading_status"), tick.get("market_phase")], "两项均需可信", code, as_of=ts)
            events = info.get("events") or []
            issue("EVENT_COVERAGE", "事件记录待核实" if events else "未核实赎回、回售和到期事件",
                  "对照正式公告核实最后交易日与赎回日", "bond_profile_event_history",
                  len(events) if "events" in info else None, "需原始公告与有效期", code,
                  as_of=events[0]["observed_at"] if events else None)
            if not tick.get("best_bid") or not tick.get("best_ask"):
                issue("LIQUIDITY", "买卖报价不完整，无法判断退出流动性", "核对盘口与可成交数量",
                      "market_tick", [tick.get("best_bid"), tick.get("best_ask")],
                      "买一 / 卖一", code, as_of=ts)
            resale = next((row for row in events if row.get("sellback_end")), None)
            if resale and resale["sellback_end"] >= now.date().isoformat():
                issue("SELLBACK_WINDOW", "回售申报窗口，不能当作强赎截止日", "复核回售、暂停转股及后续公告",
                      resale["source"], f'{resale["effective_date"]} 至 {resale["sellback_end"]}',
                      "按发行人公告核实", code, decision="WARN", as_of=resale["observed_at"])
            event = next((row for row in events if row["event_type"] == "redeem"), None)
            if event and event["redemption_date"]:
                redemption = event["redemption_date"]
                last_trade = event["last_trade_date"]
                if last_trade and last_trade[:10] > redemption[:10]:
                    issue("EVENT_CONFLICT", "最后交易日晚于赎回日，日期记录冲突", "对照原始公告核对",
                          event["source"], f"{last_trade} / {redemption}", "最后交易日不晚于赎回日",
                          code, as_of=event["observed_at"])
                if redemption[:10] >= now.date().isoformat():
                    issue("REDEMPTION", "发现赎回日期线索，尚未核实公告", "优先核对公告和实际交易截止时间",
                          event["source"], event["redemption_date"], "待人工核验", code,
                          decision="WARN", as_of=event["observed_at"])

    def _manual_checks(self, data, intent, issue):
        account = data["account"]
        active = account["status"] == "active"
        if not active:
            issue("INACTIVE", "模拟账户未启用", "核实账户状态", "fusion_manual_account",
                  account["status"], "active", decision="BLOCK")
        positions = {p["code"]: p for p in data["positions"]}
        buys = [(o["code"], o["limit_price"], o["stop_price"], o["requested_quantity"],
                 o["filled_quantity"], o["reserved_cash"], o["status"])
                for o in data["orders"] if o["side"] == "BUY"]
        codes = set(positions) | set(data["stops"]) | {o[0] for o in buys}
        if intent:
            codes.add(intent["code"])
        trial = None
        for code in sorted(codes):
            stops = data["stops"].get(code, [])
            if code in positions:
                positions[code]["stops"] = [s[3] for s in stops if s[0] == "active"]
            try:
                summary, pending, protected = manual_reservations(
                    code=code, available_cash=account["available_cash"], frozen_cash=account["frozen_cash"],
                    positions=[(p["code"], p["quantity"], p["mark"]) for p in data["positions"]],
                    orders=buys, stops=stops, **self.cost)
            except ValueError as exc:
                issue("RESERVATIONS", str(exc), "核对持仓、在途买单和止损保护", "fusion_manual_stop / order",
                      code=code)
                continue
            if code in positions:
                positions[code]["protected_risk"] = float(protected)
            if pending + protected > summary.equity * Decimal("0.02"):
                issue("USED_BUDGET", "同券已占风险超过权益的 2%", "复核在途买单和止损",
                      "manual_reservations", str(pending + protected), str(summary.equity * Decimal("0.02")),
                      code, "BLOCK")
            if not intent or code != intent["code"] or not active:
                continue
            price, qty = intent["limit_price"], intent["quantity"]
            sizing = assess_manual_buy_risk(
                equity=summary.equity, limit_price=price, stop_price=intent["stop_price"], quantity=qty,
                pending_risk=pending, protected_risk=protected, **self.cost)
            cost = price * (Decimal("1.0001") + sum(Decimal(str(v)) for v in self.cost.values()))
            cash_max = int(summary.available_cash // (cost * 10)) * 10
            trial = {**sizing, **intent, **self.cost, "cash_required": cost * qty, "cash_max": cash_max,
                     "budget_max": min(sizing["max_quantity"], cash_max)}
            if qty > sizing["max_quantity"]:
                issue("STOP_BUDGET", "预计损失超过剩余风险预算", "减少数量后重算", "assess_manual_buy_risk",
                      sizing["new_risk"], sizing["remaining_budget_before_order"], code, "BLOCK")
            if qty > cash_max:
                issue("CASH", "可用资金不足", "核实冻结金额并减少数量", "fusion_manual_account",
                      str(cost * qty), str(summary.available_cash), code, "BLOCK")
        return trial
