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
