/* 《籌碼大股東》iPhone PWA 行動版核心應用 */
(() => {
  const API = "/api/v1";

  const DEFAULT_GROUPS = [
    { id: "g1", name: "核心半導體", category: "產業", stockIds: ["2330", "2454", "3661", "3529", "5274"] },
    { id: "g2", name: "AI 波段觀察", category: "波段策略", stockIds: ["2317", "2382", "3017", "6669", "2345"] }
  ];

  const loadJSON = (k, fallback) => {
    try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
  };
  const saveJSON = (k, v) => {
    try { localStorage.setItem(k, JSON.stringify(v)); } catch {}
  };

  const state = {
    tab: "ranking",
    activeStockId: "2330",
    detailSection: "chips",
    isVIP: loadJSON("chip_vip", false),
    theme: loadJSON("chip_theme", "dark"),
    groups: loadJSON("chip_groups_v1", DEFAULT_GROUPS),
    selectedGroupIdx: 0,
    showFundamentals: false,
    thresholds: loadJSON("chip_thresholds_v1", { "2330": 1000, "3017": 400, "5274": 400 }),
    ranking: {
      market: "ALL",
      dimension: "tdcc_major",
      periodDays: 5,
      sortOrder: "desc",
      excludeLowVolume: true,
      overview: null,
      data: null
    },
    strategy: {
      presets: [],
      selectedPresetId: "thousand_lot_core",
      customMode: false,
      custom: {
        major_threshold_lots: 1000,
        min_major_wow_pct: 0.1,
        min_major_up_weeks: 2,
        require_minor_down: true,
        require_insider_stable: true,
        min_inst_5d_net: 300,
        min_foreign_trust_buy_days: 1,
        exclude_low_volume: true
      },
      result: null
    },
    detail: { info: null, aligned: null, chips: null },
    settings: { alerts: [], brokers: [], health: null }
  };

  // 工具函式
  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const colorCls = (v) => (v > 0.0001 ? "up" : v < -0.0001 ? "down" : "flat");
  const fmtSigned = (v, d = 2, suffix = "") => `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}${suffix}`;
  const marketBadge = (m) => {
    if (m === "TWSE") return '<span class="badge badge-twse">市</span>';
    if (m === "TPEx") return '<span class="badge badge-tpex">櫃</span>';
    return '<span class="badge badge-emg">興</span>';
  };
  const isWatched = (sid) => state.groups.some((g) => g.stockIds.includes(sid));
  const getThreshold = (sid) => state.thresholds[sid] || 1000;

  let toastTimer = null;
  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2200);
  }

  async function apiFetch(path, options = {}) {
    const res = await fetch(`${API}${path}`, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  function applyThemeAndVIP() {
    document.body.classList.toggle("light-theme", state.theme === "light");
    const banner = $("#freemium-banner");
    banner.classList.toggle("hidden", state.isVIP);
  }

  function toggleWatch(sid, name = "") {
    if (!state.groups.length) return;
    if (isWatched(sid)) {
      state.groups.forEach((g) => { g.stockIds = g.stockIds.filter((id) => id !== sid); });
      showToast(`已移出自選：${name || sid}`);
    } else {
      const idx = Math.min(state.selectedGroupIdx, state.groups.length - 1);
      state.groups[idx].stockIds.push(sid);
      showToast(`已加入「${state.groups[idx].name}」：${name || sid}`);
    }
    saveJSON("chip_groups_v1", state.groups);
  }

  function openStock(sid, section = "chips") {
    state.activeStockId = sid;
    state.detailSection = section;
    switchTab("detail");
  }

  // Modal Bottom Sheet
  function openModal(title, html) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    $("#modal-backdrop").classList.remove("hidden");
  }
  function closeModal() {
    $("#modal-backdrop").classList.add("hidden");
  }

  // ======================== SVG 圖表繪製引擎 ========================

  function renderSparklineSVG(values, isUp) {
    if (!values || values.length < 2) return "";
    const w = 66, h = 28;
    const min = Math.min(...values), max = Math.max(...values);
    const span = Math.max(0.01, max - min);
    const pts = values.map((v, i) => {
      const x = (i / (values.length - 1)) * w;
      const y = h - 3 - ((v - min) / span) * (h - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const stroke = isUp ? "var(--up)" : "var(--down)";
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
      <polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${pts.join(" ")}" />
    </svg>`;
  }

  function renderDualAxisSVG(points, majorLots) {
    if (!points || points.length < 2) {
      return '<div class="loading-box">暫無時間軸對齊資料</div>';
    }
    const W = 340, H = 205, padL = 38, padR = 40, padT = 12, padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const prices = points.map((p) => p.close);
    const pMin = Math.min(...prices) * 0.985;
    const pMax = Math.max(...prices) * 1.015;
    const pSpan = Math.max(0.1, pMax - pMin);

    const majors = points.map((p) => p.major_ratio_pct ?? 50);
    const rMin = Math.max(0, Math.min(...majors) - 1.2);
    const rMax = Math.min(100, Math.max(...majors) + 1.2);
    const rSpan = Math.max(0.5, rMax - rMin);

    const xOf = (i) => padL + (i / (points.length - 1)) * plotW;
    const yPrice = (v) => padT + (1 - (v - pMin) / pSpan) * plotH;
    const yRatio = (v) => padT + (1 - (v - rMin) / rSpan) * plotH;

    const pricePath = points.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yPrice(p.close).toFixed(1)}`).join(" ");
    const ratioLine = points.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yRatio(p.major_ratio_pct ?? rMin).toFixed(1)}`).join(" ");
    const ratioArea = `${ratioLine} L${xOf(points.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} L${padL},${(padT + plotH).toFixed(1)} Z`;

    const gridYs = [0, 0.5, 1];
    const gridHtml = gridYs.map((t) => {
      const y = padT + t * plotH;
      const pVal = (pMax - t * pSpan).toFixed(0);
      const rVal = (rMax - t * rSpan).toFixed(1) + "%";
      return `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="rgba(148,163,184,0.18)" stroke-dasharray="3 3" />
        <text x="${padL - 4}" y="${y + 3}" text-anchor="end" fill="var(--up)" font-size="9">${pVal}</text>
        <text x="${W - padR + 4}" y="${y + 3}" text-anchor="start" fill="var(--gold)" font-size="9">${rVal}</text>
      `;
    }).join("");

    const xTicks = [0, Math.floor(points.length / 2), points.length - 1].map((idx) => {
      const lbl = points[idx].trade_date.slice(5);
      return `<text x="${xOf(idx)}" y="${H - 6}" text-anchor="middle" fill="var(--text-sub)" font-size="9">${lbl}</text>`;
    }).join("");

    return `
      <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:6px">
        <span class="up">● 收盤價（左軸）</span>
        <span class="gold">■ ${majorLots}張大戶%（右軸）</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
        ${gridHtml}
        <path d="${ratioArea}" fill="rgba(245,181,46,0.16)" />
        <path d="${ratioLine}" fill="none" stroke="var(--gold)" stroke-width="1.8" stroke-dasharray="4 2" />
        <path d="${pricePath}" fill="none" stroke="var(--up)" stroke-width="2.2" />
        ${xTicks}
      </svg>
    `;
  }

  function renderCandlestickSVG(points) {
    if (!points || points.length < 2) {
      return '<div class="loading-box">暫無 K 線資料</div>';
    }
    const W = 340, H = 235, padL = 6, padR = 38, padT = 10, kH = 148, vTop = 172, vH = 44;
    const plotW = W - padL - padR;

    const lows = points.map((p) => p.low), highs = points.map((p) => p.high);
    const lo = Math.min(...lows) * 0.988, hi = Math.max(...highs) * 1.012;
    const span = Math.max(0.1, hi - lo);
    const maxVol = Math.max(1, ...points.map((p) => p.volume));

    const step = plotW / points.length;
    const candleW = Math.max(2.5, Math.min(7, step * 0.62));
    const xOf = (i) => padL + i * step + step / 2;
    const yOf = (v) => padT + (1 - (v - lo) / span) * kH;

    const candles = points.map((p, i) => {
      const cx = xOf(i);
      const isUp = p.close >= p.open;
      const col = isUp ? "var(--up)" : "var(--down)";
      const top = yOf(Math.max(p.open, p.close));
      const bot = yOf(Math.min(p.open, p.close));
      const bodyH = Math.max(1.5, bot - top);
      const vh = (p.volume / maxVol) * vH;
      return `
        <line x1="${cx.toFixed(1)}" y1="${yOf(p.high).toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yOf(p.low).toFixed(1)}" stroke="${col}" stroke-width="1.2" />
        <rect x="${(cx - candleW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${candleW.toFixed(1)}" height="${bodyH.toFixed(1)}" fill="${col}" />
        <rect x="${(cx - candleW / 2).toFixed(1)}" y="${(vTop + vH - vh).toFixed(1)}" width="${candleW.toFixed(1)}" height="${vh.toFixed(1)}" fill="${col}" opacity="0.65" />
      `;
    }).join("");

    const maPath = (key, color) => {
      let d = "";
      points.forEach((p, i) => {
        if (p[key] != null) {
          d += `${d ? "L" : "M"}${xOf(i).toFixed(1)},${yOf(p[key]).toFixed(1)} `;
        }
      });
      return d ? `<path d="${d}" fill="none" stroke="${color}" stroke-width="1.3" />` : "";
    };

    const yAxis = [0, 0.5, 1].map((t) => {
      const y = padT + t * kH;
      const val = (hi - t * span).toFixed(0);
      return `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="rgba(148,163,184,0.15)" />
        <text x="${W - padR + 4}" y="${y + 3}" fill="var(--text-sub)" font-size="9">${val}</text>
      `;
    }).join("");

    const xTicks = [0, Math.floor(points.length / 2), points.length - 1].map((idx) =>
      `<text x="${xOf(idx)}" y="${H - 4}" text-anchor="middle" fill="var(--text-sub)" font-size="9">${points[idx].trade_date.slice(5)}</text>`
    ).join("");

    return `
      <div style="display:flex;gap:12px;font-size:11px;margin-bottom:6px">
        <span style="color:var(--orange)">― MA5</span>
        <span style="color:var(--blue)">― MA20</span>
        <span class="sub" style="margin-left:auto">下方柱狀：成交量(張)</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
        ${yAxis}
        ${candles}
        ${maPath("ma5", "var(--orange)")}
        ${maPath("ma20", "var(--blue)")}
        ${xTicks}
      </svg>
    `;
  }

  // ======================== 1. 自選股（Watchlist） ========================

  async function renderWatchlist() {
    $("#nav-title").textContent = "自選股";
    const main = $("#main-content");
    const grp = state.groups[Math.min(state.selectedGroupIdx, state.groups.length - 1)];

    main.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入自選股籌碼資料中...</div>`;

    let stocksMap = {};
    if (grp && grp.stockIds.length) {
      try {
        const list = await apiFetch(`/stocks?ids=${encodeURIComponent(grp.stockIds.join(","))}&major_threshold_lots=1000`);
        list.forEach((s) => { stocksMap[s.stock_id] = s; });
        // 針對有自訂門檻（非 1000 張）的個股並行抓取重算結果
        const customIds = grp.stockIds.filter((sid) => getThreshold(sid) !== 1000);
        await Promise.all(customIds.map(async (sid) => {
          try {
            const det = await apiFetch(`/stocks/${sid}?major_threshold_lots=${getThreshold(sid)}`);
            stocksMap[sid] = det.stock;
          } catch {}
        }));
      } catch (e) {
        main.innerHTML = `<div class="loading-box">連線伺服器中（Render 免費方案冷啟動約需 25 秒），請稍候點右上角重整。<br/><small>${esc(e.message)}</small></div>`;
        return;
      }
    }

    const groupPills = state.groups.map((g, idx) => `
      <button class="pill ${idx === state.selectedGroupIdx ? "active" : ""}" data-group-idx="${idx}">
        ${esc(g.name)} (${g.stockIds.length})
      </button>
    `).join("");

    const rowsHtml = (grp && grp.stockIds.length) ? grp.stockIds.map((sid) => {
      const s = stocksMap[sid];
      if (!s) return "";
      const cCls = colorCls(s.change);
      const thr = getThreshold(sid);
      const chip = s.chip_summary;
      const fund = s.fundamental;

      const bottomBlock = !state.showFundamentals
        ? (chip ? `
          <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
            <div class="pill" style="padding:4px 9px;font-size:11px;pointer-events:none">
              <span class="sub">大戶(${chip.major_threshold_lots}張)</span>
              <strong class="mono"> ${chip.major_ratio_pct.toFixed(1)}%</strong>
              <strong class="mono ${colorCls(chip.major_ratio_wow)}"> ${fmtSigned(chip.major_ratio_wow, 2, "%")}</strong>
            </div>
            <div class="pill" style="padding:4px 9px;font-size:11px;pointer-events:none">
              <span class="sub">散戶(&lt;${chip.minor_threshold_lots}張)</span>
              <strong class="mono"> ${chip.minor_ratio_pct.toFixed(1)}%</strong>
              <strong class="mono ${colorCls(chip.minor_ratio_wow)}"> ${fmtSigned(chip.minor_ratio_wow, 2, "%")}</strong>
            </div>
          </div>` : "")
        : (fund ? `
          <div class="grid-3" style="margin-top:8px">
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">單月營收</div><div class="mono" style="font-size:12px;font-weight:700">${fund.monthly_revenue_million.toFixed(0)}M</div></div>
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">毛利率</div><div class="mono" style="font-size:12px;font-weight:700">${fund.gross_margin_pct.toFixed(1)}%</div></div>
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">營益率</div><div class="mono" style="font-size:12px;font-weight:700">${fund.operating_margin_pct.toFixed(1)}%</div></div>
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">淨利率</div><div class="mono" style="font-size:12px;font-weight:700">${fund.net_margin_pct.toFixed(1)}%</div></div>
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">ROE</div><div class="mono" style="font-size:12px;font-weight:700">${fund.roe_pct.toFixed(1)}%</div></div>
            <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:10px">ROA</div><div class="mono" style="font-size:12px;font-weight:700">${fund.roa_pct.toFixed(1)}%</div></div>
          </div>` : "");

      return `
        <div class="card" style="margin-bottom:10px" data-open-stock="${s.stock_id}">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
            <div>
              <div style="display:flex;align-items:center;gap:5px">
                <strong style="font-size:15px">${esc(s.name)}</strong>
                ${marketBadge(s.market)}
              </div>
              <div style="display:flex;align-items:center;gap:6px;margin-top:3px">
                <span class="sub mono" style="font-size:12px">${s.stock_id}</span>
                <button class="btn-ghost" style="padding:2px 6px;font-size:10px;color:var(--gold)" data-edit-thr="${s.stock_id}" data-stock-name="${esc(s.name)}" data-capital="${s.capital_billion}">&gt;${thr}張 ▾</button>
              </div>
            </div>
            ${!state.showFundamentals ? renderSparklineSVG(s.sparkline, s.change >= 0) : ""}
            <div style="text-align:right">
              <div class="mono ${cCls}" style="font-size:16px;font-weight:700">${s.price.toFixed(2)}</div>
              <div class="mono ${cCls}" style="font-size:11px">${fmtSigned(s.change)} (${fmtSigned(s.change_pct, 2, "%")})</div>
            </div>
          </div>
          ${bottomBlock}
        </div>
      `;
    }).join("") : `<div class="loading-box">此群組尚無自選股，請至「籌碼排行」點星號加入。</div>`;

    main.innerHTML = `
      <div class="section-pad">
        <div class="h-scroll" style="margin-bottom:10px">
          ${groupPills}
          <button id="btn-add-group" class="pill">+ 新增群組</button>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
          <span class="sub" style="font-size:12px">分類：${esc(grp?.category || "")}</span>
          <div class="seg-bar" style="width:190px">
            <button class="seg-btn ${!state.showFundamentals ? "active" : ""}" data-wl-mode="chips">籌碼走勢</button>
            <button class="seg-btn ${state.showFundamentals ? "active" : ""}" data-wl-mode="fund">基本面</button>
          </div>
        </div>
        ${rowsHtml}
      </div>
    `;

    main.querySelectorAll("[data-group-idx]").forEach((btn) => {
      btn.onclick = () => { state.selectedGroupIdx = Number(btn.dataset.groupIdx); renderWatchlist(); };
    });
    main.querySelectorAll("[data-wl-mode]").forEach((btn) => {
      btn.onclick = () => { state.showFundamentals = btn.dataset.wlMode === "fund"; renderWatchlist(); };
    });
    main.querySelectorAll("[data-edit-thr]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const sid = btn.dataset.editThr;
        const sname = btn.dataset.stockName;
        const cap = btn.dataset.capital;
        const cur = getThreshold(sid);
        openModal(`${sname}(${sid}) 大股東門檻`, `
          <p class="sub" style="font-size:13px;margin-top:0">依個股股本（約 ${cap} 億元）自訂大戶張數門檻，即時重算集保比例：</p>
          <div style="display:grid;gap:8px">
            ${[400, 600, 800, 1000].map((lots) => `
              <button class="btn-ghost" style="padding:12px;text-align:left;font-size:14px;display:flex;justify-content:space-between;${cur === lots ? "border-color:var(--gold);color:var(--gold);font-weight:700" : ""}" data-pick-thr="${lots}">
                <span>大於 ${lots} 張以上大戶</span><span>${cur === lots ? "✓ 目前套用" : ""}</span>
              </button>
            `).join("")}
          </div>
        `);
        $("#modal-body").querySelectorAll("[data-pick-thr]").forEach((b) => {
          b.onclick = () => {
            state.thresholds[sid] = Number(b.dataset.pickThr);
            saveJSON("chip_thresholds_v1", state.thresholds);
            closeModal();
            showToast(`已調整 ${sname} 大戶門檻為 >${b.dataset.pickThr} 張`);
            renderWatchlist();
          };
        });
      };
    });
    main.querySelectorAll("[data-open-stock]").forEach((card) => {
      card.onclick = () => openStock(card.dataset.openStock, "chips");
    });
    const addBtn = $("#btn-add-group");
    if (addBtn) {
      addBtn.onclick = () => {
        const limit = state.isVIP ? 99 : 2;
        if (state.groups.length >= limit) {
          showToast("免費版上限 2 組自選群組，可至「設定通知」開啟 VIP 體驗！");
          return;
        }
        openModal("新增自選群組", `
          <div style="display:grid;gap:10px">
            <input id="new-grp-name" class="input" placeholder="群組名稱（例：高股息存股）" />
            <select id="new-grp-cat" class="select">
              <option value="主題">主題</option>
              <option value="產業">產業</option>
              <option value="波段策略">波段策略</option>
              <option value="持股狀態">持股狀態</option>
            </select>
            <button id="confirm-add-grp" class="btn-primary">建立群組</button>
          </div>
        `);
        $("#confirm-add-grp").onclick = () => {
          const name = $("#new-grp-name").value.trim();
          if (!name) return;
          state.groups.push({ id: `g${Date.now()}`, name, category: $("#new-grp-cat").value, stockIds: [] });
          state.selectedGroupIdx = state.groups.length - 1;
          saveJSON("chip_groups_v1", state.groups);
          closeModal();
          renderWatchlist();
        };
      };
    }
  }

  // ======================== 2. 籌碼排行／大盤（三層架構） ========================

  async function renderRanking() {
    $("#nav-title").textContent = "籌碼排行／大盤";
    const main = $("#main-content");
    const r = state.ranking;

    if (!r.overview && !r.data) {
      main.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入大盤總覽與籌碼排行中...<br/><small style="opacity:.7">首次喚醒 Render 免費伺服器約需 20～30 秒</small></div>`;
    }

    try {
      const [ov, rank] = await Promise.all([
        apiFetch("/market/overview"),
        apiFetch(`/rankings?market=${r.market}&dimension=${r.dimension}&period_days=${r.periodDays}&sort_order=${r.sortOrder}&exclude_low_volume=${r.excludeLowVolume}&limit=50`)
      ]);
      r.overview = ov;
      r.data = rank;
    } catch (e) {
      main.innerHTML = `<div class="loading-box">無法取得排行資料（${esc(e.message)}），請點右上角重新整理。</div>`;
      return;
    }

    const o = r.overview;
    const totalStocks = Math.max(1, o.advancing_count + o.unchanged_count + o.declining_count);
    const upPct = (o.advancing_count / totalStocks) * 100;
    const flatPct = (o.unchanged_count / totalStocks) * 100;
    const totInst = o.foreign_net_billion + o.trust_net_billion + o.dealer_net_billion;

    const markets = [["ALL", "全部"], ["TWSE", "上市"], ["TPEx", "上櫃"], ["EMERGING", "興櫃"]];
    const dims = [
      ["tdcc_major", "集保大股東", "週更"],
      ["institutional", "法人籌碼", "日更"],
      ["momentum", "行情熱度", "日更"],
      ["alert_special", "警示特殊", "日更"]
    ];

    const listHtml = (r.data.items || []).map((item) => {
      const pCls = colorCls(item.change);
      const mCls = r.dimension === "alert_special" ? "gold" : colorCls(item.primary_value);
      const watched = isWatched(item.stock_id);
      return `
        <div class="rank-row" data-open-stock="${item.stock_id}" data-target-tab="${item.target_tab}">
          <div class="col-left">
            <span class="rank-num mono ${item.rank <= 3 ? "top3" : ""}">${item.rank}</span>
            <div style="min-width:0">
              <div style="font-size:14px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(item.name)}</div>
              <div style="display:flex;align-items:center;gap:4px;margin-top:2px">
                <span class="sub mono" style="font-size:11px">${item.stock_id}</span>
                ${marketBadge(item.market)}
                ${item.is_disposition ? '<span class="badge badge-warn">處</span>' : (item.is_attention ? '<span class="badge badge-att">注</span>' : "")}
              </div>
            </div>
          </div>
          <div class="col-mid">
            <div class="mono ${pCls}" style="font-size:14px;font-weight:700">${item.price.toFixed(2)}</div>
            <div class="mono ${pCls}" style="font-size:11px">${fmtSigned(item.change_pct, 2, "%")}</div>
          </div>
          <div class="col-right">
            <div>
              <div class="mono ${mCls}" style="font-size:13px;font-weight:700">${esc(item.primary_display)}</div>
              <div class="sub mono" style="font-size:10px">${esc(item.secondary_label)} ${esc(item.secondary_display)}</div>
            </div>
            <button class="icon-btn" style="width:28px;height:28px;border-radius:8px;font-size:13px;color:${watched ? "var(--gold)" : "var(--text-sub)"}" data-quick-star="${item.stock_id}" data-stock-name="${esc(item.name)}" title="加入自選">${watched ? "★" : "☆"}</button>
          </div>
        </div>
      `;
    }).join("");

    main.innerHTML = `
      <!-- 上層｜大盤資訊總覽 -->
      <div class="section-pad" id="market-overview-card" style="cursor:pointer">
        <div class="grid-2" style="margin-bottom:10px">
          <div class="card">
            <div style="display:flex;justify-content:space-between;font-size:11px" class="sub">
              <span>加權指數</span><span class="mono">量 ${o.taiex_volume_billion.toFixed(0)}億</span>
            </div>
            <div class="mono ${colorCls(o.taiex_change)}" style="font-size:20px;font-weight:800;margin:3px 0">${o.taiex_close.toFixed(2)}</div>
            <div class="mono ${colorCls(o.taiex_change)}" style="font-size:11px">${fmtSigned(o.taiex_change)} (${fmtSigned(o.taiex_change_pct, 2, "%")})</div>
          </div>
          <div class="card">
            <div style="display:flex;justify-content:space-between;font-size:11px" class="sub">
              <span>櫃買指數</span><span class="mono">量 ${o.tpex_volume_billion.toFixed(0)}億</span>
            </div>
            <div class="mono ${colorCls(o.tpex_change)}" style="font-size:20px;font-weight:800;margin:3px 0">${o.tpex_close.toFixed(2)}</div>
            <div class="mono ${colorCls(o.tpex_change)}" style="font-size:11px">${fmtSigned(o.tpex_change)} (${fmtSigned(o.tpex_change_pct, 2, "%")})</div>
          </div>
        </div>

        <div class="card">
          <div class="ratio-bar">
            <div class="ratio-up" style="width:${upPct.toFixed(1)}%"></div>
            <div class="ratio-flat" style="width:${flatPct.toFixed(1)}%"></div>
            <div class="ratio-down" style="flex:1"></div>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:10px" class="mono">
            <span class="up">漲 ${o.advancing_count}</span>
            <span class="sub">平 ${o.unchanged_count}</span>
            <span class="down">跌 ${o.declining_count}</span>
          </div>
          <div class="grid-3" style="border-top:1px solid var(--border);padding-top:10px">
            <div><div class="sub" style="font-size:10px">三大法人</div><div class="mono ${colorCls(totInst)}" style="font-size:12px;font-weight:700">${fmtSigned(totInst, 1, "億")}</div></div>
            <div><div class="sub" style="font-size:10px">外資買賣超</div><div class="mono ${colorCls(o.foreign_net_billion)}" style="font-size:12px;font-weight:700">${fmtSigned(o.foreign_net_billion, 1, "億")}</div></div>
            <div><div class="sub" style="font-size:10px">投信買賣超</div><div class="mono ${colorCls(o.trust_net_billion)}" style="font-size:12px;font-weight:700">${fmtSigned(o.trust_net_billion, 1, "億")}</div></div>
            <div><div class="sub" style="font-size:10px">融資增減</div><div class="mono ${colorCls(o.margin_change_billion)}" style="font-size:12px;font-weight:700">${fmtSigned(o.margin_change_billion, 1, "億")}</div></div>
            <div><div class="sub" style="font-size:10px">外資台指期</div><div class="mono ${colorCls(o.tx_foreign_oi_net)}" style="font-size:12px;font-weight:700">${o.tx_foreign_oi_net}口</div></div>
            <div><div class="sub" style="font-size:10px">小台多空比</div><div class="mono ${colorCls(o.mtx_retail_ratio_pct)}" style="font-size:12px;font-weight:700">${fmtSigned(o.mtx_retail_ratio_pct, 2, "%")}</div></div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;font-size:11px" class="sub">
            <span>點擊展開大盤完整籌碼明細</span><span>›</span>
          </div>
        </div>
      </div>

      <!-- 中層｜Sticky 雙層切換列 + 基準日標註 -->
      <div class="sticky-filter">
        <div class="seg-bar" style="margin-bottom:8px">
          ${markets.map(([val, lbl]) => `<button class="seg-btn ${r.market === val ? "active" : ""}" data-mkt="${val}">${lbl}</button>`).join("")}
        </div>
        <div class="h-scroll" style="margin-bottom:8px">
          ${dims.map(([val, lbl, tag]) => `
            <button class="pill ${r.dimension === val ? "active" : ""}" data-dim="${val}">
              ${lbl} <span style="font-size:9px;opacity:.85">[${tag}]</span>
            </button>
          `).join("")}
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11px">
          <span class="mono" style="color:${r.dimension === "tdcc_major" ? "var(--orange)" : "var(--blue)"}">${esc(r.data.date_label)}</span>
          <div style="display:flex;gap:5px;align-items:center">
            ${r.dimension === "institutional" ? `
              <button class="btn-ghost" style="padding:3px 7px;font-size:11px" id="btn-cycle-period">${r.periodDays}日 ▾</button>
            ` : ""}
            <button class="btn-ghost" style="padding:3px 7px;font-size:11px;${r.excludeLowVolume ? "color:var(--down)" : ""}" id="btn-toggle-vol">${r.excludeLowVolume ? "已濾低量" : "含低量"}</button>
            <button class="btn-ghost" style="padding:3px 7px;font-size:11px" id="btn-toggle-sort">${r.sortOrder === "desc" ? "↓ 降冪" : "↑ 升冪"}</button>
          </div>
        </div>
        <div class="rank-header" style="padding-left:0;padding-right:0">
          <div class="col-left">名次 / 個股</div>
          <div class="col-mid">股價 / 漲跌</div>
          <div class="col-right">主次籌碼指標</div>
        </div>
      </div>

      <!-- 下層｜排行清單 -->
      <div>${listHtml || '<div class="loading-box">此條件目前無符合標的</div>'}</div>
    `;

    $("#market-overview-card").onclick = () => {
      openModal(`大盤籌碼詳情（${o.trade_date}）`, `
        <div style="display:grid;gap:8px;font-size:13px">
          <div class="card" style="display:flex;justify-content:space-between"><span>加權指數</span><strong class="mono ${colorCls(o.taiex_change)}">${o.taiex_close.toFixed(2)} (${fmtSigned(o.taiex_change_pct, 2, "%")})</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>櫃買指數</span><strong class="mono ${colorCls(o.tpex_change)}">${o.tpex_close.toFixed(2)} (${fmtSigned(o.tpex_change_pct, 2, "%")})</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>外資 / 投信 / 自營</span><strong class="mono">${fmtSigned(o.foreign_net_billion, 1)} / ${fmtSigned(o.trust_net_billion, 1)} / ${fmtSigned(o.dealer_net_billion, 1)} 億</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>融資餘額 / 增減</span><strong class="mono">${o.margin_balance_billion.toFixed(1)} 億 (${fmtSigned(o.margin_change_billion, 1)})</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>融券餘額 / 增減</span><strong class="mono">${o.short_balance_lots.toLocaleString()} 張 (${o.short_change_lots >= 0 ? "+" : ""}${o.short_change_lots})</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>台指期外資未平倉</span><strong class="mono ${colorCls(o.tx_foreign_oi_net)}">${o.tx_foreign_oi_net} 口 (${o.tx_foreign_oi_change >= 0 ? "+" : ""}${o.tx_foreign_oi_change})</strong></div>
          <div class="card" style="display:flex;justify-content:space-between"><span>散戶小台多空比</span><strong class="mono ${colorCls(o.mtx_retail_ratio_pct)}">${fmtSigned(o.mtx_retail_ratio_pct, 2, "%")}</strong></div>
        </div>
      `);
    };

    main.querySelectorAll("[data-mkt]").forEach((b) => {
      b.onclick = () => { r.market = b.dataset.mkt; renderRanking(); };
    });
    main.querySelectorAll("[data-dim]").forEach((b) => {
      b.onclick = () => { r.dimension = b.dataset.dim; renderRanking(); };
    });
    const perBtn = $("#btn-cycle-period");
    if (perBtn) {
      perBtn.onclick = () => {
        const order = [1, 5, 20];
        r.periodDays = order[(order.indexOf(r.periodDays) + 1) % order.length];
        renderRanking();
      };
    }
    $("#btn-toggle-vol").onclick = () => { r.excludeLowVolume = !r.excludeLowVolume; renderRanking(); };
    $("#btn-toggle-sort").onclick = () => { r.sortOrder = r.sortOrder === "desc" ? "asc" : "desc"; renderRanking(); };

    main.querySelectorAll("[data-quick-star]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        toggleWatch(btn.dataset.quickStar, btn.dataset.stockName);
        renderRanking();
      };
    });
    main.querySelectorAll("[data-open-stock]").forEach((row) => {
      row.onclick = () => openStock(row.dataset.openStock, row.dataset.targetTab === "technical" ? "technical" : "chips");
    });
  }

  // ======================== 3. 策略選股（Strategy） ========================

  async function renderStrategy() {
    $("#nav-title").textContent = "策略選股";
    const main = $("#main-content");
    const st = state.strategy;

    main.innerHTML = `<div class="loading-box"><div class="spinner"></div>執行多因子籌碼策略運算中...</div>`;

    try {
      if (!st.presets.length) {
        st.presets = await apiFetch("/strategies/presets");
      }
      const payload = st.customMode ? st.custom : { preset_id: st.selectedPresetId, market: "ALL" };
      st.result = await apiFetch("/strategies/screen", { method: "POST", body: JSON.stringify(payload) });
    } catch (e) {
      main.innerHTML = `<div class="loading-box">策略運算失敗（${esc(e.message)}）</div>`;
      return;
    }

    const presetsHtml = st.presets.map((p) => {
      const locked = p.is_vip_only && !state.isVIP;
      const active = !st.customMode && st.selectedPresetId === p.id;
      return `
        <div class="card" style="min-width:240px;cursor:pointer;opacity:${locked ? 0.68 : 1};border-color:${active ? "var(--gold)" : "var(--border)"}" data-preset-id="${p.id}" data-locked="${locked ? "1" : "0"}">
          <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:5px">
            <span class="gold" style="font-weight:700">${esc(p.subtitle)}</span>
            <span>${locked ? "🔒 VIP" : `${p.match_count} 檔`}</span>
          </div>
          <div style="font-size:14px;font-weight:700;margin-bottom:4px">${esc(p.name)}</div>
          <div class="sub" style="font-size:11px;margin-bottom:8px;line-height:1.4">${esc(p.description)}</div>
          <div style="display:flex;gap:4px;flex-wrap:wrap">
            ${p.tags.map((t) => `<span class="badge" style="background:var(--bg-elevated);color:var(--text-sub)">${esc(t)}</span>`).join("")}
          </div>
        </div>
      `;
    }).join("");

    const customPanelHtml = `
      <div class="card" style="display:grid;gap:10px;font-size:13px">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span>大股東張數門檻</span>
          <select id="st-lots" class="select" style="width:130px;padding:6px">
            ${[400, 600, 800, 1000].map((v) => `<option value="${v}" ${st.custom.major_threshold_lots === v ? "selected" : ""}>&gt;${v} 張</option>`).join("")}
          </select>
        </div>
        <label style="display:flex;justify-content:space-between;align-items:center">
          <span>散戶（&lt;10張）同步減持</span>
          <input id="st-minor" type="checkbox" ${st.custom.require_minor_down ? "checked" : ""} />
        </label>
        <label style="display:flex;justify-content:space-between;align-items:center">
          <span>內部人（董監）持股穩定</span>
          <input id="st-insider" type="checkbox" ${st.custom.require_insider_stable ? "checked" : ""} />
        </label>
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span>外資投信連買天數下限</span>
          <input id="st-ftdays" class="input" type="number" min="0" max="5" value="${st.custom.min_foreign_trust_buy_days}" style="width:80px;padding:6px;text-align:center" />
        </div>
        <button id="btn-run-custom" class="btn-primary">執行複合策略篩選</button>
      </div>
    `;

    const itemsHtml = (st.result?.items || []).map((it) => `
      <div class="card" style="margin-bottom:10px;cursor:pointer" data-open-stock="${it.stock_id}">
        <div style="display:flex;justify-content:space-between;align-items:flex-start">
          <div>
            <div style="display:flex;align-items:center;gap:6px">
              <strong style="font-size:15px">${esc(it.name)}</strong>
              <span class="sub mono" style="font-size:12px">${it.stock_id}</span>
              ${marketBadge(it.market)}
            </div>
            <div class="sub" style="font-size:11px;margin-top:2px">${esc(it.industry)}・董監 ${it.insider_holding_pct.toFixed(1)}%</div>
          </div>
          <div style="text-align:right">
            <div class="mono ${colorCls(it.change_pct)}" style="font-size:16px;font-weight:700">${it.price.toFixed(2)}</div>
            <div class="mono ${colorCls(it.change_pct)}" style="font-size:11px">${fmtSigned(it.change_pct, 2, "%")}</div>
          </div>
        </div>
        <div style="display:flex;gap:12px;font-size:12px;margin:8px 0" class="mono">
          <span class="${colorCls(it.major_ratio_wow)}">大戶 ${it.major_ratio_pct.toFixed(1)}% (${fmtSigned(it.major_ratio_wow, 2, "%")})</span>
          <span class="${colorCls(it.inst_5d_net)}">法人5日 ${it.inst_5d_net >= 0 ? "+" : ""}${it.inst_5d_net}張</span>
        </div>
        <div style="display:flex;gap:5px;flex-wrap:wrap">
          ${it.matched_reasons.map((r) => `<span class="badge" style="background:rgba(245,181,46,0.16);color:var(--gold)">${esc(r)}</span>`).join("")}
        </div>
      </div>
    `).join("") || `<div class="loading-box">目前條件無符合標的，請放寬篩選門檻後重試。</div>`;

    main.innerHTML = `
      <div class="section-pad">
        <div class="seg-bar" style="margin-bottom:12px">
          <button class="seg-btn ${!st.customMode ? "active" : ""}" data-st-mode="preset">精選策略模型</button>
          <button class="seg-btn ${st.customMode ? "active" : ""}" data-st-mode="custom">自訂複合條件</button>
        </div>
        ${!st.customMode ? `<div class="h-scroll" style="margin-bottom:14px">${presetsHtml}</div>` : `<div style="margin-bottom:14px">${customPanelHtml}</div>`}
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
          <strong>符合條件標的（${st.result?.total_matched || 0} 檔）</strong>
          <span class="sub mono" style="font-size:11px">集保：${st.result?.tdcc_date || "-"}</span>
        </div>
        ${itemsHtml}
      </div>
    `;

    main.querySelectorAll("[data-st-mode]").forEach((b) => {
      b.onclick = () => { st.customMode = b.dataset.stMode === "custom"; renderStrategy(); };
    });
    main.querySelectorAll("[data-preset-id]").forEach((card) => {
      card.onclick = () => {
        if (card.dataset.locked === "1") {
          showToast("此為 VIP 進階策略，請至「設定通知」啟用 VIP 體驗！");
          return;
        }
        st.selectedPresetId = card.dataset.presetId;
        renderStrategy();
      };
    });
    const runBtn = $("#btn-run-custom");
    if (runBtn) {
      runBtn.onclick = () => {
        st.custom.major_threshold_lots = Number($("#st-lots").value);
        st.custom.require_minor_down = $("#st-minor").checked;
        st.custom.require_insider_stable = $("#st-insider").checked;
        st.custom.min_foreign_trust_buy_days = Number($("#st-ftdays").value || 0);
        renderStrategy();
      };
    }
    main.querySelectorAll("[data-open-stock]").forEach((c) => {
      c.onclick = () => openStock(c.dataset.openStock, "chips");
    });
  }

  // ======================== 4. 個股詳情（Stock Detail） ========================

  async function renderDetail() {
    $("#nav-title").textContent = "個股詳情";
    const main = $("#main-content");
    const sid = state.activeStockId;
    const majorLots = getThreshold(sid);

    main.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入 ${esc(sid)} 走勢與集保籌碼中...</div>`;

    try {
      const days = state.isVIP ? 90 : 45;
      const [info, aligned, chips] = await Promise.all([
        apiFetch(`/stocks/${sid}?major_threshold_lots=${majorLots}`),
        apiFetch(`/stocks/${sid}/charts/aligned?major_threshold_lots=${majorLots}&days=${days}`),
        apiFetch(`/stocks/${sid}/chips?major_threshold_lots=${majorLots}`)
      ]);
      state.detail = { info, aligned, chips };
    } catch (e) {
      main.innerHTML = `<div class="loading-box">無法載入個股詳情（${esc(e.message)}）</div>`;
      return;
    }

    const { info, aligned, chips } = state.detail;
    const s = info.stock;
    const pCls = colorCls(s.change);
    const watched = isWatched(s.stock_id);

    let bodyHtml = "";
    if (state.detailSection === "technical") {
      const lv = aligned.key_levels;
      bodyHtml = `
        <div class="card" style="margin-bottom:12px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>日 K 線與均線（MA5 / MA20）</strong>
            <span class="sub mono" style="font-size:11px">${aligned.latest_trade_date || ""}</span>
          </div>
          ${renderCandlestickSVG(aligned.points)}
        </div>
        ${lv ? `
          <div class="grid-3">
            <div class="card" style="text-align:center"><div class="sub" style="font-size:11px">近 20 日支撐</div><div class="mono down" style="font-size:16px;font-weight:700">${lv.support_price.toFixed(2)}</div></div>
            <div class="card" style="text-align:center"><div class="sub" style="font-size:11px">樞紐參考價</div><div class="mono" style="font-size:16px;font-weight:700">${lv.pivot_price.toFixed(2)}</div></div>
            <div class="card" style="text-align:center"><div class="sub" style="font-size:11px">近 20 日壓力</div><div class="mono up" style="font-size:16px;font-weight:700">${lv.resistance_price.toFixed(2)}</div></div>
          </div>` : ""}
      `;
    } else if (state.detailSection === "chips") {
      const sum = chips.summary;
      const inst = info.latest_institutional;
      const levelsHtml = (chips.levels || []).slice().reverse().slice(0, 7).map((l) => `
        <div class="level-row">
          <span style="width:74px" class="sub">${esc(l.label)}</span>
          <div class="level-track"><div class="level-fill" style="width:${Math.min(100, l.ratio_pct)}%;background:${l.is_major ? "var(--gold)" : (l.is_minor ? "var(--blue)" : "#64748b")}"></div></div>
          <span class="mono" style="width:42px;text-align:right">${l.ratio_pct.toFixed(1)}%</span>
        </div>
      `).join("");

      const brokerRows = (arr, isBuy) => arr.map((b) => `
        <div style="display:flex;justify-content:space-between;font-size:12px;padding:4px 0;border-bottom:1px solid var(--border)">
          <span>${b.is_tracked ? "📌 " : ""}${esc(b.broker_name)}</span>
          <strong class="mono ${isBuy ? "up" : "down"}">${b.net_lots >= 0 ? "+" : ""}${b.net_lots}</strong>
        </div>
      `).join("");

      bodyHtml = `
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
          <span class="sub" style="font-size:12px">大股東張數門檻</span>
          <div style="display:flex;gap:6px">
            ${[400, 600, 800, 1000].map((lots) => `
              <button class="pill ${majorLots === lots ? "active" : ""}" style="padding:4px 9px;font-size:11px" data-det-lots="${lots}">${lots}張</button>
            `).join("")}
          </div>
        </div>

        <div class="card" style="margin-bottom:12px">
          <div style="font-weight:700;margin-bottom:8px">股價 × 集保大戶持股（時間軸對齊）</div>
          ${renderDualAxisSVG(aligned.points, majorLots)}
        </div>

        ${sum ? `
          <div class="card" style="margin-bottom:12px">
            <div style="display:flex;justify-content:space-between;margin-bottom:10px">
              <strong>集保股權分散摘要</strong>
              <span class="mono" style="font-size:11px;color:var(--orange)">週更 ${sum.data_date}</span>
            </div>
            <div class="grid-2" style="margin-bottom:12px">
              <div style="background:var(--bg-elevated);padding:10px;border-radius:10px">
                <div class="sub" style="font-size:11px">&gt;${sum.major_threshold_lots}張大戶</div>
                <div class="mono" style="font-size:18px;font-weight:800">${sum.major_ratio_pct.toFixed(2)}%</div>
                <div class="mono ${colorCls(sum.major_ratio_wow)}" style="font-size:11px">週變動 ${fmtSigned(sum.major_ratio_wow, 2, "%")}・${sum.major_holders.toLocaleString()}人</div>
              </div>
              <div style="background:var(--bg-elevated);padding:10px;border-radius:10px">
                <div class="sub" style="font-size:11px">&lt;${sum.minor_threshold_lots}張散戶</div>
                <div class="mono" style="font-size:18px;font-weight:800">${sum.minor_ratio_pct.toFixed(2)}%</div>
                <div class="mono ${colorCls(sum.minor_ratio_wow)}" style="font-size:11px">週變動 ${fmtSigned(sum.minor_ratio_wow, 2, "%")}・${sum.minor_holders.toLocaleString()}人</div>
              </div>
            </div>
            ${levelsHtml}
          </div>` : ""}

        ${inst ? `
          <div class="card" style="margin-bottom:12px">
            <div style="font-weight:700;margin-bottom:8px">三大法人與融資融券（${inst.trade_date}）</div>
            <div class="grid-3">
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">外資</div><div class="mono ${colorCls(inst.foreign_net)}" style="font-size:12px;font-weight:700">${inst.foreign_net >= 0 ? "+" : ""}${inst.foreign_net}張</div></div>
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">投信</div><div class="mono ${colorCls(inst.trust_net)}" style="font-size:12px;font-weight:700">${inst.trust_net >= 0 ? "+" : ""}${inst.trust_net}張</div></div>
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">自營商</div><div class="mono ${colorCls(inst.dealer_net)}" style="font-size:12px;font-weight:700">${inst.dealer_net >= 0 ? "+" : ""}${inst.dealer_net}張</div></div>
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">法人合計</div><div class="mono ${colorCls(inst.total_inst_net)}" style="font-size:12px;font-weight:700">${inst.total_inst_net >= 0 ? "+" : ""}${inst.total_inst_net}張</div></div>
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">融資增減</div><div class="mono ${colorCls(inst.margin_change)}" style="font-size:12px;font-weight:700">${inst.margin_change >= 0 ? "+" : ""}${inst.margin_change}張</div></div>
              <div style="background:var(--bg-elevated);padding:8px;border-radius:8px"><div class="sub" style="font-size:10px">融券增減</div><div class="mono ${colorCls(inst.short_change)}" style="font-size:12px;font-weight:700">${inst.short_change >= 0 ? "+" : ""}${inst.short_change}張</div></div>
            </div>
          </div>` : ""}

        <div class="card">
          <div style="font-weight:700;margin-bottom:8px">主力券商分點進出前五</div>
          <div class="grid-2">
            <div><div class="up" style="font-size:12px;font-weight:700;margin-bottom:4px">買超前五</div>${brokerRows(info.top_buy_brokers || [], true)}</div>
            <div><div class="down" style="font-size:12px;font-weight:700;margin-bottom:4px">賣超前五</div>${brokerRows(info.top_sell_brokers || [], false)}</div>
          </div>
        </div>
      `;
    } else if (state.detailSection === "fundamental") {
      const f = s.fundamental;
      bodyHtml = f ? `
        <div class="card">
          <div style="font-weight:700;margin-bottom:10px">財報與董監持股（${esc(f.period)}）</div>
          <div class="grid-2">
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">單月營收</div><div class="mono" style="font-size:16px;font-weight:700">${f.monthly_revenue_million.toFixed(0)} 百萬</div><div class="mono ${colorCls(f.revenue_yoy_pct)}" style="font-size:11px">YoY ${fmtSigned(f.revenue_yoy_pct, 1, "%")}</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">EPS / 本益比</div><div class="mono" style="font-size:16px;font-weight:700">${f.eps.toFixed(2)} 元</div><div class="sub mono" style="font-size:11px">PE ${f.pe_ratio.toFixed(1)} 倍</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">毛利率</div><div class="mono" style="font-size:16px;font-weight:700">${f.gross_margin_pct.toFixed(1)}%</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">營益率</div><div class="mono" style="font-size:16px;font-weight:700">${f.operating_margin_pct.toFixed(1)}%</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">稅後淨利率</div><div class="mono" style="font-size:16px;font-weight:700">${f.net_margin_pct.toFixed(1)}%</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px"><div class="sub" style="font-size:11px">ROE / ROA</div><div class="mono" style="font-size:16px;font-weight:700">${f.roe_pct.toFixed(1)}%</div><div class="sub mono" style="font-size:11px">ROA ${f.roa_pct.toFixed(1)}%</div></div>
            <div style="background:var(--bg-elevated);padding:10px;border-radius:10px;grid-column:span 2"><div class="sub" style="font-size:11px">董監持股比例</div><div class="mono" style="font-size:16px;font-weight:700">${f.insider_holding_pct.toFixed(1)}% <span class="${colorCls(f.insider_change_pct)}" style="font-size:12px">(月變動 ${fmtSigned(f.insider_change_pct, 2, "%")})</span></div></div>
          </div>
        </div>
      ` : '<div class="loading-box">暫無基本面資料</div>';
    } else {
      bodyHtml = (info.news || []).map((n) => `
        <div class="card" style="margin-bottom:10px">
          <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:5px">
            <span class="gold" style="font-weight:700">${esc(n.source)}</span>
            <span class="badge ${n.sentiment === "bullish" ? "badge-warn" : (n.sentiment === "bearish" ? "badge-twse" : "")}">${n.sentiment === "bullish" ? "偏多" : n.sentiment === "bearish" ? "偏空" : "中性"}</span>
          </div>
          <div style="font-size:14px;font-weight:700;margin-bottom:5px">${esc(n.title)}</div>
          <div class="sub" style="font-size:12px;line-height:1.5">${esc(n.summary)}</div>
        </div>
      `).join("") || '<div class="loading-box">暫無相關新聞</div>';
    }

    main.innerHTML = `
      <div class="sticky-quote">
        <div>
          <div style="display:flex;align-items:center;gap:6px">
            <strong style="font-size:18px">${esc(s.name)}</strong>
            <span class="sub mono" style="font-size:13px">${s.stock_id}</span>
            ${marketBadge(s.market)}
          </div>
          <div class="sub" style="font-size:11px;margin-top:2px">${esc(s.industry)}・成交量 ${s.volume.toLocaleString()} 張</div>
        </div>
        <div style="display:flex;align-items:center;gap:10px">
          <div style="text-align:right">
            <div class="mono ${pCls}" style="font-size:20px;font-weight:800">${s.price.toFixed(2)}</div>
            <div class="mono ${pCls}" style="font-size:11px">${fmtSigned(s.change)} (${fmtSigned(s.change_pct, 2, "%")})</div>
          </div>
          <button id="btn-det-star" class="icon-btn" style="font-size:18px;color:var(--gold)">${watched ? "★" : "☆"}</button>
        </div>
      </div>

      <div class="section-pad">
        <div class="seg-bar" style="margin-bottom:12px">
          ${[["technical", "技術走勢"], ["chips", "籌碼動向"], ["fundamental", "基本面"], ["news", "相關新聞"]].map(([k, lbl]) => `
            <button class="seg-btn ${state.detailSection === k ? "active" : ""}" data-det-sec="${k}">${lbl}</button>
          `).join("")}
        </div>
        ${bodyHtml}
      </div>
    `;

    $("#btn-det-star").onclick = () => { toggleWatch(s.stock_id, s.name); renderDetail(); };
    main.querySelectorAll("[data-det-sec]").forEach((b) => {
      b.onclick = () => { state.detailSection = b.dataset.detSec; renderDetail(); };
    });
    main.querySelectorAll("[data-det-lots]").forEach((b) => {
      b.onclick = () => {
        state.thresholds[sid] = Number(b.dataset.detLots);
        saveJSON("chip_thresholds_v1", state.thresholds);
        renderDetail();
      };
    });
  }

  // ======================== 5. 設定與通知（Settings） ========================

  async function renderSettings() {
    $("#nav-title").textContent = "設定與通知";
    const main = $("#main-content");
    main.innerHTML = `<div class="loading-box"><div class="spinner"></div>同步雲端通知規則與追蹤分點中...</div>`;

    try {
      const [alerts, brokers, health] = await Promise.all([
        apiFetch("/alerts"),
        apiFetch("/tracked-brokers"),
        apiFetch("/health")
      ]);
      state.settings = { alerts, brokers, health };
    } catch {}

    const { alerts, brokers, health } = state.settings;
    const isStandalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone;

    main.innerHTML = `
      <div class="section-pad" style="display:grid;gap:12px">
        ${!isStandalone ? `
          <div class="card" style="border-color:rgba(245,181,46,0.45);background:rgba(245,181,46,0.08)">
            <div class="gold" style="font-weight:700;font-size:14px;margin-bottom:4px">📱 加到 iPhone 主畫面（像原生 App 一樣開啟）</div>
            <div style="font-size:12px;line-height:1.5">在 iPhone <strong>Safari</strong> 點擊下方中間的<strong>「分享」按鈕 ⬆</strong> → 往下滑點選<strong>「加入主畫面」</strong>，桌面即出現《籌碼大股東》圖示與全螢幕介面！</div>
          </div>` : ""}

        <div class="card">
          <div style="font-weight:700;margin-bottom:10px">👑 會員方案與外觀（Feature Flag）</div>
          <label style="display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px">
            <div><div>啟用 VIP 訂閱權限</div><div class="sub" style="font-size:11px">解鎖無限自選群組、VIP 進階策略與無廣告</div></div>
            <input id="chk-vip" type="checkbox" ${state.isVIP ? "checked" : ""} />
          </label>
          <label style="display:flex;justify-content:space-between;align-items:center;padding:8px 0 2px;font-size:13px">
            <span>深色模式（護眼看盤）</span>
            <input id="chk-dark" type="checkbox" ${state.theme === "dark" ? "checked" : ""} />
          </label>
        </div>

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>🔔 到價與大戶通知（${alerts.length}）</strong>
            <button id="btn-add-alert" class="btn-ghost">+ 新增</button>
          </div>
          ${alerts.map((a) => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border);font-size:13px">
              <div>
                <strong>${esc(a.stock_name)} (${a.stock_id})</strong>
                <div class="sub mono" style="font-size:11px">${a.alert_type === "price_above" ? "股價突破" : a.alert_type === "price_below" ? "股價跌破" : "大戶週增達"} ${a.threshold_value}</div>
              </div>
              <button class="btn-danger" data-del-alert="${a.id}">刪除</button>
            </div>
          `).join("") || '<div class="sub" style="font-size:12px">尚無通知規則</div>'}
        </div>

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>📌 自訂追蹤券商分點（${brokers.length}）</strong>
            <button id="btn-add-broker" class="btn-ghost">+ 新增</button>
          </div>
          ${brokers.map((b) => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border);font-size:13px">
              <div>
                <strong>${esc(b.broker_name)}</strong> <span class="sub mono">(${esc(b.broker_code)})</span>
                ${b.note ? `<div class="sub" style="font-size:11px">${esc(b.note)}</div>` : ""}
              </div>
              <button class="btn-danger" data-del-broker="${b.id}">移除</button>
            </div>
          `).join("") || '<div class="sub" style="font-size:12px">尚無追蹤分點</div>'}
        </div>

        <div class="card" style="font-size:12px">
          <div style="font-weight:700;margin-bottom:6px">☁️ 雲端連線狀態（Render PostgreSQL）</div>
          <div class="sub mono">狀態：${health?.status === "ok" ? "🟢 連線正常" : "🔴 離線"}・收錄檔數：${health?.stock_count || 0} 檔</div>
          <div class="sub mono">行情基準：${health?.latest_trade_date || "-"}・集保基準：${health?.latest_tdcc_date || "-"}</div>
        </div>
      </div>
    `;

    $("#chk-vip").onchange = (e) => {
      state.isVIP = e.target.checked;
      saveJSON("chip_vip", state.isVIP);
      applyThemeAndVIP();
      showToast(state.isVIP ? "已開啟 VIP 完整權限！" : "已切換回免費版體驗");
    };
    $("#chk-dark").onchange = (e) => {
      state.theme = e.target.checked ? "dark" : "light";
      saveJSON("chip_theme", state.theme);
      applyThemeAndVIP();
    };
    main.querySelectorAll("[data-del-alert]").forEach((b) => {
      b.onclick = async () => {
        await apiFetch(`/alerts/${b.dataset.delAlert}`, { method: "DELETE" });
        showToast("已刪除通知規則");
        renderSettings();
      };
    });
    main.querySelectorAll("[data-del-broker]").forEach((b) => {
      b.onclick = async () => {
        await apiFetch(`/tracked-brokers/${b.dataset.delBroker}`, { method: "DELETE" });
        showToast("已移除追蹤分點");
        renderSettings();
      };
    });

    $("#btn-add-alert").onclick = () => {
      openModal("新增到價／大戶通知", `
        <div style="display:grid;gap:10px">
          <input id="al-sid" class="input" placeholder="股票代號（如 2330）" value="${state.activeStockId}" />
          <select id="al-type" class="select">
            <option value="price_above">股價突破</option>
            <option value="price_below">股價跌破</option>
            <option value="major_chip_jump">大戶單週增持 %</option>
          </select>
          <input id="al-val" class="input" type="number" step="0.1" placeholder="觸發門檻數值（如 1120）" />
          <button id="al-save" class="btn-primary">儲存通知規則</button>
        </div>
      `);
      $("#al-save").onclick = async () => {
        const stock_id = $("#al-sid").value.trim();
        const threshold_value = Number($("#al-val").value);
        if (!stock_id || !threshold_value) return;
        await apiFetch("/alerts", {
          method: "POST",
          body: JSON.stringify({ stock_id, alert_type: $("#al-type").value, threshold_value })
        });
        closeModal();
        showToast("已儲存至雲端資料庫");
        renderSettings();
      };
    };

    $("#btn-add-broker").onclick = () => {
      openModal("新增追蹤券商分點", `
        <div style="display:grid;gap:10px">
          <input id="br-code" class="input" placeholder="分點代號（如 1470）" />
          <input id="br-name" class="input" placeholder="分點名稱（如 台灣摩根士丹利）" />
          <input id="br-note" class="input" placeholder="備註（選填）" />
          <button id="br-save" class="btn-primary">加入追蹤</button>
        </div>
      `);
      $("#br-save").onclick = async () => {
        const broker_code = $("#br-code").value.trim();
        const broker_name = $("#br-name").value.trim();
        if (!broker_code || !broker_name) return;
        await apiFetch("/tracked-brokers", {
          method: "POST",
          body: JSON.stringify({ broker_code, broker_name, note: $("#br-note").value.trim() })
        });
        closeModal();
        showToast("已加入追蹤分點");
        renderSettings();
      };
    };
  }

  // ======================== 全域個股搜尋彈窗 ========================

  async function openSearchModal() {
    openModal("搜尋台股標的", `
      <input id="global-q" class="input" placeholder="輸入代號、名稱或產業（如 2330、台積電、半導體）" style="margin-bottom:10px" />
      <div id="global-q-list" style="display:grid;gap:6px"></div>
    `);
    const run = async (q) => {
      const box = $("#global-q-list");
      box.innerHTML = '<div class="sub" style="padding:12px;text-align:center">搜尋中...</div>';
      try {
        const list = await apiFetch(`/stocks?q=${encodeURIComponent(q)}`);
        box.innerHTML = list.map((s) => `
          <div class="card" style="display:flex;justify-content:space-between;align-items:center;padding:10px;cursor:pointer" data-pick-sid="${s.stock_id}">
            <div>
              <strong>${esc(s.name)}</strong> <span class="sub mono">${s.stock_id}</span> ${marketBadge(s.market)}
              <div class="sub" style="font-size:11px">${esc(s.industry)}</div>
            </div>
            <div style="text-align:right">
              <div class="mono ${colorCls(s.change)}" style="font-weight:700">${s.price.toFixed(2)}</div>
              <div class="mono ${colorCls(s.change)}" style="font-size:11px">${fmtSigned(s.change_pct, 2, "%")}</div>
            </div>
          </div>
        `).join("") || '<div class="sub" style="text-align:center;padding:16px">查無符合標的</div>';
        box.querySelectorAll("[data-pick-sid]").forEach((el) => {
          el.onclick = () => { closeModal(); openStock(el.dataset.pickSid, "chips"); };
        });
      } catch {
        box.innerHTML = '<div class="sub" style="text-align:center;padding:16px">搜尋失敗，請稍後再試</div>';
      }
    };
    $("#global-q").oninput = (e) => run(e.target.value.trim());
    run("");
  }

  // ======================== 導覽與初始化 ========================

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    window.scrollTo({ top: 0, behavior: "instant" });
    if (tab === "watchlist") renderWatchlist();
    else if (tab === "ranking") renderRanking();
    else if (tab === "strategy") renderStrategy();
    else if (tab === "detail") renderDetail();
    else renderSettings();
  }

  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });
  $("#btn-search-global").onclick = openSearchModal;
  $("#btn-refresh").onclick = () => { showToast("更新最新資料中..."); switchTab(state.tab); };
  $("#btn-go-vip").onclick = () => switchTab("settings");
  $("#modal-close").onclick = closeModal;
  $("#modal-backdrop").onclick = (e) => { if (e.target.id === "modal-backdrop") closeModal(); };

  // 註冊 PWA Service Worker
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/app/sw.js").catch(() => {});
  }

  applyThemeAndVIP();
  switchTab("ranking");
})();
