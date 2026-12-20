/** Display-only guard. Never a broker order or a trading authorization. */
import type { Tick } from "./intraday";

type Kind = "equity" | "balanced" | "debt";
export interface Thresholds {
  callDays:number; exitDays:number; resetDays:number; premium:number; swing:number; drop:number;
  callRemaining:number; weakDays:number; floorMonths:number; hotRatio:number;
}
export interface Limits {
  block:number; reduce:number; tighten:number; cooldown:number; maxWeight:number; sectorWeight:number;
  maxSpread:number; discount:number;
}
export interface Policy {
  limits:Limits; created_at?:string;
  version:string; operator:string; effective_from:string; groups: Record<Kind,Thresholds>;
}
// Append a new snapshot for the next trading day. Each chart pins one version.
export const policies:Policy[]=[{
  version:"SR-M1",operator:"Codex",effective_from:"2026-12-20",
  limits:{block:35,reduce:55,tighten:75,cooldown:180,maxWeight:20,sectorWeight:35,maxSpread:30,discount:0.1},
  groups:{
    equity:{callDays:10,exitDays:5,resetDays:15,premium:40,swing:8,drop:15,callRemaining:3,weakDays:2,floorMonths:6,hotRatio:2},
    balanced:{callDays:10,exitDays:5,resetDays:15,premium:50,swing:10,drop:15,callRemaining:3,weakDays:2,floorMonths:6,hotRatio:2},
    debt:{callDays:10,exitDays:5,resetDays:20,premium:60,swing:12,drop:20,callRemaining:3,weakDays:2,floorMonths:6,hotRatio:2},
  },
}];
export function policyAt(day:string, history=policies) {
  let prior="";
  const versions=new Set<string>();
  for (const p of history) {
    if (!p.operator?.trim() || !p.version?.trim() || versions.has(p.version.trim()) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(p.effective_from) ||
        new Date(p.effective_from).toISOString().slice(0,10)!==p.effective_from || p.effective_from<=prior)
      throw new Error("策略生效日、版本或操作人不合法");
    const l=p.limits;
    if(!l || !Object.values(l).every(Number.isFinite) || !(l.block>0 && l.block<l.reduce && l.reduce<l.tighten && l.tighten<=95 &&
      l.maxWeight>0 && l.maxWeight<=l.sectorWeight && l.sectorWeight<=100 && l.cooldown>=180 && l.cooldown<=300 &&
      l.maxSpread>0 && l.maxSpread<=200 && l.discount>=0 && l.discount<=0.2)) throw new Error("评分阈值无效");
    for (const k of ["equity","balanced","debt"] as const) {
      const g=p.groups[k];
      if (!g || ![g.callDays,g.exitDays,g.resetDays,g.callRemaining,g.weakDays,g.floorMonths].every(n=>Number.isInteger(n)&&n>0&&n<=30) ||
          ![g.premium,g.swing,g.drop,g.hotRatio].every(n=>Number.isFinite(n)&&n>0))
        throw new Error("风控阈值无效");
    }
    versions.add(p.version.trim());
    prior=p.effective_from;
  }
  const selected=history.filter(p=>p.effective_from<=day).at(-1);
  return selected && structuredClone(selected);
}
export interface Evidence {
  conflict:boolean; call_hint:boolean; sellback:string[]|null; premium_before:number|null;
  review:{
    source?:string; operator?:string; reviewed_at?:string; type?:Kind; terms_verified?:boolean;
    call_announced?:boolean; call_days?:number; call_required_days?:number; days_to_exit?:number; reset_days?:number;
    weak_days_after_refusal?:number; months_to_maturity?:number; floor_limited?:boolean;
    effective_conversion?:number; effective_date?:string; pending_adjustment?:boolean; conversion_open?:boolean;
    clause_cap?:number; clause_floor?:number; tick_size?:number; coverage?:number;
    rating_warning?:boolean; delist_warning?:boolean; ex_date_today?:boolean;
  };
}
interface GuardInput {
  policy:Policy|undefined; evidence?:Evidence|null; tick?:Tick|null; age:number|null; ratio:number|null;
  session:boolean; stale:boolean; conflict:boolean; accountBlocked:boolean; statusVerified:boolean;
}
export function evaluateGate(input:GuardInput) {
  const {policy,evidence:e,tick:t,age,ratio}=input;
  const review=e?.review??{};
  const kind=review.type==="equity"||review.type==="debt"?review.type:"balanced";
  const limits=policy?.groups[kind];
  const codes:{code:string;level:"CRIT"|"WARN"|"INFO";message:string}[]=[];
  const add=(code:string,message:string,level:"CRIT"|"WARN"|"INFO"="CRIT")=>codes.push({code,level,message});
  const days=review.days_to_exit;
  if (input.conflict || e?.conflict) add("CALL_DATE_CONFLICT","赎回日期冲突，核实最后交易日");
  if (review.call_announced===true || (limits && days!=null && Number.isInteger(days) && days<=limits.exitDays))
    add("CALL_TRIGGERED_EXIT","强赎或截止临近，限退出核对"+(days!=null?" · 剩余 "+days+" 个交易日":""));
  const premium=t?.premium, before=e?.premium_before;
  if (limits && premium!=null && (premium<0 || (before!=null && Math.abs(premium-before)>=limits.drop)))
    add("PREMIUM_ANOMALY_DROP","溢价异常，核实转股价与正股状态");
  if (!input.session) add("MARKET_CLOSED","非连续交易时段");
  if (input.stale || !t || !Number.isFinite(t.price) || !(t.price>0) || age==null || !Number.isFinite(age) || age<0 || age>10) add("STALE_QUOTE","行情过期或缺口");
  if (!t?.best_ask || !t.best_bid || !Number.isFinite(t.best_bid) || !Number.isFinite(t.best_ask) ||
      t.best_bid<=0 || t.best_ask<t.best_bid) add("NO_ORDERBOOK","盘口待核");
  if (!input.statusVerified) add("UNVERIFIED_STATUS","交易状态待核");
  if (input.accountBlocked) add("ACCOUNT_GUARD","账户证据未通过");
  if (!limits || !e || review.terms_verified!==true || !review.source || !review.operator ||
      !review.type || !["equity","balanced","debt"].includes(review.type) ||
      typeof review.call_announced!=="boolean" || !Number.isInteger(review.call_days) || !Number.isInteger(review.reset_days) ||
      !Number.isFinite(premium) || !Number.isFinite(before) || !Number.isFinite(ratio) || e.call_hint || !!e.sellback)
    add("EVIDENCE_MISSING","条款、估值或量能待核");
  if (limits) {
    if ((review.call_days??0)>=limits.callDays || (review.call_required_days!=null && review.call_days!=null &&
        review.call_required_days-review.call_days<=limits.callRemaining))
      add("CALL_COUNTDOWN_ALERT","强赎计数预警，仅观察回踩，禁追高","WARN");
    const swing=t?.high && t.low && t.low>0 ? (t.high/t.low-1)*100 : null;
    if (premium!=null && premium>limits.premium && ((swing??0)>=limits.swing || (ratio??0)>=limits.hotRatio))
      add("PREMIUM_EXTREME_HIGH","溢价过高·慎追，防回吐","WARN");
    if ((review.weak_days_after_refusal??0)>=limits.weakDays || ((review.months_to_maturity??99)<limits.floorMonths && review.floor_limited))
      add("DOWNWARD_RESET_FAIL_RISK","下修预期落空，禁博弈买点，持仓反弹时复核减仓","WARN");
    else if ((review.reset_days??0)>=limits.resetDays) add("DOWNWARD_RESET_WATCH","下修博弈未兑现，禁重仓追涨","INFO");
  }
  const blocked=codes.some(c=>c.level==="CRIT");
  const exitOnly=codes.some(c=>c.code==="CALL_TRIGGERED_EXIT");
  return {codes,blocked,exitOnly,kind,limits,canChase:!blocked && codes.length===0,
    canPulse:!blocked && !codes.some(c=>c.level==="WARN")};
}
export type Badge = {key:"SL"|"TP"|"B"|"成本"|"卖出";price:number;detail:string};
export function proposals(gate:ReturnType<typeof evaluateGate>, x:{
  stop?:number;target?:number;cost?:number;price:number;ratio:number|null;
  breakout:boolean;rebound:boolean;bearish:boolean;
}) {
  const result:Badge[]=[];
  if (x.cost) {
    result.push({key:"成本",price:x.cost,detail:"账本成本"});
    if(x.stop) result.push({key:"SL",price:x.stop,detail:x.price<=x.stop?"收盘触及保护":"保护"});
    if(x.target && !gate.exitOnly) result.push({key:"TP",price:x.target,detail:x.price>=x.target?"收盘触及止盈":"止盈"});
    if(gate.exitOnly || (!gate.blocked && x.bearish))
      result.push({key:"卖出",price:x.price,detail:gate.exitOnly?"退出核对":"放量下跌确认"});
  } else if(!gate.blocked && x.ratio!=null && x.ratio>=1.5 &&
    ((gate.canChase && x.breakout) || x.rebound)) {
    result.push({key:"B",price:x.price,detail:x.rebound?"支撑回收量价确认":"放量突破阻力"});
  }
  return result;
}

// Compare against the levels visible BEFORE the new close. Replays and revised
// bars may update the chart but must never generate a new crossing alert.
export function crossing(input:{
  previous:number; price:number; badges:Badge[]; support?:number; resistance?:number;
  continuous:boolean; allowed:boolean; elapsedMs:number;
}) {
  const {previous,price,badges,support,resistance,elapsedMs}=input;
  if (!input.continuous || !input.allowed || !(elapsedMs>=0 && elapsedMs<60000)) return;
  const stop=badges.find(b=>b.key==="SL")?.price;
  const target=badges.find(b=>b.key==="TP")?.price;
  if (stop!=null && previous>stop && price<=stop) return {key:"SL",price:stop};
  if (target!=null && previous<target && price>=target) return {key:"TP",price:target};
  if (support!=null && previous>=support && price<support) return {key:"S1",price:support};
  if (resistance!=null && previous<=resistance && price>resistance) return {key:"R1",price:resistance};
}
