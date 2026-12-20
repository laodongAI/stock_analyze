import test from "node:test";
import assert from "node:assert/strict";
import {policies} from "./src/utils/advisorGate.ts";
import {freshness,freshnessSummary} from "./src/utils/riskFreshness.ts";
import {classify, evaluateContext, isFresh, projection, stockState, transition, weighted} from "./src/utils/resonance.ts";

const policy=policies[0], l=policy.limits;
test("thresholds, concentration and independent penalty caps",()=>{
  assert.deepEqual([34.99,35,54.99,55,74.99,75].map(s=>classify(s,l,false,false)),
    ["BLOCK","REDUCE_ONLY","REDUCE_ONLY","TIGHTEN","TIGHTEN","ALLOW"]);
  const x={index:100,sector:80,stock:90,bond:70,divergence:0,clause:0};
  assert.equal(weighted(x,l).total,84);
  assert.equal(weighted({...x,weak:true},l).raw,"TIGHTEN");
  for(const flags of [{concentrated:true},{broken:true,rank:90},{clause:15},{hit:true},{detached:true}])
    assert.equal(weighted({...x,...flags},l).raw,"REDUCE_ONLY");
  const low=weighted({...x,clause:40,divergence:30},l);
  assert.equal(low.total,34);
  assert.equal(low.raw,"BLOCK");
});
test("immediate downgrade, 3pt hysteresis, interrupted recovery resets",()=>{
  let m=transition(undefined,"ALLOW",88,l,0);
  m=transition(m,"BLOCK",null,l,1);
  assert.equal(m.action,"BLOCK");
  assert.equal(transition(m,"ALLOW",77,l,2).since,undefined);
  m=transition(m,"ALLOW",78,l,3);
  m=transition(m,"ALLOW",78,l,20000);
  assert.equal(m.since,20000);
  for(let t=30000;t<200000;t+=10000)m=transition(m,"ALLOW",78,l,t);
  assert.equal(m.action,"BLOCK");
  assert.equal(transition(m,"ALLOW",78,l,200000).action,"ALLOW");
});
test("twenty observed closes, conservative rounding, cap and floor",()=>{
  const args=[{low:9.0012,high:9.5},{low:10.5012,high:11},10,120,10,Array.from({length:20},(_,i)=>i)];
  const p=projection(...args,.01);
  assert.equal(p.p20,3);assert.equal(p.target,9.5);
  assert.equal(p.conservative[0],98.56);assert.equal(p.ceiling[0],123.92);
  assert.equal(projection(...args,.01,.1,120.009,95.001).base[0],95.01);
  assert.equal(projection(...args,.01,.1,120.009).ceiling[1],120);
  for(const [i,v] of [[2,0],[3,NaN],[4,-1],[5,[1]],[6,0],[7,.5]]){
    const invalid=args.slice();invalid[i]=v;assert.equal(projection(...invalid),undefined);
  }
});
test("stock confirmation needs two closes and volume or ATR beyond a frozen edge",()=>{
  const support={low:10,high:10.1}, resistance={low:11,high:11.1};
  const z={atr:1,supports:[support],resistances:[resistance]};
  function check(a,b,ratio,prev={...z,broken:support}){
    const stock_bars=[a,b].map((n,i)=>({ohlc:[10,n,8,12],time:String(i),ratio}));
    return stockState({stock_bars,stock:{time:"1"}},z,prev);
  }
  assert.equal(check(10,9,2).broken,false);
  assert.equal(check(9.9,9.99,1).broken,false);
  assert.equal(check(9.9,9.99,1.5).broken,true);
  assert.equal(check(9.9,9.75,1).broken,true);
  assert.equal(check(11.2,11.5,1,{...z,crossed:resistance}).breakout,true);
});
const time="2026-12-21 10:15:00",now=Date.parse("2026-12-21T10:15:05+08:00");
test("exchange-local lag uses the oldest observed snapshot and separates unknown dates",()=>{
  const data=freshnessSummary([["行情",time,10],["资金","2026-12-19 09:00:00",180],["委托",null,15]],now);
  assert.equal(data.text,"最大滞后 2天1小时 · 资金 · 1 项时间待核");
  assert.equal(data.rows[0].stale,false);
  assert.equal(data.rows[1].stale,true);
  assert.equal(freshness("2026-12-21T02:15:00Z",now,5).age,5);
  assert.equal(freshness(time,now+1,5).stale,true);
  assert.equal(freshness(time,now-6000,10).text,"时间异常");
});
function fixture(){
  const indices=["000001","399001","399006"].map(code=>({code,time,price:100,change:1,ratio:2,drawdown:0,ma20:99,vwap:99}));
  const history=Array.from({length:20},(_,i)=>({day:"2026-11-"+(30-i),premium:20+i,conversion:10}));
  const context={indices,sector:{time,name:"行业",change:4},stock:{code:"600001",time,change:5},history};
  const data={code:"110001",as_of:time,checked:time,active:true,period:"15",context,bars:[{time,ohlc:[110,110],ratio:2}],
    evidence:{premium_before:10,review:{terms_verified:true,effective_conversion:10,effective_date:"2026-01-01",
      coverage:1,reviewed_at:time,conversion_open:true,days_to_exit:100}}};
  const book={time,spread:2,price:110,change:3,bids:[[109.99,100]],asks:[[110.01,10]]};
  const depth={code:data.code,stock_code:"600001",checked:time,connected:true,bond:book,stock:{...book,price:10,change:5},
    indices:Object.fromEntries(indices.map(i=>[i.code,i])),
    breadth:{time,sector:"行业",source:"fixture",total:100,rising:100,leader_broken:false,stock_status:"continuous"}};
  const news={code:data.code,checked:time,items:[],fetched:1,total:1,search_complete:true};
  const levels={support:{low:9,high:9.1},resistance:{low:11,high:11.1},buffer:3};
  const report={positions:[],orders:[],market:{},ledger_type:"manual_paper"};
  return [data,depth,news,levels,report,{blocked:false,canChase:true,codes:[],limits:policy.groups.balanced},policy,now,{convert_price:10}];
}
test("complete evidence, concentration override and pending adjustment uses old price",()=>{
  const f=fixture();
  const valid=evaluateContext(...f);
  assert.deepEqual(valid.issues,[]);
  assert.equal(valid.score.raw,"ALLOW");
  f[2].items.push({day:"2026-12-20",fields:{effective_date:"2027-01-01",new_conversion:9}});
  assert.equal(evaluateContext(...f).score.raw,"TIGHTEN");
  assert.equal(evaluateContext(...f).projection.ratio,10);
  f[4].positions.push({code:"110001",weight:21});
  f[4].market["110001"]={profile:{industry:"行业"}};
  assert.equal(evaluateContext(...f).score.raw,"REDUCE_ONLY");
});
test("no score or mapped zones on stale, missing, substituted, conflicting or future evidence",()=>{
  assert.ok(isFresh(time,now+10000));assert.ok(!isFresh(time,now+10001));assert.ok(!isFresh(time,now-6000));
  for(const change of [
    f=>f[0].context.indices[1].code="000688",f=>f[0].context.history.pop(),
    f=>f[0].context.history[0].day="2026-12-22",f=>f[0].context.history[1].conversion=8,
    f=>f[0].evidence.review.ex_date_today=true,f=>f[1].bond.bids=[],f=>f[1].bond.spread=31,
    f=>f[1].breadth.stock_status="locked",f=>f[1].breadth.total=0,f=>f[1].connected=false,
    f=>f[2].search_complete=false,f=>f[2].items.push({fields:{call:true}}),
    f=>f[2].items.push({fields:{new_conversion:8,effective_date:"2026-12-20"}}),
    f=>f[3].reset=true,f=>f[4].orders=null,f=>f[5].blocked=true,f=>f[6]=undefined,f=>f[7]+=11000,
    f=>f[8].convert_price=0]){
    const f=fixture();change(f);const x=evaluateContext(...f);
    assert.ok(x.issues.length,String(change));assert.equal(x.score,undefined);assert.equal(x.projection,undefined);
  }
});
