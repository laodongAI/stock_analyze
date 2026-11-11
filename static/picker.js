/* 可转债可视化选择器：搜索下拉 + 键盘导航。
   单选模式：点选回填代码并回显名称/现价（防下错单）；
   多选模式：点选累积为 chips 标签，可删除，供组合回测。 */
const Picker = (() => {
  const $ = (s) => document.querySelector(s);
  let pool = [];           // 无关键字时的基础列表（按成交额排序，缓存复用）
  let poolTime = 0;

  const cls = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
  const fmtPct = (v) => v == null ? "-" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%";

  const qCache = new Map();   // 关键字 -> {t, list}，5秒内重复搜索不再请求

  async function search(q) {
    const now = Date.now();
    if (q) {
      const hit = qCache.get(q);
      if (hit && now - hit.t < 5000) return hit.list;
      const r = await fetch("/api/bonds?q=" + encodeURIComponent(q));
      const list = await r.json();
      qCache.set(q, { t: now, list });
      if (qCache.size > 50) qCache.clear();
      return list;
    }
    if (!pool.length || now - poolTime > 60000) {
      const r = await fetch("/api/bonds");
      pool = await r.json();
      poolTime = now;
    }
    return pool;
  }

  function itemHtml(b, i, active, picked) {
    const px = b.price != null ? b.price.toFixed(3) : "-";
    const prem = b.premium != null ? ` <span class="hint">溢${b.premium.toFixed(0)}%</span>` : "";
    return `<div class="bp-item${active ? " active" : ""}${picked ? " picked" : ""}" data-i="${i}">
      <span class="bp-name"><b>${b.name}</b><span class="hint"> ${b.code}</span></span>
      <span>${px} <span class="${cls(b.chg_pct)}">${fmtPct(b.chg_pct)}</span>${prem}</span></div>`;
  }

  function debounce(fn, ms) {
    let t;
    return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  }

  function attach(inputId, opts = {}) {
    const { multi = false, chipsId = null, infoId = null,
            placeholder = "输入代码 / 名称搜索，↑↓选择，回车确认" } = opts;
    const input = document.getElementById(inputId);
    if (!input) return null;
    input.placeholder = placeholder;
    input.autocomplete = "off";
    const wrap = input.closest(".bp-picker") || input.parentElement;
    let drop = wrap.querySelector(".bp-dropdown");
    if (!drop) { drop = document.createElement("div"); drop.className = "bp-dropdown"; wrap.appendChild(drop); }
    const chipsEl = chipsId ? document.getElementById(chipsId) : null;
    const infoEl = infoId ? document.getElementById(infoId) : null;

    let items = [], activeIdx = -1, selected = [];   // multi: [{code,name,price,chg_pct}]

    function isOpen() { return drop.classList.contains("open"); }
    function close() { drop.classList.remove("open"); activeIdx = -1; }
    function open() { drop.classList.add("open"); }

    function renderInfo() {
      if (!infoEl) return;
      if (multi) {
        infoEl.innerHTML = selected.length
          ? `已选 <b>${selected.length}</b> 只：${selected.map((s) => s.name).join("、")}` : "";
        return;
      }
      const b = selected[0];
      infoEl.innerHTML = b ? `<b>${b.name}</b> ${b.code} · 现价 ${b.price != null ? b.price.toFixed(3) : "-"} <span class="${cls(b.chg_pct)}">${fmtPct(b.chg_pct)}</span>` : "";
    }

    function renderChips() {
      if (!chipsEl) return;
      chipsEl.innerHTML = selected.map((b, i) =>
        `<span class="bp-chip" title="点击移除">${b.name} ${b.code}<span class="x" data-i="${i}">×</span></span>`).join("");
      renderInfo();
    }

    async function refresh() {
      const q = input.value.trim();
      open();
      drop.innerHTML = '<div class="bp-empty">搜索中…</div>';   // 立即反馈，避免首次等待时空白
      let list;
      try { list = await search(q); } catch (e) {
        drop.innerHTML = '<div class="bp-empty">加载失败，请重试</div>';
        return;
      }
      if (input.value.trim() !== q) return;   // 输入已变化：丢弃过期结果
      items = list.slice(0, 60);
      activeIdx = Math.min(activeIdx, items.length - 1);
      const codes = new Set(selected.map((s) => s.code));
      drop.innerHTML = items.length
        ? items.map((b, i) => itemHtml(b, i, i === activeIdx, multi && codes.has(b.code))).join("")
        : '<div class="bp-empty">无匹配转债</div>';
    }

    function pick(b) {
      if (multi) {
        if (!selected.some((s) => s.code === b.code)) selected.push(b);
        input.value = "";
        renderChips();
        refresh();   // 清空关键字后重新展示基础列表，便于连续添加
      } else {
        selected = [b];
        input.value = b.code;
        renderInfo();
        close();
      }
      if (opts.onPick) opts.onPick(multi ? [...selected] : b);
    }

    function highlight(idx) {   // 键盘移动高亮只改样式，不重新搜索
      activeIdx = idx;
      [...drop.querySelectorAll(".bp-item")].forEach((el, i) => el.classList.toggle("active", i === activeIdx));
    }

    input.addEventListener("focus", refresh);
    input.addEventListener("input", debounce(refresh, 180));
    input.addEventListener("keydown", (e) => {
      if (!isOpen() || !items.length) {
        if (e.key === "ArrowDown") refresh();
        return;
      }
      if (e.key === "ArrowDown") { e.preventDefault(); highlight((activeIdx + 1) % items.length); }
      else if (e.key === "ArrowUp") { e.preventDefault(); highlight((activeIdx - 1 + items.length) % items.length); }
      else if (e.key === "Enter") { e.preventDefault(); pick(items[activeIdx >= 0 ? activeIdx : 0]); }
      else if (e.key === "Escape") { close(); }
    });
    drop.addEventListener("mousedown", (e) => {
      const it = e.target.closest(".bp-item");
      if (it) { e.preventDefault(); pick(items[Number(it.dataset.i)]); }
    });
    if (chipsEl) {
      chipsEl.addEventListener("click", (e) => {
        const x = e.target.closest(".x");
        if (x) { selected.splice(Number(x.dataset.i), 1); renderChips(); }
      });
    }
    document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) close(); });

    search("").catch(() => {});   // 后台预热基础列表：首次打开下拉即有数据（后端TTL过期时会重新抓全市场，较慢）

    return {
      getCodes: () => selected.map((s) => s.code),
      getCount: () => selected.length,
      getValue: () => input.value.trim(),
      setItems: (list) => { selected = [...list]; renderChips(); },
      addItems: (list) => {
        const codes = new Set(selected.map((s) => s.code));
        selected.push(...list.filter((b) => !codes.has(b.code)));
        renderChips();
      },
      clear: () => { selected = []; input.value = ""; renderChips(); renderInfo(); },
    };
  }

  return { attach };
})();
