/* 持仓同步 tab：配置交易账号密码、自动登录交易、截图 OCR 同步持仓/委托/成交 */
const E$ = (s) => document.querySelector(s);
/* D18：后端文本统一转义（同步日志 msg 可能含任意字符）。
   注意命名：trade.js 已有全局 function esc，经典脚本同名声明会整体解析失败 */
const emEsc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let emBusy = false;              // 是否有同步/登录任务在执行，防止重复点击
let emTimer = null;              // 状态轮询定时器
let emShotName;                  // 当前展示的截图文件名（undefined=尚未渲染，""=无截图），避免轮询重复加载

/* 交易面板状态 -> 中文文案 */
const EM_STATE_TEXT = {
  login: "未登录（需交易密码）",
  trade: "已登录",
  unknown: "未知（点「识别登录状态」）",
  closed: "交易面板未打开",
};

/* 统一请求：把后端 {ok:false,error} 转成异常，便于统一提示 */
async function eFetch(url, opts) {
  const r = await fetch(url, opts);
  let d = {};
  try { d = await r.json(); } catch (e) { d = {}; }
  if (d.error) throw new Error(d.error);
  return d;
}
const ePost = (url, body) => eFetch(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body || {}),
});

/* 同步进度提示 */
function emMsg(text, ok) {
  const el = E$("#emSyncMsg");
  if (!el) return;
  el.innerHTML = `<span style="color:${ok === false ? "#c0392b" : "#1e8449"}">${text}</span>`;
}

/* 任务执行期间禁用所有按钮，避免重复触发 GUI 操作 */
function setEmBusy(busy) {
  emBusy = busy;
  document.querySelectorAll("#view-em button").forEach((b) => { b.disabled = busy; });
}

/* 数字格式化：空值显示 - */
function emNum(v, digits) {
  return v == null || isNaN(v) ? "-" : Number(v).toFixed(digits == null ? 2 : digits);
}

/* 读取客户端/登录/凭据状态并渲染顶部卡片 */
async function loadEmStatus() {
  try {
    const d = await eFetch("/api/em/status");
    const cred = d.credential || {};
    const last = d.last_sync;
    const stateText = EM_STATE_TEXT[d.state] || d.state || "-";
    E$("#emCards").innerHTML = `
      <div class="card"><div class="label">资金账号</div>
        <div class="value">${cred.masked || "未配置"}</div>
        <div class="sub">交易密码：${cred.has_password ? "已加密保存" : "未保存"}</div></div>
      <div class="card"><div class="label">最近同步</div>
        <div class="value" style="font-size:15px;">${last ? last.ts : "从未同步"}</div>
        <div class="sub">${last ? `${last.kind} · ${last.ok ? "成功" : "失败"}` : "点击「一键同步全部」"}</div></div>
      <div class="card"><div class="label">交易登录状态</div>
        <div class="value" style="color:${d.state === "trade" ? "#1e8449" : "#c0392b"}">${stateText}</div>
        <div class="sub">客户端启动/登录请按上方引导操作</div></div>`;

    // 账号输入框：仅在用户没输入时回填，避免覆盖正在编辑的内容
    if (cred.account && !E$("#emAccount").value) E$("#emAccount").value = cred.account;
    E$("#emRemember").checked = cred.remember !== false;
    // 自动登录开关回显（后端默认关闭；变更即时保存）
    const autoCb = E$("#emAutoLogin");
    if (autoCb && !autoCb.matches(":focus")) autoCb.checked = !!d.auto_login_enabled;

    // 最近截图预览：仅当文件名变化时才重建 img，避免 10 秒轮询反复请求图片
    if (d.snapshot) {
      if (d.snapshot !== emShotName) {
        emShotName = d.snapshot;   // 记录当前展示的文件名
        E$("#emShotWrap").innerHTML =
          `<img src="/api/em/snapshot/${d.snapshot}?t=${Date.now()}" style="max-width:100%;border-radius:8px;box-shadow:0 1px 3px rgba(0,0,0,.12);">`;
      }
    } else if (emShotName !== "") {
      emShotName = "";             // 标记为“已渲染无截图”，后续轮询不再重复写 DOM
      E$("#emShotWrap").innerHTML = '<div class="empty">还没有截图，先执行一次同步。</div>';
    }
  } catch (e) {
    emMsg(`读取状态失败：${e.message}`, false);
  }
}

/* 渲染资金信息卡片 */
function renderEmAccount(acc) {
  if (!acc) { E$("#emAccountWrap").innerHTML = '<div class="empty">暂无资金快照，点「同步资金」。</div>'; return; }
  // A2.8：快照超过 5 分钟未更新时明确标注「非当前值」并整块置灰
  // （此前 17:18 的资金快照会一直显示成当前数据，容易误判可用资金）
  const age = acc.stale_seconds;
  const stale = age != null && age > 300;
  const ageText = age == null ? "" : (age >= 3600
    ? `${Math.floor(age / 3600)} 小时` : `${Math.round(age / 60)} 分钟`);
  E$("#emAccountWrap").innerHTML =
    (stale ? `<div class="hint down">资金快照已 ${ageText}未更新（最后一次 ${emEsc(acc.as_of || acc.ts || "-")}），以下不是当前值。</div>` : "") +
    `<div class="cards ${stale ? "stale-row" : ""}">
    <div class="card"><div class="label">总资产</div><div class="value">${emNum(acc.total)}</div><div class="sub">${acc.ts}</div></div>
    <div class="card"><div class="label">可用资金</div><div class="value">${emNum(acc.avail)}</div><div class="sub">可买额度</div></div>
    <div class="card"><div class="label">持仓市值</div><div class="value">${emNum(acc.market_value)}</div><div class="sub">按现价估算</div></div>
  </div>`;
}

/* 渲染持仓表：盈亏用系统现价重算，避免 OCR 丢负号 */
function renderEmPositions(rows) {
  if (!rows.length) { E$("#emPosWrap").innerHTML = '<div class="empty">暂无持仓数据，请先同步。</div>'; return; }
  E$("#emPosWrap").innerHTML = `<table><thead><tr>
    <th>代码</th><th>名称</th><th>持仓(张)</th><th>可用</th><th>成本价</th><th>现价</th>
    <th>盈亏%</th><th>盈亏额</th><th>当日盈亏</th><th>更新时间</th><th>操作</th></tr></thead><tbody>` +
    rows.map((p) => {
      // A2.8：单行超过 5 分钟未更新 → 整行置灰 + 时间列标注，避免把旧持仓当成当前持仓
      const stale = (p.stale_seconds ?? 0) > 300;
      return `<tr class="${stale ? "stale-row" : ""}">
      <td>${p.code}</td><td>${p.name || "-"}</td><td>${p.num == null ? "-" : p.num}</td>
      <td>${p.avail == null ? "-" : p.avail}</td><td>${emNum(p.cost, 3)}</td><td>${emNum(p.last, 3)}</td>
      <td class="${cls(p.pnl_pct)}">${fmtPct(p.pnl_pct)}</td>
      <td class="${cls(p.pnl_amt)}">${emNum(p.pnl_amt)}</td>
      <td class="${cls(p.day_pnl)}">${emNum(p.day_pnl)}</td>
      <td>${p.updated_at || "-"}${stale ? '<br><span class="hint">已过期</span>' : ""}</td>
      <td><button class="btn-sm" ${stale ? 'disabled title="数据已过期，请先同步"' : ""} onclick="openInClient('${p.code}')">客户端查看</button></td></tr>`;
    }).join("") + "</tbody></table>";
}

/* 渲染在途委托（A2.7）：挂单时长 + 一键撤销入口 */
async function loadPendingOrders() {
  let d;
  try { d = await eFetch("/api/em/pending-orders"); }
  catch (e) { E$("#emPendingWrap").innerHTML = `<div class="empty">在途委托读取失败：${emEsc(e.message)}</div>`; return; }
  const orders = d.orders || [];
  if (!orders.length) {
    E$("#emPendingWrap").innerHTML = '<div class="empty">无在途委托（数据时间 ' + emEsc(d.as_of || "-") + '）</div>';
    return;
  }
  const ageText = (m) => m == null ? "-" : (m >= 60 ? Math.floor(m / 60) + "时" + Math.round(m % 60) + "分" : Math.round(m) + "分钟");
  const rowsHtml = orders.map((o) => `<tr>
    <td>${emEsc(o.ts || "-")}</td><td>${emEsc(o.code)}</td><td>${emEsc(o.name || "-")}</td>
    <td class="${o.side && o.side.indexOf("买") >= 0 ? "up" : "down"}">${emEsc(o.side || "-")}</td>
    <td>${emNum(o.price, 3)}</td><td>${o.num == null ? "-" : o.num}</td>
    <td>${o.status ? emEsc(o.status) : '<span class="hint">未知·待同步刷新</span>'}</td>
    <td class="st-err">挂单 ${ageText(o.age_minutes)}</td></tr>`).join("");
  const frozenNote = orders.some((o) => o.side && o.side.indexOf("买") >= 0)
    ? `　冻结资金约 ${emNum(d.buy_frozen_amount, 0)} 元` : "";
  E$("#emPendingWrap").innerHTML = `
    <table><thead><tr><th>时间</th><th>代码</th><th>名称</th><th>方向</th><th>委托价</th><th>数量</th><th>状态</th><th>挂单时长</th></tr></thead>
    <tbody>${rowsHtml}</tbody></table>
    <div style="margin:8px 0">
      <button class="btn-sm" id="emCancelAllBtn" style="color:#c0392b;border-color:#c0392b">⚠ 一键撤销全部在途委托</button>
      <span class="hint">　共 ${orders.length} 笔${frozenNote}；执行期间请勿动鼠标键盘</span>
    </div>`;
  document.getElementById("emCancelAllBtn").addEventListener("click", cancelAllOrders);
}

/* 一键撤单（A2.7）：确认框列清单 → POST /api/em/cancel-orders（后端全撤A+是(Y)+双重验证） */
async function cancelAllOrders() {
  let d;
  try { d = await eFetch("/api/em/pending-orders"); }
  catch (e) { emMsg("读取在途委托失败：" + e.message, false); return; }
  const orders = d.orders || [];
  if (!orders.length) { emMsg("当前无在途委托，无需撤销", true); loadPendingOrders(); return; }
  const list = orders.map((o) => `${o.side || "?"} ${o.code} ${o.num}张 @${o.price ?? "-"}（${o.status || "?"}）`).join("\n");
  if (!confirm(`撤销以下全部 ${orders.length} 笔在途委托？

${list}

将通过客户端「全撤」执行，执行期间请勿操作鼠标键盘。`)) return;
  if (typeof guiMask === "function") guiMask(true, "撤销在途委托");
  setEmBusy(true);
  try {
    const r = await ePost("/api/em/cancel-orders", { scope: "all" });
    emMsg(r.msg || `已撤销 ${r.cancelled} 笔`, !!r.ok);
  } catch (e) { emMsg("撤单失败：" + e.message, false); }
  setEmBusy(false);
  if (typeof guiMask === "function") guiMask(false);
  loadPendingOrders(); loadEmData();
}

/* 渲染当日委托 */
function renderEmOrders(rows) {
  if (!rows.length) { E$("#emOrderWrap").innerHTML = '<div class="empty">暂无当日委托。</div>'; return; }
  E$("#emOrderWrap").innerHTML = `<table><thead><tr>
    <th>时间</th><th>代码</th><th>名称</th><th>方向</th><th>委托价</th><th>数量</th><th>状态</th></tr></thead><tbody>` +
    rows.map((o) => `<tr><td>${o.ts || "-"}</td><td>${o.code}</td><td>${o.name || "-"}</td>
      <td class="${o.side && o.side.indexOf("买") >= 0 ? "up" : "down"}">${o.side || "-"}</td>
      <td>${emNum(o.price, 3)}</td><td>${o.num == null ? "-" : o.num}</td><td>${o.status || "-"}</td></tr>`).join("") +
    "</tbody></table>";
}

/* 渲染当日成交 */
function renderEmDeals(rows) {
  if (!rows.length) { E$("#emDealWrap").innerHTML = '<div class="empty">暂无当日成交。</div>'; return; }
  E$("#emDealWrap").innerHTML = `<table><thead><tr>
    <th>时间</th><th>代码</th><th>名称</th><th>方向</th><th>成交价</th><th>数量</th><th>金额</th></tr></thead><tbody>` +
    rows.map((o) => `<tr><td>${o.ts || "-"}</td><td>${o.code}</td><td>${o.name || "-"}</td>
      <td class="${o.side && o.side.indexOf("买") >= 0 ? "up" : "down"}">${o.side || "-"}</td>
      <td>${emNum(o.price, 3)}</td><td>${o.num == null ? "-" : o.num}</td><td>${emNum(o.amount)}</td></tr>`).join("") +
    "</tbody></table>";
}

/* 渲染同步日志 */
function renderEmLogs(rows) {
  if (!rows.length) { E$("#emLogWrap").innerHTML = '<div class="empty">暂无同步日志。</div>'; return; }
  E$("#emLogWrap").innerHTML = `<table><thead><tr><th>时间</th><th>类型</th><th>结果</th><th>说明</th></tr></thead><tbody>` +
    rows.map((r) => `<tr><td>${r.ts}</td><td>${r.kind}</td>
      <td class="${r.ok ? "st-ok" : "st-err"}">${r.ok ? "成功" : "失败"}</td><td>${emEsc(r.msg)}</td></tr>`).join("") +
    "</tbody></table>";
}

/* 并行拉取本地已同步的数据 */
async function loadEmData() {
  try {
    const [acc, pos, orders, deals, logs] = await Promise.all([
      eFetch("/api/em/account"), eFetch("/api/em/positions"),
      eFetch("/api/em/orders"), eFetch("/api/em/deals"), eFetch("/api/em/sync-log"),
    ]);
    loadPendingOrders();   // 在途委托独立拉取（含挂单时长与撤单入口）
    renderEmAccount(acc.account);
    renderEmPositions(pos || []);
    renderEmOrders(orders || []);
    renderEmDeals(deals || []);
    renderEmLogs(logs || []);
  } catch (e) {
    emMsg(`读取数据失败：${e.message}`, false);
  }
}

/* 保存账号密码 */
E$("#emSave").addEventListener("click", async () => {
  const account = E$("#emAccount").value.trim();
  const password = E$("#emPassword").value;
  if (!/^\d{6,20}$/.test(account)) { emMsg("资金账号需为 6~20 位数字", false); return; }
  setEmBusy(true);
  try {
    const d = await ePost("/api/em/credentials", { account, password, remember: E$("#emRemember").checked });
    E$("#emPassword").value = "";
    emMsg(`已保存：${d.masked}（密码${d.has_password ? "已加密保存" : "未保存"}）`, true);
  } catch (e) {
    emMsg(e.message, false);
  }
  setEmBusy(false);
  loadEmStatus();
});

/* D10：一键清除已保存的账号与密码（换机/交还设备场景），双确认 */
E$("#emSave").insertAdjacentHTML("afterend",
  '<button class="btn-sm" id="emClearCred" style="margin-left:8px">清除已保存密码</button>');
E$("#emClearCred").addEventListener("click", async () => {
  if (!confirm("清除已保存的资金账号与交易密码密文？\n\n清除后自动登录立即失效，需重新配置。")) return;
  if (!confirm("再次确认：本机将不再保存任何交易凭据。")) return;
  setEmBusy(true);
  try {
    const d = await eFetch("/api/em/credentials", { method: "DELETE" });
    emMsg(d.msg || "已清除", true);
    E$("#emAccount").value = ""; E$("#emPassword").value = "";
    if (E$("#emAutoLogin")) E$("#emAutoLogin").checked = false;
  } catch (e) { emMsg(e.message, false); }
  setEmBusy(false);
  loadEmStatus();
});

/* 自动登录开关：变更即保存到后端（安全默认关闭） */
E$("#emAutoLogin").addEventListener("change", async (e) => {
  const want = e.target.checked;
  if (want && !confirm("开启自动登录？\n\n开启后点「自动登录交易」，系统会将交易密码代填进东方财富客户端（击键方式）。\n确认开启？")) {
    e.target.checked = false; return;
  }
  try {
    await ePost("/api/em/autologin", { enabled: want });
    emMsg(want ? "已允许自动登录" : "已关闭自动登录（回客户端按 F12 手动登录）", true);
  } catch (err) {
    e.target.checked = !want;
    emMsg(err.message, false);
  }
});

/* 自动登录交易 */
E$("#emLogin").addEventListener("click", async () => {
  if (!E$("#emAutoLogin").checked) {
    emMsg("自动登录未启用：请先勾选「允许自动登录」，或在客户端按 F12 手动登录", false);
    return;
  }
  if (!confirm("将自动在东方财富客户端输入交易密码并登录。\n登录期间请勿操作鼠标键盘。继续？")) return;
  setEmBusy(true);
  emMsg("正在自动登录交易，请勿操作鼠标键盘…（若弹出验证窗口会自动停止并提示）");
  try {
    const d = await ePost("/api/em/login", {});
    emMsg(d.msg || (d.ok ? "登录成功" : "登录失败"), !!d.ok);
  } catch (e) {
    emMsg(e.message, false);
  }
  setEmBusy(false);
  loadEmStatus();
});

/* 同步单个目标 */
async function emSync(target) {
  if (emBusy) return;
  setEmBusy(true);
  const label = { account: "资金", positions: "持仓", orders: "当日委托", deals: "当日成交", all: "全部数据" }[target] || target;
  emMsg(`正在同步${label}…（首次会加载 OCR 模型，请稍候）`);
  try {
    const d = await ePost("/api/em/sync", { target });
    if (target === "all") {
      const okCount = Object.values(d.results || {}).filter((r) => r && r.ok).length;
      emMsg(`同步完成：${okCount}/4 项成功${d.ok ? "" : "（请查看同步日志中的失败原因）"}`, !!d.ok);
    } else {
      emMsg(d.ok ? `同步${label}成功` : `同步${label}失败：${d.msg || "详见日志"}`, !!d.ok);
    }
  } catch (e) {
    emMsg(e.message, false);
  }
  setEmBusy(false);
  loadEmStatus();
  loadEmData();
}

E$("#emSyncAll").addEventListener("click", () => emSync("all"));
document.querySelectorAll("[data-em-sync]").forEach((btn) => {
  btn.addEventListener("click", () => emSync(btn.dataset.emSync));
});

/* 主动识别登录状态（会截屏 + OCR） */
E$("#emDetect").addEventListener("click", async () => {
  if (emBusy) return;
  setEmBusy(true);
  emMsg("正在识别交易面板状态…");
  try {
    const d = await eFetch("/api/em/detect");
    emMsg(`当前状态：${EM_STATE_TEXT[d.state] || d.state}`, d.state === "trade");
  } catch (e) {
    emMsg(e.message, false);
  }
  setEmBusy(false);
  loadEmStatus();
});

/* 切到本页签时加载；停留期间每 10 秒刷新一次状态（状态接口不跑 OCR，开销很小） */
document.querySelector('nav button[data-view="em"]').addEventListener("click", () => {
  loadEmStatus();
  loadEmData();
});
if (!emTimer) {
  emTimer = setInterval(() => {
    if (E$("#view-em").classList.contains("active")) loadEmStatus();
  }, 10000);
}
