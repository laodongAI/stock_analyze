import { test } from "node:test";
import assert from "node:assert/strict";
import { analyseStructure, structureFrames } from "./src/utils/swing.ts";
import { advanceProtection, protection, protectionPath, replayStrategy, trackRetests } from "./src/utils/structureStrategy.ts";

const costs = { commission:0.00005, slippage:0.0005, stamp_tax_sell:0, min_commission:0, lot_size:10, t_plus_1:false };
function series() {
  const daily = Array.from({length:30}, (_,i) => ({
    time:"2026-01-" + String(i+1).padStart(2,"0"), has_volume:true,
    ohlc:[100,100,99,i === 11 || i === 16 ? 105 : 101],
  }));
  const input = { asset:"bond", daily, index:structuredClone(daily), stock:structuredClone(daily),
    periods:{}, as_of:daily.at(-1).time, latest_session:daily.at(-1).time,
    volume_windows:{}, volume_ratio:1 };
  daily[21].ohlc = [100,108,99,109];
  daily[22].ohlc = [108,107,105,109];
  daily.slice(23).forEach(b => { b.ohlc = [107,108,106,109]; });
  daily.forEach((b,i) => {
    input.volume_windows[b.time] = { provider:"test", period:15, unit:"手", volume:i === 21 ? 200 : 100,
      ratio:i === 21 ? 2 : 1 };
  });
  return input;
}
const fixture = () => structureFrames(series()).slice(1);

test("strength scores only past daily reactions, not today or repeated minute periods", () => {
  const f = series();
  f.daily = f.daily.slice(0,22);
  f.as_of = f.latest_session = f.daily.at(-1).time;
  const a = analyseStructure(f).reference;
  assert.equal(a.days,2);
  assert.equal(a.strength.anchors,30);
  assert.equal(a.strength.samples,2);
  assert.equal(a.strength.grade,"强");
  f.daily.at(-1).ohlc = [100,120,98,180];
  assert.deepEqual(analyseStructure(f).reference.strength,a.strength);
});

test("historical frames never inherit later volume, bars or stock prices", () => {
  const f = series();
  const before = structureFrames(f);
  f.daily.at(-1).ohlc = [200,220,180,250];
  f.stock.at(-1).ohlc = [100,80,79,102];
  f.volume_windows[f.as_of].ratio = 10;
  assert.deepEqual(structureFrames(f).slice(0,-1),before.slice(0,-1));
});

test("a later pullback confirms the frozen resistance, never the breakout itself", () => {
  const f = fixture();
  const states = trackRetests(f);
  assert.equal(states[0].status,"waiting");
  assert.equal(states[1].status,"confirmed");
  assert.equal(states[1].age,1);
  assert.equal(states[1].zone.center,105);
  assert.equal(states[1].zone,states[0].zone);
  assert.equal(states[2],null);
  f[0].snapshot.reference.strength.score = 44;
  assert.equal(trackRetests(f)[0],null);
});

test("weak linkage, excessive volume, source mismatch and deep wicks do not confirm", () => {
  for (const change of [
    f => { f.volume = null; }, f => { f.volume.volume = 201; }, f => { f.volume.unit = "张"; },
    f => { f.volume.period = 5; }, f => { f.volume.provider = "other"; },
    f => { f.snapshot.aligned = false; }, f => { f.bar.ohlc[2] = 102; },
  ]) {
    const frames = fixture();
    change(frames[1]);
    const states = trackRetests(frames);
    assert.equal(states[1].status,"waiting");
    assert.equal(states[5].status,"expired");
    assert.equal(states[6],null);
  }
});

test("a broken support or gap terminates the old setup", () => {
  const f = fixture();
  f[1].bar.ohlc = [108,102,99,108];
  assert.equal(trackRetests(f)[1].status,"failed");
  f[1].contiguous = false;
  assert.equal(trackRetests(f)[1].status,"gap");
});

test("protective stop ratchets, survives volatility expansion and exits on a trailing breach", () => {
  const p = protection(100,2,95,106);
  assert.equal(p.initial,96);
  assert.equal(p.target,106);
  const a = advanceProtection(p,104,2).plan;
  assert.equal(a.stop,100);
  const b = advanceProtection(a,107,2).plan;
  assert.equal(b.trailing,true);
  assert.equal(b.stop,105);
  const c = advanceProtection(b,106,8);
  assert.equal(c.plan.stop,105);
  assert.equal(c.exit,null);
  assert.equal(advanceProtection(c.plan,104,8).exit,"stop");
  assert.equal(protection(100,0,96),null);
});

test("entry and exit wait for next opening, costs, sizing and gap losses are included", () => {
  const f = fixture();
  f[2].bar.ohlc = [107,101,100,108];
  f[3].bar.ohlc = [90,90,89,100];
  const result = replayStrategy(f,costs);
  const t = result.trades[0];
  assert.equal(t.signal,f[1].bar.time);
  assert.equal(t.entered,f[2].bar.time);
  assert.equal(t.exitSignal,t.entered);
  assert.equal(t.exited,f[3].bar.time);
  assert.equal(t.qty % 10,0);
  assert.equal(t.entryPrice,107*1.0005);
  assert.equal(t.exitPrice,90*0.9995);
  assert.ok(t.pnl < -17*t.qty && t.pnl < -2000);
  assert.equal(result.winPct,0);
  assert.ok(result.drawdown > 2);
  assert.ok(result.doubleSlipPct < result.netPct);
  const expected = (90*0.999*(1-costs.commission)-107*1.001*(1+costs.commission))*t.qty/1000;
  assert.ok(Math.abs(result.doubleSlipPct-expected)<1e-9);
});

test("locked bars, gaps, no fill and open marks are never counted as closed trades", () => {
  const f = fixture();
  assert.equal(replayStrategy(f.slice(0,2),costs).pending.signal,f[1].bar.time);
  const open = replayStrategy(f.slice(0,3),costs);
  assert.ok(open.position);
  assert.equal(open.winPct,null);
  f[3].contiguous = false;
  assert.equal(replayStrategy(f,costs).netPct,null);
  f[2].bar.ohlc = [107,107,107,107];
  const skipped = replayStrategy(f,costs);
  assert.equal(skipped.skipped.length,1);
  assert.equal(skipped.netPct,null);
});

test("fixed-stop comparison can diverge and a one-price bar defers an exit", () => {
  const f = fixture();
  f[2].bar.ohlc = [107,120,105,121];
  f[3].bar.ohlc = [120,110,109,121];
  f[4].bar.ohlc = [110,110,110,110];
  const trial = replayStrategy(f,costs);
  assert.equal(trial.trades[0].exit,"移动止盈");
  assert.equal(trial.trades[0].exited,f[5].bar.time);
  assert.equal(replayStrategy(f,costs,false).trades.length,0);
});

test("what-if path starts on the selected close and retains no post-exit information", () => {
  const f = fixture();
  f[3].bar.has_volume = false;
  const path = protectionPath(f,f[1].bar.time);
  assert.equal(path[0].plan.entry,107);
  assert.equal(path.length,3);
  assert.match(path.at(-1).status,/中断/);
  assert.deepEqual(protectionPath(f,"unknown"),[]);
});
