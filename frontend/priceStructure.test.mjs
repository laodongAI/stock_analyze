// node --experimental-strip-types --test frontend/priceStructure.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { analyseStructure, findSwingsFromOhlc, paramsForPeriod } from "./src/utils/swing.ts";

function fixture(ohlc = [100,100,99,101]) {
  const bars = Array.from({ length: 25 }, (_,i) => ({
    time: "2026-01-" + String(i+1).padStart(2,"0"),
    ohlc: [100,100, i === 7 || i === 15 ? 95 : 99, i === 9 || i === 17 ? 105 : 101],
  }));
  const input = { daily: structuredClone(bars), index: structuredClone(bars), stock: structuredClone(bars),
    periods:{}, volume_ratio:1.5, asset:"bond", latest_session:bars.at(-1).time, as_of:bars.at(-1).time };
  input.daily.at(-1).ohlc = ohlc;
  return input;
}

test("confirmed pivots need right-side bars and use [open,close,low,high]", () => {
  const bars = fixture().daily.map(b => b.ohlc);
  assert.deepEqual(findSwingsFromOhlc(bars.slice(0,9), paramsForPeriod("daily")), []);
  assert.deepEqual(findSwingsFromOhlc(bars.slice(0,10), paramsForPeriod("daily")), [{i:7,price:95,kind:"valley"}]);
});

test("overlapping anchors merge and 20-day extremes are not counted twice", () => {
  const a = analyseStructure(fixture());
  assert.equal(a.supports.length,1);
  assert.equal(a.resistances.length,1);
  assert.equal(a.supports[0].days,2);
  assert.equal(a.resistances[0].days,2);
  assert.equal(a.next.state,"range");
  assert.ok(a.room > 0);
});

test("current bar cannot redefine the resistance it breaks", () => {
  const a = analyseStructure(fixture([100,108,98,120]));
  assert.equal(a.next.state,"retest");
  assert.equal(a.reference.center,105);
  assert.equal(a.resistances.length,0);
  assert.equal(a.room,null);
});

test("missing volume, low volume or off-date stock cannot confirm a breakout", () => {
  for (const v of [null, 0.99, 1.49]) {
    const f = fixture([100,108,98,110]);
    f.volume_ratio = v;
    assert.equal(analyseStructure(f).next.state,"unconfirmed");
  }
  const f = fixture([100,108,98,110]);
  f.stock.pop();
  assert.equal(analyseStructure(f).next.state,"unconfirmed");
});

test("support loss preserves the broken level and does not invent a next target", () => {
  const a = analyseStructure(fixture([100,92,91,100]));
  assert.equal(a.next.state,"breakdown");
  assert.equal(a.reference.center,95);
  assert.equal(a.supports.length,0);
});

test("wick rejection and support reclaim need distinct scenarios", () => {
  assert.equal(analyseStructure(fixture([100,102,99,107])).next.state,"resistance");
  assert.equal(analyseStructure(fixture([100,102,94,103])).next.state,"support");
});

test("intraday pivots cannot move daily zones or trigger breakouts", () => {
  const f = fixture();
  const initial = analyseStructure(f);
  f.periods["15"] = Array.from({length:17},(_,i) => ({time:f.as_of,ohlc:[100,100,99,i===7?101:100]}));
  const a = analyseStructure(f);
  assert.equal(a.intraday.resistances[0].price,101);
  assert.deepEqual(a.resistances,initial.resistances);
  assert.deepEqual(a.next,initial.next);
});

test("gaps and index declines take priority over expansion signals", () => {
  const f = fixture([100,108,98,110]);
  f.index.at(-1).ohlc = [100,90,89,100];
  assert.equal(analyseStructure(f).next.state,"risk_off");
  f.index.splice(16,1);
  assert.equal(analyseStructure(f).next.state,"stale");
  f.daily = f.daily.slice(-20);
  assert.equal(analyseStructure(f),null);
});
