/* 交易下单 tab：模拟默认 / 实盘需确认 / 止损仅提醒 */
const T$ = (s) => document.querySelector(s);
let tradeStatus = null;

/* 可视化转债选择：搜索点选回填代码并回显名称/现价，防下错单 */
const tradePicker = Picker.attach("tradeCode", { infoId: "tradeCodeInfo" });

async function tFetch(url, opts) {
  const r = await fetch(url, opts);
  const d = await r.json();
  if (d.error) throw new Error(d.error);
  return d;
}
const tPost = (url, body) => tFetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function tradeMsg(text, ok) {
  T$("#tradeMsg").innerHTML = `<span style="color:${ok ? "#1e8449" : "#c0392b"}">${text}</span>`;
}

async function loadTradeStatus() {
  try {
    tradeStatus = await tFetch("/api/trade/status");
    const s = tradeStatus;
    T$("#tradeCards").innerHTML = `
      <div class="card"><div class="label">下单模式</div><div class="value" style="color:${s.mode === "live" ? "#c0392b" : "#2f6fbd"}">${s.mode === "live" ? "实盘" : "模拟"}</div><div class="sub">${s.mode === "live" ? "真实资金，谨慎操作" : "只记录日志，不动真实账户"}</div></div>
      <div class="card"><div class="label">止损监控</div><div class="value">${s.stoploss_enabled ? "运行中" : "已关闭"}</div><div class="sub">止损线 -${s.stoploss_pct}% · 仅提醒</div></div>
      <div class="card"><div class="label">交易时段</div><div class="value">${s.trading ? "交易中" : "非交易"}</div><div class="sub">${s.trading ? "实盘可下单" : "实盘下单被禁止"}</div></div>`;
    T$("#liveMode").checked = s.mode === "live";
    T$("#modeNote").className = s.mode === "live" ? "live-warn" : "paper-note";
    T$("#modeNote").textContent = s.mode === "live"
      ? "当前为实盘模式：下单将真实操作东方财富客户端！每单仍需确认，止损只提醒不自动卖。"
      : "当前为模拟模式：下单只记录日志并模拟成交，不会操作真实账户。";
    if (!T$("#slEnabled").matches(":focus")) T$("#slEnabled").checked = s.stoploss_enabled;
    if (!T$("#slPct").matches(":focus")) T$("#slPct").value = s.stoploss_pct;
  } catch (e) { console.error(e); }
}

T$("#liveMode").addEventListener("change", async (e) => {
  const wantLive = e.target.checked;
  if (wantLive && !confirm("开启实盘模式？\n\n下单将真实操作东方财富客户端账户资金！\n确认开启？")) {
    e.target.checked = false; return;
  }
  try {
    await tPost("/api/trade/mode", { mode: wantLive ? "live" : "paper", confirm: wantLive });
  } catch (err) { alert(err.message); e.target.checked = !wantLive; }
  loadTradeStatus();
});

async function submitOrder(side) {
  const code = T$("#tradeCode").value.trim();
  if (!/^\d{6}$/.test(code)) { tradeMsg("请从下拉选择转债，或输入6位代码", false); return; }
  const nameText = T$("#tradeCodeInfo").textContent.trim();
  const ratio = T$("#tradeRatio").value;
  const live = tradeStatus && tradeStatus.mode === "live";
  const sideText = side === "buy" ? "买入" : "卖出";
  const ok = confirm(`${live ? "【实盘】" : "【模拟】"}${sideText} ${code}${nameText ? "（" + nameText.split(" ").slice(0, 3).join(" ") + "）" : ""}，仓位 ${ratio}。\n\n${live ? "将真实操作客户端账户资金！" : "仅模拟成交，不动真实账户。"}\n确认下单？`);
  if (!ok) return;
  try {
    const d = await tPost("/api/trade/order", { side, code, ratio, confirm: true });
    tradeMsg(d.msg, true);
  } catch (e) { tradeMsg(e.message, false); }
  loadPositions(); loadOrders();
}
T$("#buyBtn").addEventListener("click", () => submitOrder("buy"));
T$("#sellBtn").addEventListener("click", () => submitOrder("sell"));

T$("#slSave").addEventListener("click", async () => {
  try {
    await tPost("/api/trade/stoploss", { enabled: T$("#slEnabled").checked, pct: parseFloat(T$("#slPct").value) });
    tradeMsg("止损设置已保存", true);
  } catch (e) { tradeMsg(e.message, false); }
  loadTradeStatus();
});

T$("#posAdd").addEventListener("click", async () => {
  try {
    await tPost("/api/trade/positions", { code: T$("#posCode").value.trim(), cost: parseFloat(T$("#posCost").value), num: parseInt(T$("#posNum").value) });
    T$("#posCode").value = T$("#posCost").value = T$("#posNum").value = "";
    loadPositions();
  } catch (e) { tradeMsg(e.message, false); }
});

T$("#posImportEm").addEventListener("click", async () => {
  if (!confirm("用「持仓同步」页最近一次客户端同步的真实持仓覆盖本地登记？\n\n（成本与数量以客户端为准；本地多出的不会被删除）")) return;
  try {
    const d = await tPost("/api/trade/positions/import-em", {});
    tradeMsg(d.msg, true);
    loadPositions();
  } catch (e) { tradeMsg(e.message, false); }
});

async function delPos(code) {
  if (!confirm(`删除持仓 ${code}？（仅删除本地登记，不影响真实账户）`)) return;
  await tFetch("/api/trade/positions/" + code, { method: "DELETE" });
  loadPositions();
}
async function quickSell(code, name) {
  tradePicker.clear();
  T$("#tradeCode").value = code;
  T$("#tradeCodeInfo").innerHTML = name ? `<b>${name}</b> ${code}` : code;
  submitOrder("sell");
}

async function loadPositions() {
  try {
    const rows = await tFetch("/api/trade/positions");
    if (!rows.length) { T$("#posWrap").innerHTML = '<div class="empty">暂无持仓登记。模拟买入会自动登记；实盘请手动添加。</div>'; return; }
    T$("#posWrap").innerHTML = `<table><thead><tr>
      <th>代码</th><th>名称</th><th>成本</th><th>数量(张)</th><th>现价</th><th>盈亏%</th><th>盈亏额</th><th>止损价</th><th>操作</th></tr></thead><tbody>` +
      rows.map((p) => `<tr>
        <td>${p.code}</td><td>${p.name}</td><td>${p.cost.toFixed(3)}</td><td>${p.num}</td>
        <td>${p.price != null ? p.price.toFixed(3) : "-"}</td>
        <td class="${cls(p.pnl_pct)}">${fmtPct(p.pnl_pct)}</td>
        <td class="${cls(p.pnl_amt)}">${p.pnl_amt != null ? p.pnl_amt.toFixed(0) : "-"}</td>
        <td>${p.stop_price.toFixed(3)}</td>
        <td><button class="btn-sm" onclick="quickSell('${p.code}','${p.name}')">卖出</button>
            <button class="btn-sm" onclick="delPos('${p.code}')">删除</button></td></tr>`).join("") + "</tbody></table>";
  } catch (e) { console.error(e); }
}

async function loadOrders() {
  try {
    const rows = await tFetch("/api/trade/orders");
    if (!rows.length) { T$("#orderWrap").innerHTML = '<div class="empty">暂无订单记录。</div>'; return; }
    T$("#orderWrap").innerHTML = `<table><thead><tr>
      <th>时间</th><th>模式</th><th>方向</th><th>代码</th><th>名称</th><th>仓位</th><th>状态</th><th>备注</th></tr></thead><tbody>` +
      rows.map((o) => `<tr><td>${o.ts}</td>
        <td style="color:${o.mode === "live" ? "#c0392b" : "#2f6fbd"}">${o.mode === "live" ? "实盘" : "模拟"}</td>
        <td class="${o.side === "buy" ? "up" : "down"}">${o.side === "buy" ? "买入" : "卖出"}</td>
        <td>${o.code}</td><td>${o.name}</td><td>${o.ratio}</td><td>${o.status}</td><td>${o.msg}</td></tr>`).join("") + "</tbody></table>";
  } catch (e) { console.error(e); }
}

setInterval(() => {
  if (T$("#view-trade").classList.contains("active")) { loadTradeStatus(); loadPositions(); loadOrders(); }
}, 5000);
document.querySelector('nav button[data-view="trade"]').addEventListener("click", () => {
  loadTradeStatus(); loadPositions(); loadOrders();
});