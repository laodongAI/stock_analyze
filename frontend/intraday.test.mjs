import { test } from "node:test";
import assert from "node:assert/strict";
import { minuteStructure } from "./src/utils/swing.ts";
import { turningPoints, mergeMinutes, interpretMinute } from "./src/utils/intraday.ts";
import { crossing, policyAt, policies, evaluateGate, proposals } from "./src/utils/advisorGate.ts";

const series = Array.from({length:50},(_,i)=>({time:String(i),ohlc:[100,100,99,101],ratio:1}));
test("each minute period freezes levels before the assessment bar",()=>{
  for(const p of ["5","15","30","60"]){
    const bars=structuredClone(series);
    bars[30].ohlc[3]=105;
    bars[48].ohlc[2]=92;
    bars[49].ohlc=[100,106,90,130];
    const z=minuteStructure(bars,p);
    assert.equal(z.crossed.center,105);
    assert.equal(z.supports.at(-1).center,92);
    assert.ok(z.supports.at(-1).anchors.every(a=>a.source==="20"));
    assert.ok(z.crossed.anchors.every(a=>Number(a.confirmed)<49));
    assert.match(interpretMinute({bars},z).title,/未获放量/);
    bars[49].ratio=2;
    assert.match(interpretMinute({bars},z).title,/放量突破/);
    assert.equal(interpretMinute({bars,pending:"later"},z).title,"行情未跟上");
  }
});
test("reversals require a later close and comparable volume",()=>{
  const bars=[106,105,104,103,102].map((v,i)=>({time:String(i),ohlc:[v,v,v-1,v+1],ratio:1}));
  bars.push({time:"5",ohlc:[101,102,98,103],ratio:0.7});
  assert.equal(turningPoints(bars)[0].status,"候选");
  bars.push({time:"6",ohlc:[102,104,101,105],ratio:null});
  assert.equal(turningPoints(bars)[0].status,"价格确认");
  bars[6].ratio=1.2;
  assert.equal(turningPoints(bars)[0].confirmed,"6");
  const reverse=bars.map(b=>({...b,ohlc:[200-b.ohlc[0],200-b.ohlc[1],200-b.ohlc[3],200-b.ohlc[2]]}));
  assert.equal(turningPoints(reverse)[0].up,false);
  assert.equal(turningPoints(reverse)[0].status,"量价确认");
  bars[6].ohlc[2]=97;
  assert.equal(turningPoints(bars)[0].status,"失效");
});
test("incremental updates replace corrected tail without duplicates",()=>{
  const old={asset:"bond",code:"123001",period:"15",bars:series.slice(0,30)};
  const delta={...old,incremental:true,bars:series.slice(28)};
  assert.deepEqual(mergeMinutes(old,delta).bars,series);
  assert.throws(()=>mergeMinutes(old,{...delta,period:"5"}));
  assert.throws(()=>mergeMinutes(old,{...delta,bars:series.slice(31)}));
});
const policy=policyAt("2026-12-20");
const review={terms_verified:true,call_announced:false,operator:"test",source:"fixture",type:"balanced",call_days:0,reset_days:0};
const evidence={review,premium_before:20};
const input={policy,evidence,tick:{price:100,premium:21,best_bid:99,best_ask:101},age:2,
  statusVerified:true,session:true,stale:false,accountBlocked:false,ratio:2};
const buy={breakout:true,ratio:2,price:100};
test("no stale, unverified, closed, illiquid or conflicting buy or pulse",()=>{
  assert.equal(proposals(evaluateGate(input),buy)[0].key,"B");
  for (const change of [{stale:true},{session:false},{age:11},{age:-1},{age:null},
      {tick:{...input.tick,best_ask:null}},{statusVerified:false},{accountBlocked:true},
      {conflict:true},{evidence:null},{policy:undefined},{ratio:null},{age:NaN},
      {tick:{...input.tick,best_bid:102}},{tick:{...input.tick,best_ask:Infinity}}]) {
    const gate=evaluateGate({...input,...change});
    assert.equal(gate.canPulse,false);
    assert.deepEqual(proposals(gate,buy),[]);
  }
});
test("priority, exit-only, reset and premium reason codes remain distinct",()=>{
  const result=evaluateGate({...input,conflict:true,age:100,tick:{...input.tick,premium:55},
    evidence:{...evidence,review:{...review,call_days:10,days_to_exit:5,weak_days_after_refusal:2}}});
  assert.deepEqual(result.codes.map(c=>c.code),["CALL_DATE_CONFLICT","CALL_TRIGGERED_EXIT","PREMIUM_ANOMALY_DROP",
    "STALE_QUOTE","CALL_COUNTDOWN_ALERT","PREMIUM_EXTREME_HIGH","DOWNWARD_RESET_FAIL_RISK"]);
  assert.deepEqual(proposals(result,{...buy,cost:90,stop:87,target:110}).map(b=>b.key),["成本","SL","卖出"]);
  const watch=evaluateGate({...input,evidence:{...evidence,review:{...review,reset_days:15}}});
  assert.equal(watch.codes[0].code,"DOWNWARD_RESET_WATCH");
  assert.deepEqual(proposals(watch,buy),[]);
});
test("policies are effective-dated, tiered and auditable",()=>{
  assert.equal(policyAt("2026-12-19"),undefined);
  assert.notEqual(policy.groups.equity.premium,policy.groups.debt.premium);
  for(const change of [{operator:""},{version:""},{effective_from:"2026-12-30T10:00:00"},{groups:{}}])
    assert.throws(()=>policyAt("2026-12-20",[{...policy,...change}]));
  assert.throws(()=>policyAt("2026-12-20",policies.concat(policy)));
  const snapshot=policyAt("2026-12-20");
  snapshot.groups.balanced.premium=1;
  assert.equal(policyAt("2026-12-20").groups.balanced.premium,50);
  assert.throws(()=>policyAt("2026-12-20",[{...policy,groups:{...policy.groups,debt:{...policy.groups.debt,hotRatio:0}}}]));
});
test("a crossing must be new, continuous, permitted and against the preceding level",()=>{
  const base={previous:100,price:98,continuous:true,allowed:true,elapsedMs:12000,support:99,resistance:101,badges:[]};
  assert.equal(crossing(base).key,"S1");
  assert.equal(crossing({...base,price:102}).key,"R1");
  const badges=[{key:"SL",price:98},{key:"TP",price:102}];
  assert.equal(crossing({...base,badges}).key,"SL");
  assert.equal(crossing({...base,badges,price:102}).key,"TP");
  for(const change of [{previous:97},{price:100},{continuous:false},{elapsedMs:60000},
    {elapsedMs:-1},{elapsedMs:NaN},{allowed:false}]) assert.equal(crossing({...base,badges,...change}),undefined);
});
test("call watch limits chasing, exit overrides all green markers, high premium suppresses pulses",()=>{
  const gateFor=change=>evaluateGate({...input,evidence:{...evidence,review:{...review,...change}}});
  const watch=gateFor({call_days:7,call_required_days:10});
  assert.equal(watch.codes[0].code,"CALL_COUNTDOWN_ALERT");
  assert.deepEqual(proposals(watch,buy),[]);
  assert.equal(proposals(watch,{...buy,rebound:true})[0].key,"B");
  const exit=gateFor({call_announced:true});
  assert.equal(exit.exitOnly,true);
  assert.deepEqual(proposals(exit,{...buy,rebound:true}),[]);
  const hot=evaluateGate({...input,tick:{...input.tick,premium:52},evidence:{...evidence,premium_before:51}});
  assert.equal(hot.codes[0].code,"PREMIUM_EXTREME_HIGH");
  assert.equal(hot.canPulse,false);
  assert.deepEqual(proposals(hot,buy),[]);
  assert.equal(gateFor({floor_limited:true,months_to_maturity:5}).codes[0].code,"DOWNWARD_RESET_FAIL_RISK");
});
