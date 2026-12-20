/** Read-only risk overlays. Percentages are points, quote spread is in basis points. */
import type { Limits, Policy, evaluateGate } from "./advisorGate";
import type { MinuteData, Tick } from "./intraday";
import type { RiskReport } from "@/api/risk";
import type { minuteStructure, StructureBar } from "./swing";

export type Action="BLOCK"|"REDUCE_ONLY"|"TIGHTEN"|"ALLOW";
const actions:Action[]=["BLOCK","REDUCE_ONLY","TIGHTEN","ALLOW"];
export const instructions:Record<Action,string>={
  BLOCK:"仅观察与核对，禁开仓、加仓及自动市价清仓",
  REDUCE_ONLY:"禁新增敞口，持仓仅复核限价分批减仓 25%–50%",
  TIGHTEN:"仅底仓保护或做 T 评估，降低单券上限，保护线只上移",
  ALLOW:"可继续常规策略评估，仍须独立交易核验",
};
export interface Series {
  code:string; name:string; time:string|null; trend?:number[]; price?:number; change?:number|null;
  ratio?:number|null; ma20?:number|null; vwap?:number|null; drawdown?:number; prior?:number; opening?:number;
}
export interface Context {
  indices:Series[]; stock:Series; sector:Series; stock_bars:(StructureBar & {ratio:number|null})[];
  history:{day:string;premium:number;conversion:number}[];
}
type Quote={time:string;price:number;change:number};
type Book=Quote & {bids:([number,number]|null)[];asks:([number,number]|null)[];spread:number|null};
export interface Depth {
  code:string;stock_code:string; checked:string; connected:boolean; bond:Book|null;stock:Book|null;
  indices:Record<string,Quote>;
  breadth:{time:string;source:string;sector:string;stock_status:string;rising:number;total:number;leader_broken:boolean}|null;
  broker:{reason:string;as_of:string|null;complete:boolean;orders:{side:string;price:number;num:number;status:string;matched:boolean;remaining:number|null}[]};
}
export interface Notices {
  code:string;checked:string;total:number|null;fetched:number;search_complete:boolean;items:{
    day:string;title:string;url:string;sha256?:string;
    fields:{call?:boolean;last_trade?:string;call_date?:string;record_date?:string;no_call_notice?:boolean;
      sellback?:string[];conversion_paused?:boolean;new_conversion?:number;effective_date?:string};
  }[];
}
const finite=(n:unknown):n is number=>typeof n==="number" && Number.isFinite(n);
const clamp=(n:number)=>Math.min(100,Math.max(0,n));
const mean=(v:number[])=>v.reduce((a,b)=>a+b,0)/v.length;
export function isFresh(stamp:string|undefined,now:number,seconds=15){
  if(!stamp) return false;
  const age=now-Date.parse(stamp.replace(" ","T")+(/[Zz]|[+-]\d\d:\d\d$/.test(stamp)?"":"+08:00"));
  return age>=0 && age<=seconds*1000;
}
type Band={low:number;high:number};
export function projection(s:Band,r:Band,conversion:number,bond:number,stock:number,history:number[],
  tick=.001,discount=.1,cap?:number,floor?:number){
  if(![s.low,s.high,r.low,r.high,conversion,bond,stock,tick].every(v=>finite(v)&&v>0) ||
     s.low>s.high || r.low>r.high || s.high>=r.low || !(discount>=0 && discount<=.2) ||
     (cap!=null && !(finite(cap)&&cap>0)) || (floor!=null && !(finite(floor)&&floor>0)) ||
     (cap!=null && floor!=null && cap<floor) || history.length!==20 || !history.every(p=>finite(p)&&p>-100)) return;
  const sorted=[...history].sort((a,b)=>a-b);
  const ratio=100/conversion, current=(bond/(stock*ratio)-1)*100;
  const p20=sorted[3], target=(sorted[9]+sorted[10])/2, rank=sorted.filter(x=>x<=current).length*5;
  const anchor=Math.min(current,p20), defensive=Math.min(current,target);
  const resistance=Math.max(current,target)*(1-discount);
  function round(price:number,up:boolean) {
    const bounded=Math.min(cap??Infinity,Math.max(floor??0,price));
    const n=bounded/tick;
    let units=up?Math.ceil(n-1e-9):Math.floor(n+1e-9);
    if(cap!=null)units=Math.min(units,Math.floor(cap/tick+1e-9));
    if(floor!=null)units=Math.max(units,Math.ceil(floor/tick-1e-9));
    return +(units*tick).toFixed(8);
  }
  const map=(z:Band,p:number,up=false)=>[z.low,z.high].map(v=>round(v*ratio*(1+p/100),up));
  const conservative=map(s,defensive), base=map(s,anchor), ceiling=map(r,resistance,true);
  if(![...conservative,...base,...ceiling].every(v=>finite(v)&&v>0 && v<=(cap??Infinity) && v>=(floor??0))) return;
  return {ratio,current,p20,target,rank,anchor,conservative,base,ceiling,
    downside:(conservative[0]/bond-1)*100, reprice:(stock*ratio*(1+target/100)/bond-1)*100};
}
export function classify(score:number,l:Limits,reduce:boolean,tighten:boolean):Action{
  if(!finite(score)||score<l.block)return "BLOCK";
  if(reduce || score<l.reduce)return "REDUCE_ONLY";
  if(tighten || score<l.tighten)return "TIGHTEN";
  return "ALLOW";
}
export interface Memory {action:Action;since?:number;target?:Action;at:number}
export function transition(old:Memory|undefined,raw:Action,score:number|null,l:Limits,now:number):Memory{
  if(!old || actions.indexOf(raw)<=actions.indexOf(old.action)) return {action:raw,at:now};
  const margin=({REDUCE_ONLY:l.block,TIGHTEN:l.reduce,ALLOW:l.tighten} as Record<string,number>)[raw]+3;
  if(!finite(score)||score<margin)return {action:old.action,at:now};
  const since=old.target===raw && old.since!=null && now>=old.at && now-old.at<=15000 ? old.since : now;
  return now-since>=l.cooldown*1000 ? {action:raw,at:now} : {action:old.action,since,target:raw,at:now};
}

type Zones=ReturnType<typeof minuteStructure>;
export function stockState(context:Context,current:Zones,previous:Zones,lookback?:(n:number)=>Zones){
  const bars=context.stock_bars, prior=bars.at(-2), last=bars.at(-1);
  if(!current || !previous || !last || !prior || last.time!==context.stock.time)return;
  // Freeze the original edge before the first break. A wick alone cannot confirm.
  let lost=previous.broken, cleared=previous.crossed;
  for(let n=2;lookback && n<=12 && n<bars.length-20 && (!lost || !cleared);n++){
    const old=lookback(n), tail=bars.slice(-n);
    if(!lost && old?.broken && tail.every(b=>b.ohlc[1]<old.broken!.low))lost=old.broken;
    if(!cleared && old?.crossed && tail.every(b=>b.ohlc[1]>old.crossed!.high))cleared=old.crossed;
  }
  const support=lost??current.broken??current.supports[0];
  const resistance=cleared??current.crossed??current.resistances[0];
  const atr=previous.atr;
  if(!support || !resistance || !(atr>0))return;
  const confirmed=(edge:number,sign:number)=>sign*(prior.ohlc[1]-edge)>0 && sign*(last.ohlc[1]-edge)>0 &&
    ((last.ratio??0)>=1.5 || sign*(last.ohlc[1]-edge)>=.25*atr);
  const broken=!!lost && confirmed(support.low,-1), breakout=!!cleared && confirmed(resistance.high,1);
  const {prior:close,opening}=context.stock;
  const reset=!!(close && opening && ((close>=support.high && opening<support.low) ||
    (close<=resistance.low && opening>resistance.high)));
  return {support,resistance,atr,broken,breakout,reset,buffer:(last.ohlc[1]-support.low)/atr};
}

export interface ScoreInputs {
  index:number;sector:number;stock:number;bond:number;divergence:number;clause:number;
  concentrated:boolean;broken:boolean;rank:number;detached:boolean;weak:boolean;restricted:boolean;hit:boolean;
}
export function weighted(x:ScoreInputs,l:Limits) {
  const parts=[x.index,x.sector,x.stock,x.bond].map(clamp);
  const penalties=[x.divergence,x.clause].map(n=>Math.min(25,Math.max(0,n)));
  const total=clamp(parts.reduce((sum,v,i)=>sum+v*[.2,.2,.3,.3][i],0)-penalties[0]-penalties[1]);
  const raw=classify(total,l,x.concentrated || (x.broken && x.rank>=90) || x.detached || penalties[1]>=15 || x.hit,
    x.weak || x.broken || x.restricted || penalties.some(n=>n>0));
  const reasons=[
    x.concentrated && "集中度超限", x.broken && (x.rank>=90?"正股破位且溢价高分位":"正股确认破位"),
    x.detached && "股债脱锚", x.hit && "放量失守折算防守线", x.weak && "指数或行业走弱",
    x.restricted && "条款或追高限制", penalties[0]>0 && "股债背离", penalties[1]>0 && "条款窗口或覆盖风险",
  ].filter(Boolean);
  return {parts,penalties,total,raw,reasons};
}
export function evaluateContext(data:MinuteData,depth:Depth|undefined,news:Notices|undefined,
  levels:ReturnType<typeof stockState>,report:RiskReport|undefined,gate:ReturnType<typeof evaluateGate>,
  policy:Policy|undefined,now:number,tick:Tick|null){
  const c=data.context, q=depth?.bond, st=depth?.stock, review=data.evidence?.review;
  const day=data.checked.slice(0,10), issues:string[]=[];
  const missing=(s:string)=>issues.push(s);
  const active=!!data.active && isFresh(data.checked,now,20);
  if(!active || data.pending || !isFresh(data.as_of,now,Number(data.period)*60) ||
     data.bars.at(-1)?.time!==data.as_of)missing("非盘中或收盘线滞后");
  if(gate.blocked)missing("基础门禁未通过");
  if(!policy)missing("配置未核实");
  if(!depth?.connected || !isFresh(depth.checked,now))missing("交易客户端离线或过期");
  if(!report || report.orders==null || (report.ledger_type==="live_account" && !depth?.broker.complete))missing("在途委托未全量核实");
  const synced=!!(q && st && [q,st].every(b=>finite(b.price) && b.price>0 && finite(b.change)) &&
    isFresh(q.time,now) && isFresh(st.time,now) && q.time===st.time &&
    depth?.code===data.code && depth.stock_code===c?.stock.code);
  if(!synced)missing("股债快照不同步或过期");
  const l=policy?.limits;
  if(!q || !finite(q.spread) || q.spread<=0 || q.spread>(l?.maxSpread??0) ||
    ![q.bids[0],q.asks[0]].every(x=>x && x.every(v=>finite(v)&&v>0)))missing("盘口缺档或价差过大");
  const indices=c?.indices??[];
  if(indices.map(x=>x.code).sort().join()!=="000001,399001,399006" ||
     indices.some(x=>x.time!==data.as_of || !finite(x.price) || !finite(x.change) || !finite(x.vwap) ||
      !finite(x.ma20) || !finite(x.ratio) || !finite(x.drawdown) || !isFresh(depth?.indices[x.code]?.time,now) ||
      !finite(depth?.indices[x.code]?.price) || !finite(depth?.indices[x.code]?.change)))missing("三指数或同段量能不全");
  const breadth=depth?.breadth;
  if(!breadth || !breadth.source || typeof breadth.leader_broken!=="boolean" ||
     !(breadth.total>0 && breadth.rising>=0 && breadth.rising<=breadth.total) ||
     breadth.sector!==c?.sector.name || !isFresh(breadth.time,now) || !finite(c?.sector.change) ||
     c?.sector.time!==data.as_of)missing("行业行情、扩散度或龙头状态缺失");
  const tradable=!!breadth && isFresh(breadth.time,now) && breadth.stock_status==="continuous" &&
    !!st && finite(st.spread) && st.spread>0;
  if(!tradable)missing("正股停牌、封板或状态待核");
  if(!levels || !finite(c?.stock.change) || c?.stock.time!==data.as_of)missing("正股价区或同刻行情不足");
  const announcements=news?.items??[];
  const call=announcements.some(n=>n.fields.call);
  const sellback=announcements.find(n=>n.fields.sellback && n.fields.sellback[1]>=day)?.fields.sellback;
  const paused=announcements.some(n=>n.fields.conversion_paused && n.fields.sellback && n.fields.sellback[0]<=day && day<=n.fields.sellback[1]);
  const adjustments=announcements.filter(n=>n.fields.effective_date && n.fields.new_conversion);
  const applied=adjustments.filter(n=>n.fields.effective_date!<=day).sort((a,b)=>b.fields.effective_date!.localeCompare(a.fields.effective_date!))[0];
  const pending=!!review?.pending_adjustment || adjustments.some(n=>n.fields.effective_date!>day);
  const conversion=review?.effective_conversion;
  const validConversion=finite(conversion) && conversion>0 && review?.terms_verified===true &&
    !!review.effective_date && review.effective_date<=day && conversion===tick?.convert_price &&
    (!applied || applied.fields.effective_date!<review.effective_date ||
      (applied.fields.effective_date===review.effective_date && adjustments.every(n=>
        n.fields.effective_date!==review.effective_date || n.fields.new_conversion===conversion)));
  if(!validConversion)missing("INVALID_CONV_PRICE · 生效转股价待核");
  const reset=levels?.reset || review?.ex_date_today || applied?.fields.effective_date===day || review?.effective_date===day;
  if(reset)missing("REGIME_RESET · 跨日跳空或调价，重建价区");
  if(!news || news.code!==data.code || !isFresh(news.checked,now,1800) || !news.search_complete || !news.total || news.fetched!==news.total ||
      !finite(review?.coverage) || !review?.reviewed_at || announcements.some(n=>n.day>=review.reviewed_at!.slice(0,10) && !Object.keys(n.fields).length))
    missing("公告覆盖或正文待核");
  if(call)missing("强赎实施公告，限退出核对");
  if(review?.conversion_open!==true || paused)missing("转股期外、暂停或未核实");
  if(!finite(review?.days_to_exit))missing("退出窗口待核");
  const history=c?.history??[];
  if(history.length!==20)missing("收盘溢价样本 "+history.length+"/20");
  else if(history.some((h,i)=>!finite(h.conversion) || h.conversion<=0 || h.day>=(i?history[i-1].day:day) ||
     (review?.effective_date && h.day>=review.effective_date && h.conversion!==conversion)))
    missing("历史转股价或交易日不一致");
  if(!finite(data.evidence?.premium_before))missing("前收溢价缺失");
  const projectionResult=validConversion && synced && tradable && !reset && levels && l && !paused &&
    review?.conversion_open===true && !call && !gate.exitOnly && !data.evidence?.conflict &&
    active && !data.pending && c?.stock.time===data.as_of && finite(q?.spread) && q.spread<=l.maxSpread ?
    projection(levels.support,levels.resistance,conversion,q.price,st.price,history.map(h=>h.premium),
      review.tick_size,l.discount,review.clause_cap,review.clause_floor):undefined;
  const position=report?.positions.find(p=>p.code===data.code);
  const weight=position?position.weight:0;
  const holdings=report?.positions??[];
  const industry=(code:string)=>report?.market[code]?.profile?.industry;
  const sectorWeight=holdings.filter(p=>industry(p.code)===c?.sector.name).reduce((sum,p)=>sum+(p.weight??0),0);
  if(!finite(weight)||holdings.some(p=>!industry(p.code)||!finite(p.weight)))missing("持仓集中度待核");
  const concentrated=!!l && ((weight??0)>l.maxWeight || sectorWeight>l.sectorWeight);
  if(!issues.length && !projectionResult)missing("转债折算区间无效");
  if(projectionResult && gate.limits && (projectionResult.current<0 ||
    Math.abs(projectionResult.current-(data.evidence?.premium_before??0))>=gate.limits.drop))missing("五档溢价重定价待核");
  const result={issues,projection:issues.length?undefined:projectionResult,weight,sectorWeight,concentrated,pending,call,paused,sellback};
  if(issues.length || !c || !projectionResult || !l || !breadth || !st || !q || !review || !levels)
    return {...result,score:undefined};
  const idx=mean(indices.map(x=>{
    const live=depth!.indices[x.code];
    return clamp(50+(live.price>=x.vwap!?12:-12)+(live.price>=x.ma20!?12:-12)+
      x.drawdown!*5+Math.sign(live.change)*Math.min(15,x.ratio!*8));
  }));
  const sector=clamp(35+c.sector.change!*6+40*breadth.rising/breadth.total-(breadth.leader_broken?25:0));
  const indexChange=mean(indices.map(x=>depth!.indices[x.code].change));
  const rs=st.change-indexChange;
  const stock=clamp(55+Math.max(-2,Math.min(2,levels.buffer))*10+rs*5-(levels.broken?35:0)+
    (levels.breakout?10:st.price>=levels.resistance.low?-10:0));
  const {rank,current,target}=projectionResult;
  const size=q.bids.reduce((n,b)=>n+(b?.[1]??0),0);
  const asks=q.asks.reduce((n,b)=>n+(b?.[1]??0),0);
  const bond=clamp(85-rank*.45+20*size/(size+asks)-q.spread!*.5-
    Math.max(0,q.price+current-140)*(review.type==="equity"?.1:review.type==="debt"?.3:.2));
  const rise=current-data.evidence!.premium_before!;
  const divergence=(levels.broken || st.change<0) && rise>0 ? Math.min(25,rise*2+(levels.broken?10:0)):0;
  const clause=(review.coverage!<.8?15:0)+(sellback?15:0)+(review.rating_warning||review.delist_warning?20:0)+
    (gate.codes.some(r=>r.code==="CALL_COUNTDOWN_ALERT")?10:0)+(review.days_to_exit!<=10?5:0);
  const detached=rank>=95 && current>target && st.change<0 && q.change>0;
  const hit=data.bars.at(-1)!.ohlc[1]<projectionResult.conservative[0] && (data.bars.at(-1)!.ratio??0)>=1.5;
  return {...result,score:weighted({index:idx,sector,stock,bond,divergence,clause,concentrated,rank,
    detached,hit,weak:idx<50 || sector<50 || c.sector.change!<0 || indexChange<0,
    restricted:pending || !gate.canChase,broken:levels.broken},l)};
}
