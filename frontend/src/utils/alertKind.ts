/** 预警买卖方向分类（用户 2026-11-17：预警中心按买入/卖出预警分色）。
 *  口径与后端 alerts.py / t0.py / trading.py 推送的 kind 一致；
 *  A股配色约定：红=买/涨，绿=卖/跌（与 K 线蜡烛 #e74c3c/#27ae60 同源）。 */
export type AlertSide = "buy" | "sell" | "neutral";

/** 卖出/风险侧：高位拐点减仓、滞涨、砸盘回落、坎位向下、天量上影勿追高、止损、T+0 卖出/诱多。 */
const SELL_KINDS = [
  "高位拐点", "滞涨预警", "尾盘砸盘", "高开回落", "15坎向下变", "15分钟天量上影",
  "止损提醒", "止损预警", "T+0卖出信号", "T+0诱多警示",
];

/** 买入/机会侧：放量突破、底部拐点/筑底、背离修复、补涨/共振、上穿/冲高/拉升、坎位向上、T+0 买点。 */
const BUY_KINDS = [
  "放量突破", "底部拐点", "买入信号", "筑底", "滞跌背离", "补涨预期", "股债共振",
  "开盘上穿", "开盘冲高", "午盘冲高", "尾盘拉升", "日线放量破前高", "15坎向上变", "T+0买点",
  "开盘上行观察", "15分钟反弹过前开",
];

/** 预警方向：按 kind 关键字匹配（含「止损」的已由预警中心置顶红条带，此处兜底归卖出侧）。 */
export function alertSide(kind: string): AlertSide {
  if (SELL_KINDS.some((k) => kind.includes(k))) return "sell";
  if (BUY_KINDS.some((k) => kind.includes(k))) return "buy";
  return "neutral";
}

/** el-tag 语义色：买入=红(danger)、卖出=绿(success)、T+0 中性=橙(warning)、其余=灰(info)。 */
export function alertTagType(kind: string): "danger" | "success" | "warning" | "info" {
  const side = alertSide(kind);
  if (side === "buy") return "danger";
  if (side === "sell") return "success";
  return kind.includes("T+0") ? "warning" : "info";
}

/** 图表标记/文字用色（与蜡烛红绿同源）。 */
export function alertColor(kind: string): string {
  const side = alertSide(kind);
  if (side === "buy") return "#e74c3c";
  if (side === "sell") return "#27ae60";
  return "#f39c12";
}

/** ---- 预警有效期（用户 2026-11-17）：短周期信号时效短，过期自动隐藏 ----
 *  30 分钟：15 分钟及以下周期的短线信号（结构/拐点/坎位/天量上影/开盘上穿/T+0 全系）
 *  24 小时：日线级与当日联动/时段类（放量破前高/补涨/共振/开盘冲高/尾盘砸盘等——
 *           时段类是对当日的描述，收盘后复盘仍有价值）
 *  止损走置顶红条带（安全类不自动过期，不在预警流过滤范围）。 */
const TTL_SHORT_MIN = ["放量突破", "底部拐点", "高位拐点", "滞跌背离", "筑底", "买入信号",
                       "15坎向上变", "15坎向下变", "15分钟天量上影", "开盘上穿", "15分钟反弹过前开",
                       "T+0买点", "T+0卖出信号", "T+0诱多警示"];

/** 预警有效期（分钟）：短周期 30 分钟；日线/联动/时段类 24 小时；未知类型 24 小时（不误隐藏）。 */
export function alertTtlMinutes(kind: string): number {
  return TTL_SHORT_MIN.some((k) => kind.includes(k)) ? 30 : 24 * 60;
}

/** 预警年龄（分钟）。ts 缺失（旧后端）时按「今天 + HH:MM:SS」估龄，跨午夜回退一天。 */
export function alertAgeMinutes(a: { ts?: string; time: string }): number | null {
  let d: Date | null = a.ts ? new Date(a.ts) : null;
  if (!d || Number.isNaN(d.getTime())) {
    const m = /^(\d{2}):(\d{2}):(\d{2})$/.exec(a.time || "");
    if (!m) return null;
    d = new Date();
    d.setHours(+m[1], +m[2], +m[3], 0);
    if (Date.now() < d.getTime()) d = new Date(d.getTime() - 86400000);  // 跨午夜
  }
  return (Date.now() - d.getTime()) / 60000;
}

/** 预警是否在有效期内。年龄不可得（缺 ts 且 time 解析失败）按有效处理（不误隐藏）。 */
export function alertAlive(a: { ts?: string; time: string; kind: string }): boolean {
  const age = alertAgeMinutes(a);
  return age == null ? true : age <= alertTtlMinutes(a.kind);
}

function tsValue(ts?: string): number {
  if (!ts) return 0;
  const t = new Date(ts).getTime();
  return Number.isNaN(t) ? 0 : t;
}

/** 止损条带按债去重：止损条件持续满足时后端每 30 分钟重提一次（设计如此），
 *  条带只反映当前状态，每债保留 ts 最新的一条快照，避免同一转债堆多条横幅。 */
export function latestAlertPerCode<T extends { code: string; ts?: string }>(rows: T[]): T[] {
  const latest = new Map<string, T>();
  for (const a of rows) {
    const prev = latest.get(a.code);
    if (!prev || tsValue(a.ts) > tsValue(prev.ts)) latest.set(a.code, a);
  }
  return [...latest.values()];
}
