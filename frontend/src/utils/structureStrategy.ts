/** Close-only research. No fills, permissions or account state are written by this module. */
import type { PriceZone, StructureCosts, VolumeWindow, structureFrames } from "./swing";

type Frame = ReturnType<typeof structureFrames>[number];
type Phase = "waiting" | "confirmed" | "failed" | "expired" | "gap";
export interface Retest {
  day: string; zone: PriceZone; volume: VolumeWindow; age: number;
  status: Phase; updated: string; reason: string;
}
export const settings = {
  version: "SR-1", wait: 5, maxHold: 10, capital: 100000, risk: 0.02, minScore: 45,
};

function comparable(a: VolumeWindow, b: VolumeWindow) {
  return a.period === b.period && a.provider === b.provider && a.unit === b.unit;
}

export function trackRetests(frames: Frame[]) {
  let active: Retest | null = null;
  return frames.map(({ bar, snapshot, contiguous, volume }): Retest | null => {
    const day = bar.time, [, close, low] = bar.ohlc;
    if (active) {
      const base: Retest = { ...active, age: active.age + 1, updated: day };
      active = null;
      const zone = base.zone;
      if (!contiguous || snapshot.stale || !bar.has_volume)
        return { ...base, status:"gap", reason:"交易日、成交量或指数证据中断" };
      if (close < zone.low || snapshot.next.state === "breakdown" || snapshot.index?.below || snapshot.stock?.below)
        return { ...base, status:"failed", reason:"收盘跌破原区下沿、其他支撑或联动风险线" };
      const touch = low >= zone.low && low <= zone.high && close > zone.high;
      const contracts = volume && comparable(volume, base.volume) && volume.volume <= base.volume.volume;
      if (touch && contracts && snapshot.aligned)
        return { ...base, status:"confirmed", reason:"回踩区间内，收回上沿，量不高于突破日且联动确认" };
      const reason = !touch ? "等待最低价落入原区且收盘重回上沿"
        : !contracts ? "回踩量偏高或成交量不可比" : "联动条件未满足";
      if (base.age >= settings.wait) return { ...base, status:"expired", reason:"五日观察期结束，" + reason };
      active = { ...base, reason };
      return active;
    }
    const zone = snapshot.reference;
    if (snapshot.next.state !== "retest" || !volume || !bar.has_volume || !zone ||
        zone.kind !== "peak" || zone.strength.score < settings.minScore) return null;
    active = { day, updated:day, zone, volume, age:0, status:"waiting", reason:"冻结原阻力区，从下一交易日观察" };
    return active;
  });
}

export interface Protection {
  entry: number; stop: number; initial: number; target: number; peak: number; trailing: boolean;
}

// The signal close fixes the structural floor. The target arms a tighter trailing stop.
export function protection(entry: number, atr: number, lower: number | undefined, ceiling?: number): Protection | null {
  if (!(entry > 0 && atr > 0 && Number.isFinite(entry) && Number.isFinite(atr))) return null;
  const initial = Math.max(entry - 2 * atr, lower == null ? 0 : lower - 0.25 * atr);
  if (!(initial > 0 && initial < entry)) return null;
  const target = Math.min(entry + 2 * (entry - initial), ceiling != null && ceiling > entry ? ceiling : Infinity);
  return { entry, initial, stop:initial, peak:entry, target, trailing:false };
}

export function advanceProtection(previous: Protection, close: number, atr: number, support?: number) {
  // Compare the close against yesterday's stop BEFORE ratcheting the next session's stop.
  if (close <= previous.stop) return { plan: previous, exit:"stop" as const };
  const peak = Math.max(previous.peak, close);
  const trailing = previous.trailing || close >= previous.target;
  const floor = peak >= previous.entry + (previous.entry - previous.initial) ? previous.entry : 0;
  const structural = support != null && support < close ? support - 0.25 * atr : 0;
  const stop = Math.max(previous.stop, structural, floor, peak - (trailing ? 1 : 2) * atr);
  return { plan:{ ...previous, stop, peak, trailing }, exit:close <= stop ? "stop" as const : null };
}

function buyCost(quantity: number, price: number, costs: StructureCosts) {
  const gross = quantity * price * (1 + costs.slippage);
  return gross + Math.max(costs.min_commission, gross * costs.commission);
}
function sellValue(quantity: number, price: number, costs: StructureCosts) {
  const gross = quantity * price * (1 - costs.slippage);
  return gross * (1 - costs.stamp_tax_sell) - Math.max(costs.min_commission, gross * costs.commission);
}

function size(cash: number, cap: number, stop: number, costs: StructureCosts) {
  let lo = 0, hi = Math.floor(cash / (cap * costs.lot_size));
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2), qty = mid * costs.lot_size;
    const debit = buyCost(qty, cap, costs);
    if (debit <= cash && debit - sellValue(qty, stop, costs) <= cash * settings.risk) lo = mid;
    else hi = mid - 1;
  }
  return lo * costs.lot_size;
}

interface Order { signal: string; cap: number; lower: number; atr: number; ceiling?: number; qty: number; grade: string }
interface Position extends Order {
  entered: string; entryPrice: number; debit: number; plan: Protection; held: number;
  exit?: string; exitSignal?: string;
}
interface Trade extends Position { exited: string; exitPrice: number; pnl: number; netPct: number }

export function replayStrategy(frames: Frame[], costs: StructureCosts, dynamic = true) {
  const states = trackRetests(frames);
  let cash: number = settings.capital, peak = cash, drawdown = 0, equity = cash;
  let pending: Order | null = null, position: Position | null = null;
  const trades: Trade[] = [];
  const skipped: {day:string; reason:string}[] = [];
  const curve: {day:string; equity:number}[] = [];
  let invalid: string | null = null;
  for (const [i, frame] of frames.entries()) {
    const { bar, snapshot:s, contiguous } = frame;
    const day = bar.time, [open, close, low, high] = bar.ohlc;
    if (position && (!contiguous || !bar.has_volume)) {
      invalid = day;
      break;
    }
    // A one-price session may be locked. Don't assume the order could trade.
    const canFill = contiguous && bar.has_volume && high > low;
    if (position?.exit && canFill) {
      const credit = sellValue(position.qty, open, costs);
      const pnl = credit - position.debit;
      trades.push({ ...position, exited:day, exitPrice:open*(1-costs.slippage), pnl, netPct:100*pnl/position.debit });
      cash += credit;
      position = null;
    }
    if (pending) {
      const order: Order = pending;
      pending = null;
      const plan = protection(open, order.atr, order.lower, order.ceiling);
      if (canFill && open >= order.lower && open*(1+costs.slippage) <= order.cap && plan &&
          buyCost(order.qty, open, costs) - sellValue(order.qty, plan.stop, costs) <= cash * settings.risk) {
        const debit = buyCost(order.qty, open, costs);
        position = { ...order, entered:day, entryPrice:open*(1+costs.slippage), debit, plan, held:0 };
        cash -= debit;
      } else skipped.push({day, reason:"次日开盘越界、风险超限或缺少成交条件"});
    }
    if (position && !position.exit) {
      position.held++;
      const update = dynamic
        ? advanceProtection(position.plan, close, s.atr, s.stale ? undefined : s.supports[0]?.low)
        : { plan:position.plan, exit:close <= position.plan.initial };
      position.plan = update.plan;
      if (update.exit) position.exit = update.plan.trailing ? "移动止盈" : "保护止损";
      else if (s.index?.below || s.stock?.below || s.next.state === "breakdown") position.exit = "支撑失守";
      else if (position.held >= settings.maxHold) position.exit = "持有到期";
      if (position.exit) position.exitSignal = day;
    }
    equity = cash + (position ? sellValue(position.qty,close,costs) : 0);
    peak = Math.max(peak, equity);
    drawdown = Math.max(drawdown, 100*(1-equity/peak));
    curve.push({day,equity});
    const state = states[i];
    if (state?.status !== "confirmed") continue;
    if (position) {
      skipped.push({day,reason:"已有持仓，不重复开仓"});
      continue;
    }
    const ceiling = s.resistances[0]?.low;
    const cap = Math.min(close + 0.5*s.atr, ceiling ?? Infinity);
    const plan = protection(cap, s.atr, state.zone.low, ceiling);
    const qty = plan && cap > close ? size(cash, cap, plan.stop, costs) : 0;
    if (!qty) skipped.push({day,reason:"上方空间或单手预算不足"});
    else pending = { signal:day, lower:state.zone.low, cap, atr:s.atr, ceiling, qty, grade:state.zone.strength.grade };
  }
  const realized = trades.reduce((sum,t) => sum+t.pnl,0);
  const invested = !!position || trades.length > 0;
  // Reprice the exact same orders. Re-sizing on larger slippage can mask the cost of a gap.
  const stress = { ...costs, slippage:2*costs.slippage };
  const stressedPnl = (p: Position, rawExit: number) =>
    sellValue(p.qty,rawExit,stress) - buyCost(p.qty,p.entryPrice/(1+costs.slippage),stress);
  const stressed = trades.reduce((sum,t) => sum+stressedPnl(t,t.exitPrice/(1-costs.slippage)),0)
    + (position ? stressedPnl(position,frames.at(-1)!.bar.ohlc[1]) : 0);
  return {
    states, trades, skipped, position, pending, curve, invalid,
    start:frames[0]?.bar.time, end:frames.at(-1)?.bar.time,
    comparable:frames.filter(f => f.volume && !f.snapshot.stale).length,
    doubleSlipPct:!invalid && invested ? 100*stressed/settings.capital : null,
    realized, netPct:!invalid && invested ? 100*(equity/settings.capital-1) : null,
    drawdown:!invalid && invested ? drawdown : null,
    winPct:trades.length ? 100*trades.filter(t => t.pnl>0).length/trades.length : null,
  };
}

// Optional what-if path starting at an explicitly selected close, independent of signal admission.
export function protectionPath(frames: Frame[], start: string) {
  const first = frames.findIndex(f => f.bar.time === start);
  if (first < 0 || frames[first].snapshot.stale || !frames[first].bar.has_volume) return [];
  const origin = frames[first].snapshot;
  let plan = protection(origin.price, origin.atr, origin.supports[0]?.low, origin.resistances[0]?.low);
  if (!plan) return [];
  const path = [{day:start, plan, close:origin.price, status:"初始保护"}];
  for (const {bar, snapshot:s, contiguous} of frames.slice(first+1)) {
    const day = bar.time, close = bar.ohlc[1];
    if (!contiguous || !bar.has_volume || s.stale) {
      path.push({day, plan, close, status:"数据中断，停止推演"});
      break;
    }
    const update = advanceProtection(plan, close, s.atr, s.supports[0]?.low);
    plan = update.plan;
    path.push({day, plan, close, status:update.exit ? "收盘触发退出" : plan.trailing ? "移动止盈" : "保护跟踪"});
    if (update.exit) break;
  }
  return path;
}
