/** Shared closed-bar T research rules. All actions are read-only hypotheses. */
import type { MinuteBar } from './intraday';
import type { Action } from './resonance';
export const T_VERSION = 'intraday-t-v1';
export type TAction = 'WAIT'|'LOW_BUY'|'HIGH_SELL'|'BUY_BACK'|'CLOSE_T'|'STOP_T'|'BLOCK';
export type TLeg = {side:'buy'|'sell'; time:string; price:number; quantity:number; protection:number};
export type TSeries = {five:MinuteBar[]; fifteen:MinuteBar[]; daily:{time:string;close:number}[]; pending?:string|null};
export type TInput = {series:TSeries; at:string; gate:Action; evidence:boolean; quantity:number; available:number; cash:number; count:number; failed?:boolean; open?:TLeg; price?:number};
const finite=(n:unknown):n is number=>typeof n==='number' && Number.isFinite(n);
const same=(a:MinuteBar,b:MinuteBar)=>!!a.provider && !!a.unit && a.provider===b.provider && a.unit===b.unit && a.base===b.base;
const avg=(a:number[])=>a.reduce((s,v)=>s+v,0)/a.length;
const minute=(t:string)=>Number(t.slice(11,13))*60+Number(t.slice(14,16));
const day=(t:string)=>t.slice(0,10);
const close=(b:MinuteBar)=>b.ohlc[1];
const lot=(q:number)=>Math.max(0,Math.floor(q/10)*10);
export function obvChange(bars:MinuteBar[]):number|null {
  const b=bars.slice(-6); if(b.length<6 || b.some(x=>!same(x,b[0]) || !finite(x.volume) || x.volume<0))return null;
  return b.slice(1).reduce((n,x,i)=>n+Math.sign(close(x)-close(b[i]))*x.volume!,0);
}
export function evaluateT(x:TInput) {
  const {series,at}=x, date=day(at), m=minute(at);
  const five=series.five.filter(b=>b.time<=at), fifteen=series.fifteen.filter(b=>b.time<=at);
  const a=five.at(-1), p=five.at(-2), b=fifteen.at(-1), q=fifteen.at(-2);
  const session=five.filter(v=>day(v.time)===date), daily=series.daily.filter(v=>v.time<date).slice(-20);
  const volumeOk=!!a && session.length>0 && session.every(v=>same(v,a)&&finite(v.volume)&&v.volume>=0);
  const sum=volumeOk?session.reduce((n,v)=>n+v.volume!,0):0;
  const vwap=sum>0?session.reduce((n,v)=>n+(v.ohlc[1]+v.ohlc[2]+v.ohlc[3])/3*v.volume!,0)/sum:null;
  const price=x.open&&finite(x.price)&&x.price>0?x.price:a?close(a):null;
  const ratio=a?.ratio??null, obv=obvChange(five);
  const previousLow=five.length>=7?Math.min(...five.slice(-7,-1).map(v=>v.ohlc[2])):null;
  const previousHigh=five.length>=7?Math.max(...five.slice(-7,-1).map(v=>v.ohlc[3])):null;
  const dailyWeak=daily.length===20 && daily[19].close<avg(daily.map(v=>v.close)) && daily[19].close<daily[18].close && daily[18].close<daily[17].close;
  const singleDown=fifteen.length>=4 && fifteen.slice(-4).every((v,i,arr)=>i===0||close(v)<close(arr[i-1])) && b?.hist!=null && b.hist<0;
  const flags:{name:string;low:boolean|null;high:boolean|null;weight:number}[]=[];
  const result=(action:TAction,reason:string,qty=0,protection:number|null=null)=>({version:T_VERSION,action,reason,quantity:qty,protection,price,vwap,ratio,obv,flags,time:a?.time??'',confirmation:b?.time??'',count:x.count,deadline:date+' 14:50:00',score:flags.reduce((n,f)=>n+(f.low===true?f.weight:0),0),highScore:flags.reduce((n,f)=>n+(f.high===true?f.weight:0),0)});
  if(!x.evidence || x.gate==='BLOCK' || x.gate==='REDUCE_ONLY' || series.pending || !a || !b || !price || day(a.time)!==date || day(b.time)!==date || minute(a.time)>m || (m-minute(a.time)>5 && !(m>=780&&m<785&&minute(a.time)===690)) || (m-minute(b.time)>15 && !(m>=780&&m<795&&minute(b.time)===690)))return result('BLOCK','核心门禁或 5/15 分钟证据不足；暂停做 T，已有模拟腿待核对');
  if(x.open){
    if(day(x.open.time)!==date)return result('STOP_T','隔日未闭合模拟腿，人工核对');
    const stopped=x.open.side==='buy'?price<=x.open.protection:price>=x.open.protection;
    if(stopped)return result('STOP_T','触及模拟保护参考线',x.open.quantity,x.open.protection);
    if(m>=890)return result('CLOSE_T','收盘前核对等量回补/了结，成交仍需确认',x.open.quantity,x.open.protection);
    if(vwap!=null && (x.open.side==='buy'?price>=vwap:price<=vwap))return result(x.open.side==='sell'?'BUY_BACK':'CLOSE_T','回归成交量加权典型价',x.open.quantity,x.open.protection);
    return result('WAIT','已有模拟腿，等待回归均价或保护触发',x.open.quantity,x.open.protection);
  }
  if(m>=885)return result('WAIT','临近收盘，不新增做 T');
  if(x.failed)return result('WAIT','本日首次模拟失败，停止新增做 T');
  if(x.count>=2)return result('WAIT','今日已达两次模拟做 T 上限');
  if(!x.quantity || !finite(x.available) || x.available<0)return result('WAIT','需已核实底仓与可用数量');
  const vol=finite(ratio)&&!!p&&a.volume!=null&&same(a,p)&&obv!=null;
  const recent=session.slice(-6); const selloff=recent.some(v=>finite(v.ratio)&&v.ratio>2.5&&close(v)<v.ohlc[0]&&same(v,a));
  const shrink=session.slice(-3).some(v=>finite(v.ratio)&&v.ratio<.8&&close(v)>v.ohlc[0]&&same(v,a));
  flags.push({name:'成交量 / OBV',weight:40,low:vol?selloff:null,high:vol?shrink:null});
  const ma=fifteen.length>=20?avg(fifteen.slice(-20).map(close)):null;
  const wick=b.ohlc[3]-b.ohlc[2], lower=Math.min(b.ohlc[0],close(b))-b.ohlc[2];
  const w=fifteen.slice(-5);
  const doubleBottom=w.length===5&&w[1].ohlc[2]<w[0].ohlc[2]&&w[3].ohlc[2]<w[2].ohlc[2]&&Math.abs(w[1].ohlc[2]/w[3].ohlc[2]-1)<.003&&close(w[4])>close(w[3]);
  const rebound=!!q&&(close(b)>close(q)&& ((wick>0&&lower>=wick*.35) || doubleBottom));
  flags.push({name:'均线 / 15分形态',weight:30,low:ma!=null&&vwap!=null&&daily.length===20?rebound&&price<vwap*.998&&!dailyWeak&&!singleDown:null,high:ma!=null&&vwap!=null&&daily.length===20?price>vwap*1.004&&close(b)>ma&&!dailyWeak:null});
  const recent15=fifteen.filter(v=>day(v.time)===date).slice(-3);
  const macdCross=recent15.some((v,i)=>i>0&&finite(v.hist)&&finite(recent15[i-1].hist)&&recent15[i-1].hist!<0&&v.hist>=0);
  flags.push({name:'MACD',weight:20,low:finite(b.hist)&&finite(q?.hist)?macdCross&&b.hist>=0:null,high:finite(b.hist)&&finite(q?.hist)?b.hist>0&&b.hist<q!.hist!:null});
  const kd=finite(b.k)&&finite(b.d)&&finite(q?.k)&&finite(q?.d);
  const cross=(up:boolean)=>recent15.some((v,i)=>{const prev=recent15[i-1];return !!prev&&finite(v.k)&&finite(v.d)&&finite(prev.k)&&finite(prev.d)&&(up?prev.k<=prev.d&&v.k>v.d&&Math.min(v.k,prev.k)<20:prev.k>=prev.d&&v.k<v.d&&Math.max(v.k,prev.k)>80);});
  flags.push({name:'KDJ',weight:10,low:kd?cross(true)&&b.k!>b.d!:null,high:kd?cross(false)&&b.k!<b.d!:null});
  if(flags.some(f=>f.low===null||f.high===null))return result('WAIT','指标预热或量能口径不足');
  if(dailyWeak||singleDown)return result('WAIT','日线弱势或单边下跌，暂停做 T');
  if(flags.every(f=>f.low) && previousLow!=null){const qty=lot(Math.min(x.quantity*.2,x.cash/(price*1.01)));if(qty>=10)return result('LOW_BUY','四指标低吸共振，模拟参考 20% 底仓',qty,Math.min(previousLow,a.ohlc[2]));}
  if(flags.every(f=>f.high) && previousHigh!=null){const qty=lot(Math.min(x.quantity*.2,x.available));if(qty>=10)return result('HIGH_SELL','四指标高抛共振，模拟参考 20% 底仓',qty,Math.max(previousHigh,a.ohlc[3]));}
  return result('WAIT','等待四指标同时确认；部分满足仅观察');
}
export type TSignal=ReturnType<typeof evaluateT>;
export const T_LABEL:Record<TAction,string>={WAIT:'等待观察',LOW_BUY:'低吸推演',HIGH_SELL:'高抛推演',BUY_BACK:'回补推演',CLOSE_T:'了结核对',STOP_T:'保护触发',BLOCK:'门禁阻断'};
export const T_COSTS={commission:.0002,minCommission:1,slippage:.0005};
export type TTrade={started:TLeg; ended:string; exitPrice:number; net:number; fees:number; slippage:number; reason:string};
export function simulatedLeg(side:'buy'|'sell',quantity:number,raw:number,time:string,protection:number):TLeg {
  return {side,quantity,price:raw*(side==='buy'?1+T_COSTS.slippage:1-T_COSTS.slippage),time,protection};
}
export function completeLeg(leg:TLeg,raw:number,time:string,reason:string):TTrade {
  const exit=simulatedLeg(leg.side==='buy'?'sell':'buy',leg.quantity,raw,time,leg.protection);
  const fees=[leg.price,exit.price].reduce((n,p)=>n+Math.max(T_COSTS.minCommission,p*leg.quantity*T_COSTS.commission),0);
  const entryRaw=leg.price/(leg.side==='buy'?1+T_COSTS.slippage:1-T_COSTS.slippage);
  return {started:leg,ended:time,exitPrice:exit.price,net:(leg.side==='buy'?exit.price-leg.price:leg.price-exit.price)*leg.quantity-fees,fees,slippage:(raw+entryRaw)*leg.quantity*T_COSTS.slippage,reason};
}
