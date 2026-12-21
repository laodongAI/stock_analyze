import {createInterface} from 'node:readline';
import {evaluateT,simulatedLeg,completeLeg,T_VERSION,T_COSTS} from '../frontend/src/utils/intradayTStrategy.ts';
const reports=[];
const holdings=100, initialCash=50000;
for await(const line of createInterface({input:process.stdin})){
  const {code,day,series}=JSON.parse(line);
  const bars=series.five.filter(b=>b.time.startsWith(day));
  const fifteens=series.fifteen.filter(b=>b.time.startsWith(day));
  const report={code,day,bars:bars.length,confirmationBars:fifteens.length,strictBlocked:bars.length,missing:0,signals:0,skipped:0,trades:[],unclosed:null,net:0,drawdown:0,maxConsecutiveLoss:0,excluded:null};
  // This is a research-only scenario. Historical live-account, L1, trading status and announcement gates cannot be reconstructed from OHLC.
  if(series.pending||bars.length!==48||fifteens.length!==16){report.excluded='当日已结束 K 线不完整';reports.push(report);continue;}
  let open, count=0, pending, cash=initialCash, peak=0, equity=0, losses=0;
  for(const bar of bars){
    // An action at the previous bar close can only fill at the subsequent bar open.
    if(pending){
      const s=pending; pending=undefined;
      const [price,,low,high]=bar.ohlc;
      if(!(price>0&&high>low&&bar.volume>0)){report.skipped++;}
      else if(open){const t=completeLeg(open,price,bar.time,s.action);report.trades.push(t);report.net+=t.net;cash+=t.net;open=undefined;losses=t.net<0?losses+1:0;report.maxConsecutiveLoss=Math.max(report.maxConsecutiveLoss,losses);}
      else if(s.action==='LOW_BUY'||s.action==='HIGH_SELL'){
        if(s.action==='LOW_BUY'&&price*s.quantity*1.01>cash)report.skipped++;
        else {open=simulatedLeg(s.action==='LOW_BUY'?'buy':'sell',s.quantity,price,bar.time,s.protection);count++;}
      }
    }
    const input={series,at:bar.time,gate:'ALLOW',evidence:true,quantity:holdings,available:holdings,cash,count,failed:report.trades.some(t=>t.net<0),open};
    const s=evaluateT(input);
    if(s.action==='BLOCK'||s.flags.some(f=>f.low===null||f.high===null))report.missing++;
    if(s.quantity&&['LOW_BUY','HIGH_SELL','STOP_T','BUY_BACK','CLOSE_T'].includes(s.action)){report.signals++;pending=s;}
    equity=report.net+(open?completeLeg(open,bar.ohlc[1],bar.time,'MARK').net:0);
    peak=Math.max(peak,equity);report.drawdown=Math.max(report.drawdown,peak-equity);
  }
  report.unclosed=open??null;
  if(pending)report.skipped++;
  reports.push(report);
}
const trades=reports.flatMap(r=>r.trades), sum=(a,f)=>a.reduce((n,x)=>n+f(x),0);
console.log(JSON.stringify({version:T_VERSION,costs:T_COSTS,mode:'historical technical research only; strict real-time gate lacks archived evidence',assumptions:{holdings,initialCash,execution:'next closed bar open with hypothetical fees/slippage; one-price or empty-volume bars cannot fill'},summary:{sessions:reports.length,excluded:reports.filter(r=>r.excluded).length,strictBlocked:sum(reports,r=>r.strictBlocked),missing:sum(reports,r=>r.missing),signals:sum(reports,r=>r.signals),closed:trades.length,winPct:trades.length?100*trades.filter(t=>t.net>0).length/trades.length:null,realized:sum(trades,t=>t.net),fees:sum(trades,t=>t.fees),slippage:sum(trades,t=>t.slippage),maxSessionDrawdown:Math.max(0,...reports.map(r=>r.drawdown)),maxConsecutiveLoss:Math.max(0,...reports.map(r=>r.maxConsecutiveLoss)),unclosed:reports.filter(r=>r.unclosed).length,skipped:sum(reports,r=>r.skipped)},reports},null,2));
