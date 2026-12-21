import type { Evidence } from "./advisorGate";
import type { MinutePeriod, StructureBar, minuteStructure } from "./swing";

interface VolumeBar extends StructureBar {
  base: number; provider: string | null; unit: string | null; volume: number | null; ratio: number | null;
}
export interface MinuteBar extends VolumeBar {
  stock: number | null; baseline: number | null;
  dif: number | null; dea: number | null; hist: number | null;
  k: number | null; d: number | null; j: number | null; rsi: number | null;
}
export interface Tick {
  convert_price?:number;
  ts:string; price:number; status_verified?:boolean; trading_status?:string; market_phase?:string; high?:number; low?:number; stock_chg?:number; best_bid:number|null; best_ask:number|null; premium:number|null; convert_value:number|null;
}
export interface MinuteData {
  t_strategy?:import("./intradayTStrategy").TSeries|null;
  context?:import("./resonance").Context|null;
  profile:{name:string; stock_code:string; stock_name:string; convert_price:number; updated_at:string} | null;
  tick:Tick | null; evidence?:Evidence|null;
  asset: "bond" | "stock"; code: string; period: MinutePeriod; bars: MinuteBar[];
  as_of: string; checked: string; gap: string | null; pending: string | null;
  incremental: boolean; forming: (VolumeBar & { ends: string }) | null; active: boolean;
}

export function mergeMinutes(previous: MinuteData | undefined, update: MinuteData): MinuteData {
  if (!update.incremental) return update;
  if (!previous || previous.code !== update.code || previous.period !== update.period ||
      previous.asset !== update.asset) throw new Error("行情对象已改变，请重新分析");
  const start = previous.bars.findIndex(b => b.time === update.bars[0]?.time);
  if (start < 0) throw new Error("增量时间不连续，请重新分析");
  return { ...update, bars:[...previous.bars.slice(0,start), ...update.bars].slice(-180) };
}

type TurnBar = StructureBar & { ratio: number | null };
export interface Turn {
  up: boolean; time: string; price: number; trigger: number;
  status: "候选" | "价格确认" | "量价确认" | "失效" | "到期";
  confirmed?: string; ratio: number | null; pivotRatio: number | null;
}

// Streaming state machine. An earlier pivot can only be identified as confirmed
// on a later close. Do not search future bars for an optimal reversal point.
export function turningPoints(bars: TurnBar[]) {
  const turns: Turn[] = [];
  let pending: Turn | undefined;
  let age = 0;
  for (let i = 5; i < bars.length; i++) {
    const bar = bars[i], [,close,low,high] = bar.ohlc;
    if (pending) {
      age++;
      const up = pending.up;
      if (up ? low < pending.price : high > pending.price) pending.status = "失效";
      else if (up ? close > pending.trigger : close < pending.trigger) {
        pending.ratio = bar.ratio;
        pending.confirmed = bar.time;
        pending.status = bar.ratio != null && bar.ratio >= 1.2 ? "量价确认" : "价格确认";
      } else if (age === 3) pending.status = "到期";
      if (pending.status !== "候选") pending = undefined;
    }
    if (pending || high === low) continue;
    const prior = bars.slice(i-5,i);
    const bottom = Math.min(...prior.map(b => b.ohlc[2]));
    const top = Math.max(...prior.map(b => b.ohlc[3]));
    const position = (close-low)/(high-low);
    const up = low < bottom && position >= 0.6 && bars[i-1].ohlc[1] < prior[0].ohlc[1];
    const down = high > top && position <= 0.4 && bars[i-1].ohlc[1] > prior[0].ohlc[1];
    if (!up && !down) continue;
    age = 0;
    pending = { up, time:bar.time, price:up ? low : high, trigger:up ? high : low,
      status:"候选", pivotRatio:bar.ratio, ratio:null };
    turns.push(pending);
  }
  return turns;
}

export const volumeText = (ratio: number | null) => ratio == null ? "量能不可比" :
  ratio.toFixed(2) + " 倍 · " + (ratio >= 1.5 ? "放量" : ratio >= 1.2 ? "增量" : ratio < 0.8 ? "缩量" : "常量");

export function interpretMinute(data: MinuteData, zones: ReturnType<typeof minuteStructure>) {
  const b = data.bars.at(-1)!, prev = data.bars.at(-2);
  const { hist, k, d, rsi, ratio } = b;
  const momentum = hist == null ? "预热中" :
    (hist > 0 ? "多方" : hist < 0 ? "空方" : "平衡") +
    (prev?.hist == null ? "" : Math.abs(hist) > Math.abs(prev.hist) ? "柱增长" :
      Math.abs(hist) < Math.abs(prev.hist) ? "柱缩短" : "柱持平");
  const kd = k == null || d == null ? "预热中" :
    (k > d ? "K 在 D 上方" : k < d ? "K 在 D 下方" : "K、D 持平") +
    (k >= 80 ? "，高位" : k <= 20 ? "，低位" : "");
  const relative = rsi == null ? "预热中" : rsi >= 70 ? "高位，警惕回落" :
    rsi <= 30 ? "低位，留意超跌" : rsi > 50 ? "偏强" : rsi < 50 ? "偏弱" : "中性";
  const indicators = [momentum, kd, relative];
  const aligned = hist != null && k != null && d != null && rsi != null;
  const firm = aligned && hist > 0 && k > d && rsi > 50;
  const weak = aligned && hist < 0 && k < d && rsi < 50;
  const state = !aligned ? "指标预热中" : firm ? "动量一致偏强" : weak ? "动量一致偏弱" : "动量尚未同向";
  const plan = (title:string, action:string) => ({ title, action, state, indicators });
  if (data.pending) return plan("行情未跟上", "缺少后续时段数据，仅展示最后可复核的价区，暂停当前判断。");
  if (!zones) return plan("价区证据不足", "至少需要 21 根连续 K 线，且前 14 根须有波动。");
  const { price, prior, broken, crossed, supports:[s], resistances:[r] } = zones;
  const loud = ratio != null && ratio >= 1.5;
  if (broken) return plan((loud ? "放量" : "") + "跌破支撑",
    "收盘低于 " + broken.low.toFixed(3) + "，若反抽不能收回 " + broken.high.toFixed(3) + "，原支撑可能转为阻力。");
  if (crossed) return plan(loud ? "放量突破，待回踩" : ratio == null ? "突破，量能未知" : "突破未获放量确认",
    "观察回踩 " + crossed.high.toFixed(3) + " 后能否重新站稳。收盘跌回 " + crossed.low.toFixed(3) + " 下方则突破失效。");
  const support = s && b.ohlc[2] <= s.high && b.ohlc[3] >= s.low;
  const pressure = r && b.ohlc[3] >= r.low && b.ohlc[2] <= r.high;
  if (support && pressure) return plan("双向测试", "同根触及支撑和阻力，无法还原盘中先后，等待收盘脱离区间。");
  if (support) return plan(price > s.high && price > prior ? "支撑回收" : "测试支撑",
    (firm && loud ? "量价配合回升。" : "反弹仍需量价确认。") + "收盘跌破 " + s.low.toFixed(3) + " 则支撑失效。");
  if (pressure) return plan(price < r.low && price < prior ? "阻力承压" : "测试阻力",
    (weak ? "动量转弱，留意回落。" : "") + "观察能否放量收在 " + r.high.toFixed(3) + " 上方并回踩守住。");
  return plan(s && r ? "区间内波动" : "单侧价区不足", "等待接近已确认价区，再结合成交量与收盘位置复核。");
}
