/** Swing 峰谷检测（Pivot High-Low，支撑阻力参考线核心算法）。
 *
 *  设计原则（来自 docs/交易方法论总纲.md 第二节）：
 *  - 大峰谷（日线级）是有效结构信号 → 选券与目标价体系
 *  - 小峰谷（分钟级）只描述当下结构位置 → 不触发分钟级追突破/杀破位
 *  - 本模块对每个周期用独立 lookback 窗口 + 最小间距，短周期更严格过滤噪声
 *
 *  算法流程：
 *  1) Pivot High：high[i] 是窗口 [i-left, i+right] 内最大值
 *     （左边严格大于避免前一根平高被误判，右边 >= 防止同峰左右重复标记）
 *  2) Pivot Low：low[i] 是窗口 [i-left, i+right] 内最小值
 *  3) 最小间距过滤：同 kind 的 swings 距离 < minDistance 时，
 *     peak 留高者、valley 留低者（保留信息量大的那个）
 *
 *  输入 ohlc 格式：后端契约 [open, close, low, high] 顺序（绝不可交换）。 */

/** Swings 单个峰谷点结构。 */
export interface SwingPoint {
  /** 在 K 线数组中的下标（直接作 ECharts scatter x 值）。 */
  i: number;
  /** 峰价取 high，谷价取 low。 */
  price: number;
  /** peak=波峰（阻力），valley=波谷（支撑）。 */
  kind: "peak" | "valley";
}

/** 每个周期的检测参数：lookback 窗口 + 最小间距。
 *  短周期 bar 密度高、噪声大 → lookback 更大、间距更严。 */
export interface SwingParams {
  /** 左窗口（left 根 bar 必须 < 当前）。 */
  lookbackLeft: number;
  /** 右窗口（right 根 bar 必须 <= 当前）。 */
  lookbackRight: number;
  /** 同 kind 最小 bar 间距（避免密集噪声）。 */
  minDistance: number;
}

/** 周期字符串 → SwingParams 的映射（默认表）。
 *  period 值对齐前端 period radio："1" / "5" / "15" / "30" / "60" / "daily" / "weekly"。 */
export const PERIOD_SWING_PARAMS: Record<string, SwingParams> = {
  daily:   { lookbackLeft: 2, lookbackRight: 2, minDistance: 3 },
  weekly:  { lookbackLeft: 2, lookbackRight: 2, minDistance: 3 },
  60:      { lookbackLeft: 3, lookbackRight: 3, minDistance: 4 },
  30:      { lookbackLeft: 4, lookbackRight: 4, minDistance: 5 },
  15:      { lookbackLeft: 4, lookbackRight: 4, minDistance: 6 },
  5:       { lookbackLeft: 5, lookbackRight: 5, minDistance: 8 },
  1:       { lookbackLeft: 6, lookbackRight: 6, minDistance: 10 },
};

/** 默认参数（period 不在表中时回退到 15 分钟级）。 */
export const DEFAULT_SWING_PARAMS: SwingParams = PERIOD_SWING_PARAMS["15"];

/** 周期 → 参数便捷函数。 */
export function paramsForPeriod(period: string): SwingParams {
  return PERIOD_SWING_PARAMS[period] ?? DEFAULT_SWING_PARAMS;
}

/** Pivot High-Low 核心检测。
 *
 *  @param highs   每根 bar 的 high 数组（长度 N）
 *  @param lows    每根 bar 的 low 数组（长度 N，与 highs 同长度）
 *  @param params  检测参数（lookback + minDistance）
 *  @returns       峰谷点数组（按下标 i 升序排列）
 *
 *  边界处理：
 *  - 首尾各 (lookbackLeft / lookbackRight) 根 bar 不参与判定（窗口不完整）
 *  - NaN / 空值被跳过（若某 bar high 或 low 为 undefined） */
export function findSwings(
  highs: number[],
  lows: number[],
  params: SwingParams,
): SwingPoint[] {
  const { lookbackLeft: L, lookbackRight: R, minDistance } = params;
  const n = highs.length;
  const out: SwingPoint[] = [];

  // ---- 第一步：Pivot 判定 ----
  for (let i = L; i <= n - 1 - R; i++) {
    const h = highs[i];
    const lo = lows[i];
    if (!Number.isFinite(h) || !Number.isFinite(lo)) continue;

    // 左边窗口：严格大于（等于视为"同峰尚未分出"，避免误标记）
    let leftMax = -Infinity;
    let leftMin = Infinity;
    for (let k = i - L; k <= i - 1; k++) {
      if (highs[k] > leftMax) leftMax = highs[k];
      if (lows[k] < leftMin) leftMin = lows[k];
    }

    // 右边窗口：>= / <= 兼容相等场景
    let rightMax = -Infinity;
    let rightMin = Infinity;
    for (let k = i + 1; k <= i + R; k++) {
      if (highs[k] > rightMax) rightMax = highs[k];
      if (lows[k] < rightMin) rightMin = lows[k];
    }

    if (h > leftMax && h >= rightMax) {
      out.push({ i, price: h, kind: "peak" });
    } else if (lo < leftMin && lo <= rightMin) {
      out.push({ i, price: lo, kind: "valley" });
    }
  }

  // ---- 第二步：最小间距过滤 ----
  return applyMinDistance(out, minDistance);
}

/** 从 ohlc 数组直接提取 highs / lows 并调用 findSwings。
 *
 *  @param ohlc  后端契约 [open, close, low, high] 的 2D 数组
 *  @param params 检测参数（默认 15 分钟级）
 *  @returns      峰谷点数组
 *
 *  这是业务层最常用的便捷入口，前端无需知道 ohlc 字段顺序细节。 */
export function findSwingsFromOhlc(
  ohlc: number[][],
  params: SwingParams = DEFAULT_SWING_PARAMS,
): SwingPoint[] {
  const highs: number[] = [];
  const lows: number[] = [];
  for (const o of ohlc) {
    highs.push(o[3]);   // high
    lows.push(o[2]);    // low
  }
  return findSwings(highs, lows, params);
}

/** 同 kind 的 swing 之间最小间距过滤。
 *
 *  规则：
 *  - 对每一种 kind（peak / valley）各自独立过滤
 *  - 相邻两个点如果距离 < minDistance → 去掉"信息量少"的那个：
 *    peak 保留更高者（阻力位以更高的为关键）
 *    valley 保留更低者（支撑位以更低的为关键）
 *  - 跨 kind 不影响（峰谷交错必然距离 < minDistance，但语义完全不同） */
function applyMinDistance(points: SwingPoint[], minDistance: number): SwingPoint[] {
  const filterKind = (kind: "peak" | "valley"): SwingPoint[] => {
    const list = points.filter((p) => p.kind === kind);
    if (list.length <= 1) return list;
    const kept: SwingPoint[] = [];
    for (const p of list) {
      const last = kept[kept.length - 1];
      if (!last || p.i - last.i >= minDistance) {
        kept.push(p);
      } else {
        // 间距不够 → 保留 price 更极端的那个
        const shouldReplace = kind === "peak"
          ? p.price > last.price
          : p.price < last.price;
        if (shouldReplace) {
          kept[kept.length - 1] = p;
        }
      }
    }
    return kept;
  };

  const peaks = filterKind("peak");
  const valleys = filterKind("valley");
  // 合并后按 i 升序（原数组已是升序，但两次合并需重排）
  return [...peaks, ...valleys].sort((a, b) => a.i - b.i);
}

/** 多周期支撑阻力 Top N：把各周期独立检测出的峰谷合并，
 *  从当前价向上找最接近的 N 个阻力（peak 且 price > currentPrice，升序）、
 *  向下找最接近的 N 个支撑（valley 且 price < currentPrice，降序）。
 *  返回的 price 直接作为 ECharts markLine 的 yAxis 值画水平虚线，
 *  不依赖 bar 下标——这是多周期叠加的关键（见 pickTopNSupportResistanceWithPeriod）。 */
/** 支撑/阻力单条：价格 + 来源周期 + 类型，供 tooltip 展示「15分钟 阻力位」。 */
export interface SRItem {
  /** 价格（peak 取 high，valley 取 low）。 */
  price: number;
  /** 来源周期字符串（"1"/"5"/"15"/"30"/"60"），多周期合并时打标。 */
  period: string;
  /** peak=阻力 / valley=支撑。 */
  kind: "peak" | "valley";
}

export interface SupportResistance {
  /** 阻力位：peak 且 price > currentPrice，按距离升序。每项含周期来源。 */
  resistances: SRItem[];
  /** 支撑位：valley 且 price < currentPrice，按距离升序。每项含周期来源。 */
  supports: SRItem[];
}

/** 给 swing 元素打上 period 标记再 pickTopN。
 *  这是 tooltip 能显示「R1 来自 60分钟」的关键 — 每一条 SR 都携带它来自哪个周期。
 *
 *  @param periodSwings  周期 → 该周期 swing 数组（各周期独立检测的结果）
 *  @param currentPrice  当前价（转债最新收盘价）
 *  @param n             每档返回数量（默认 3）
 *  @returns             { resistances: SRItem[], supports: SRItem[] } */
export function pickTopNSupportResistanceWithPeriod(
  periodSwings: Record<string, SwingPoint[]>,
  currentPrice: number,
  n: number = 3,
): SupportResistance {
  // 合并所有周期 swing 并打上 period 标记
  const all: Array<SwingPoint & { period: string }> = [];
  for (const [period, list] of Object.entries(periodSwings)) {
    for (const s of list) all.push({ ...s, period });
  }

  // 阻力：当前价上方的 peak，按价格升序（最接近的在最前）
  const peaksAbove: SRItem[] = all
    .filter((s) => s.kind === "peak" && s.price > currentPrice)
    .sort((a, b) => a.price - b.price)
    .slice(0, n)
    .map((s) => ({ price: s.price, period: s.period, kind: "peak" as const }));

  // 支撑：当前价下方的 valley，按价格降序（最接近的在最前）
  const valleysBelow: SRItem[] = all
    .filter((s) => s.kind === "valley" && s.price < currentPrice)
    .sort((a, b) => b.price - a.price)
    .slice(0, n)
    .map((s) => ({ price: s.price, period: s.period, kind: "valley" as const }));

  return { resistances: peaksAbove, supports: valleysBelow };
}

// 风控师与行情图共用上面的峰谷检测。日线设定观察区，分钟只补充位置证据。
export interface StructureBar { time: string; ohlc: number[]; has_volume?: boolean }
export interface VolumeWindow { volume: number; provider: string; unit: string; period: number; ratio: number }
export interface StructureCosts {
  commission: number; slippage: number; stamp_tax_sell: number; min_commission: number;
  lot_size: number; t_plus_1: boolean;
}
export interface StructureInput {
  code: string; asset: "bond" | "stock"; name?: string; stock_code?: string; stock_name?: string;
  daily: StructureBar[]; periods: Record<string, StructureBar[]>; stock: StructureBar[]; index: StructureBar[];
  volume_windows?: Record<string,VolumeWindow>; warmup?: StructureBar[]; costs?: StructureCosts;
  volume_ratio: number | null; volume_source: string | null; as_of: string; latest_session: string | null;
}
interface Anchor {
  price: number; kind: SwingPoint["kind"]; time: string; confirmed: string; source: string;
}
export interface PriceZone {
  low: number; high: number; center: number; kind: SwingPoint["kind"];
  strength: ReturnType<typeof rateZone>;
  anchors: Anchor[]; minutePeriods: string[]; days: number; distance: number;
}
const closeOf = (b: StructureBar) => b.ohlc[1];
const highOf = (b: StructureBar) => b.ohlc[3];
const lowOf = (b: StructureBar) => b.ohlc[2];
const lastBar = (bars: StructureBar[]) => bars[bars.length - 1];
const fixed = (n: number) => n.toFixed(3);
const mean = (values: number[]) => values.reduce((a,b) => a+b, 0) / values.length;

function confirmed(bars: StructureBar[], period: string): (Anchor & SwingPoint)[] {
  const params = paramsForPeriod(period);
  return findSwingsFromOhlc(bars.map(b => b.ohlc), params).map(p => ({
    ...p, time: bars[p.i].time, confirmed: bars[p.i + params.lookbackRight].time, source: period,
  }));
}

// No weight for derived minute periods: all three share the same underlying trades.
// Strength describes pre-session evidence, not a probability of holding.
function rateZone(group: Anchor[], history: StructureBar[], atr: number) {
  const dates = new Set(group.map(p => p.time));
  const indices = history.flatMap((bar, i) => dates.has(bar.time) ? [i] : []);
  const age = history.length - 1 - indices.at(-1)!;
  const anchors = Math.min(3, dates.size) * 15;
  const recency = age < 10 ? 20 : age < 30 ? 12 : age < 60 ? 6 : 0;
  const extreme = group.some(p => p.source.includes("20")) ? 10 : 0;
  // Use completed two-bar reactions only, never the assessment bar.
  const moves = indices.filter(i => i + 2 < history.length).map(i => {
    const after = history.slice(i+1,i+3).map(closeOf);
    return group[0].kind === "peak" ? highOf(history[i]) - Math.min(...after)
      : Math.max(...after) - lowOf(history[i]);
  });
  const reaction = moves.length && atr > 0 ? Math.round(25 * Math.min(1, Math.max(0,mean(moves) / (2*atr)))) : 0;
  const score = anchors + recency + extreme + reaction;
  return { score, grade:score >= 70 ? "强" : score >= 45 ? "中" : "弱",
    anchors, recency, extreme, reaction, age, samples:moves.length };
}

function priceZones(history: StructureBar[], price: number, width: number, minute: Anchor[], atr: number, period = "daily") {
  const anchors = confirmed(history, period);
  const recent = history.slice(-20);
  const levels: PriceZone[] = [];
  for (const kind of ["peak", "valley"] as const) {
    const peak = kind === "peak";
    const value = peak ? highOf : lowOf;
    const extreme = recent.reduce((a,b) => (peak ? value(a) > value(b) : value(a) < value(b)) ? a : b);
    const points: Anchor[] = anchors.filter(p => p.kind === kind);
    const duplicate = points.find(p => p.time === extreme.time);
    if (duplicate) duplicate.source = period + "+20";
    else points.push({ price:value(extreme), kind, time:extreme.time, confirmed:lastBar(history).time, source:"20" });
    // Bound the whole group's span. Chained near-neighbours must not fuse distant zones.
    const groups: Anchor[][] = [];
    for (const p of points.sort((a,b) => a.price - b.price)) {
      const group = groups.at(-1);
      if (!group || p.price - group[0].price > width * 2) groups.push([p]);
      else group.push(p);
    }
    for (const group of groups) {
      const center = (group[0].price + group.at(-1)!.price) / 2;
      const low = center - width, high = center + width;
      const same = minute.filter(p => p.kind === kind && p.price >= low && p.price <= high);
      const distance = (price < low ? low - price : price > high ? high - price : 0) / price * 100;
      levels.push({ low, high, center, kind, anchors: group, distance, strength:rateZone(group,history,atr),
        days: new Set(group.map(p => p.time)).size,
        minutePeriods: [...new Set(same.map(p => p.source))] });
    }
  }
  return levels;
}

export type MinutePeriod = "1" | "5" | "15" | "30" | "60";

/** Price evidence is frozen at the previous close, including both ATR and pivots. */
export function minuteStructure(bars: StructureBar[], period: MinutePeriod) {
  if (bars.length < 21) return null;
  const history = bars.slice(-126,-1);
  const price = closeOf(lastBar(bars)), prior = closeOf(lastBar(history));
  const atr = mean(history.slice(-14).map((b,i) => {
    const prev = closeOf(history[history.length - 15 + i]);
    return Math.max(highOf(b),prev) - Math.min(lowOf(b),prev);
  }));
  if (!(atr > 0)) return null;
  const width = Math.max(prior * 0.0003, Math.min(prior * 0.005, atr * 0.15));
  const levels = priceZones(history, price, width, [], atr, period);
  const floors = levels.filter(z => z.kind === "valley").sort((a,b) => b.center - a.center);
  const caps = levels.filter(z => z.kind === "peak").sort((a,b) => a.center - b.center);
  return { price, prior, atr, width,
    supports:floors.filter(z => price >= z.low).slice(0,3),
    resistances:caps.filter(z => price <= z.high).slice(0,3),
    broken:floors.filter(z => prior >= z.low && price < z.low).at(-1),
    crossed:caps.filter(z => prior <= z.high && price > z.high).at(-1),
  };
}

function trend(bars: StructureBar[], day: string) {
  if (bars.length < 21 || lastBar(bars).time !== day) return null;
  const price = closeOf(lastBar(bars)), previous = bars.slice(-21, -1);
  const floor = Math.min(...previous.map(lowOf)), ceiling = Math.max(...previous.map(highOf));
  const ma5 = mean(bars.slice(-5).map(closeOf));
  return { price, floor, ceiling, ma5, below: price < floor, firm: price >= ma5 && price >= closeOf(lastBar(previous)) };
}

export function analyseStructure(input: StructureInput) {
  const bars = input.daily;
  if (bars.length < 21 || lastBar(bars).time !== input.as_of) return null;
  const now = lastBar(bars), previous = bars.slice(0, -1);
  const price = closeOf(now), prior = closeOf(lastBar(previous));
  const tr = previous.slice(-14).map((b,i) => {
    const prev = closeOf(previous[previous.length - 15 + i]);
    return Math.max(highOf(b), prev) - Math.min(lowOf(b), prev);
  });
  const atr = mean(tr);
  const width = Math.max(prior * 0.0015, Math.min(prior * 0.01, atr * 0.15));
  const minutes: Anchor[] = [];
  const minuteSwings: Record<string, SwingPoint[]> = {};
  for (const [period, series] of Object.entries(input.periods)) {
    if (!series.length || lastBar(series).time.slice(0,10) !== now.time) continue;
    const points = confirmed(series, period);
    minutes.push(...points);
    minuteSwings[period] = points;
  }
  const intraday = pickTopNSupportResistanceWithPeriod(minuteSwings, price, 1);
  const levels = priceZones(previous, price, width, minutes, atr);
  const supports = levels.filter(z => z.kind === "valley" && z.low <= price)
    .sort((a,b) => b.center - a.center).slice(0,3);
  const resistances = levels.filter(z => z.kind === "peak" && z.high >= price)
    .sort((a,b) => a.center - b.center).slice(0,3);
  const broken = levels.filter(z => z.kind === "valley" && price < z.low && prior >= z.low)
    .sort((a,b) => a.low - b.low)[0];
  const crossed = levels.filter(z => z.kind === "peak" && price > z.high && prior <= z.high)
    .sort((a,b) => b.high - a.high)[0];
  const support = supports[0], resistance = resistances[0];
  const stock = input.asset === "bond" && input.stock.length >= 21 &&
    input.stock.slice(-21).every((b,i) => b.time === bars[bars.length-21+i].time)
    ? trend(input.stock, now.time) : null;
  const index = trend(input.index, now.time);
  const indexHistory = input.index.slice(-21,-1);
  const stale = input.latest_session !== now.time || !index ||
    previous.slice(-20).some((b,i) => b.time !== indexHistory[i]?.time);
  const riskOff = index?.below || stock?.below;
  const aligned = !stale && !riskOff && (input.asset === "stock" || !!stock?.firm);
  const ratio = input.volume_ratio;
  const volume = ratio == null ? "量能不可比" : ratio >= 1.5 ? "放量" : ratio < 1 ? "缩量" : "常量";
  const upper = resistance ? fixed(resistance.high) : null;
  const lower = support ? fixed(support.low) : null;
  const rejected = resistance && highOf(now) > resistance.high && price < resistance.low;
  const rebound = support && lowOf(now) <= support.high && price > support.high && price > prior;
  const conflict = support && resistance && support.high >= resistance.low;
  const plan = (state: string, title: string, action: string, invalidation: string) =>
    ({ state, title, action, invalidation });
  function scenario() {
    if (stale) return plan("stale", "交易日未对齐", "仅保留历史价区，暂停判断。", "更新标的与指数日线后重新评估。");
    if (broken) return plan("breakdown", "收盘跌破原支撑",
      `原支撑下沿 ${fixed(broken.low)} 已失守。暂停加仓，复核持仓保护和减仓条件。`,
      `收盘重新站上 ${fixed(broken.high)} 才重新评估原支撑，反抽不回则观察其阻力作用。`);
    if (riskOff) return plan("risk_off", "外部支撑失守", "正股或上证指数跌破前 20 日低点，优先复核敞口，暂停新增风险。", "等待对应品种收复前低并核对量价。");
    if (crossed) {
      const strongEnough = crossed.strength.score >= 45;
      const confirmedBreak = ratio != null && ratio >= 1.5 && aligned && strongEnough;
      return plan(confirmedBreak ? "retest" : "unconfirmed",
        confirmedBreak ? "放量越过阻力，等待回踩" : "越过阻力，确认不足",
        `收盘越过 ${fixed(crossed.high)}。` + (confirmedBreak ?
          "等待回踩原阻力区并收回上沿，再评估支撑转换。" : strongEnough ? "量能或联动条件不完整，暂不追价。" : "阻力证据偏弱，暂不跟踪回踩。"),
        `收盘跌回 ${fixed(crossed.low)} 下方则突破假设失效。`);
    }
    if (conflict) return plan("overlap", "支撑与阻力重叠", "双向空间有限，等待收盘脱离重叠区。", `上破 ${upper} 或下破 ${lower} 后重估。`);
    if (rejected || resistance?.distance === 0)
      return plan("resistance", rejected ? "冲高回落，突破未维持" : "进入阻力区",
        "复核止盈与回撤保护，避免在上沿前追高。", `放量收于 ${upper} 上方并通过联动检查后，转为观察回踩。`);
    if (rebound || support?.distance === 0)
      return plan("support", rebound ? "触及支撑后收复" : "进入支撑区",
        rebound && aligned && ratio != null && ratio >= 1.2 ? "量价与外部结构配合，观察二次回踩及剩余空间。" :
          "等待收回支撑上沿、量比达到 1.2 且联动确认，避免直接抄底。",
        `收盘跌破 ${lower} 则支撑假设失效，复核退出条件。`);
    return plan("range", support && resistance ? "区间内观察" : "单侧结构不足",
      support && resistance ? "等待支撑回踩或阻力突破后再核对量能，不在区间中部追价。" : "缺失一侧不外推目标。等待新峰谷确认。",
      [lower && `跌破 ${lower} 复核风险`, upper && `突破 ${upper} 等待回踩`].filter(Boolean).join("，") || "等待有效价区。");
  }
  const next = scenario();
  return { supports, resistances, price, prior, atr, width, stock, index, volume, next,
    reference: broken || crossed, aligned, stale, intraday,
    room: !stale && !broken && !crossed && support && resistance && !conflict && price < resistance.low && price > support.high
      ? (resistance.low - price) / (price - support.low) : null };
}

// Rolling analysis uses identical 125-bar windows. Minute pivots are display-only.
// Never copy the latest volume ratio, stock price or signal backwards into an earlier session.
export function structureFrames(input: StructureInput) {
  const bars = [...(input.warmup || []), ...input.daily];
  const frames = [];
  for (let i = Math.max(20, bars.length - 30); i < bars.length; i++) {
    const bar = bars[i], day = bar.time;
    const index = input.index.filter(b => b.time <= day);
    const volume = input.volume_windows?.[day] ?? null;
    const snapshot = analyseStructure({
      ...input, daily:bars.slice(Math.max(0,i-124),i+1), as_of:day, index,
      latest_session:day === input.as_of ? input.latest_session : index.at(-1)?.time ?? null,
      periods:{}, stock:input.stock.filter(b => b.time <= day), volume_ratio:volume?.ratio ?? null,
    });
    if (snapshot) frames.push({ bar, volume, snapshot,
      contiguous:index.at(-2)?.time === bars[i-1].time && index.at(-1)?.time === day });
  }
  return frames;
}
