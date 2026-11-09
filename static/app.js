/* 可转债预警系统前端 v2：四图联动 + 涨速排序 + 声音弹窗 + 组合回测 */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);
const fmtPct = (v) => v == null ? "-" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%";
const cls = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
const fmtAmount = (v) => v >= 1e8 ? (v / 1e8).toFixed(2) + "亿" : (v / 1e4).toFixed(0) + "万";

let currentBond = null, currentPeriod = "15";
let quadCharts = {}, eqchart = null;
let bondsCache = [], sortKey = "chg_pct", sortDir = -1;
let activeSortKey = "amount", activeSortDir = -1;
let alertCache = [], alertSortKey = "time", alertSortDir = -1;
let seenAlerts = new Set(), alertsInitialized = false;
let btMode = "single";

/* ---------- 导航 ---------- */
function switchView(name) {
  $$("nav button").forEach((x) => x.classList.toggle("active", x.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
}
$$("nav button").forEach((b) => b.addEventListener("click", () => {
  switchView(b.dataset.view);
  if (b.dataset.view === "detail") { loadSidebar(); if (currentBond) loadQuad(); }
}));
function gotoDetail(code, kind) {
  // 从预警中心跳转：同步预警类型到左侧列表过滤（显式类型 > 预警中心当前筛选）
  syncSideKindFilter(kind || $("#kindFilter").value || "");
  switchView("detail");
  currentBond = code;
  if (bondsCache.length) renderSidebar();  // 让新过滤条件立即生效
  else loadSidebar();                      // 首次进入详情页时加载列表
  updateSidebarActive();
  loadQuad();
}
function syncSideKindFilter(kind) {
  const sel = $("#sideKindFilter");
  if (sel && kind && [...sel.options].some((o) => o.value === kind)) sel.value = kind;
}

/* ---------- 声音 + 弹窗 ---------- */
function beep() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    [0, 0.25].forEach((d, i) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.connect(g); g.connect(ctx.destination);
      o.frequency.value = i ? 880 : 660;
      g.gain.setValueAtTime(0.15, ctx.currentTime + d);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + d + 0.2);
      o.start(ctx.currentTime + d); o.stop(ctx.currentTime + d + 0.2);
    });
  } catch (e) {}
}
function toast(a) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = `<b>[${a.kind}]</b> ${a.name} ${a.code}<br>${a.detail}`;
  el.style.cursor = "pointer";
  el.onclick = () => { gotoDetail(a.code, a.kind); el.remove(); };
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 12000);
}
function notifyNew(alerts) {
  const fresh = alerts.filter((a) => !seenAlerts.has(a.time + a.code + a.kind));
  fresh.forEach((a) => seenAlerts.add(a.time + a.code + a.kind));
  if (!alertsInitialized) { alertsInitialized = true; return; }
  if (!fresh.length || !$("#soundOn").checked) return;
  beep();
  fresh.slice(0, 3).forEach(toast);
  if (Notification.permission === "granted") {
    const a = fresh[0];
    new Notification(`可转债预警 · ${a.kind}`, { body: `${a.name} ${a.code}\n${a.detail}` });
  }
}
$("#soundOn").addEventListener("change", (e) => {
  if (e.target.checked && Notification.permission === "default") Notification.requestPermission();
  if (e.target.checked) beep();
});

/* ---------- 预警中心 ---------- */
async function loadOverview() {
  try {
    const r = await fetch("/api/overview"); const d = await r.json();
    const badge = $("#sessionBadge");
    badge.textContent = d.trading ? "交易时段 · 实时" : "非交易时段 · 最近收盘数据";
    badge.classList.toggle("on", d.trading);
    $("#indexCards").innerHTML = (d.indices || []).map((i) => `
      <div class="card"><div class="label">${i.name}</div>
        <div class="value ${cls(i.chg_pct)}">${i.price.toFixed(2)}</div>
        <div class="sub ${cls(i.chg_pct)}">${fmtPct(i.chg_pct)}</div>
        <div class="sub">MACD状态：<span class="badge ${i.macd_ok ? "ok" : "no"}">${i.macd_ok ? "金叉·允许做多" : "死叉·谨慎"}</span></div>
      </div>`).join("");
    $("#scanStatus").textContent = d.scanning ? "扫描进行中…" : (d.last_scan ? "上次扫描 " + d.last_scan : "每60秒自动扫描");
    $("#scanBtn").disabled = d.scanning;
    if (d.store) $("#storeStatus").textContent =
      `本地沉淀：转债 ${d.store.bonds} 只 · 正股映射 ${d.store.mapped} · 板块 ${d.store.sectors} 个 · 日线 ${d.store.daily_bars} 根 · 分钟线 ${d.store.minute_bars} 根（${d.store.db_mb}MB）——清单/日线每日只抓一次，分钟线逐日累积，非交易时段直接读本地`;
    alertCache = d.alerts || [];
    notifyNew(alertCache);
    renderKindFilter();
    renderAlerts();
  } catch (e) { console.error(e); }
}
function renderKindFilter() {
  const sel = $("#kindFilter"), cur = sel.value;
  const kinds = [...new Set(alertCache.map((a) => a.kind))];
  sel.innerHTML = '<option value="">全部</option>' + kinds.map((k) => `<option ${k === cur ? "selected" : ""}>${k}</option>`).join("");
}
$("#kindFilter").addEventListener("change", renderAlerts);
function renderAlerts() {
  const filter = $("#kindFilter").value;
  let rows = alertCache.filter((a) => !filter || a.kind === filter);
  rows = [...rows].sort((a, b) => {
    const va = a[alertSortKey] ?? "", vb = b[alertSortKey] ?? "";
    return (va > vb ? 1 : va < vb ? -1 : 0) * alertSortDir;
  });
  if (!rows.length) { $("#alertsWrap").innerHTML = '<div class="empty">当前暂无该类型预警。</div>'; return; }
  const arrow = (k) => alertSortKey === k ? (alertSortDir > 0 ? " ↑" : " ↓") : "";
  $("#alertsWrap").innerHTML = `<table><thead><tr>
    <th class="sortable" data-k="time">时间${arrow("time")}</th><th>代码</th>
    <th class="sortable" data-k="name">名称${arrow("name")}</th>
    <th class="sortable" data-k="kind">类型${arrow("kind")}</th><th>详情</th><th>操作</th></tr></thead><tbody>` +
    rows.map((a) => `<tr><td>${a.time}</td><td>${a.code}</td><td>${a.name}</td>
      <td><span class="kind ${a.kind}">${a.kind}</span></td><td>${a.detail}</td>
      <td><button class="btn-sm" onclick="gotoDetail('${a.code}','${a.kind}')">查看图表</button></td></tr>`).join("") + "</tbody></table>";
  $$("#alertsWrap th.sortable").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.k;
    if (alertSortKey === k) alertSortDir *= -1; else { alertSortKey = k; alertSortDir = 1; }
    renderAlerts();
  }));
}
const COL_DEFS = { premium: ["溢价率", (b) => b.premium == null ? "-" : b.premium.toFixed(1) + "%"],
  convert_value: ["转股价值", (b) => b.convert_value == null ? "-" : b.convert_value.toFixed(1)],
  stock_chg: ["正股涨幅", (b) => `<span class="${cls(b.stock_chg)}">${fmtPct(b.stock_chg)}</span>`],
  speed1: ["1分涨速", (b) => `<span class="${cls(b.speed1)}">${fmtPct(b.speed1)}</span>`],
  speed5: ["5分涨速", (b) => `<span class="${cls(b.speed5)}">${fmtPct(b.speed5)}</span>`] };
async function loadActive() {
  try {
    const r = await fetch("/api/bonds"); bondsCache = await r.json();
    renderActive();
  } catch (e) { console.error(e); }
}
function visibleCols() { return $$(".colopt:checked").length ? [...$$(".colopt:checked")].map((c) => c.value) : []; }
$$(".colopt").forEach((c) => c.addEventListener("change", renderActive));
function renderActive() {
  const cols = visibleCols();
  const rows = [...bondsCache].sort((a, b) => ((a[activeSortKey] ?? -1e18) - (b[activeSortKey] ?? -1e18)) * activeSortDir).slice(0, 30);
  const arrow = (k) => activeSortKey === k ? (activeSortDir > 0 ? " ↑" : " ↓") : "";
  $("#activeWrap").innerHTML = `<table><thead><tr>
    <th>代码</th><th>名称</th><th class="sortable" data-k="price">现价${arrow("price")}</th>
    <th class="sortable" data-k="chg_pct">涨幅${arrow("chg_pct")}</th>
    ${cols.map((c) => `<th class="sortable" data-k="${c}">${COL_DEFS[c][0]}${arrow(c)}</th>`).join("")}
    <th class="sortable" data-k="amount">成交额${arrow("amount")}</th></tr></thead><tbody>` +
    rows.map((b) => `<tr class="clickable" onclick="gotoDetail('${b.code}')">
      <td>${b.code}</td><td>${b.name}</td><td>${b.price.toFixed(2)}</td>
      <td class="${cls(b.chg_pct)}">${fmtPct(b.chg_pct)}</td>
      ${cols.map((c) => `<td>${COL_DEFS[c][1](b)}</td>`).join("")}
      <td>${fmtAmount(b.amount)}</td></tr>`).join("") + "</tbody></table>";
  $$("#activeWrap th.sortable").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.k;
    if (activeSortKey === k) activeSortDir *= -1; else { activeSortKey = k; activeSortDir = -1; }
    renderActive();
  }));
}
$("#scanBtn").addEventListener("click", async () => {
  $("#scanBtn").disabled = true;
  await fetch("/api/scan", { method: "POST" });
  $("#scanStatus").textContent = "扫描进行中…";
  setTimeout(loadOverview, 3000);
});

/* ---------- 详情页：左侧列表 ---------- */
$$(".sortbar button").forEach((b) => b.addEventListener("click", () => {
  $$(".sortbar button").forEach((x) => x.classList.toggle("active", x === b));
  sortKey = b.dataset.sort; sortDir = -1;
  renderSidebar();
}));
$("#bondSearch").addEventListener("input", loadSidebar);
$("#sideKindFilter").addEventListener("change", renderSidebar);
async function loadSidebar() {
  const q = $("#bondSearch").value.trim();
  try {
    const r = await fetch("/api/bonds?q=" + encodeURIComponent(q));
    bondsCache = await r.json();
    renderSidebar();
  } catch (e) { console.error(e); }
}
function alertKindCodes(kind) {
  return new Set(alertCache.filter((a) => a.kind === kind).map((a) => a.code));
}
function renderSidebar() {
  let rows = [...bondsCache];
  const kind = $("#sideKindFilter").value;
  if (kind) {
    // 预警类型过滤：列表接口未覆盖的预警转债也补充展示（价格为空显示"-"）
    const codes = alertKindCodes(kind);
    rows = rows.filter((b) => codes.has(b.code));
    const have = new Set(rows.map((b) => b.code));
    for (const a of alertCache) {
      if (a.kind === kind && !have.has(a.code)) {
        rows.push({ code: a.code, name: a.name, price: null, chg_pct: null, speed1: null, speed5: null });
        have.add(a.code);
      }
    }
  }
  rows = rows.sort((a, b) => ((a[sortKey] ?? -1e18) - (b[sortKey] ?? -1e18)) * sortDir).slice(0, 60);
  const spd = sortKey.startsWith("speed") ? sortKey : "speed1";
  const emptyMsg = kind ? "暂无该预警类型的转债（扫描后自动出现）" : "无匹配";
  $("#bondListSide").innerHTML = rows.map((b) => `
    <div class="bond-item ${b.code === currentBond ? "active" : ""}" data-code="${b.code}" onclick="gotoDetail('${b.code}')">
      <div class="row1"><span>${b.name}</span><span class="${cls(b.chg_pct)}">${fmtPct(b.chg_pct)}</span></div>
      <div class="row2"><span>${b.code} · ${b.price != null ? b.price.toFixed(2) : "-"}</span><span>速${fmtPct(b[spd])}</span></div>
    </div>`).join("") || `<div class="empty">${emptyMsg}</div>`;
}
function updateSidebarActive() {
  // 切换转债只更新高亮，不重建列表（保留滚动位置，避免闪烁）
  $$("#bondListSide .bond-item").forEach((el) => el.classList.toggle("active", el.dataset.code === currentBond));
}

/* ---------- 详情页：四图 ---------- */
$$("#periodTabs button").forEach((b) => b.addEventListener("click", () => {
  $$("#periodTabs button").forEach((x) => x.classList.toggle("active", x === b));
  currentPeriod = b.dataset.period;
  if (currentBond) loadQuad();
}));
const QUAD_KEYS = ["bond", "stock", "sh", "cyb"];
const PERIOD_LABELS = { "1": "1分钟", "5": "5分钟", "15": "15分钟", "30": "30分钟",
                        "60": "60分钟", "daily": "日线", "weekly": "周线" };
let quadSeq = 0, quadAbort = null;

async function loadQuad() {
  if (!currentBond) return;
  const seq = ++quadSeq;               // 请求序号：快速连续切换时丢弃过期响应
  if (quadAbort) quadAbort.abort();
  quadAbort = new AbortController();
  const code = currentBond, period = currentPeriod;
  for (const key of QUAD_KEYS) {
    if (!quadCharts[key]) quadCharts[key] = echarts.init($(`#chart-${key}`));
    quadCharts[key].showLoading("default", { text: "加载中…", color: "#2f81f7",
      textColor: "#8a97a5", textSize: 11, maskColor: "rgba(255,255,255,.7)" });
  }
  try {
    const r = await fetch(`/api/quad?code=${code}&period=${period}`, { signal: quadAbort.signal });
    const d = await r.json();
    if (seq !== quadSeq) return;       // 已切换到其他转债/周期
    if (!d.charts) { $("#kdj-bond").textContent = d.error || "加载失败"; return; }
    renderQuadInfo(d, code);
    for (const key of QUAD_KEYS) {
      const data = d.charts[key];
      if (data) {
        const rv = data.rsi && data.rsi.length ? data.rsi[data.rsi.length - 1] : null;
        $(`#kdj-${key}`).textContent = `KDJ ${data.kdj_last.join(" / ")}${rv != null ? ` · RSI ${rv.toFixed(1)}` : ""}`;
        renderQuadChart(key, data, key === "bond");
      } else {
        $(`#kdj-${key}`).textContent = "无数据";
        quadCharts[key].clear();
        quadCharts[key]._errState = true;
        quadCharts[key].setOption({ title: { text: (d.errors || {})[key] || "暂无数据",
          left: "center", top: "middle", textStyle: { color: "#9aa7b4", fontSize: 12, fontWeight: 400 } } });
      }
    }
    updateSidebarActive();
    loadOpening();
  } catch (e) {
    if (e.name === "AbortError") return;
    console.error(e);
    $("#kdj-bond").textContent = "加载失败，稍后自动重试";
  } finally {
    for (const key of QUAD_KEYS) { if (quadCharts[key]) quadCharts[key].hideLoading(); }
  }
}

let lastQuadInfo = null;  // 供增量刷新更新现价卡片/标题
function renderQuadInfo(d, code) {
  const i = d.info;
  lastQuadInfo = i;
  const momTxt = d.market.sh_mom == null ? "-" : (d.market.sh_mom > 0 ? "改善 ↑" : "恶化 ↓");
  $("#bondInfoCards").innerHTML = `
    <div class="card"><div class="label">${i.bond_name || code} · ${i.industry || "板块未知"}</div>
      <div class="value ${cls(i.bond_chg)}">${i.bond_price != null ? i.bond_price.toFixed(3) : "-"}</div>
      <div class="sub ${cls(i.bond_chg)}">${fmtPct(i.bond_chg)}${i.sector ? ` · ${i.sector}5日 <span class="${cls(i.sector_chg5)}">${fmtPct(i.sector_chg5)}</span>` : ""}</div></div>
    <div class="card"><div class="label">正股 ${i.stock_name || ""} ${i.stock_code || ""}</div><div class="value ${cls(i.stock_chg)}">${i.stock_price != null ? i.stock_price.toFixed(2) : "-"}</div><div class="sub ${cls(i.stock_chg)}">${fmtPct(i.stock_chg)}</div></div>
    <div class="card"><div class="label">转股价值 / 溢价率</div><div class="value">${i.convert_value != null ? i.convert_value.toFixed(1) : "-"}</div><div class="sub">溢价率 ${i.premium != null ? i.premium.toFixed(1) + "%" : "-"} · 转股价 ${i.convert_price ?? "-"}</div></div>
    <div class="card"><div class="label">大盘 MACD（日 / ${PERIOD_LABELS[currentPeriod] || currentPeriod}动量）</div>
      <div class="sub">上证日：<span class="badge ${d.market.sh_ok ? "ok" : "no"}">${d.market.sh_ok ? "金叉" : "死叉"}</span>
        创业板日：<span class="badge ${d.market.cyb_ok ? "ok" : "no"}">${d.market.cyb_ok ? "金叉" : "死叉"}</span></div>
      <div class="sub">上证同周期动量：<span class="badge ${d.market.sh_mom > 0 ? "ok" : "no"}">${momTxt}</span>（拐点过滤参考）</div></div>
    <div class="card"><div class="label">操作（跳转交易下单）</div>
      <div class="sub" style="display:flex;gap:8px;margin-top:6px;">
        <button class="btn-sm" style="background:#fdecea;color:#c0392b;border-color:#f5b7b1;" onclick="gotoTrade('${code}','buy')">买入</button>
        <button class="btn-sm" style="background:#e8f6ef;color:#1e8449;border-color:#a9dfbf;" onclick="gotoTrade('${code}','sell')">卖出</button>
      </div></div>`;
  const priceText = i.bond_price != null
    ? ` 现价 <span style="color:${i.bond_chg > 0 ? "#e74c3c" : i.bond_chg < 0 ? "#27ae60" : "#7a8794"}">${i.bond_price.toFixed(3)}</span> ${fmtPct(i.bond_chg)}` : "";
  const plabel = PERIOD_LABELS[currentPeriod] || currentPeriod;
  $("#title-bond").innerHTML = `转债 ${i.bond_name || code}（${plabel}）${priceText}`;
  $("#title-stock").textContent = `正股 ${i.stock_name || ""}（${plabel}）`;
  $("#title-sh").textContent = `上证指数（${plabel}）`;
  $("#title-cyb").textContent = `创业板指（${plabel}）`;
}

/* 信号->下单闭环：从图表详情跳转交易页并预填代码 */
function gotoTrade(code, side) {
  switchView("trade");
  tradePicker.clear();
  const hit = bondsCache.find((b) => b.code === code);
  document.querySelector("#tradeCode").value = code;
  document.querySelector("#tradeCodeInfo").innerHTML = hit
    ? `<b>${hit.name}</b> ${code}` + (hit.price != null ? ` · 现价 ${hit.price.toFixed(3)}` : "") : code;
  document.querySelector("#tradeRatio").focus();
}

/* ---------- 增量刷新：只替换每图最后一根柱（新柱出现时回退全量） ---------- */
async function loadQuadTail() {
  if (!currentBond) return;
  const seq = quadSeq;  // 不递增：与最近一次全量同代才应用
  try {
    const r = await fetch(`/api/quad_tail?code=${currentBond}&period=${currentPeriod}`);
    const d = await r.json();
    if (seq !== quadSeq || !d.charts) return;
    const i = d.info;
    // 现价卡片与标题
    if (i.bond_price != null && lastQuadInfo) {
      lastQuadInfo.bond_price = i.bond_price;
      lastQuadInfo.bond_chg = i.bond_chg;
      const name = lastQuadInfo.bond_name || currentBond;
      const col = i.bond_chg > 0 ? "#e74c3c" : i.bond_chg < 0 ? "#27ae60" : "#7a8794";
      const plabel = PERIOD_LABELS[currentPeriod] || currentPeriod;
      $("#title-bond").innerHTML = `转债 ${name}（${plabel}） 现价 <span style="color:${col}">${i.bond_price.toFixed(3)}</span> ${fmtPct(i.bond_chg)}`;
      const cards = document.querySelectorAll("#bondInfoCards .card");
      if (cards[0]) {
        const v = cards[0].querySelector(".value"), s = cards[0].querySelectorAll(".sub");
        if (v) { v.textContent = i.bond_price.toFixed(3); v.className = "value " + cls(i.bond_chg); }
        if (s[0]) { s[0].textContent = fmtPct(i.bond_chg); s[0].className = "sub " + cls(i.bond_chg); }
      }
      if (cards[1]) {
        const v = cards[1].querySelector(".value"), s = cards[1].querySelectorAll(".sub");
        if (v && i.stock_price != null) { v.textContent = i.stock_price.toFixed(2); v.className = "value " + cls(i.stock_chg); }
        if (s[0] && i.stock_chg != null) { s[0].textContent = fmtPct(i.stock_chg); s[0].className = "sub " + cls(i.stock_chg); }
      }
    }
    let needFull = false;
    for (const key of QUAD_KEYS) {
      const t = d.charts[key], chart = quadCharts[key];
      if (!t || !chart || chart._errState) continue;
      const opt = chart.getOption();
      const times = opt.xAxis[0].data;
      if (!times || !times.length || times[times.length - 1] !== t.time) { needFull = true; continue; }
      // 替换最后一根：K线/量/MACD/DIF/DEA，MA 尾部重算，最新价标线移动
      const n = times.length;
      const sd = {};
      opt.series.forEach((s) => { sd[s.name] = s.data; });
      if (!sd["K线"]) continue;
      sd["K线"][n - 1] = t.ohlc;
      sd["成交量"][n - 1] = t.volume;
      sd["MACD柱"][n - 1] = t.macd.hist;
      sd["DIF"][n - 1] = t.macd.dif;
      sd["DEA"][n - 1] = t.macd.dea;
      if (sd["RSI"] && t.rsi != null) sd["RSI"][n - 1] = t.rsi;
      const closes = sd["K线"].map((x) => x[1]);
      [[5, "MA5"], [10, "MA10"], [20, "MA20"]].forEach(([w, name]) => {
        const seg = closes.slice(-w);
        sd[name][n - 1] = seg.length === w ? +(seg.reduce((a, b) => a + b, 0) / w).toFixed(3) : null;
      });
      const px = t.ohlc[1];
      chart.setOption({
        xAxis: [{ data: times }, { data: times }, { data: times }],
        series: [
          { name: "K线", data: sd["K线"],
            markLine: { data: [{ yAxis: px }], label: { formatter: px.toFixed(2) } } },
          { name: "MA5", data: sd["MA5"] }, { name: "MA10", data: sd["MA10"] },
          { name: "MA20", data: sd["MA20"] },
          { name: "成交量", data: sd["成交量"] },
          { name: "MACD柱", data: sd["MACD柱"] },
          { name: "DIF", data: sd["DIF"] }, { name: "DEA", data: sd["DEA"] },
        ],
      });
      $(`#kdj-${key}`).textContent = `KDJ ${t.kdj_last.join(" / ")}`;
    }
    if (needFull) loadQuad();  // 新柱出现：全量刷新对齐窗口与信号标记
  } catch (e) { /* 增量失败静默，等下次轮询 */ }
}
let openingSeq = 0, openingAbort = null;
async function loadOpening() {
  if (!currentBond) return;
  const seq = ++openingSeq;
  if (openingAbort) openingAbort.abort();
  openingAbort = new AbortController();
  const code = currentBond;
  try {
    const r = await fetch(`/api/opening?code=${code}`, { signal: openingAbort.signal });
    if (seq !== openingSeq) return;
    const d = await r.json();
    if (d.error) { $("#openingStats").innerHTML = ""; $("#openingWrap").innerHTML = ""; return; }
    const s = d.stats;
    $("#openingStats").innerHTML = `<div class="sig-card"><b>开盘上穿统计</b>：本地沉淀 ${s.n_days} 个交易日，其中开盘上穿 ${s.n_cross} 天` +
      (s.n_cross ? ` · 上穿日胜率 ${s.win_rate}% · 上穿点买入持有到收盘平均 <span class="${cls(s.avg_after_ret)}">${fmtPct(s.avg_after_ret)}</span>` : "") +
      `<br><span class="hint">判定：首根15分钟收盘低于开盘价（先抑），10:30前放量（≥1.3倍）收盘上穿开盘价（后扬）。${d.note || ""}</span></div>`;
    $("#openingWrap").innerHTML = d.days.length ? `<table><thead><tr>
      <th>日期</th><th>开盘上穿</th><th>放量倍数</th><th>分时走势（开盘/早盘/午盘/尾盘）</th><th>当日涨跌</th><th>上穿点至收盘</th></tr></thead><tbody>` +
      d.days.map((r) => `<tr><td>${r.date}</td>
        <td>${r.crossed ? `<span class="kind 开盘上穿">${r.cross_time} 上穿</span>` : "—"}</td>
        <td>${r.vol_ratio != null ? r.vol_ratio + "×" : "—"}</td><td>${r.sessions}</td>
        <td class="${cls(r.day_ret)}">${fmtPct(r.day_ret)}</td>
        <td class="${cls(r.after_ret)}">${r.after_ret != null ? fmtPct(r.after_ret) : "—"}</td></tr>`).join("") + "</tbody></table>"
      : '<div class="empty">本地暂无完整交易日沉淀，交易时段运行后逐日累积。</div>';
  } catch (e) {
    if (e.name !== "AbortError") console.error(e);
  }
}
/* ---------- K线渲染：MA均线 / 最新价标线 / 滚轮+滑块缩放 / 增强tooltip ---------- */
const MA_COLORS = { 5: "#e67e22", 10: "#8e44ad", 20: "#2f81f7" };

function calcMA(closes, n) {
  const out = new Array(closes.length).fill(null);
  let sum = 0;
  for (let i = 0; i < closes.length; i++) {
    sum += closes[i];
    if (i >= n) sum -= closes[i - n];
    if (i >= n - 1) out[i] = +(sum / n).toFixed(3);
  }
  return out;
}

function quadTooltip(params, closes, ma, rsi) {
  if (!params || !params.length) return "";
  let html = `<b>${params[0].axisValue}</b>`;
  const cm = params.find((p) => p.seriesName === "K线");
  if (cm && Array.isArray(cm.data)) {
    const idx = cm.dataIndex;
    const [o, c, l, h] = cm.data;
    const pc = idx > 0 ? closes[idx - 1] : o;
    const chg = pc ? (c / pc - 1) * 100 : 0;
    const col = c >= o ? "#e74c3c" : "#27ae60";
    html += `<br/>开 ${o.toFixed(3)}　收 <span style="color:${col}">${c.toFixed(3)}</span>` +
            `<br/>高 ${h.toFixed(3)}　低 ${l.toFixed(3)}` +
            `<br/>涨跌 <span style="color:${chg >= 0 ? "#e74c3c" : "#27ae60"}">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%</span>`;
    for (const n of [5, 10, 20]) {
      const v = ma[n][idx];
      if (v != null) html += `　<span style="color:${MA_COLORS[n]}">MA${n} ${v.toFixed(3)}</span>`;
    }
    if (rsi && rsi[idx] != null) html += `　<span style="color:#c0392b">RSI ${rsi[idx].toFixed(1)}</span>`;
  }
  const vol = params.find((p) => p.seriesName === "成交量");
  if (vol && vol.value != null) html += `<br/>量 ${Number(vol.value).toLocaleString()}`;
  const hist = params.find((p) => p.seriesName === "MACD柱");
  if (hist && hist.value != null) html += `<br/>MACD ${Number(hist.value).toFixed(4)}`;
  const dif = params.find((p) => p.seriesName === "DIF");
  const dea = params.find((p) => p.seriesName === "DEA");
  if (dif && dif.value != null) {
    html += `　DIF ${Number(dif.value).toFixed(4)}` +
            `　DEA ${dea && dea.value != null ? Number(dea.value).toFixed(4) : "-"}`;
  }
  return `<div style="font-size:11px;line-height:1.7">${html}</div>`;
}

function renderQuadChart(key, d, withMarks) {
  if (!quadCharts[key]) quadCharts[key] = echarts.init($(`#chart-${key}`));
  const chart = quadCharts[key];
  if (chart._errState) { chart.clear(); chart._errState = false; }  // 从错误占位恢复时清残留title
  const closes = d.ohlc.map((x) => x[1]);
  const ma = { 5: calcMA(closes, 5), 10: calcMA(closes, 10), 20: calcMA(closes, 20) };
  const lastClose = closes.length ? closes[closes.length - 1] : null;
  // 保留用户当前缩放窗口；首次默认展示最近约150根
  const prev = chart.getOption();
  const pdz = prev && prev.dataZoom && prev.dataZoom[0];
  const dzStart = pdz && pdz.start != null ? pdz.start : Math.max(0, 100 - (150 / d.times.length) * 100);
  const dzEnd = pdz && pdz.end != null ? pdz.end : 100;
  const markData = (withMarks ? d.marks || [] : []).map((m) => ({
    coord: [d.times[m.i], d.ohlc[m.i][1]], value: m.text,
    symbol: m.type === "entry" ? "triangle" : m.type === "stag_bear" ? "arrow" : m.type === "open_cross" ? "diamond"
          : m.type === "turn_up" || m.type === "turn_dn" ? "pin" : "circle",
    symbolSize: m.type === "entry" ? 13 : m.type === "turn_up" || m.type === "turn_dn" ? 14 : m.type === "open_cross" ? 11 : 8,
    symbolRotate: m.type === "turn_dn" ? 180 : 0,
    itemStyle: { color: m.type === "entry" ? "#e74c3c" : m.type === "bottom" ? "#e67e22"
      : m.type === "stag_bull" ? "#8e44ad" : m.type === "open_cross" ? "#16a085"
      : m.type === "turn_up" ? "#1e8449" : m.type === "turn_dn" ? "#922b21" : "#27ae60" },
    label: { show: ["entry", "open_cross", "turn_up", "turn_dn"].includes(m.type),
             formatter: m.type === "entry" ? "买" : m.type === "open_cross" ? "穿" : m.type === "turn_up" ? "拐" : "顶",
             color: "#fff", fontSize: 9, offset: m.type === "turn_dn" ? [0, 4] : [0, -4] },
  }));
  chart.setOption({
    animation: false,
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    tooltip: { trigger: "axis", axisPointer: { type: "cross", label: { fontSize: 10 } }, confine: true,
      formatter: (params) => quadTooltip(params, closes, ma, d.rsi) },
    grid: [{ left: 55, right: 12, top: 6, height: "42%" },
           { left: 55, right: 12, top: "52%", height: "8%" },
           { left: 55, right: 12, top: "63%", height: "10%" },
           { left: 55, right: 12, top: "76%", height: "9%" }],
    xAxis: [0, 1, 2, 3].map((g) => ({ type: "category", data: d.times, gridIndex: g,
      axisLabel: g === 3 ? { fontSize: 9, color: "#5b6b7c" } : { show: false } })),
    yAxis: [{ scale: true, gridIndex: 0, splitLine: { lineStyle: { color: "#f0f3f6" } }, axisLabel: { fontSize: 10, color: "#5b6b7c" } },
            { scale: true, gridIndex: 1, axisLabel: { fontSize: 9, color: "#8a97a5" }, splitLine: { show: false } },
            { scale: true, gridIndex: 2, axisLabel: { fontSize: 9, color: "#8a97a5" }, splitLine: { show: false } },
            { min: 0, max: 100, gridIndex: 3, interval: 50, axisLabel: { fontSize: 9, color: "#8a97a5" }, splitLine: { show: false } }],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2, 3], start: dzStart, end: dzEnd, zoomOnMouseWheel: true, moveOnMouseMove: true },
      { type: "slider", xAxisIndex: [0, 1, 2, 3], bottom: 0, height: 16, start: dzStart, end: dzEnd,
        borderColor: "#d5dde5", fillerColor: "rgba(47,129,247,.15)", handleStyle: { color: "#2f81f7", borderColor: "#2f81f7" },
        dataBackground: { lineStyle: { color: "#b0bec5" }, areaStyle: { color: "rgba(176,190,197,.25)" } },
        labelFormatter: (v) => (d.times[v] || "").slice(0, 5), textStyle: { fontSize: 9, color: "#8a97a5" } }
    ],
    series: [
      { name: "K线", type: "candlestick", data: d.ohlc, xAxisIndex: 0, yAxisIndex: 0,
        barMaxWidth: 13,
        itemStyle: { color: "#e74c3c", color0: "#27ae60", borderColor: "#e74c3c", borderColor0: "#27ae60", borderWidth: 1 },
        emphasis: { disabled: true },
        markPoint: { data: markData, silent: true },
        markLine: lastClose != null ? { silent: true, symbol: ["none", "none"], data: [{ yAxis: lastClose }],
          lineStyle: { type: "dashed", color: "#95a5a6", width: 1, opacity: 0.9 },
          label: { formatter: lastClose.toFixed(2), fontSize: 10, color: "#7a8794", position: "insideEndTop" } } : undefined },
      ...[5, 10, 20].map((n) => ({ name: `MA${n}`, type: "line", data: ma[n], xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, lineStyle: { width: 1, color: MA_COLORS[n] }, emphasis: { disabled: true }, z: 3 })),
      { name: "成交量", type: "bar", data: d.volume, xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 13, itemStyle: { color: "#b0bec5" } },
      { name: "MACD柱", type: "bar", data: d.macd.hist, xAxisIndex: 2, yAxisIndex: 2, barMaxWidth: 8,
        itemStyle: { color: (p) => p.value >= 0 ? "#e74c3c" : "#27ae60" } },
      { name: "DIF", type: "line", data: d.macd.dif, xAxisIndex: 2, yAxisIndex: 2, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } },
      { name: "DEA", type: "line", data: d.macd.dea, xAxisIndex: 2, yAxisIndex: 2, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } },
      { name: "RSI", type: "line", data: d.rsi || [], xAxisIndex: 3, yAxisIndex: 3, showSymbol: false,
        lineStyle: { width: 1, color: "#c0392b" },
        markLine: { silent: true, symbol: ["none", "none"], data: [{ yAxis: 70 }, { yAxis: 30 }],
          lineStyle: { type: "dotted", color: "#bdc3c7", width: 1 }, label: { show: false } } },
    ],
  });  // merge模式：更新数据的同时保留用户缩放位置与交互状态
}

/* ---------- 策略回测 ---------- */
$$("#btModeTabs button").forEach((b) => b.addEventListener("click", () => {
  $$("#btModeTabs button").forEach((x) => x.classList.toggle("active", x === b));
  btMode = b.dataset.mode;
  $("#singleCodeWrap").style.display = btMode === "single" ? "" : "none";
  $("#multiCodeWrap").style.display = btMode === "portfolio" ? "" : "none";
}));

/* 可视化转债选择器：单只回测单选 / 组合回测多选chips */
const btSinglePicker = Picker.attach("btCode", { infoId: "btCodeInfo" });
const btMultiPicker = Picker.attach("btCodes", { multi: true, chipsId: "btChips", infoId: "btCodesInfo" });
$("#btUseChart").addEventListener("click", () => {   // 单只：用图表详情当前转债
  if (!currentBond) { $("#btCodeInfo").textContent = "请先在「图表详情」选择一只转债"; return; }
  const hit = bondsCache.find((b) => b.code === currentBond);
  btSinglePicker.clear();
  $("#btCode").value = currentBond;
  $("#btCodeInfo").innerHTML = hit ? `<b>${hit.name}</b> ${hit.code}` : currentBond;
});
$("#btFromChart").addEventListener("click", () => {  // 组合：追加图表详情当前转债
  if (!currentBond) { $("#btCodesInfo").textContent = "请先在「图表详情」选择一只转债"; return; }
  if (btMultiPicker.getCodes().includes(currentBond)) return;
  const hit = bondsCache.find((b) => b.code === currentBond)
    || { code: currentBond, name: currentBond, price: null, chg_pct: null };
  btMultiPicker.addItems([hit]);
});
$("#btClearCodes").addEventListener("click", () => btMultiPicker.clear());
$("#btImportPos").addEventListener("click", async () => {   // 组合：导入当前持仓
  try {
    const rows = await (await fetch("/api/trade/positions")).json();
    if (!rows.length) { $("#btCodesInfo").textContent = "当前无持仓登记"; return; }
    btMultiPicker.setItems(rows.map((p) => ({ code: p.code, name: p.name, price: p.price, chg_pct: null })));
    $("#btCodesInfo").innerHTML = `已导入 ${rows.length} 只持仓（覆盖原选择）`;
  } catch (e) { $("#btCodesInfo").textContent = "持仓读取失败"; }
});
function btParams() {
  return { period: $("#btPeriod").value,
    stop_loss: parseFloat($("#btStop").value) / 100, take_profit: parseFloat($("#btTake").value) / 100,
    vol_mult: parseFloat($("#btVol").value), breakout_window: parseInt($("#btWindow").value),
    market_mode: $("#btMarket").value, cash: parseFloat($("#btCash").value),
    entry_mode: $("#btEntryMode").value };
}
function metricsCards(m) {
  return `<div class="cards" style="margin-top:14px;">
    <div class="card"><div class="label">总收益</div><div class="value ${cls(m.total_return)}">${fmtPct(m.total_return * 100)}</div></div>
    <div class="card"><div class="label">最大回撤</div><div class="value down">${fmtPct(m.max_drawdown * 100)}</div></div>
    <div class="card"><div class="label">夏普</div><div class="value">${m.sharpe}</div></div>
    <div class="card"><div class="label">交易次数</div><div class="value">${m.trades}</div></div>
    <div class="card"><div class="label">胜率</div><div class="value">${fmtPct(m.win_rate * 100)}</div></div>
    <div class="card"><div class="label">盈亏比</div><div class="value">${m.profit_factor}</div></div></div>`;
}
function drawEquity(eq) {
  if (eqchart) eqchart.dispose();
  eqchart = echarts.init($("#eqchart"));
  eqchart.setOption({ tooltip: { trigger: "axis" }, grid: { left: 70, right: 30, top: 20, bottom: 40 },
    xAxis: { type: "category", data: eq.times, axisLabel: { fontSize: 10 } },
    yAxis: { scale: true, axisLabel: { formatter: (v) => (v / 10000).toFixed(1) + "万" } },
    series: [{ type: "line", data: eq.values, showSymbol: false, lineStyle: { color: "#2f81f7" }, areaStyle: { opacity: 0.08 } }] });
}
function tradesTable(trades, withCode) {
  if (!trades.length) return '<div class="empty">该参数组合在数据范围内没有产生交易。</div>';
  return `<table><thead><tr>${withCode ? "<th>代码</th>" : ""}<th>买入时间</th><th>卖出时间</th><th>买价</th><th>卖价</th><th>数量</th><th>盈亏</th><th>收益率</th><th>退出原因</th></tr></thead><tbody>` +
    trades.slice(0, 200).map((t) => `<tr>${withCode ? `<td>${t.code}</td>` : ""}<td>${t.entry_time}</td><td>${t.exit_time}</td><td>${t.entry_price}</td><td>${t.exit_price}</td><td>${t.shares}</td><td class="${cls(t.pnl)}">${t.pnl}</td><td class="${cls(t.ret)}">${fmtPct(t.ret * 100)}</td><td>${t.reason}</td></tr>`).join("") + "</tbody></table>";
}
$("#btRun").addEventListener("click", async () => {
  const btn = $("#btRun"); btn.disabled = true; btn.textContent = "回测运行中…";
  $("#btResult").innerHTML = "";
  try {
    const isPortfolio = btMode === "portfolio";
    const url = isPortfolio ? "/api/backtest_portfolio" : "/api/backtest";
    const codes = isPortfolio ? btMultiPicker.getCodes() : null;
    if (isPortfolio && (codes.length < 2 || codes.length > 20)) {
      $("#btResult").innerHTML = `<div class="empty">请通过搜索选择 2~20 只转债（当前已选 ${codes.length} 只）。</div>`;
      return;
    }
    const singleCode = $("#btCode").value.trim();
    if (!isPortfolio && !/^\d{6}$/.test(singleCode)) {
      $("#btResult").innerHTML = '<div class="empty">请先选择或输入 6 位转债代码。</div>';
      return;
    }
    const body = isPortfolio ? { codes: codes.join(","), ...btParams() } : { code: singleCode, ...btParams() };
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json();
    if (d.error) { $("#btResult").innerHTML = `<div class="empty">回测失败：${d.error}</div>`; return; }
    let html = metricsCards(d.metrics);
    if (isPortfolio) {
      const s = d.significance;
      html += `<div class="sig-card"><b>统计显著性检验</b>（${s.n}笔交易）：
        单笔均值 ${s.mean_ret != null ? fmtPct(s.mean_ret * 100) : "-"} ·
        t=${s.t_stat ?? "-"} · p=${s.p_value ?? "-"} ·
        均值95%置信区间 ${s.ci95 ? "[" + fmtPct(s.ci95[0] * 100) + ", " + fmtPct(s.ci95[1] * 100) + "]" : "-"}<br>
        <b>结论：${s.verdict}</b>　策略收益 ${fmtPct(s.strategy_return * 100)} vs 等权买入持有基准 ${fmtPct(s.benchmark_buy_hold * 100)}
        ${d.skipped.length ? `<br><span class="hint">跳过无数据：${d.skipped.join(",")}</span>` : ""}</div>`;
      html += `<h2>各转债表现</h2><table><thead><tr><th>代码</th><th>收益</th><th>回撤</th><th>交易数</th><th>胜率</th></tr></thead><tbody>` +
        d.per_bond.map((b) => `<tr><td>${b.code}</td><td class="${cls(b.total_return)}">${fmtPct(b.total_return * 100)}</td><td>${fmtPct(b.max_drawdown * 100)}</td><td>${b.trades}</td><td>${fmtPct(b.win_rate * 100)}</td></tr>`).join("") + "</tbody></table>";
    } else {
      html += `<p class="hint">数据范围：${d.data_range[0]} ~ ${d.data_range[1]}（${d.bars}根）</p>`;
    }
    html += `<div id="eqchart"></div><h2>交易明细</h2>${tradesTable(d.trades, isPortfolio)}`;
    $("#btResult").innerHTML = html;
    drawEquity(d.equity);
  } finally { btn.disabled = false; btn.textContent = "运行回测"; }
});

/* ---------- 侧栏收起/展开 ---------- */
function resizeQuad() { Object.values(quadCharts).forEach((c) => c.resize()); }
$("#sidebarCollapse").addEventListener("click", () => {
  $("#sidebarPanel").classList.add("collapsed");
  $("#sidebarExpand").style.display = "block";  // CSS类默认display:none，需内联覆盖
  setTimeout(resizeQuad, 50);
});
$("#sidebarExpand").addEventListener("click", () => {
  $("#sidebarPanel").classList.remove("collapsed");
  $("#sidebarExpand").style.display = "";
  setTimeout(resizeQuad, 50);
});

/* ---------- 定时刷新 ---------- */
setInterval(() => { if ($("#autoRefresh").checked && $("#view-home").classList.contains("active")) { loadOverview(); loadActive(); } }, 10000);
let detailTick = 0;  // 详情页轮询：增量刷最后一根柱为主，每6次(60秒)全量对齐窗口/信号标记
setInterval(() => {
  if ($("#view-detail").classList.contains("active")) {
    loadSidebar();
    if ($("#detailRefresh").checked && currentBond) {
      detailTick++;
      if (detailTick % 6 === 0) loadQuad();
      else loadQuadTail();
    }
  }
}, 10000);
loadOverview(); loadActive();
window.addEventListener("resize", () => { Object.values(quadCharts).forEach((c) => c.resize()); if (eqchart) eqchart.resize(); });