import {test} from 'node:test';
import assert from 'node:assert/strict';
import {evaluateT,completeLeg,simulatedLeg,obvChange} from './src/utils/intradayTStrategy.ts';
const date='2026-12-18';
const bar=(time,p,extra={})=>({time:date+' '+time+':00',ohlc:[p-.1,p,p-.2,p+.2],provider:'source',unit:'张',base:5,volume:100,ratio:1,k:50,d:50,hist:0,...extra});
function fixture(){
  const five=Array.from({length:36},(_,i)=>bar('09:35',104)).map((b,i)=>({...b,time:'2026-12-17 15:'+String(i).padStart(2,'0')+':00'}));
  five.push(bar('09:35',104),bar('09:40',104),bar('09:45',104),bar('09:50',100,{ratio:3,ohlc:[104,100,99.8,104.2]}),bar('09:55',100.1),bar('10:00',100.3));
  const fifteen=Array.from({length:20},(_,i)=>({...bar('15:00',101),time:'2026-12-17 13:'+String(i).padStart(2,'0')+':00'}));
  fifteen.push(bar('09:45',100,{hist:-.1,k:12,d:15}),bar('10:00',100.3,{ohlc:[100.1,100.3,99.5,100.5],hist:.01,k:17,d:14}));
  const daily=Array.from({length:20},(_,i)=>({time:`2026-11-${String(i+1).padStart(2,'0')}`,close:100+i*.1}));
  return {series:{five,fifteen,daily},at:date+' 10:00:00',gate:'ALLOW',evidence:true,quantity:100,available:100,cash:25000,count:0};
}
test('volume-first low buy requires all four conditions and uses close only',()=>{
  const x=fixture(), s=evaluateT(x);assert.equal(s.action,'LOW_BUY');assert.equal(s.quantity,20);assert.equal(s.score,100);
  assert.equal(evaluateT({...x,price:300}).price,s.price);
  assert.equal(evaluateT({...x,gate:'BLOCK'}).action,'BLOCK');assert.equal(evaluateT({...x,gate:'REDUCE_ONLY'}).action,'BLOCK');
  assert.equal(evaluateT({...x,evidence:false}).action,'BLOCK');assert.equal(evaluateT({...x,count:2}).action,'WAIT');assert.equal(evaluateT({...x,failed:true}).action,'WAIT');
  x.series.fifteen.at(-1).hist=-.2;assert.equal(evaluateT(x).action,'WAIT');
});
test('no look-ahead and no incomparable volume',()=>{
  const x=fixture(), expected=evaluateT(x);x.series.five.push(bar('10:05',1));x.series.fifteen.push(bar('10:15',1));assert.deepEqual(evaluateT(x),expected);
  x.series.five.at(-2).unit='手';assert.equal(evaluateT(x).action,'WAIT');
  assert.equal(obvChange(x.series.five),null);
});
test('open simulated leg stops, closes or waits, with explicit safety gates',()=>{
  const x=fixture(), open=simulatedLeg('buy',20,100,x.at,99.5);
  assert.equal(evaluateT({...x,open,price:99}).action,'STOP_T');
  assert.equal(evaluateT({...x,open,price:104}).action,'CLOSE_T');
  assert.equal(evaluateT({...x,open,evidence:false,price:99}).action,'BLOCK');
  const result=completeLeg(open,101,x.at,'test');assert.ok(result.net<20&&result.net>0);assert.ok(result.fees>0&&result.slippage>0);
});
