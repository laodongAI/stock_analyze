/** 后端响应契约类型（与 FastAPI 端点一一对应；新增字段在此补充） */

export interface BondRow {
  code: string; name: string;
  price: number | null; chg_pct: number | null; amount: number | null;
  speed1: number | null; speed5: number | null;
  premium: number | null; convert_value: number | null;
  stock_chg: number | null; stock_name: string | null; stock_code?: string | null;
  double_low?: number | null;
  halted?: 0 | 1 | 2; stock_limit_up?: boolean;
  rating?: string | null; issue_scale?: number | null; pure_bond_value?: number | null;
  redeem_notice_date?: string | null; redeem_trig_price?: number | null;
  turnover_amt_pct?: number | null;
  as_of?: string | null; stale_seconds?: number | null;
}

export interface AlertItem {
  time: string; code: string; name: string; kind: string; detail: string;
  /** 推送完整时间戳（ISO）：预警有效期计算用；旧后端无此字段（前端回退按当天 time 估龄） */
  ts?: string;
}

export interface TradePosition {
  code: string; name: string; cost: number; num: number;
  mode: "live" | "paper"; source: string;
  price: number | null; price_as_of?: string | null; pnl_pct: number | null;
  pnl_amt: number | null; stop_price: number;
  frozen_num?: number; as_of?: string; stale_seconds?: number | null;
  updated_at: string;
}

export interface TradeStatus {
  connected: boolean; login_state: string | null; mode: "paper" | "live";
  stoploss_enabled: boolean; stoploss_pct: number;
  monitor_error: string | null; trading: boolean;
  pending_count?: number; terms_ready?: boolean;
  instance?: string; instance_pid?: number;
  busy?: boolean; owner?: string | null; seconds?: number;
}

export interface DaytradeMetrics {
  total_return: number; buy_hold: number; trades: number;
  win_rate: number; avg_ret: number; max_drawdown: number; final_cash: number;
}

export interface DaytradeResult {
  ok: boolean; day: string; period: string; bars: number;
  metrics: DaytradeMetrics;
  equity: [string, number][];
  trades: { entry_time: string; exit_time: string; entry_price: number;
            exit_price: number; shares: number; pnl: number; ret: number; reason: string }[];
  kline: [string, number, number, number, number, number][];
  indicators: { ma5: (number | null)[]; ma10: (number | null)[]; ma20: (number | null)[];
                dif: number[]; dea: number[]; hist: number[];
                kdj_k: number[]; kdj_d: number[]; kdj_j: number[]; rsi: number[] };
  auto_strategy: { variant: string; days: number; avg_ret: number | null;
                   win_rate: number | null; note: string };
}

export interface ClientStatus {
  phase: "closed" | "booting" | "quote_ready" | "trade_pane" | "login_required"
       | "verify_required" | "trade_ready" | "unknown";
  pane_open: boolean; notice_popups: number; popup_titles: string[];
  autologin_hint?: boolean; busy: boolean; owner: string | null; seconds: number;
}

export interface EmStatus {
  ok?: boolean; running: boolean; pane_open: boolean; login_dialog: boolean;
  state: string; positions_as_of: string | null; account_as_of: string | null;
  stale_seconds: number | null;
  credential: { masked: string | null; has_account: boolean; has_password: boolean };
  auto_login_enabled?: boolean; busy?: boolean;
}
