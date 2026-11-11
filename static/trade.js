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
  T$("#tradeMsg").innerHTML = `<span style="color:${ok ? "#1e8449" : "#c0392b"}">${esc(text)}</span>`;
}

/* D18：后端/用户文本统一转义，杜绝名称带引号破坏 HTML 或注入 */
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* D2：GUI 执行遮罩。客户端自动化执行期间（下单/同步/登录）用户绝不能动
   鼠标键盘——全局遮罩 + 买卖按钮禁用，把这条铁律画在屏幕上。 */
function guiMask(show, owner) {
  const m = T$("#guiMask");
  if (!m) return;
  m.style.display = show ? "flex" : "none";
  if (show) T$("#guiMaskOwner").textContent = owner ? `：${owner}` : "";
  T$("#buyBtn").disabled = show;
  T$("#sellBtn").disabled = show;
}

/* D4：服务不可达时的离线态——全页可见 + 禁用下单（而非静默沿用旧状态） */
function offlineBanner(show, text) {
  let el = T$("#tradeOffline");
  if (!el) return;
  el.style.display = show ? "block" : "none";
  if (show) el.textContent = text || "服务连接失败：数据可能过期，已暂停下单（恢复后自动可用）";
  T$("#buyBtn").disabled = show;
  T$("#sellBtn").disabled = show;
}

async function loadTradeStatus() {
  try {
    tradeStatus = await tFetch("/api/trade/status");
    offlineBanner(false);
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
  } catch (e) {
    // D4：轮询失败 → 离线态可见 + 禁用下单
    offlineBanner(true);
    console.error(e);
  }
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
  // D1：下单前实时取一次状态——5 秒轮询缓存可能过期（模式刚切换/服务重启），
  // 拿不到状态绝不发单；客户端被占用时同样阻止
  let fresh;
  try {
    fresh = await tFetch("/api/trade/status");
    tradeStatus = fresh;
  } catch (e) {
    tradeMsg("无法获取交易状态，已阻止下单：" + e.message, false);
    return;
  }
  if (fresh.busy) { tradeMsg(`客户端正被「${esc(fresh.busy)}」占用，请稍后再下单`, false); return; }
  const nameText = T$("#tradeCodeInfo").textContent.trim();
  const ratio = T$("#tradeRatio").value;
  const live = fresh.mode === "live";
  const sideText = side === "buy" ? "买入" : "卖出";
  // D3：确认框带现价/张数/金额/费用——下单前让用户看到真实数字，不盲下
  // A3.3：确认时的价格会随下单一起回传，后端校验「现价 vs 预估」偏离，超阈值直接拒单
  let estLine = "";
  let estPrice = null;
  let slipPct = null;
  try {
    const est = await tPost("/api/trade/estimate", { side, code, ratio });
    estPrice = est.price;
    slipPct = est.max_slippage_pct;
    if (est.price != null && est.num != null) {
      estLine = "\n现价 " + est.price.toFixed(3) + " × " + est.num + " 张 ≈ " +
        (est.amount != null ? est.amount.toFixed(0) : "?") + " 元（费用约 " +
        (est.fee != null ? est.fee.toFixed(2) : "?") + " 元）\n依据：" + est.basis;
    } else if (est.basis) {
      estLine = "\n" + est.basis;
    }
    if (slipPct != null) {
      estLine += "\n滑点保护：提交时现价偏离预估超过 " + (slipPct * 100).toFixed(2) + "% 将自动拒单";
    }
  } catch (e) { estLine = "\n（估算不可用：" + e.message + "）"; }
  const ok = confirm(`${live ? "【实盘】" : "【模拟】"}${sideText} ${code}${nameText ? "（" + nameText.split(" ").slice(0, 3).join(" ") + "）" : ""}，仓位 ${ratio}。${estLine}

${live ? "将真实操作客户端账户资金！" : "仅模拟成交，不动真实账户。"}
确认下单？`);
  if (!ok) return;
  // D2：提交期间锁 UI——实盘路径后端要动真实鼠标键盘，用户此刻碰键鼠会互相干扰
  guiMask(true, live ? `实盘${sideText}` : "模拟下单");
  try {
    const d = await tPost("/api/trade/order", { side, code, ratio, confirm: true, price: estPrice });
    tradeMsg(d.msg, d.ok !== false);
  } catch (e) { tradeMsg(e.message, false); }
  guiMask(false);
  loadTradeStatus(); loadPositions(); loadOrders();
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
let ratioExplicit = false;      // D3：用户是否手动选过仓位
T$("#tradeRatio").addEventListener("change", () => { ratioExplicit = true; });

async function quickSell(code, name) {
  // D3：快捷卖出必须显式选仓位——沿用上次默认曾把 1/4 仓口径放大
  if (!ratioExplicit) {
    T$("#tradeRatio").focus();
    tradeMsg("请先在上方选择本次卖出的仓位比例，再点击卖出（防止误全仓）", false);
    return;
  }
  tradePicker.clear();
  T$("#tradeCode").value = code;
  T$("#tradeCodeInfo").innerHTML = name ? `<b>${esc(name)}</b> ${esc(code)}` : esc(code);
  submitOrder("sell");
}

async function loadPositions() {
  try {
    const rows = await tFetch("/api/trade/positions");
    if (!rows.length) { T$("#posWrap").innerHTML = '<div class="empty">暂无持仓登记。模拟买入会自动登记；实盘请手动添加。</div>'; return; }
    T$("#posWrap").innerHTML = `<table><thead><tr>
      <th>代码</th><th>名称</th><th>成本</th><th>数量(张)</th><th>现价</th><th>盈亏%</th><th>盈亏额</th><th>止损价</th><th>操作</th></tr></thead><tbody>` +
      rows.map((p) => {
        // D4：持仓数据超 5 分钟未更新 → 整行置灰，禁用快捷卖出（现价已不可信）
        const stale = (p.stale_seconds ?? 0) > 300 || p.price == null;
        return `<tr class="${stale ? "stale-row" : ""}">
        <td>${esc(p.code)}</td><td>${esc(p.name)}</td><td>${p.cost.toFixed(3)}</td><td>${p.num}</td>
        <td>${p.price != null ? p.price.toFixed(3) : "-"}</td>
        <td class="${cls(p.pnl_pct)}">${fmtPct(p.pnl_pct)}</td>
        <td class="${cls(p.pnl_amt)}">${p.pnl_amt != null ? p.pnl_amt.toFixed(0) : "-"}</td>
        <td>${p.stop_price.toFixed(3)}</td>
        <td>${stale ? '<span class="hint">数据过期</span>'
          : `<button class="btn-sm" data-act="quick-sell" data-code="${esc(p.code)}" data-name="${esc(p.name)}">卖出</button>`}
          <button class="btn-sm" data-act="del-pos" data-code="${esc(p.code)}">删除</button></td></tr>`;
      }).join("") + "</tbody></table>";
  } catch (e) { console.error(e); }
}

/* D18：持仓操作改事件委托——内联 onclick 拼名称会被特殊字符破坏并形成注入面 */
T$("#posWrap").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  if (btn.dataset.act === "quick-sell") quickSell(btn.dataset.code, btn.dataset.name);
  else if (btn.dataset.act === "del-pos") delPos(btn.dataset.code);
});

async function loadOrders() {
  try {
    const rows = await tFetch("/api/trade/orders");
    if (!rows.length) { T$("#orderWrap").innerHTML = '<div class="empty">暂无订单记录。</div>'; return; }
    T$("#orderWrap").innerHTML = `<table><thead><tr>
      <th>时间</th><th>模式</th><th>方向</th><th>代码</th><th>名称</th><th>仓位</th><th>状态</th><th>备注</th></tr></thead><tbody>` +
      rows.map((o) => `<tr><td>${esc(o.ts)}${o.pending ? ' <span class="hint">(在途)</span>' : ""}</td>
        <td style="color:${o.mode === "live" ? "#c0392b" : "#2f6fbd"}">${o.mode === "live" ? "实盘" : "模拟"}</td>
        <td class="${o.side === "buy" ? "up" : "down"}">${o.side === "buy" ? "买入" : "卖出"}</td>
        <td>${esc(o.code)}</td><td>${esc(o.name)}</td><td>${esc(o.ratio)}</td><td>${esc(o.status)}</td><td>${esc(o.msg)}</td></tr>`).join("") + "</tbody></table>";
  } catch (e) { console.error(e); }
}

setInterval(() => {
  if (T$("#view-trade").classList.contains("active")) { loadTradeStatus(); loadPositions(); loadOrders(); }
}, 5000);
document.querySelector('nav button[data-view="trade"]').addEventListener("click", () => {
  loadTradeStatus(); loadPositions(); loadOrders();
});