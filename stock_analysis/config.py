from dataclasses import dataclass, field


@dataclass
class SignalParams:
    stag_range_pct: float = 0.015      # 滞涨/滞跌判定：N根K线内振幅占价格比例上限
    stag_window: int = 6               # 滞涨/滞跌观察窗口
    breakout_window: int = 20          # 突破参照的前期高点窗口
    vol_mult: float = 1.8              # 放量倍数（相对窗口均量）
    near_bottom_pct: float = 0.08      # 距30周期最低点8%以内视为底部区域
    setup_valid_bars: int = 5          # 筑底/背离信号在几根K线内有效（等突破确认）
    stop_loss: float = 0.05            # 固定止损比例
    take_profit: float = 0.0           # 固定止盈比例，0=不启用
    exit_low_window: int = 10          # 跌破前N根最低点退出（趋势破坏）
    # ---- 拐点信号（实证参数：本地数据回测 大盘过滤下底部拐点胜率~78%）----
    rsi_period: int = 14               # RSI 周期
    rsi_low: float = 45.0              # 底部拐点要求 RSI 低于此值且回升
    rsi_high: float = 65.0             # 高位拐点要求 RSI 高于此值且回落
    kdj_turn_low: float = 35.0         # 底部拐点 K 值上限（低位）
    kdj_turn_high: float = 75.0        # 高位拐点 K 值下限（高位）
    mkt_turn_filter: bool = True       # 拐点信号是否要求大盘同周期 MACD 同向（实证显著提升胜率）


@dataclass
class CostParams:
    commission: float = 0.00025        # 佣金 万2.5（双边）
    stamp_tax_sell: float = 0.0005     # 印花税 万5（仅卖出）
    slippage: float = 0.001            # 滑点 0.1%
    min_commission: float = 5.0        # 最低佣金5元
    lot_size: int = 100                # 一手数量：股票100股，转债10张
    t_plus_1: bool = True              # 股票T+1，转债T+0


# 可转债：T+0、10张一手、无印花税、佣金万0.5（沪市常有最低0.1元，深市无，按0处理）
BOND_COST = CostParams(commission=0.00005, stamp_tax_sell=0.0, slippage=0.0005,
                       min_commission=0.0, lot_size=10, t_plus_1=False)


DAILY_PARAMS = SignalParams(stag_range_pct=0.03, setup_valid_bars=10)
MINUTE_PARAMS = SignalParams(stag_range_pct=0.004, near_bottom_pct=0.03,
                             breakout_window=32, stop_loss=0.02,
                             exit_low_window=16, setup_valid_bars=10)
BOND_MINUTE_PARAMS = SignalParams(stag_range_pct=0.003, near_bottom_pct=0.03,
                                  breakout_window=32, stop_loss=0.02,
                                  exit_low_window=16, setup_valid_bars=10)
BOND_DAILY_PARAMS = SignalParams(stag_range_pct=0.02, setup_valid_bars=10,
                                 stop_loss=0.03, near_bottom_pct=0.06)