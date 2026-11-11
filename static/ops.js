/* 系统运维 tab：服务状态监控、启动/停止/重启、日志与预警历史查看 */
(function () {
  "use strict";

  // 简写：按 id 取元素
  const $ = (id) => document.getElementById(id);
  // 自动刷新定时器句柄
  let autoTimer = null;
  // 最近一次运维总览数据，避免重复请求
  let lastOverview = null;

  /** HTML 转义：所有来自后端/日志的文本都要转义后再拼接 */
  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  /** 把秒数格式化为「1天2小时3分」 */
  function fmtUptime(sec) {
    const s = Number(sec);
    if (!isFinite(s) || s <= 0) return "—";
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d) return d + "天" + h + "小时";
    if (h) return h + "小时" + m + "分";
    return m + "分" + Math.floor(s % 60) + "秒";
  }

  /** 统一请求：非 2xx 或 {error} 时抛错 */
  async function api(url, opts) {
    const resp = await fetch(url, opts);
    let data = null;
    try { data = await resp.json(); } catch (e) { data = {}; }
    if (!resp.ok || data.error) throw new Error(data.error || ("HTTP " + resp.status));
    return data;
  }

  /** 发送 POST（启停操作） */
  const apiPost = (url) => api(url, { method: "POST" });

  /** 渲染服务状态表格 */
  function renderServices(services) {
    const rows = services.map((s) => {
      const on = s.running;
      // 端口在监听但协议无响应（僵死进程）单独标注，避免误显示为“运行中”
      const bad = s.running && s.responsive === false;
      const state = bad
        ? '<span class="svc-state na">无响应</span>'
        : (on ? '<span class="svc-state on">运行中</span>' : '<span class="svc-state off">已停止</span>');
      const d = s.detail || {};
      // 状态明细按服务类型展示不同字段
      const info = [];
      if (d.version) info.push("版本 " + esc(d.version));
      if (d.memory_mb) info.push("内存 " + esc(d.memory_mb) + " MB");
      if (d.used_memory_human) info.push("缓存 " + esc(d.used_memory_human));
      if (d.connected_clients != null) info.push("连接 " + esc(d.connected_clients));
      if (d.connections_current != null) info.push("连接 " + esc(d.connections_current));
      if (d.uptime_seconds) info.push("运行 " + esc(fmtUptime(d.uptime_seconds)));
      if (d.size_mb != null) info.push("主库 " + esc(d.size_mb) + " MB / WAL " + esc(d.wal_mb) + " MB");
      if (d.pid) info.push("PID " + esc(d.pid));
      // 操作按钮：SQLite 不允许启停，按钮直接禁用
      const canStart = s.startable && !on;
      const canStop = s.stoppable && on;
      const btns = s.name === "sqlite"
        ? '<span class="hint">无进程可控制</span>'
        : `<button class="btn-sm" data-act="start" data-name="${esc(s.name)}" ${canStart ? "" : "disabled"}>启动</button>
           <button class="btn-sm" data-act="restart" data-name="${esc(s.name)}" ${on ? "" : "disabled"}>重启</button>
           <button class="btn-sm" data-act="stop" data-name="${esc(s.name)}" ${canStop ? "" : "disabled"}>停止</button>`;
      return `<tr>
        <td><b>${esc(s.label)}</b><div class="hint">${esc(s.exe || s.port || "")}</div></td>
        <td>${state}${!s.exe_exists && s.name !== "sqlite" ? '<div class="hint" style="color:#c0392b">未找到程序</div>' : ""}</td>
        <td>${s.port || "—"}</td>
        <td>${info.length ? info.join("<br>") : "—"}</td>
        <td><div class="ops-cell">${btns}</div></td>
      </tr>`;
    }).join("");
    $("opsServices").innerHTML = `<table><thead><tr>
      <th>服务</th><th>状态</th><th>端口</th><th>指标</th><th>操作</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
  }

  /** 渲染缓存层与归档库摘要卡片 */
  function renderLayers(overview) {
    const c = overview.cache || {};
    const m = overview.docstore || {};
    const a = overview.autostart || { services: {} };
    const as = a.services || {};
    const sqlite = (overview.app && overview.app.sqlite) || {};
    const cols = m.collections || {};
    // 自动拉起状态文案：手动停止 > 重试倒计时 > 上次结果
    const autoText = (name) => {
      const st = as[name] || {};
      if (st.disabled) return "已手动停止，自动拉起暂停";
      if (st.retry_in > 0) return `失败 ${st.fails} 次，${st.retry_in}s 后重试`;
      if (st.last_msg) return esc(st.last_msg);
      return "正常";
    };
    $("opsLayers").innerHTML = `
      <div class="card"><div class="label">缓存后端</div>
        <div class="value" style="font-size:16px">${esc(c.backend || "—")}</div>
        <div class="sub">${c.available ? "Redis 已连接" : "降级为进程内缓存"}</div></div>
      <div class="card"><div class="label">Redis 内存 / 键数</div>
        <div class="value" style="font-size:16px">${esc(c.used_memory_human || "—")}</div>
        <div class="sub">键 ${esc(c.keys == null ? "—" : c.keys)} · 客户端 ${esc(c.connected_clients == null ? "—" : c.connected_clients)}</div></div>
      <div class="card"><div class="label">MongoDB 归档</div>
        <div class="value" style="font-size:16px">${m.available ? "已连接" : "未连接"}</div>
        <div class="sub">预警 ${esc(cols.alerts || 0)} · 快照 ${esc(cols.scan_snapshots || 0)} · 审计 ${esc(cols.audit_logs || 0)}</div></div>
      <div class="card"><div class="label">SQLite 主库</div>
        <div class="value" style="font-size:16px">${esc(sqlite.size_mb || 0)} MB</div>
        <div class="sub">WAL ${esc(sqlite.wal_mb || 0)} MB · 行情主存储</div></div>
      <div class="card"><div class="label">自动拉起</div>
        <div class="value" style="font-size:16px">${a.enabled ? "已开启" : "已关闭"}</div>
        <div class="sub">巡检 ${esc(a.interval_sec || "—")}s · ${a.supervisor_running ? "线程运行中" : "线程未运行"}</div>
        <div class="sub">Redis：${autoText("redis")}</div>
        <div class="sub">MongoDB：${autoText("mongodb")}</div></div>`;
  }

  /** 拉取总览与状态 */
  async function loadStatus() {
    try {
      lastOverview = await api("/api/ops/overview");
      renderServices(lastOverview.services || []);
      renderLayers(lastOverview);
      $("opsUpdated").textContent = "更新时间：" + (lastOverview.server_time || "—");
    } catch (e) {
      $("opsServices").innerHTML = `<div class="empty">读取状态失败：${esc(e.message)}</div>`;
    }
  }

  /** 执行启动/停止/重启，操作前二次确认 */
  async function doServiceAction(name, act) {
    const label = { redis: "Redis", mongodb: "MongoDB" }[name] || name;
    const title = { start: "启动", stop: "停止", restart: "重启" }[act] || act;
    if (!confirm(`确认${title} ${label} 服务？\n\n这是本机真实进程操作，行情功能不受影响，缓存/归档会短暂中断。`)) return;
    const buttons = document.querySelectorAll(`#opsServices button[data-name="${name}"]`);
    buttons.forEach((b) => (b.disabled = true));
    try {
      const d = await apiPost(`/api/ops/service/${name}/${act}`);
      // 审计 C15：后端成功详情字段已统一为 msg（历史上有 message/msg 两种）
      alert(d.msg || (d.ok ? "操作成功" : "操作失败"));
    } catch (e) {
      alert("操作失败：" + e.message);
    }
    // 服务启停后给端口/进程一点时间稳定，再刷新状态
    setTimeout(loadStatus, 800);
  }

  /** 读取预警归档历史 */
  async function loadAlerts() {
    const code = $("opsAlertCode").value.trim();
    const url = "/api/ops/alerts?limit=100" + (code ? "&code=" + encodeURIComponent(code) : "");
    try {
      const d = await api(url);
      if (!d.available) {
        $("opsAlertHint").textContent = "MongoDB 未运行，暂无归档可读";
        $("opsAlertWrap").innerHTML = '<div class="empty">启动 MongoDB 后，新产生的预警会自动归档到此处。</div>';
        return;
      }
      const items = d.items || [];
      $("opsAlertHint").textContent = `共 ${items.length} 条`;
      if (!items.length) {
        $("opsAlertWrap").innerHTML = '<div class="empty">暂无归档记录（需先触发预警）。</div>';
        return;
      }
      const rows = items.map((a) => `<tr>
        <td>${esc(a.created_at || a.ts || "")}</td>
        <td>${esc(a.code)}</td>
        <td>${esc(a.name)}</td>
        <td><span class="kind ${esc(a.kind)}">${esc(a.kind)}</span></td>
        <td style="white-space:normal">${esc(a.detail)}</td>
      </tr>`).join("");
      $("opsAlertWrap").innerHTML = `<table><thead><tr>
        <th>时间</th><th>代码</th><th>名称</th><th>类型</th><th>说明</th>
      </tr></thead><tbody>${rows}</tbody></table>`;
    } catch (e) {
      $("opsAlertHint").textContent = "读取失败：" + e.message;
    }
  }

  /** 读取指定日志尾部 */
  async function loadLog(name) {
    try {
      const d = await api("/api/ops/logs/" + name + "?lines=100");
      $("opsLogPath").textContent = d.path || (d.msg || "");
      $("opsLogs").textContent = (d.lines && d.lines.length)
        ? d.lines.join("\n")
        : (d.msg || "暂无日志内容");
    } catch (e) {
      $("opsLogs").textContent = "读取日志失败：" + e.message;
    }
  }

  /* ---------- 事件绑定 ---------- */

  $("opsRefresh").addEventListener("click", loadStatus);

  // 服务操作按钮采用事件委托，表格重绘后依然有效
  $("opsServices").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn || btn.disabled) return;
    doServiceAction(btn.dataset.name, btn.dataset.act);
  });

  $("opsAlertQuery").addEventListener("click", loadAlerts);
  $("opsAlertCode").addEventListener("keydown", (e) => { if (e.key === "Enter") loadAlerts(); });

  document.querySelectorAll("button[data-log]").forEach((b) => {
    b.addEventListener("click", () => loadLog(b.dataset.log));
  });

  // 导航切入运维页时立即刷新一次
  document.querySelectorAll("nav button").forEach((b) => {
    if (b.dataset.view === "ops") {
      b.addEventListener("click", () => { loadStatus(); loadAlerts(); });
    }
  });

  // 自动刷新：仅当运维页处于显示状态且勾选了自动刷新
  autoTimer = setInterval(() => {
    const view = $("view-ops");
    if (view && view.classList.contains("active") && $("opsAuto").checked) loadStatus();
  }, 10000);
})();
