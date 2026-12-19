import { createInterface } from "node:readline";
import { structureFrames } from "../frontend/src/utils/swing.ts";
import { settings, replayStrategy } from "../frontend/src/utils/structureStrategy.ts";

let meta;
const results = [], excluded = [], signals = {};
for await (const line of createInterface({ input:process.stdin })) {
  const input = JSON.parse(line);
  if (!meta) { meta = input; continue; }
  const code = input.code;
  if (input.error) { excluded.push({ code, reason:input.error }); continue; }
  const frames = structureFrames(input);
  if (frames.length !== meta.sessions.length || frames.some((f,i) => f.bar.time !== meta.sessions[i])) {
    excluded.push({ code, reason:"交易日不完整或预热不足" });
    continue;
  }
  const report = replayStrategy(frames, input.costs);
  if (report.invalid) {
    excluded.push({ code, reason:"持仓期间证据中断", day:report.invalid });
    continue;
  }
  const fixed = replayStrategy(frames, input.costs, false);
  const events = report.states.filter(Boolean).filter(s => s.age === 0 || s.status !== "waiting");
  for (const event of events) signals[event.status] = (signals[event.status] || 0) + 1;
  results.push({ code, comparable:report.comparable, trades:report.trades, skipped:report.skipped,
    open:report.position, pending:report.pending, realized:report.realized, netPct:report.netPct,
    fixedPct:fixed.netPct, fixedInvalid:fixed.invalid,
    doubleSlipPct:report.doubleSlipPct, drawdown:report.drawdown, curve:report.curve.map(p => p.equity),
    events:events.map(s => ({start:s.day,day:s.updated,status:s.status,grade:s.zone.strength.grade})) });
}
const invested = results.filter(r => r.netPct != null);
const trades = results.flatMap(r => r.trades);
const sum = (items, fn) => items.reduce((v,i) => v+fn(i),0);
const equity = meta.sessions.map((day,i) => ({day, value:sum(results,r=>r.curve[i])}));
let peak = results.length*settings.capital, maxDrawdown = 0;
for (const p of equity) {
  peak = Math.max(peak,p.value);
  if (peak) maxDrawdown = Math.max(maxDrawdown,100*(1-p.value/peak));
}
const summary = {
  included:results.length, excluded:excluded.length, withVolume:results.filter(r=>r.comparable).length,
  comparableDays:sum(results,r=>r.comparable), signals, traded:invested.length,
  open:results.filter(r=>r.open).length, pending:results.filter(r=>r.pending).length,
  skipped:sum(results,r=>r.skipped.length), closed:trades.length,
  winning:trades.filter(t=>t.pnl>0).length, realized:sum(trades,t=>t.pnl),
  netPct:invested.length ? sum(results,r=>r.netPct ?? 0)/results.length : null,
  fixedPct:!results.some(r=>r.fixedInvalid) && results.some(r=>r.fixedPct != null)
    ? sum(results,r=>r.fixedPct ?? 0)/results.length : null,
  doubleSlipPct:invested.length ? sum(results,r=>r.doubleSlipPct ?? 0)/results.length : null,
  drawdown:invested.length ? maxDrawdown : null,
};
console.log(JSON.stringify({meta,settings,summary,equity,excluded,results:results.map(({curve,...r})=>r)}, null, 2));
