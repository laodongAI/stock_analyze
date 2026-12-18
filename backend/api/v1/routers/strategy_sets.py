# -*- coding: utf-8 -*-
"""策略集实时监控 API：总览、决策看板、成交流水、引擎开关、回测、版本运行配置、复盘、迭代、复盘K线。

全部为模拟账本读写；不触碰任何真实交易接口。
"""
from fastapi import APIRouter, Body, Query

from api.responses import err
from app.dependencies import get_strategy_set_replay_query_service, get_strategy_set_read_service
from stock_analysis import (strategy_set_backtest, strategy_set_evolution, strategy_set_live,
                            strategy_set_store, strategy_set_views)
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.strategy_sets")

_SOURCES = ("paper", "replay")


def _strategy_ids(body: dict) -> list[str] | None:
    """校验请求里的 strategy_ids：必须是已知的策略集（内置预设或版本库里已有）。"""
    ids = body.get("strategy_ids") or None
    if ids is None:
        return None
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise ValueError("strategy_ids 必须是字符串数组")
    from stock_analysis import strategy_set_presets
    known = set(strategy_set_presets.PRESET_BY_ID) | {v["strategy_id"] for v in strategy_set_store.list_versions()}
    unknown = sorted(set(ids) - known)
    if unknown:
        raise ValueError(f"未知策略集：{unknown}")
    return ids


@bp.post("/api/strategy/sets/migrate-v1")
def strategy_sets_migrate_v1(body: dict = Body(default=None)):
    """只读迁移V1六套预设为24项类型化资产和6套研究草稿，不启用交易。"""
    try:
        from stock_analysis.strategy_migration import migrate_strategy_sets_and_build_combinations
        result = migrate_strategy_sets_and_build_combinations()
        return {"ok": True, **result}
    except (KeyError, TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("V1策略资产迁移失败")
        return err("V1策略资产迁移失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/overview")
def strategy_sets_overview():
    """监控总览：节点时钟 + 创业板门禁 + 各策略集版本/模拟/回测摘要 + 引擎状态。"""
    try:
        engine = strategy_set_live.live_engine
        return strategy_set_views.overview(engine.status(), engine.market_gate())
    except Exception:
        log.exception("策略集总览读取失败")
        return err("策略集总览读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/board")
def strategy_sets_board():
    """决策看板：监控池内每只券在最新决策点的条件清单与判定。"""
    try:
        return strategy_set_views.board(strategy_set_live.live_engine.board_rows())
    except Exception:
        log.exception("策略集决策看板读取失败")
        return err("策略集决策看板读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/positions")
def strategy_sets_positions():
    try:
        return get_strategy_set_read_service().positions(strategy_set_live.live_engine.status())
    except Exception:
        log.exception("策略集持仓读取失败")
        return err("策略集持仓读取失败，详情见服务端日志", 500)


def _source(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if value not in _SOURCES:
        raise ValueError(f"source 只能是 {'/'.join(_SOURCES)}")
    return value


@bp.get("/api/strategy/sets/trades")
def strategy_sets_trades(source: str | None = Query(default=None),
                         strategy_id: str | None = Query(default=None),
                         version: int | None = Query(default=None, ge=1),
                         day: str | None = Query(default=None),
                         limit: int = Query(default=200, ge=1, le=2000)):
    """完整回合（一买一卖）流水：含每次建仓/离场的原因与时间点。"""
    try:
        return get_strategy_set_read_service().trades(_source(source), strategy_id, version, day, limit)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集回合读取失败")
        return err("策略集回合读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/fills")
def strategy_sets_fills(source: str | None = Query(default=None),
                        strategy_id: str | None = Query(default=None),
                        version: int | None = Query(default=None, ge=1),
                        day: str | None = Query(default=None),
                        code: str | None = Query(default=None),
                        limit: int = Query(default=300, ge=1, le=3000)):
    """逐笔成交（分批建仓的每一批）流水。"""
    try:
        rows = strategy_set_store.list_fills(_source(source), strategy_id, version, day, code, limit)
        return {"ok": True, "fills": rows}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集成交读取失败")
        return err("策略集成交读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/events")
def strategy_sets_events(source: str | None = Query(default=None),
                         strategy_id: str | None = Query(default=None),
                         version: int | None = Query(default=None, ge=1),
                         day: str | None = Query(default=None),
                         event_type: str | None = Query(default=None),
                         limit: int = Query(default=300, ge=1, le=2000)):
    """信号/拦截/未成交/选债事件——"为什么没买""为什么没成交"的原始记录。"""
    try:
        rows = strategy_set_store.list_events(_source(source), strategy_id, version, day, event_type, limit)
        return {"ok": True, "events": rows}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集事件读取失败")
        return err("策略集事件读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/sell-policies")
def strategy_sell_policies():
    """列出已保存的版本化卖出策略；不代表已接入模拟执行。"""
    try:
        from stock_analysis import strategy_repository
        rows = [row for row in strategy_repository.list_latest_definitions()
                if row.get("kind") == "sell"]
        return {"ok": True, "items": rows}
    except Exception:
        log.exception("卖出策略版本列表读取失败")
        return err("卖出策略版本列表读取失败", 500)


@bp.post("/api/strategy/sets/sell-policies")
def strategy_sell_policy_create(body: dict = Body(...)):
    """创建不可变MACD卖出策略版本，初始状态为draft。"""
    try:
        from stock_analysis import strategy_repository, strategy_sell_policy
        from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion

        strategy_id = str(body.get("strategy_id") or "").strip()
        name = str(body.get("name") or "").strip()
        if not strategy_id or not name:
            return err("strategy_id和name不能为空")
        policy = strategy_sell_policy.MacdSellPolicy.from_dict(body.get("macd_exit_policy"))
        latest = strategy_repository.get_version(strategy_id)
        if not latest or latest.get("kind") != StrategyKind.SELL.value:
            return err("请先选择策略库中已有的卖出策略资产；新规则必须继承原规则快照，不能丢失策略来源")
        latest_snapshot = dict(latest.get("snapshot") or {})
        definition = dict(latest_snapshot.get("definition") or {})
        definition["policy_schema"] = "macd_sell_policy_v1"
        definition["macd_exit_policy"] = policy.to_dict()
        next_version = int(latest["version"]) + 1
        version = StrategyVersion(
            strategy_id=strategy_id,
            version=next_version,
            kind=StrategyKind.SELL,
            lifecycle=StrategyLifecycle.DRAFT,
            definition=definition,
            parameters=dict(latest_snapshot.get("parameters") or {}),
            parent_version=int(latest["version"]),
        )
        created = strategy_repository.create_version(
            version, name, str(body.get("description") or ""),
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "创建MACD卖出策略版本"),
        )
        return {"ok": True, "item": created, "execution_enabled": False}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("MACD卖出策略版本创建失败")
        return err("MACD卖出策略版本创建失败", 500)


@bp.post("/api/strategy/runs")
def strategy_run_create(body: dict = Body(...)):
    """通过精确版本风控证据和10只选债快照门禁，创建并准备独立模拟运行实例。"""
    try:
        from stock_analysis import strategy_repository, strategy_run_lifecycle
        payload = body or {}
        combination_id = str(payload.get("combination_id") or "").strip()
        version = int(payload.get("combination_version") or 0)
        actor = str(payload.get("actor") or "operator").strip()
        if not combination_id or version < 1:
            return err("必须指定组合ID和组合版本")
        if not actor:
            return err("创建人不能为空")
        combo = strategy_repository.get_version(combination_id, version)
        if not combo or combo.get("kind") != "combination":
            return err("组合策略版本不存在")
        if not strategy_repository.has_valid_server_risk_review(combination_id, version):
            return err("当前组合版本缺少可核验的服务端风控预审报告，禁止创建运行实例")
        result = strategy_repository.create_paper_run_instance(
            combination_id, version,
            float(payload.get("initial_cash") or
                  (combo.get("snapshot", {}).get("definition", {}).get("account") or {}).get("initial_cash") or 0),
            created_by=actor,
        )
        try:
            prepared = strategy_run_lifecycle.prepare_run(result["run_id"], actor=actor)
        except Exception as prepare_error:
            # Instance/account creation and run preparation span multiple repositories.
            # Compensate all run-scoped rows if the exact-ten manifest or ledger setup fails.
            try:
                strategy_repository.rollback_paper_run_instance(result["run_id"])
            except Exception:
                # Keep the preparation failure as the causal exception while recording the
                # compensation failure explicitly; the latter may leave artifacts requiring
                # operator reconciliation and must never be silently hidden.
                log.exception("模拟运行实例补偿清理失败 run_id=%s", result["run_id"])
                raise RuntimeError(
                    f"运行准备失败且补偿清理失败，请检查运行实例 {result['run_id']}"
                ) from prepare_error
            raise
        return {"ok": True, **result, "lifecycle": prepared,
                "prepared": prepared.get("state") == "prepared", "paper_only": True}
    except (KeyError, TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("创建组合独立模拟运行实例失败")
        return err("创建组合独立模拟运行实例失败", 500)


@bp.get("/api/strategy/runs")
def strategy_runs_list(combination_id: str | None = Query(default=None)):
    try:
        from stock_analysis import strategy_repository
        from stock_analysis import strategy_run_lifecycle
        rows = strategy_repository.list_paper_run_instances(combination_id)
        for row in rows:
            row["lifecycle"] = strategy_run_lifecycle.get_run(row["run_id"])
        return {"ok": True, "items": rows, "paper_only": True}
    except Exception:
        log.exception("组合运行实例列表读取失败")
        return err("组合运行实例列表读取失败", 500)


@bp.get("/api/strategy/runs/{run_id}/market")
def strategy_run_market(run_id: str):
    """读取固定10只标的的实时tick新鲜度和有界5分钟K线；只读、不下单。"""
    try:
        from stock_analysis import strategy_run_market as market_service
        return {"ok": True, **market_service.get_run_market(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例行情读取失败")
        return err("组合运行实例行情读取失败", 500)


@bp.get("/api/strategy/runs/{run_id}/market/30m")
def strategy_run_market_30m(run_id: str):
    """读取固定10只标的的严格完整30分钟Bar；不完整Bar不进入信号判断。"""
    try:
        from stock_analysis import strategy_run_bars
        return {"ok": True, **strategy_run_bars.get_run_30m(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例30分钟K线读取失败")
        return err("组合运行实例30分钟K线读取失败", 500)


@bp.post("/api/strategy/runs/{run_id}/signals/scan")
def strategy_run_signals_scan(run_id: str, body: dict = Body(default={})):
    """对运行实例固定10只标的执行一次收盘后信号扫描；只生成幂等信号，不下单。"""
    try:
        from stock_analysis import strategy_run_signals
        return {"ok": True, **strategy_run_signals.scan_run(
            run_id, bars_limit=int((body or {}).get("bars_limit") or 600))}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例信号扫描失败")
        return err("组合运行实例信号扫描失败", 500)


@bp.get("/api/strategy/runs/{run_id}/signals")
def strategy_run_signals_list(run_id: str, limit: int = Query(default=200, ge=1, le=1000),
                              status: str | None = Query(default=None)):
    """读取该运行实例的信号记录。"""
    try:
        from stock_analysis import strategy_run_lifecycle, strategy_run_signals
        strategy_run_lifecycle.get_run(run_id)
        return {"ok": True, "run_id": run_id,
                "items": strategy_run_signals.list_signals(run_id, limit=limit, status=status),
                "paper_only": True}
    except KeyError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("组合运行实例信号列表读取失败")
        return err("组合运行实例信号列表读取失败", 500)


@bp.get("/api/strategy/runs/{run_id}/execution-audit")
def strategy_run_execution_audit(run_id: str):
    """读取固定十只转债在本地store.db中的真实行情与成交量元数据质量。"""
    try:
        from stock_analysis import strategy_run_execution
        return {"ok": True, **strategy_run_execution.audit_market_data(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例行情成交门禁审计失败")
        return err("组合运行实例行情成交门禁审计失败", 500)


@bp.post("/api/strategy/runs/{run_id}/orders/queue")
def strategy_run_orders_queue(run_id: str):
    """将已确认信号经过后端风险门禁后放入run_id独立买卖委托队列。"""
    try:
        from stock_analysis import strategy_run_execution
        return {"ok": True, **strategy_run_execution.queue_confirmed_signals(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例委托入队失败")
        return err("组合运行实例委托入队失败", 500)


@bp.post("/api/strategy/runs/{run_id}/orders/process")
def strategy_run_orders_process(run_id: str):
    """人工触发一次下一可执行5分钟Bar撮合；不启动后台循环。"""
    try:
        from stock_analysis import strategy_run_execution
        return {"ok": True, **strategy_run_execution.process_pending_orders(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例下一Bar撮合失败")
        return err("组合运行实例下一Bar撮合失败", 500)


@bp.post("/api/strategy/runs/{run_id}/orders/{order_id}/cancel")
def strategy_run_orders_cancel(run_id: str, order_id: str, body: dict = Body(default={})):
    """撤销指定运行实例内尚未完成的模拟委托。"""
    try:
        from stock_analysis import strategy_run_execution
        return {"ok": True, **strategy_run_execution.cancel_order(
            run_id, order_id, str((body or {}).get("reason") or "operator_cancel"))}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例撤单失败")
        return err("组合运行实例撤单失败", 500)


@bp.get("/api/backtest/replay-kline")
def backtest_replay_kline(code: str = Query(), start_day: str = Query(),
                          end_day: str | None = Query(default=None),
                          entry_time: str | None = Query(default=None),
                          exit_time: str | None = Query(default=None),
                          entry_price: float | None = Query(default=None),
                          exit_price: float | None = Query(default=None),
                          period: str = Query(default="5m")):
    """回测交易复盘：读取本地5分钟历史Bar，并叠加该笔回测的买卖时间与成交价。"""
    try:
        import re
        import pandas as pd
        from stock_analysis.indicators import macd, kdj, rsi
        bond_code = str(code or "").strip()
        if not re.fullmatch(r"\d{6}", bond_code):
            return err("可转债代码必须为6位数字")
        start = pd.Timestamp(start_day).normalize()
        end = pd.Timestamp(end_day or start_day).normalize()
        if end < start or (end - start).days > 30:
            return err("回测复盘日期范围无效，最多支持31个自然日")
        bars = get_strategy_set_replay_query_service().bond_five_minute_bars(bond_code)
        if bars is None or bars.empty:
            return err(f"本地没有 {bond_code} 的5分钟历史数据", 404)
        frame = bars.copy()
        frame["datetime"] = pd.to_datetime(frame["datetime"])
        frame = frame[(frame["datetime"] >= start) &
                      (frame["datetime"] < end + pd.Timedelta(days=1))].sort_values("datetime")
        if frame.empty:
            return err(f"{start.date()} 至 {end.date()} 没有 {bond_code} 的5分钟历史数据", 404)
        period = str(period or "5m").lower()
        rule = {"5m": None, "15m": "15min", "30m": "30min", "60m": "60min", "1d": "1D"}.get(period, "invalid")
        if rule == "invalid":
            return err("K线周期仅支持5m、15m、30m、60m、1d")
        if rule:
            frame = frame.set_index("datetime").resample(
                rule, origin="start_day", offset="9h30min", closed="left", label="left"
            ).agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna(
                subset=["open","high","low","close"]
            ).reset_index()
        close = frame["close"].astype(float)
        m, k, r = macd(close), kdj(frame), rsi(close, 14)
        def values(series):
            return [None if pd.isna(v) else round(float(v), 4) for v in series]
        def align_time(raw):
            if not raw:
                return ""
            target = pd.Timestamp(raw)
            index = pd.DatetimeIndex(frame["datetime"])
            pos = max(0, min(len(index) - 1, int(index.searchsorted(target, side="right") - 1)))
            return index[pos].strftime("%Y-%m-%d %H:%M:%S")
        trade_marks = [{
            "entry_time": align_time(entry_time), "exit_time": align_time(exit_time),
            "entry_price": float(entry_price or 0), "exit_price": float(exit_price or 0), "ret": 0,
        }]
        return {"ok": True, "source": "backtest", "code": bond_code, "period": period,
                "day": f"{start.date()} 至 {end.date()}",
                "times": [pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S") for v in frame["datetime"]],
                "ohlc": [[round(float(o),4),round(float(cl),4),round(float(lo),4),round(float(hi),4)]
                         for o,cl,lo,hi in zip(frame["open"],frame["close"],frame["low"],frame["high"],strict=True)],
                "volume": [round(float(v),2) for v in frame["volume"]],
                "indicators": {"ma5": values(close.rolling(5,min_periods=5).mean()),
                               "ma10": values(close.rolling(10,min_periods=10).mean()),
                               "ma20": values(close.rolling(20,min_periods=20).mean()),
                               "dif": values(m["dif"]), "dea": values(m["dea"]), "hist": values(m["hist"]),
                               "kdj_k": values(k["k"]), "kdj_d": values(k["d"]), "kdj_j": values(k["j"]),
                               "rsi": values(r)},
                "trades": trade_marks}
    except (ValueError, TypeError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("回测交易复盘K线读取失败")
        return err("回测交易复盘K线读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/runs/{run_id}/replay-kline")
def strategy_run_replay_kline(run_id: str, code: str = Query(), day: str = Query()):
    """读取指定运行实例、指定债券和交易日的历史5分钟K线及该run成交标记。"""
    try:
        import pandas as pd
        replay_queries = get_strategy_set_replay_query_service()
        from stock_analysis.indicators import macd, kdj, rsi
        import re
        bond_code = str(code or "").strip()
        if not re.fullmatch(r"\d{6}", bond_code):
            return err("可转债代码必须为6位数字")
        target = pd.Timestamp(day).normalize()
        fills = [item for item in replay_queries.run_fills(run_id, limit=2000)
                 if item.get("code") == bond_code and
                 pd.Timestamp(item.get("bar_end")).normalize() == target]
        if not fills:
            return err(f"{bond_code} 在 {target.date()} 没有该运行实例的成交记录", 404)
        bars = replay_queries.bond_five_minute_bars(bond_code)
        if bars is None or bars.empty:
            return err(f"本地没有 {bond_code} 的5分钟历史数据", 404)
        frame = bars.copy()
        frame["datetime"] = pd.to_datetime(frame["datetime"])
        frame = frame[frame["datetime"].dt.normalize() == target].sort_values("datetime")
        if frame.empty:
            return err(f"{target.date()} 没有 {bond_code} 的5分钟历史数据", 404)
        close = frame["close"].astype(float)
        m = macd(close)
        k = kdj(frame)
        r = rsi(close, 14)
        def values(series):
            return [None if pd.isna(v) else round(float(v), 4) for v in series]
        trade_marks = []
        for fill in sorted(fills, key=lambda item: (item.get("bar_end") or "", item.get("fill_id") or "")):
            at = pd.Timestamp(fill["bar_end"]).strftime("%Y-%m-%d %H:%M:%S")
            if str(fill["side"]).upper() == "BUY":
                trade_marks.append({"entry_time": at, "exit_time": "", "entry_price": fill["price"],
                                    "exit_price": 0, "ret": 0})
            else:
                trade_marks.append({"entry_time": "", "exit_time": at, "entry_price": 0,
                                    "exit_price": fill["price"], "ret": 0})
        return {"ok": True, "paper_only": True, "run_id": run_id, "code": bond_code,
                "day": str(target.date()), "times": [pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S") for v in frame["datetime"]],
                "ohlc": [[round(float(o),4),round(float(cl),4),round(float(lo),4),round(float(hi),4)]
                         for o,cl,lo,hi in zip(frame["open"],frame["close"],frame["low"],frame["high"],strict=True)],
                "volume": [round(float(v),2) for v in frame["volume"]],
                "indicators": {"ma5": values(close.rolling(5,min_periods=5).mean()),
                               "ma10": values(close.rolling(10,min_periods=10).mean()),
                               "ma20": values(close.rolling(20,min_periods=20).mean()),
                               "dif": values(m["dif"]), "dea": values(m["dea"]), "hist": values(m["hist"]),
                               "kdj_k": values(k["k"]), "kdj_d": values(k["d"]), "kdj_j": values(k["j"]),
                               "rsi": values(r)},
                "trades": trade_marks, "fill_count": len(fills)}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("运行实例复盘K线读取失败")
        return err("运行实例复盘K线读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/runs/{run_id}/ledger")
def strategy_run_ledger_detail(run_id: str):
    """读取run_id独立模拟账户、持仓、委托和成交概览。"""
    try:
        from stock_analysis import strategy_run_ledger, strategy_run_lifecycle, strategy_run_execution
        strategy_run_lifecycle.get_run(run_id)  # verify run exists
        account = strategy_run_ledger.get_account(run_id)
        recovery_audit = strategy_run_execution.audit_run_execution_state(run_id)
        return {"ok": True, "account": account, "recovery_audit": recovery_audit,
                "positions": strategy_run_ledger.list_positions(run_id),
                "orders": strategy_run_ledger.list_orders(run_id, limit=100),
                "fills": strategy_run_ledger.list_fills(run_id, limit=200),
                "events": strategy_run_ledger.list_events(run_id, limit=100),
                "execution_connected": False, "paper_only": True}
    except KeyError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例独立账本读取失败")
        return err("组合运行实例独立账本读取失败", 500)


@bp.get("/api/strategy/runs/{run_id}")
def strategy_run_detail(run_id: str):
    """组合运行实例详情：固定标的清单、生命周期事件和执行连接状态。"""
    try:
        from stock_analysis import strategy_run_lifecycle
        return {"ok": True, **strategy_run_lifecycle.get_run(run_id)}
    except KeyError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("组合运行实例详情读取失败")
        return err("组合运行实例详情读取失败", 500)


@bp.post("/api/strategy/runs/{run_id}/prepare")
def strategy_run_prepare(run_id: str, body: dict = Body(default={})):
    try:
        from stock_analysis import strategy_run_lifecycle
        return {"ok": True, **strategy_run_lifecycle.prepare_run(
            run_id, actor=str((body or {}).get("actor") or "operator"))}
    except (KeyError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例准备失败")
        return err("组合运行实例准备失败", 500)


@bp.post("/api/strategy/runs/{run_id}/start")
def strategy_run_start(run_id: str, body: dict = Body(default={})):
    """启动请求必须经过组合执行就绪门禁；未接通执行器时明确返回blocked。"""
    try:
        from stock_analysis import strategy_run_lifecycle
        result = strategy_run_lifecycle.start_run(
            run_id, actor=str((body or {}).get("actor") or "operator"))
        if not result.get("started"):
            return {"ok": False, **result}
        return {"ok": True, **result}
    except (KeyError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例启动失败")
        return err("组合运行实例启动失败", 500)


@bp.post("/api/strategy/runs/{run_id}/stop")
def strategy_run_stop(run_id: str, body: dict = Body(default={})):
    try:
        from stock_analysis import strategy_run_lifecycle
        payload = body or {}
        return {"ok": True, **strategy_run_lifecycle.stop_run(
            run_id, actor=str(payload.get("actor") or "operator"),
            reason=str(payload.get("reason") or "操作员停止"))}
    except (KeyError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("组合运行实例停止失败")
        return err("组合运行实例停止失败", 500)


@bp.post("/api/strategy/sets/engine/start")
def strategy_sets_engine_start():
    try:
        started = strategy_set_live.live_engine.start()
        return {"ok": True, "started": started, "engine": strategy_set_live.live_engine.status()}
    except Exception as exc:
        log.exception("策略集模拟引擎启动失败")
        return err(f"策略集模拟引擎启动失败：{exc}", 500)


@bp.post("/api/strategy/sets/engine/stop")
def strategy_sets_engine_stop():
    try:
        stopped = strategy_set_live.live_engine.stop()
        if not stopped:
            return err("策略集模拟引擎停止超时，请稍后重试", 500)
        return {"ok": True, "stopped": True, "engine": strategy_set_live.live_engine.status()}
    except Exception as exc:
        log.exception("策略集模拟引擎停止失败")
        return err(f"策略集模拟引擎停止失败：{exc}", 500)


@bp.post("/api/strategy/sets/backtest/run")
def strategy_sets_backtest_run(body: dict = Body(default={})):
    """启动回测（后台单飞）：可指定策略集、版本、窗口天数与标的数。"""
    body = body or {}
    try:
        ids = _strategy_ids(body)
        versions = {str(k): int(v) for k, v in (body.get("versions") or {}).items()}
        return {"ok": True, **strategy_set_backtest.run(
            strategy_ids=ids, versions=versions,
            window_days=int(body.get("window_days") or 30),
            max_codes=int(body.get("max_codes") or 60),
            trigger=str(body.get("trigger") or "manual"))}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("策略集回测启动失败")
        return err(f"策略集回测启动失败：{exc}", 500)


@bp.get("/api/strategy/sets/backtest/status")
def strategy_sets_backtest_status():
    return {"ok": True, **strategy_set_backtest.status()}


@bp.get("/api/strategy/sets/backtest/result")
def strategy_sets_backtest_result(run_id: str | None = Query(default=None)):
    try:
        record = strategy_set_backtest.result(run_id)
        if record is None:
            return err("还没有完成的策略集回测", 404)
        return {"ok": True, **record}
    except Exception:
        log.exception("策略集回测结果读取失败")
        return err("策略集回测结果读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/compare")
def strategy_sets_compare():
    """各策略集各版本：回测 vs 模拟实测 并排对比。"""
    try:
        return get_strategy_set_read_service().compare()
    except Exception:
        log.exception("策略集对比读取失败")
        return err("策略集对比读取失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/versions")
def strategy_sets_versions(strategy_id: str | None = Query(default=None)):
    try:
        return get_strategy_set_read_service().versions(strategy_id)
    except Exception:
        log.exception("策略集版本读取失败")
        return err("策略集版本读取失败，详情见服务端日志", 500)


def _touch_run_config(strategy_id: str, version: int) -> None:
    if not strategy_set_store.get_version(strategy_id, int(version)):
        raise ValueError("策略集版本不存在")


@bp.post("/api/strategy/sets/versions/{strategy_id}/{version}/activate")
def strategy_sets_activate(strategy_id: str, version: int, body: dict = Body(default=None)):
    """手动指定主力版本（人工可随时覆盖自动迭代的选择）。"""
    try:
        _touch_run_config(strategy_id, version)
        config = strategy_set_store.set_run_config(strategy_id, int(version), is_active=True,
                                                   updated_by="manual")
        return {"ok": True, "config": config}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集主力版本切换失败")
        return err("策略集主力版本切换失败，详情见服务端日志", 500)


@bp.post("/api/strategy/sets/versions/{strategy_id}/{version}/paper")
def strategy_sets_paper(strategy_id: str, version: int, body: dict = Body(default=None)):
    """开启/关闭某版本的实时模拟（只影响模拟账本，不涉及真实交易）。"""
    body = body or {}
    try:
        _touch_run_config(strategy_id, version)
        config = strategy_set_store.set_run_config(
            strategy_id, int(version), paper_enabled=bool(body.get("enabled", True)), updated_by="manual")
        return {"ok": True, "config": config}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集模拟开关失败")
        return err("策略集模拟开关失败，详情见服务端日志", 500)


@bp.get("/api/strategy/sets/review")
def strategy_sets_review(strategy_id: str | None = Query(default=None),
                         version: int | None = Query(default=None, ge=1),
                         day: str | None = Query(default=None)):
    """复盘归因报告：亏损原因分布、应买未买、应卖未卖（含K线标点）。"""
    try:
        return get_strategy_set_read_service().review(strategy_id, version, day)
    except Exception:
        log.exception("策略集复盘读取失败")
        return err("策略集复盘读取失败，详情见服务端日志", 500)


@bp.post("/api/strategy/sets/review/run")
def strategy_sets_review_run(body: dict = Body(default=None)):
    """只重算复盘报告（不调参、不生成版本）；后台单飞任务。"""
    try:
        ids = _strategy_ids(body or {})
        return {"ok": True, **strategy_set_evolution.run(ids, trigger="manual", iterate=False)}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("策略集复盘任务启动失败")
        return err(f"策略集复盘任务启动失败：{exc}", 500)


@bp.get("/api/strategy/sets/iterations")
def strategy_sets_iterations(strategy_id: str | None = Query(default=None)):
    """迭代时间线（复盘→候选→护栏→版本→实测晋升）与任务状态。"""
    try:
        return get_strategy_set_read_service().iterations(strategy_id)
    except Exception:
        log.exception("策略集迭代记录读取失败")
        return err("策略集迭代记录读取失败，详情见服务端日志", 500)


@bp.post("/api/strategy/sets/iterations/run")
def strategy_sets_iterations_run(body: dict = Body(default=None)):
    """立即迭代一轮：复盘 → 候选 → 护栏回放 → （通过则）生成新版本并进入模拟并行验证。"""
    try:
        ids = _strategy_ids(body or {})
        return {"ok": True, **strategy_set_evolution.run(ids, trigger="manual", iterate=True)}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("策略集迭代任务启动失败")
        return err(f"策略集迭代任务启动失败：{exc}", 500)


@bp.get("/api/strategy/sets/iterations/{iteration_id}")
def strategy_sets_iteration(iteration_id: str):
    try:
        record = get_strategy_set_read_service().iteration(iteration_id)
    except Exception:
        log.exception("策略集迭代记录读取失败")
        return err("策略集迭代记录读取失败，详情见服务端日志", 500)
    if not record:
        return err("迭代记录不存在", 404)
    return {"ok": True, **record}


@bp.get("/api/strategy/sets/kline")
def strategy_sets_kline(code: str = Query(),
                        day: str = Query(),
                        strategy_id: str | None = Query(default=None),
                        version: int | None = Query(default=None, ge=1),
                        source: str = Query(default="paper")):
    """复盘K线：当日5分钟Bar + 指标 + 买卖点 + 应买未买/应卖未卖标点。"""
    try:
        return strategy_set_views.kline(code, day, strategy_id, version, _source(source))
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略集复盘K线读取失败")
        return err("策略集复盘K线读取失败，详情见服务端日志", 500)
