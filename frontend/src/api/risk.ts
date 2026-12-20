import { apiGet, apiPost } from "./http";

export const ledgerNames = { live_account: "券商快照", manual_paper: "手动模拟", v2_paper: "V2 模拟" };
export type Ledger = keyof typeof ledgerNames;
export interface Account { ledger_type: Ledger; account_id: string; name: string }
export interface Intent { code: string; limit_price?: number; stop_price?: number; quantity?: number }
export interface Finding {
  rule_id: string; decision: string; code: string | null; reason: string; action: string;
  actual: unknown; threshold: unknown; source: string; as_of: string | null;
}
interface Evidence {
  tick?: { ts: string; price: number; chg_pct?: number; best_bid?: number; best_ask?: number; trading_status?: string; market_phase?: string };
  profile?: { name: string; industry?:string; expire_date?: string; updated_at: string };
  events?: { event_type: string; event_status: string; announced_date?: string; effective_date?: string;
    redemption_date?: string; last_trade_date?: string; observed_at: string; source: string }[];
}
export interface RiskReport {
  assessment_id: string; ledger_type: Ledger; account_id: string; as_of: string; assessed_at: string;
  decision: string; rule_results: Finding[]; market: Record<string, Evidence>;
  metrics: Record<string, number | null>;
  positions: { code: string; name?: string; quantity: number; available?: number; cost: number;
    mark: number | null; value: number | null; weight: number | null; as_of: string;
    protected_risk?: number; stops?: number[] }[];
  orders: { code: string; side: string; remaining: number; limit_price: number;
    reserved_cash: number; status: string; stop_price?: number }[] | null;
  trial: (Intent & { budget_max: number; max_quantity: number; cash_max: number; cash_required: number;
    risk_budget: number; new_risk: string; risk_per_bond: number; protected_risk: string;
    remaining_budget_before_order: string; pending_risk: string; commission_rate: number; slippage_rate: number }) | null;
}

const root = "/api/v1/risk";
export const listAccounts = () => apiGet<{ accounts: Account[]; unavailable: Ledger[] }>(root + "/accounts");
export const assessAccount = (a: Account) => apiGet<RiskReport>(
  `${root}/accounts/${a.ledger_type}/${encodeURIComponent(a.account_id)}/assessment`);
export const previewBuy = (account_id: string, { code, quantity, limit_price, stop_price }: Intent) =>
  apiPost<RiskReport>(root + "/assessments/orders", {
    ledger_type: "manual_paper", account_id, code, quantity, limit_price, stop_price,
  });

export function amount(value: unknown, digits = 2) {
  return value == null || value === "" || !Number.isFinite(Number(value)) ? "—" :
    Number(value).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
export function displayTime(value?: string | null) {
  if (!value) return "未知";
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value)) return value.replace("T", " ").slice(0, 19);
  return new Date(value).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" });
}
