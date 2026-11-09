/* 全局客户端中心：交易下单与持仓同步共用的客户端登录引导。
   状态机：closed -> booting -> quote_ready -> trade_login -> trade_ready（+verify异常）。
   顶栏徽章全局轮询；两个页面的引导卡片由同一渲染函数驱动。 */
const C$ = (s) => document.querySelector(s);

const CLIENT_PHASE = {
  closed:      { cls: "s-closed",  text: "未启动" },
  booting:     { cls: "s-booting", text: "启动中" },
  quote_ready: { cls: "s-login",   text: "行情就绪" },
  trade_login: { cls: "s-login",   text: "待交易登录" },
  trade:       { cls: "s-ready",   text: "交易已登录" },
  verify:      { cls: "s-verify",  text: "需人工验证" },
};
let clientData = null;   // 最近一次 /api/client/status

async function cFetch(url, body) {
  const r = await fetch(url, body ? {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  } : undefined);
  const d = await r.json().catch(() => ({}));
  if (!r.ok && !d.error) {
    // 404 等：服务是旧版本（未加载客户端中心接口）或已掉线
    throw new Error(r.status === 404
      ? "接口不存在（404）：服务端为旧版本，请重启 python app.py 后刷新页面"
      : `请求失败（${r.status}）${r.status === 401 ? "：请刷新页面重新授权" : ""}`);
  }
  if (d.error) throw new Error(d.error);
  return d;
}

/* ---------- 动作 ---------- */
async function clientAction(name, url) {
  const hub = document.querySelector(".view.active .hub");
  const msg = hub && hub.querySelector(".hub-msg");
  if (msg) msg.innerHTML = `<span style="color:#2f6fbd">${name}执行中，请稍候（期间请勿操作鼠标键盘）…</span>`;
  try {
    const d = await cFetch(url, {});
    if (msg) msg.innerHTML = `<span style="color:${d.ok ? "#1e8449" : "#c0392b"}">${d.msg || d.error || (d.ok ? "成功" : "失败")}</span>`;
  } catch (e) {
    if (msg) msg.innerHTML = `<span style="color:#c0392b">${e.message}</span>`;
  }
  pollClientStatus(true);
}

/* ---------- 渲染 ---------- */
function renderClientBadge() {
  const el = C$("#clientBadge");
  if (!el || !clientData) return;
  const p = CLIENT_PHASE[clientData.phase] || CLIENT_PHASE.closed;
  el.className = p.cls;
  el.textContent = `客户端：${clientData.busy ? clientData.busy + "…" : p.text}`;
}

function hubStepHtml(idx, title, stateCls, stateText, body, actions) {
  return `<div class="hub-step ${stateCls}">
    <div class="st-title">${idx}. ${title}<span class="st-state">${stateText}</span></div>
    <div class="st-body">${body}</div>
    <div class="st-actions">${actions}</div>
  </div>`;
}

function renderHub(container) {
  if (!container || !clientData) return;
  const d = clientData;
  const busy = d.busy ? `<div class="hub-msg" style="margin-top:6px;"><span style="color:#2f6fbd">「${d.busy}」执行中…</span></div>` : '<div class="hub-msg" style="margin-top:6px;"></div>';

  // 步骤1：行情客户端（启动 + 行情登录）
  let s1;
  if (d.phase === "closed") {
    s1 = hubStepHtml(1, "启动客户端（行情登录）", "", "未启动",
      "启动东方财富终端并等待行情界面就绪（自动完成行情登录，无需密码）。",
      `<button class="btn-sm" onclick="clientAction('启动客户端','/api/client/launch')">启动客户端</button>`);
  } else if (d.phase === "booting") {
    s1 = hubStepHtml(1, "启动客户端（行情登录）", "active", "启动中…",
      "客户端正在启动（闪屏阶段），行情登录由客户端自动完成，请稍候。", "");
  } else {
    s1 = hubStepHtml(1, "启动客户端（行情登录）", "done", "✓ 行情就绪",
      "行情主界面运行中，下单与数据同步可使用。",
      `<button class="btn-sm" onclick="clientAction('重启客户端','/api/client/launch')">重启</button>`);
  }

  // 步骤2：交易登录（第二次登录：资金账号+交易密码）
  let s2;
  const autoOn = d.auto_login_enabled;
  if (d.phase === "trade" || d.phase === "trade_ready") {
    s2 = hubStepHtml(2, "登录交易（资金账号+交易密码）", "done", "✓ 已登录",
      "交易面板已登录：下单、持仓同步均可使用。", "");
  } else if (d.phase === "verify") {
    s2 = hubStepHtml(2, "登录交易（资金账号+交易密码）", "warn", "⚠ 需人工验证",
      "客户端出现验证窗口（验证码/短信/证书确认），系统已停止自动操作，请在客户端完成验证后点「刷新状态」。",
      `<button class="btn-sm" onclick="pollClientStatus(true)">刷新状态</button>`);
  } else if (d.phase === "quote_ready" || d.phase === "trade_login") {
    const canAuto = autoOn;
    s2 = hubStepHtml(2, "登录交易（资金账号+交易密码）", "active",
      d.phase === "trade_login" ? "登录框已弹出" : "未登录",
      d.phase === "quote_ready"
        ? "按 F12 呼出交易登录界面。" + (canAuto ? "已允许自动登录，可直接一键登录。" : "未开启自动登录：点「打开交易界面」后在客户端手动输入密码，或到「持仓同步」页开启自动登录。")
        : "交易登录框已弹出：" + (canAuto ? "可一键自动登录。" : "请在客户端输入资金账号与交易密码（自动登录未开启）。"),
      [d.phase === "quote_ready" ? `<button class="btn-sm" onclick="clientAction('打开交易界面','/api/client/open-trade')">打开交易界面 (F12)</button>` : "",
       canAuto ? `<button class="btn-sm" onclick="clientAction('自动登录交易','/api/client/login-trade')">自动登录交易</button>` : "",
       `<button class="btn-sm" onclick="pollClientStatus(true)">刷新状态</button>`].join(""));
  } else {  // closed/booting
    s2 = hubStepHtml(2, "登录交易（资金账号+交易密码）", "",
      "待上一步完成", "先完成客户端启动与行情登录。", "");
  }

  // 提示框行
  let pop = "";
  if (d.notice_popups > 0) {
    pop = `<div class="st-body" style="color:#b9770e;margin-top:4px;">⚠ 检测到 ${d.notice_popups} 个客户端提示框（${(d.popup_titles || []).join("、")}），可能拦截操作。</div>`;
    pop += `<button class="btn-sm" onclick="clientAction('关闭提示框','/api/client/dismiss-popups')">尝试关闭 (ESC)</button>`;
  }

  container.innerHTML = `
    <div style="font-size:14px;font-weight:600;color:#34495e;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
      <span>东方财富客户端 · 登录引导</span>
      <span class="hint">行情登录自动完成；交易登录受「允许自动登录」开关控制（持仓同步页设置）</span>
    </div>
    <div class="hub-steps">${s1}${s2}</div>${pop}${busy}`;
}

function renderHubs() {
  renderClientBadge();
  renderHub(C$("#clientHubTrade"));
  renderHub(C$("#clientHubEm"));
}

/* ---------- 轮询 ---------- */
let _clientSeq = 0;
async function pollClientStatus(force) {
  const seq = ++_clientSeq;
  try {
    const d = await cFetch("/api/client/status");
    if (seq !== _clientSeq) return;
    clientData = d;
    renderHubs();
  } catch (e) { /* 轮询失败静默 */ }
}

C$("#clientBadge").addEventListener("click", () => {
  document.querySelector('nav button[data-view="trade"]').click();
});

/* 每 15 秒轮询（两个页面共用）；页面加载即拉一次 */
setInterval(pollClientStatus, 15000);
pollClientStatus();

/* ---------- 客户端快捷指令 / 键盘精灵 ---------- */
async function clientHotkey(keys) {
  const el = C$("#hotkeyMsg");
  try {
    const d = await cFetch("/api/client/hotkey", { keys });
    if (el) el.innerHTML = `<span style="color:#1e8449">${d.msg}</span>`;
  } catch (e) {
    if (el) el.innerHTML = `<span style="color:#c0392b">${e.message}</span>`;
  }
}

async function openInClient(code) {
  try {
    const d = await cFetch("/api/client/open-stock", { code });
    if (d.ok) tradeMsgSafe(`已在客户端打开 ${code}`);
  } catch (e) {
    tradeMsgSafe(e.message, false);
  }
}
function tradeMsgSafe(text, ok) {
  const el = C$("#hotkeyMsg");
  if (el) el.innerHTML = `<span style="color:${ok === false ? "#c0392b" : "#1e8449"}">${text}</span>`;
}

document.querySelectorAll("[data-hk]").forEach((btn) => {
  btn.addEventListener("click", () => clientHotkey(btn.dataset.hk));
});
