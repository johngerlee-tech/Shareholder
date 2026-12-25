/* 《籌碼追追追》iPhone PWA 行動版核心應用 v2 */
(() => {
  const API = "/api/v1";

  // 免費版預設五檔台股經典權值股（唯讀不可編修：台積電、鴻海、聯發科、台達電、富邦金）
  const FREE_BLUECHIP_GROUPS = () => [
    { id: "free_bluechips", name: "台股五大權值股", category: "權值精選", stockIds: ["2330", "2317", "2454", "2308", "2881"] }
  ];
  const DEFAULT_GROUPS = FREE_BLUECHIP_GROUPS();

  const DETAIL_TABS = [
    ["intraday", "走勢"],
    ["kline", "K線"],
    ["major", "大股東週報"],
    ["broker_daily", "分點日報"],
    ["broker_mf", "分點主力"],
    ["inst", "三大法人"],
    ["margin", "資券"],
    ["day_trade", "當沖"],
    ["sbl", "借券"],
    ["dist", "籌碼分布"],
    ["news", "近況"],
    ["revenue", "營收"],
    ["earnings", "獲利"],
    ["dividend", "股利"],
    ["fundamental", "基本"]
  ];

  const RANKING_CATEGORIES = [
    { id: "chips", label: "集保/持股", dims: ["tdcc_major", "foreign_ratio", "trust_ratio", "foreign_holding"] },
    { id: "inst", label: "法人/主力", dims: ["foreign_net", "trust_net", "gov_bank_net", "major_broker_net", "foreign_streak", "trust_streak"] },
    { id: "margin", label: "資券/當沖", dims: ["margin_change", "short_change", "day_trade"] },
    { id: "alert", label: "量價/警示", dims: ["volume_surge", "disposition", "attention"] }
  ];

  const RANKING_DIMS = [
    ["tdcc_major", "大股東持股", "週更", false],
    ["foreign_net", "外資買賣超", "日更", true],
    ["trust_net", "投信買賣超", "日更", true],
    ["gov_bank_net", "官股買賣超", "日更", true],
    ["major_broker_net", "主力買賣超", "日更", true],
    ["foreign_ratio", "外本比", "日更", true],
    ["trust_ratio", "投本比", "日更", true],
    ["foreign_streak", "外資連續", "日更", false],
    ["trust_streak", "投信連續", "日更", false],
    ["foreign_holding", "外資持股比", "日更", false],
    ["margin_change", "融資變動", "日更", false],
    ["short_change", "融券變動", "日更", false],
    ["day_trade", "現股當沖率", "日更", false],
    ["volume_surge", "成交爆大量", "日更", false],
    ["disposition", "處置股", "日更", false],
    ["attention", "注意股", "日更", false]
  ];

  const getDimCategory = (dim) => {
    const found = RANKING_CATEGORIES.find((c) => c.dims.includes(dim));
    return found ? found.id : "chips";
  };

  const loadJSON = (k, fallback) => {
    try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
  };
  const saveJSON = (k, v) => {
    try { localStorage.setItem(k, JSON.stringify(v)); } catch { }
  };

  // SWR 秒開本地快取引擎（升版 v8 清除舊版快取；嚴禁快取個人敏感 API 如 /alerts、/tracked-brokers、/auth/）
  const SWR_KEY = "chip_swr_cache_v8";
  const swrMem = loadJSON(SWR_KEY, {});
  const isPersonalApiPath = (path) => /^\/(alerts|tracked-brokers|auth|admin)\b/.test(String(path || ""));
  function swrRead(path) {
    if (isPersonalApiPath(path)) return null;
    const entry = swrMem[path];
    return entry ? entry.d : null;
  }
  function swrWrite(path, data) {
    if (isPersonalApiPath(path)) return;
    swrMem[path] = { t: Date.now(), d: data };
    const keys = Object.keys(swrMem);
    if (keys.length > 32) {
      keys.sort((a, b) => (swrMem[a]?.t || 0) - (swrMem[b]?.t || 0));
      for (let i = 0; i < keys.length - 28; i++) delete swrMem[keys[i]];
    }
    saveJSON(SWR_KEY, swrMem);
  }
  function clearPersonalSwrCache() {
    Object.keys(swrMem).forEach((k) => { if (isPersonalApiPath(k)) delete swrMem[k]; });
    saveJSON(SWR_KEY, swrMem);
  }
  const stocksMap = {}; // stock_id -> StockSummaryDTO（供自選股即時查找，修正 ReferenceError）
  const liveQuotes = {}; // stock_id -> latest Cnyes / TWSE MIS realtime quote
  const liveSparklines = {}; // stock_id -> 當日即時分時走勢縮圖點位 array
  const liveSparkMeta = {}; // stock_id -> { open, high, low, close, date }（供迷你日 K 棒使用）
  const liveMarket = { taiex: null, tpex: null, updatedTime: "" };
  let liveTickerTimer = null;
  let intradayChartTimer = null;
  let lastSparkRefreshAt = 0;
  let lastMarketOpen = false;
  let lastLiveTradeDate = "";
  let tabRenderSeq = 0; // 全域分頁切換序號，徹底杜絕慢回應覆蓋新分頁

  const PWA_VERSION = "v29";
  const parsePwaVerNum = (v) => {
    const m = String(v || "").match(/(\d+)/);
    return m ? Number(m[1]) : 0;
  };
  const PWA_VERSION_NUM = parsePwaVerNum(PWA_VERSION);
  let lastVersionCheckAt = 0;
  const AUTH_TOKEN_KEY = "chip_auth_token_v1";
  const AUTH_USER_KEY = "chip_auth_user_v1";
  const DEFAULT_PERMS = {
    free_intraday_kline: true,
    free_major_weekly: true,
    free_inst_margin: true,
    free_fundamentals: true,
    free_broker_reports: true,
    free_vip_strategies: false,
    free_show_banner: true,
    free_watchlist_editable: false,
    free_watchlist_max_groups: 2,
    enable_push_channels: false
  };
  const auth = {
    token: loadJSON(AUTH_TOKEN_KEY, ""),
    user: loadJSON(AUTH_USER_KEY, null),
    googleEnabled: false,
    googleClientId: "",
    permissions: { ...DEFAULT_PERMS, ...loadJSON("chip_free_perms_v1", {}) }
  };
  // 立即清除舊版未依帳號隔離之全域鍵，杜絕其他會員看到系統總管或前一位登入者留下的庫存股／機會股／設定
  ["chip_groups_v1", "chip_thresholds_v2", "chip_push_cfg_v1"].forEach((oldK) => {
    try { localStorage.removeItem(oldK); } catch { }
  });
  const userScope = () => (auth.user?.id ? `u_${auth.user.id}` : "guest");
  const groupsKeyFor = (scope = userScope()) => `chip_groups_v2_${scope}`;
  const thrKeyFor = (scope = userScope()) => `chip_thresholds_v3_${scope}`;
  const pushKeyFor = (scope = userScope()) => `chip_push_cfg_v2_${scope}`;
  const themeKeyFor = (scope = userScope()) => `chip_theme_v2_${scope}`;
  const canEditWatchlist = () => Boolean(
    auth.user && (auth.user.is_vip || auth.user.is_super_admin || auth.permissions?.free_watchlist_editable === true)
  );
  const defaultPushConfig = () => ({
    telegram_bot_token: "",
    telegram_chat_id: "",
    line_channel_access_token: "",
    line_user_id: "",
    webhook_url: "",
    web_push_enabled: false
  });
  let pushConfig = { ...defaultPushConfig(), ...loadJSON(pushKeyFor(), {}) };
  const triggeredAlertsToday = new Set();

  const normalizeGroups = (raw) => {
    if (!Array.isArray(raw) || !raw.length) return FREE_BLUECHIP_GROUPS();
    const cleaned = raw
      .filter((g) => g && typeof g === "object" && g.name)
      .map((g, i) => ({
        id: String(g.id || `g${i + 1}`),
        name: String(g.name),
        category: String(g.category || "自訂"),
        stockIds: Array.isArray(g.stockIds) ? g.stockIds.map((x) => String(x).trim()).filter(Boolean) : []
      }));
    return cleaned.length ? cleaned : FREE_BLUECHIP_GROUPS();
  };

  const resolveInitialGroups = () => {
    if (!canEditWatchlist()) return FREE_BLUECHIP_GROUPS();
    if (Array.isArray(auth.user?.watchlist_groups) && auth.user.watchlist_groups.length) {
      return normalizeGroups(auth.user.watchlist_groups);
    }
    return normalizeGroups(loadJSON(groupsKeyFor(), FREE_BLUECHIP_GROUPS()));
  };

  const state = {
    tab: "ranking",
    prevTab: "ranking",
    prevScrollY: 0,
    exploreMode: "ranking", // "ranking" | "strategy"
    newsTab: "focus",       // "focus" | "watchlist"
    market: {
      subtab: "index",      // "index" | "contrib" | "sectors" | "hot"
      indexChart: "TAIEX",  // "TAIEX" | "TPEx"
      contribDir: "up",     // "up" | "down"
      sectorMarket: "TWSE", // "TWSE" | "TPEx"
      sectorSort: { key: "mcap", dir: "desc" },
      hotKind: "gain",      // "gain" | "loss" | "turnover" | "volume" | "turnover_rate"
      hotScope: "LISTED"    // "LISTED" | "EMERGING"
    },
    activeStockId: "2330",
    navStockList: ["2330", "2317", "2454", "2308", "2881"], // 供 ◀ ▶ 單手切換上下檔
    detailSection: "kline",
    isVIP: Boolean(auth.user?.is_vip || auth.user?.is_super_admin),
    theme: auth.user?.preferences?.theme || loadJSON(themeKeyFor(), loadJSON("chip_theme", "dark")),
    groups: resolveInitialGroups(),
    selectedGroupIdx: 0,
    showFundamentals: false,
    watchlistSort: { key: null, dir: "desc" },
    thresholds: auth.user?.preferences?.thresholds || loadJSON(thrKeyFor(), { "2330": { major: 1000, minor: 10 } }),
    kline: { interval: "1d", minutePick: "60m", adjusted: false },
    majorChart: { fixedScale: false, days: 240, tableTab: "ratio", excludeOddLots: true },
    brokerDaily: { days: 1 },
    brokerMF: { topN: 3 },
    fundUI: { revMode: "month", revYear: null, earnMode: "quarter", earnMetric: "eps", divTab: "yield" },
    ranking: {
      market: "ALL",
      category: "chips",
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
    settings: { alerts: [], brokers: [], health: null },
    appUpdate: {
      latestVersion: PWA_VERSION,
      latestNum: PWA_VERSION_NUM,
      hasUpdate: false,
      releaseNotes: "",
      checkedAt: 0
    }
  };

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const colorCls = (v) => (v > 0.0001 ? "up" : v < -0.0001 ? "down" : "flat");
  const fmtSigned = (v, d = 2, suffix = "") => `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}${suffix}`;
  const fmtPriceBox = (price, changePct) => {
    const cls = changePct >= 9.5 ? "limit-up-box" : (changePct <= -9.5 ? "limit-down-box" : colorCls(changePct));
    return `<span class="mono ${cls}">${Number(price).toFixed(price >= 500 ? 1 : 2)}</span>`;
  };
  const marketBadge = (m) => {
    if (m === "TWSE") return '<span class="badge badge-twse">市</span>';
    if (m === "TPEx") return '<span class="badge badge-tpex">櫃</span>';
    return '<span class="badge badge-emg">興</span>';
  };
  const isWatched = (sid) => state.groups.some((g) => g.stockIds.includes(sid));
  const getThr = (sid) => {
    const t = state.thresholds[sid];
    if (typeof t === "number") return { major: t, minor: 10 };
    return { major: t?.major || 1000, minor: t?.minor || 10 };
  };
  const setThr = (sid, patch) => {
    state.thresholds[sid] = { ...getThr(sid), ...patch };
    saveJSON(thrKeyFor(), state.thresholds);
    syncPreferencesToCloud();
  };

  let toastTimer = null;
  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2400);
  }

  async function performAppUpgrade(targetVersion = "") {
    showToast(`正在升級至最新版本${targetVersion ? ` (${targetVersion})` : ""}...`);
    try {
      // 僅清除系統頁面與 SWR 快取，完整保留會員登入憑證、自選清單與個人偏好
      try { localStorage.removeItem(SWR_KEY); } catch { }
      if ("caches" in window) {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      }
      if ("serviceWorker" in navigator) {
        const regs = await navigator.serviceWorker.getRegistrations();
        await Promise.all(regs.map((r) => r.unregister()));
      }
    } catch { }
    const vTag = encodeURIComponent(targetVersion || "latest");
    window.location.replace(`/app?v=${vTag}&reload=${Date.now()}`);
  }

  function openAppUpdateModal(upd) {
    if (!upd || !upd.hasUpdate) return;
    openModal(`🚀 發現新版本（${upd.latestVersion}）`, `
      <div style="display:grid;gap:12px">
        <div style="display:flex;align-items:center;justify-content:center;gap:10px;padding:12px;border-radius:12px;background:var(--bg-elevated);border:1px solid rgba(223,186,118,0.4)">
          <div style="text-align:center">
            <div class="sub" style="font-size:11.5px">目前版本</div>
            <div class="mono" style="font-size:18px;font-weight:700;margin-top:2px">${esc(PWA_VERSION)}</div>
          </div>
          <span class="gold" style="font-size:20px;font-weight:800">→</span>
          <div style="text-align:center">
            <div class="gold" style="font-size:11.5px;font-weight:700">最新版本</div>
            <div class="mono gold" style="font-size:20px;font-weight:800;margin-top:2px">${esc(upd.latestVersion)}</div>
          </div>
        </div>
        ${upd.releaseNotes ? `
          <div style="font-size:13.5px;line-height:1.55;color:var(--text-sub);background:var(--bg);padding:10px 12px;border-radius:10px;border:1px solid var(--border)">
            <div style="font-weight:700;color:var(--text);margin-bottom:4px">✨ 本次更新重點</div>
            <div>${esc(upd.releaseNotes)}</div>
          </div>
        ` : ""}
        <div class="sub" style="font-size:12px;line-height:1.45">升級僅需 2 秒且會完整保留您的會員登入狀態、自選清單與通知設定。</div>
        <button id="btn-modal-do-upgrade" class="btn-primary">🚀 立即升級至最新版本（${esc(upd.latestVersion)}）</button>
        <button id="btn-modal-later-upgrade" class="gold-link" style="padding:6px 0;font-size:13px;color:var(--text-sub)">稍後再說（可隨時於「設定」升級）</button>
      </div>
    `);
    $("#btn-modal-do-upgrade").onclick = () => performAppUpgrade(upd.latestVersion);
    $("#btn-modal-later-upgrade").onclick = () => {
      try { sessionStorage.setItem("chip_upd_dismissed_ver", upd.latestVersion); } catch { }
      closeModal();
    };
  }

  async function checkAppVersionUpdate({ showPrompt = true, manual = false } = {}) {
    const now = Date.now();
    if (!manual && now - lastVersionCheckAt < 180000) return state.appUpdate;
    lastVersionCheckAt = now;
    try {
      const res = await fetch(`${API}/app/version?_t=${now}`, { cache: "no-store" });
      if (!res.ok) return state.appUpdate;
      const info = await res.json();
      const latestVer = String(info.pwa_version || PWA_VERSION);
      const latestNum = Number(info.pwa_version_num || parsePwaVerNum(latestVer));
      const hasUpdate = latestNum > PWA_VERSION_NUM;
      state.appUpdate = {
        latestVersion: latestVer,
        latestNum,
        hasUpdate,
        releaseNotes: String(info.release_notes || ""),
        checkedAt: now
      };
      const dot = $("#settings-update-dot");
      if (dot) dot.classList.toggle("hidden", !hasUpdate);

      if (hasUpdate && showPrompt) {
        const dismissed = sessionStorage.getItem("chip_upd_dismissed_ver");
        const modalOpen = !$("#modal-backdrop")?.classList.contains("hidden");
        if ((manual || dismissed !== latestVer) && (!modalOpen || manual)) {
          openAppUpdateModal(state.appUpdate);
        }
      } else if (manual && !hasUpdate) {
        showToast(`✅ 目前已是最新版本（PWA ${PWA_VERSION}）`);
      }
      return state.appUpdate;
    } catch {
      return state.appUpdate;
    }
  }

  async function apiFetch(path, options = {}) {
    const authHdr = auth.token ? { Authorization: `Bearer ${auth.token}` } : {};
    const res = await fetch(`${API}${path}`, {
      headers: { "Content-Type": "application/json", ...authHdr, ...(options.headers || {}) },
      ...options
    });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j?.detail) msg = j.detail; } catch { }
      throw new Error(msg);
    }
    const data = await res.json();
    if (res.headers.get("X-History-Backfilling") === "1" && data && typeof data === "object" && !Array.isArray(data)) {
      Object.defineProperty(data, "_backfilling", { value: true, enumerable: false, configurable: true });
    }
    if (!options.method || options.method === "GET") {
      swrWrite(path, data);
    }
    return data;
  }

  function syncPreferencesToCloud() {
    saveJSON(thrKeyFor(), state.thresholds);
    saveJSON(themeKeyFor(), state.theme);
    if (!auth.token) return;
    fetch(`${API}/auth/preferences`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${auth.token}` },
      body: JSON.stringify({
        preferences: {
          thresholds: state.thresholds,
          theme: state.theme,
          major_days: state.majorChart.days,
          kline_interval: state.kline.interval
        }
      })
    }).catch(() => { });
  }

  function syncWatchlistToCloud() {
    if (!canEditWatchlist()) return;
    saveJSON(groupsKeyFor(), state.groups);
    if (!auth.token) return;
    fetch(`${API}/auth/watchlist`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${auth.token}` },
      body: JSON.stringify({ groups: state.groups })
    }).catch(() => { });
  }

  function loadUserScopedState(user) {
    // 嚴格依目前登入帳號重置並載入專屬資料，徹底杜絕多帳號互相殘留自選股、到價通知、分點或門檻設定
    clearPersonalSwrCache();
    state.settings.alerts = [];
    state.settings.brokers = [];
    state.selectedGroupIdx = 0;
    state.watchlistSort = { key: null, dir: "desc" };
    state.isVIP = Boolean(user?.is_vip || user?.is_super_admin);

    const scope = user?.id ? `u_${user.id}` : "guest";
    if (!canEditWatchlist()) {
      // 訪客與免費會員一律固定呈現 5 檔台股著名權值股（唯讀不可編修）
      state.groups = FREE_BLUECHIP_GROUPS();
    } else if (Array.isArray(user?.watchlist_groups) && user.watchlist_groups.length) {
      state.groups = normalizeGroups(user.watchlist_groups);
      saveJSON(groupsKeyFor(scope), state.groups);
    } else {
      // 全新 VIP／總管帳號尚未有雲端自選：僅讀自己專屬命名空間，絕不沿用前一位登入者的群組
      state.groups = normalizeGroups(loadJSON(groupsKeyFor(scope), FREE_BLUECHIP_GROUPS()));
    }

    const prefs = (user && typeof user.preferences === "object" && user.preferences) ? user.preferences : {};
    state.thresholds = (prefs.thresholds && typeof prefs.thresholds === "object")
      ? { ...prefs.thresholds }
      : loadJSON(thrKeyFor(scope), { "2330": { major: 1000, minor: 10 } });
    state.theme = (prefs.theme === "light" || prefs.theme === "dark")
      ? prefs.theme
      : loadJSON(themeKeyFor(scope), "dark");
    if (typeof prefs.major_days === "number") state.majorChart.days = prefs.major_days;
    if (typeof prefs.kline_interval === "string" && prefs.kline_interval) state.kline.interval = prefs.kline_interval;

    pushConfig = { ...defaultPushConfig(), ...loadJSON(pushKeyFor(scope), {}) };
  }

  function updateAuthUI() {
    state.isVIP = Boolean(auth.user?.is_vip || auth.user?.is_super_admin);
    applyThemeAndVIP();
    const btn = $("#btn-auth-account");
    if (!btn) return;
    if (auth.user) {
      const ch = String(auth.user.display_name || auth.user.email || "U").slice(0, 1).toUpperCase();
      btn.textContent = ch;
      btn.style.color = "var(--gold)";
      btn.style.fontWeight = "800";
      btn.title = `${auth.user.display_name}（${auth.user.is_super_admin ? "超級總管" : (auth.user.is_vip ? "VIP" : "免費版")}）`;
    } else {
      btn.textContent = "👤";
      btn.style.color = "";
      btn.style.fontWeight = "";
      btn.title = "會員登入／首次註冊";
    }
  }

  function setAuthSession(token, user) {
    auth.token = token || "";
    auth.user = user || null;
    saveJSON(AUTH_TOKEN_KEY, auth.token);
    saveJSON(AUTH_USER_KEY, auth.user);
    loadUserScopedState(auth.user);
    updateAuthUI();
    if (auth.token) {
      apiFetch("/alerts").then((a) => { state.settings.alerts = Array.isArray(a) ? a : []; }).catch(() => { });
      apiFetch("/tracked-brokers").then((b) => { state.settings.brokers = Array.isArray(b) ? b : []; }).catch(() => { });
    }
  }

  function logoutUser() {
    setAuthSession("", null);
    showToast("已登出帳號，已清除個人暫存資料");
    switchTab(state.tab);
  }

  const DISCLAIMER_VERSION = "2026-12-v1";
  const DISCLAIMER_KEY = "chip_disclaimer_accepted_v1";
  const DISCLAIMER_HTML = `
    <div style="font-size:12px;line-height:1.65;color:var(--text-sub);display:grid;gap:8px">
      <div style="font-weight:700;color:var(--text);font-size:13px">《籌碼追追追》使用者服務條款暨投資風險免責同意書</div>
      <p style="margin:0"><strong style="color:var(--text)">一、資料性質與來源說明：</strong>本系統（以下簡稱「本服務」）所呈現之台股即時／盤後股價、走勢圖、K 線、集保戶股權分散表、三大法人、官股與分點主力、資券當沖、基本面及財經新聞等資訊，係彙整自公開資訊平台（包括但不限於臺灣證券交易所 TWSE、證券櫃檯買賣中心 TPEx、臺灣集中保管結算所 TDCC、期交所 TAIFEX、公開資訊觀測站 MOPS 及各大財經資訊來源），僅供使用者作為數據查詢、學術研究與投資輔助參考之用。</p>
      <p style="margin:0"><strong style="color:var(--text)">二、資訊正確性與延遲免責：</strong>受限於網路傳輸、交易所或第三方資料源異動、系統維護與揭露時間差等因素，本服務所提供之各項數據與圖表<strong>容或有遺漏、延遲、中斷或錯誤之情形</strong>。本服務不對任何資訊之即時性、正確性、完整性或適用性作任何明示或默示之保證；所有正式公告與交易資訊，請務必以各官方公開網站（TWSE、TPEx、TDCC、MOPS 等）發布之原始資料為準。</p>
      <p style="margin:0"><strong style="color:var(--text)">三、非投資建議與盈虧自負：</strong>本服務所列之任何排行、指標、圖表與策略篩選結果，均<strong>不構成任何有價證券之買賣要約、招攬、推薦或投資建議</strong>，亦<strong>不保證、不擔保使用者之任何投資獲利或盈虧</strong>。金融市場投資具有高度風險，使用者應本於獨立判斷並審慎評估自身風險承受能力；<strong>凡因參考或使用本服務資訊所作之任何投資決策及其盈虧結果，概由使用者自行承擔全部責任</strong>，本服務及開發團隊不負任何法律責任或損害賠償責任。</p>
      <p style="margin:0"><strong style="color:var(--text)">四、帳號與合理使用：</strong>使用者完成註冊或使用 Google 帳號登入，即表示已充分審閱、理解並同意本同意書全部條款。帳號僅供個人合理查詢使用，禁止未經授權之惡意爬蟲、商業轉售或影響系統運作之行為。</p>
    </div>
  `;

  let gsiInitialized = false;
  let gsiRetryTimer = null;

  async function handleGoogleCredentialResponse(resp) {
    if (!resp?.credential) {
      showToast("Google 驗證未取得憑證，請再試一次");
      return;
    }
    try {
      saveJSON(DISCLAIMER_KEY, DISCLAIMER_VERSION);
      const res = await apiFetch("/auth/google", {
        method: "POST",
        body: JSON.stringify({ id_token: resp.credential, accepted_disclaimer: true })
      });
      setAuthSession(res.access_token, res.user);
      closeModal();
      showToast(`Google 登入成功：${res.user.display_name}（${res.user.is_vip ? "VIP" : "免費版"}）`);
      switchTab(state.tab);
    } catch (err) {
      const errEl = $("#auth-err");
      if (errEl) {
        errEl.textContent = `Google 登入失敗：${err.message}`;
        errEl.style.display = "block";
      }
      showToast(`Google 登入失敗：${err.message}`);
    }
  }

  const CLIENT_EMAIL_TYPOS = {
    "gamil.com": "gmail.com",
    "gnail.com": "gmail.com",
    "gmial.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gmail.con": "gmail.com",
    "gmail.co": "gmail.com",
    "yaho.com": "yahoo.com",
    "yaho.com.tw": "yahoo.com.tw",
    "yahoo.con": "yahoo.com",
    "hotmial.com": "hotmail.com",
    "outlok.com": "outlook.com",
    "iclod.com": "icloud.com"
  };

  const CLIENT_DISPOSABLE_DOMAINS = new Set([
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com",
    "temp-mail.org", "yopmail.com", "sharklasers.com", "trashmail.com",
    "throwawaymail.com", "getnada.com", "dispostable.com", "maildrop.cc",
    "fakeinbox.com", "example.com", "example.org", "example.net", "test.com"
  ]);

  function validateClientEmail(raw) {
    const email = String(raw || "").trim().toLowerCase();
    if (!email) return { ok: false, message: "請輸入電子信箱" };
    if (/\s/.test(email)) return { ok: false, message: "電子信箱不可包含空白字元" };
    if (email.length > 254 || (email.match(/@/g) || []).length !== 1) {
      return { ok: false, message: "電子信箱格式不正確，請確認包含單一「@」符號" };
    }
    const [local, domain] = email.split("@");
    if (!local || local.length > 64 || local.startsWith(".") || local.endsWith(".") || local.includes("..")) {
      return { ok: false, message: "信箱帳號名稱不合法（不可開頭/結尾或連續為點號）" };
    }
    if (!/^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+$/i.test(local)) {
      return { ok: false, message: "信箱帳號包含不合法字元，請重新輸入" };
    }
    if (!domain || !domain.includes(".") || domain.startsWith(".") || domain.endsWith(".") || domain.includes("..")) {
      return { ok: false, message: "信箱網域名稱不完整（例如需為 name@gmail.com）" };
    }
    const labels = domain.split(".");
    const tld = labels[labels.length - 1];
    if (tld.length < 2 || !/^[a-z]{2,24}$/i.test(tld)) {
      return { ok: false, message: `信箱網域結尾（.${tld}）不合法，請檢查是否拼錯` };
    }
    for (const lb of labels) {
      if (!lb || lb.length > 63 || lb.startsWith("-") || lb.endsWith("-") || !/^[a-z0-9-]+$/i.test(lb)) {
        return { ok: false, message: "信箱網域名稱包含不合法字元，請重新確認" };
      }
    }
    if (CLIENT_EMAIL_TYPOS[domain]) {
      return { ok: false, message: `信箱網域「${domain}」疑似拼錯，請問是否要輸入「${local}@${CLIENT_EMAIL_TYPOS[domain]}」？` };
    }
    if (CLIENT_DISPOSABLE_DOMAINS.has(domain)) {
      return { ok: false, message: "不支援臨時／拋棄式信箱，請改用常用真實電子信箱註冊" };
    }
    return { ok: true, email };
  }

  function openAuthModal(defaultMode = "login") {
    let mode = defaultMode;
    let agreed = Boolean(loadJSON(DISCLAIMER_KEY, "") === DISCLAIMER_VERSION && mode === "login");
    let pendingEmail = "";
    let verifyBanner = "";
    let resendRemain = 0;
    let resendTimer = null;

    const stopResendTimer = () => {
      if (resendTimer) {
        clearInterval(resendTimer);
        resendTimer = null;
      }
    };

    const startResendCooldown = (sec = 60) => {
      stopResendTimer();
      resendRemain = Math.max(0, Number(sec) || 0);
      const syncResendBtn = () => {
        const btn = $("#btn-auth-resend");
        if (!btn) {
          stopResendTimer();
          return;
        }
        if (resendRemain > 0) {
          btn.disabled = true;
          btn.style.opacity = "0.55";
          btn.textContent = `重新寄送驗證碼（${resendRemain}s）`;
        } else {
          btn.disabled = false;
          btn.style.opacity = "1";
          btn.textContent = "重新寄送 6 位數驗證碼";
          stopResendTimer();
        }
      };
      syncResendBtn();
      if (resendRemain > 0) {
        resendTimer = setInterval(() => {
          resendRemain -= 1;
          syncResendBtn();
        }, 1000);
      }
    };

    const draw = () => {
      clearTimeout(gsiRetryTimer);
      stopResendTimer();

      if (mode === "verify") {
        openModal("信箱驗證｜啟用帳號", `
          <div style="display:grid;gap:12px">
            <div style="background:rgba(223,186,118,0.12);border:1px solid rgba(223,186,118,0.4);border-radius:10px;padding:12px;font-size:13px;line-height:1.55">
              <div style="font-weight:700;color:var(--gold);margin-bottom:4px">✉️ 請至電子信箱收取 6 位數驗證碼</div>
              <div>驗證信已寄送至：<strong class="mono" style="color:var(--text)">${esc(pendingEmail)}</strong></div>
              <div class="sub" style="font-size:12px;margin-top:4px">${esc(verifyBanner || "請於 10 分鐘內輸入信中 6 位數驗證碼，完成驗證後即可正式登入使用。（若未看到請檢查垃圾郵件／促銷匣）")}</div>
            </div>

            <div style="display:grid;gap:6px">
              <label for="auth-otp-code" style="font-size:12px;color:var(--text-sub)">6 位數數字驗證碼</label>
              <input id="auth-otp-code" class="input mono" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="請輸入 6 位數驗證碼" style="text-align:center;font-size:24px;letter-spacing:8px;font-weight:700;padding:12px" />
            </div>

            <div id="auth-verify-err" class="up" style="font-size:12px;display:none;line-height:1.45"></div>
            <button id="btn-auth-verify-submit" class="btn-primary" style="padding:12px;font-size:15px;font-weight:700">確認驗證碼並啟用帳號</button>

            <div style="display:flex;gap:8px">
              <button id="btn-auth-resend" type="button" class="btn-ghost" style="flex:1;padding:10px;font-size:13px">重新寄送 6 位數驗證碼</button>
              <button id="btn-auth-back-reg" type="button" class="btn-ghost" style="padding:10px 12px;font-size:13px">更改信箱</button>
            </div>

            <div class="sub" style="font-size:11px;text-align:center">提示：改用 Google 帳號登入可免收驗證碼立即使用</div>
          </div>
        `);

        const otpInput = $("#auth-otp-code");
        const verifyErr = $("#auth-verify-err");
        const verifyBtn = $("#btn-auth-verify-submit");
        const resendBtn = $("#btn-auth-resend");
        const backBtn = $("#btn-auth-back-reg");

        if (otpInput) {
          otpInput.oninput = () => {
            otpInput.value = otpInput.value.replace(/\D/g, "").slice(0, 6);
            if (verifyErr) verifyErr.style.display = "none";
          };
          setTimeout(() => otpInput.focus(), 80);
        }

        const submitOtp = async () => {
          const code = (otpInput?.value || "").replace(/\D/g, "").trim();
          if (verifyErr) verifyErr.style.display = "none";
          if (!/^\d{6}$/.test(code)) {
            if (verifyErr) {
              verifyErr.textContent = "請輸入信箱收到的完整 6 位數數字驗證碼";
              verifyErr.style.display = "block";
            }
            showToast("請輸入 6 位數驗證碼");
            return;
          }
          if (verifyBtn) {
            verifyBtn.disabled = true;
            verifyBtn.textContent = "驗證中...";
          }
          try {
            const res = await apiFetch("/auth/verify-email", {
              method: "POST",
              body: JSON.stringify({ email: pendingEmail, code })
            });
            stopResendTimer();
            setAuthSession(res.access_token, res.user);
            closeModal();
            showToast(`✅ 信箱驗證成功！歡迎 ${res.user.display_name}（免費版已啟用）`);
            switchTab(state.tab);
          } catch (err) {
            if (verifyErr) {
              verifyErr.textContent = err.message || "驗證失敗，請確認驗證碼是否正確";
              verifyErr.style.display = "block";
            }
          } finally {
            if (verifyBtn && document.body.contains(verifyBtn)) {
              verifyBtn.disabled = false;
              verifyBtn.textContent = "確認驗證碼並啟用帳號";
            }
          }
        };

        if (verifyBtn) verifyBtn.onclick = submitOtp;
        if (otpInput) {
          otpInput.onkeydown = (ev) => {
            if (ev.key === "Enter") submitOtp();
          };
        }

        if (resendBtn) {
          resendBtn.onclick = async () => {
            if (resendRemain > 0) return;
            if (verifyErr) verifyErr.style.display = "none";
            resendBtn.disabled = true;
            resendBtn.textContent = "寄送中...";
            try {
              const res = await apiFetch("/auth/resend-verification", {
                method: "POST",
                body: JSON.stringify({ email: pendingEmail })
              });
              showToast(res.message || "已重新寄送驗證碼至您的信箱");
              startResendCooldown(res.resend_cooldown_seconds || 60);
            } catch (err) {
              if (verifyErr) {
                verifyErr.textContent = err.message || "重新寄送失敗";
                verifyErr.style.display = "block";
              }
              resendBtn.disabled = false;
              resendBtn.textContent = "重新寄送 6 位數驗證碼";
            }
          };
        }

        if (backBtn) {
          backBtn.onclick = () => {
            stopResendTimer();
            mode = "register";
            draw();
          };
        }

        if (resendRemain > 0) startResendCooldown(resendRemain);
        return;
      }

      const requireConsent = mode === "register" || !agreed;
      openModal(mode === "register" ? "首次註冊《籌碼追追追》" : "登入《籌碼追追追》", `
        <div style="display:grid;gap:10px">
          <div class="seg-bar">
            <button class="seg-btn ${mode === "login" ? "active" : ""}" data-auth-m="login">會員登入</button>
            <button class="seg-btn ${mode === "register" ? "active" : ""}" data-auth-m="register">第一次註冊</button>
          </div>
          <div style="background:rgba(245,181,46,0.1);border:1px solid rgba(245,181,46,0.3);border-radius:10px;padding:8px 10px;font-size:11px;line-height:1.45">
            🎁 免費註冊即享：5 檔台股權值股看盤、個人專屬到價通知、即時分時／K 線與 16 項挖寶排行。<span class="sub">（Email 註冊需收信箱驗證碼才可啟用；Google 登入免驗證碼）</span>
          </div>

          <div id="auth-disclaimer-box" style="background:var(--bg-elevated);border:1px solid var(--border);border-radius:10px;padding:10px;max-height:140px;overflow-y:auto;-webkit-overflow-scrolling:touch">
            ${DISCLAIMER_HTML}
          </div>
          <label id="auth-agree-wrap" for="auth-agree-disclaimer" style="display:flex;align-items:flex-start;gap:8px;font-size:12px;line-height:1.45;cursor:pointer;padding:8px 10px;border-radius:8px;background:${agreed ? "rgba(34,197,94,0.12)" : "rgba(239,68,68,0.1)"};border:1px solid ${agreed ? "rgba(34,197,94,0.45)" : "rgba(239,68,68,0.4)"}">
            <input id="auth-agree-disclaimer" type="checkbox" ${agreed ? "checked" : ""} style="margin-top:2px;width:18px;height:18px;flex-shrink:0;accent-color:#22c55e" />
            <span>我已詳閱並完全同意上述<strong>《使用者服務條款暨投資風險免責同意書》</strong>，了解本系統僅供數據查詢與參考、容或有資訊誤差，不擔保任何投資盈虧，願<strong>自負投資盈虧責任</strong>。</span>
          </label>

          <div style="display:flex;align-items:center;gap:8px;margin:2px 0">
            <div style="flex:1;height:1px;background:var(--border)"></div>
            <span class="sub" style="font-size:11px">使用 Google 帳號快速登入（免收驗證碼）</span>
            <div style="flex:1;height:1px;background:var(--border)"></div>
          </div>

          <div id="google-signin-wrap" style="position:relative;display:flex;flex-direction:column;align-items:center;min-height:44px">
            <div id="google-signin-slot" style="display:flex;justify-content:center;width:100%;min-height:42px;opacity:${agreed ? "1" : "0.45"};transition:opacity 0.15s">
              <button id="btn-google-fallback" type="button" class="btn-ghost" style="width:100%;padding:10px;font-weight:700">G 載入 Google 登入元件中...</button>
            </div>
            <button id="google-consent-gate" type="button" style="${agreed ? "display:none;pointer-events:none" : "display:flex"};position:absolute;inset:0;width:100%;height:100%;align-items:center;justify-content:center;background:rgba(11,15,23,0.45);border:1px dashed rgba(245,181,46,0.7);border-radius:8px;color:#fff;font-size:12px;font-weight:700;cursor:pointer;z-index:2">
              ☑️ 請先勾選上方免責同意書以點選 Google 登入
            </button>
          </div>

          <div style="display:flex;align-items:center;gap:8px;margin:2px 0">
            <div style="flex:1;height:1px;background:var(--border)"></div>
            <span class="sub" style="font-size:11px">或使用 Email 帳號${mode === "register" ? "註冊（需收驗證碼）" : "登入"}</span>
            <div style="flex:1;height:1px;background:var(--border)"></div>
          </div>

          ${mode === "register" ? `<input id="auth-name" class="input" placeholder="顯示暱稱（選填）" />` : ""}
          <input id="auth-email" class="input" type="email" autocomplete="email" value="${esc(pendingEmail)}" placeholder="電子信箱（例如 name@gmail.com）" />
          <div id="auth-email-hint" class="up" style="font-size:11px;display:none;margin-top:-6px;line-height:1.4"></div>
          <input id="auth-pass" class="input" type="password" autocomplete="${mode === "register" ? "new-password" : "current-password"}" placeholder="密碼（至少 6 碼）" />
          <div id="auth-err" class="up" style="font-size:12px;display:none;line-height:1.45"></div>
          <button id="auth-submit" class="btn-primary" style="${mode === "register" && !agreed ? "opacity:0.55" : ""}">${mode === "register" ? "同意條款並寄送驗證碼" : "登入帳號"}</button>

          <button id="btn-guest-continue" class="gold-link" style="padding:4px 0;font-size:12px;color:var(--text-sub)">先以免費訪客身分體驗</button>
        </div>
      `);

      $("#modal-body").querySelectorAll("[data-auth-m]").forEach((b) => {
        b.onclick = () => { mode = b.dataset.authM; draw(); };
      });
      $("#btn-guest-continue").onclick = () => {
        clearTimeout(gsiRetryTimer);
        stopResendTimer();
        sessionStorage.setItem("chip_guest_ok", "1");
        closeModal();
      };

      const emailInput = $("#auth-email");
      const emailHint = $("#auth-email-hint");
      const checkEmailLive = (showWhenEmpty = false) => {
        if (!emailInput || !emailHint) return { ok: true };
        const raw = emailInput.value.trim();
        if (!raw && !showWhenEmpty) {
          emailHint.style.display = "none";
          emailInput.style.borderColor = "";
          return { ok: false, message: "請輸入電子信箱" };
        }
        const v = validateClientEmail(raw);
        if (!v.ok) {
          emailHint.textContent = `⚠️ ${v.message}`;
          emailHint.style.display = "block";
          emailInput.style.borderColor = "var(--up)";
        } else {
          emailHint.style.display = "none";
          emailInput.style.borderColor = "rgba(34,197,94,0.6)";
        }
        return v;
      };
      if (emailInput) {
        emailInput.onblur = () => checkEmailLive(false);
        emailInput.oninput = () => {
          if (emailHint && emailHint.style.display === "block") checkEmailLive(false);
        };
      }

      const syncConsentVisual = () => {
        const wrap = $("#auth-agree-wrap");
        if (wrap) {
          wrap.style.background = agreed ? "rgba(34,197,94,0.12)" : "rgba(239,68,68,0.1)";
          wrap.style.borderColor = agreed ? "rgba(34,197,94,0.45)" : "rgba(239,68,68,0.4)";
        }
        const slot = $("#google-signin-slot");
        if (slot) slot.style.opacity = agreed ? "1" : "0.45";
        const gate = $("#google-consent-gate");
        if (gate) {
          gate.style.display = agreed ? "none" : "flex";
          gate.style.pointerEvents = agreed ? "none" : "auto";
        }
        const subBtn = $("#auth-submit");
        if (subBtn && mode === "register") subBtn.style.opacity = agreed ? "1" : "0.55";
        const errEl = $("#auth-err");
        if (agreed && errEl) errEl.style.display = "none";
      };

      const gateBtn = $("#google-consent-gate");
      if (gateBtn) {
        gateBtn.onclick = () => {
          const errEl = $("#auth-err");
          if (errEl) {
            errEl.textContent = "使用 Google 帳號登入前，請先勾選上方《投資風險免責同意書》";
            errEl.style.display = "block";
          }
          $("#auth-agree-wrap")?.scrollIntoView?.({ behavior: "smooth", block: "center" });
          showToast("請先勾選上方免責同意書，即可點選 Google 登入");
        };
      }

      // 始終預先掛載官方 Google 登入按鈕（自動等待 /auth/config 與 gsi/client 就緒，絕不因勾選同意書重複 initialize 導致按鈕失效）
      const mountGoogleButton = async (attempt = 0) => {
        const slot = $("#google-signin-slot");
        if (!slot) return;
        if (!auth.googleClientId && attempt === 0) {
          try {
            const cfg = await apiFetch("/auth/config");
            auth.googleEnabled = Boolean(cfg.google_enabled);
            auth.googleClientId = cfg.google_client_id || "";
          } catch { }
        }
        if (!document.body.contains(slot)) return;

        if (!auth.googleEnabled || !auth.googleClientId) {
          slot.innerHTML = `<button id="btn-google-fallback" type="button" class="btn-ghost" style="width:100%;padding:10px;font-weight:700">G 使用 Google 帳號登入</button>`;
          $("#btn-google-fallback").onclick = () => {
            showToast("伺服器尚未設定 CHIP_GOOGLE_CLIENT_ID，請先使用 Email 註冊或登入");
          };
          return;
        }

        if (!window.google?.accounts?.id) {
          if (attempt < 24) {
            gsiRetryTimer = setTimeout(() => mountGoogleButton(attempt + 1), 250);
          } else {
            slot.innerHTML = `<button id="btn-google-fallback" type="button" class="btn-ghost" style="width:100%;padding:10px;font-weight:700">G 重新載入 Google 登入</button>`;
            $("#btn-google-fallback").onclick = () => {
              showToast("Google 登入元件載入逾時，請檢查網路或關閉廣告阻擋後重試");
              mountGoogleButton(0);
            };
          }
          return;
        }

        try {
          if (!gsiInitialized) {
            window.google.accounts.id.initialize({
              client_id: auth.googleClientId,
              callback: handleGoogleCredentialResponse
            });
            gsiInitialized = true;
          }
          slot.innerHTML = "";
          const btnWidth = Math.min(300, Math.max(220, Math.floor(slot.clientWidth || 280)));
          window.google.accounts.id.renderButton(slot, {
            theme: "filled_black",
            size: "large",
            width: btnWidth,
            text: "continue_with"
          });
        } catch (err) {
          slot.innerHTML = `<button id="btn-google-fallback" type="button" class="btn-ghost" style="width:100%;padding:10px;font-weight:700">G 使用 Google 帳號登入</button>`;
          $("#btn-google-fallback").onclick = () => {
            try { window.google.accounts.id.prompt(); } catch { }
            showToast(`Google 登入初始化異常：${err?.message || "請重整頁面"}`);
          };
        }
      };

      const agreeCb = $("#auth-agree-disclaimer");
      if (agreeCb) {
        const onConsentToggle = () => {
          agreed = Boolean(agreeCb.checked);
          if (agreed) saveJSON(DISCLAIMER_KEY, DISCLAIMER_VERSION);
          syncConsentVisual();
        };
        agreeCb.onchange = onConsentToggle;
        agreeCb.oninput = onConsentToggle;
      }

      $("#auth-submit").onclick = async () => {
        const rawEmail = ($("#auth-email")?.value || "").trim();
        const password = $("#auth-pass")?.value || "";
        const display_name = ($("#auth-name")?.value || "").trim();
        const errEl = $("#auth-err");
        const submitBtn = $("#auth-submit");
        errEl.style.display = "none";

        const ev = checkEmailLive(true);
        if (!ev.ok) {
          errEl.textContent = ev.message;
          errEl.style.display = "block";
          showToast(ev.message);
          $("#auth-email")?.focus();
          return;
        }
        const email = ev.email;

        if (password.length < 6) {
          errEl.textContent = "密碼長度至少需要 6 個字元";
          errEl.style.display = "block";
          showToast("密碼至少 6 碼");
          return;
        }
        if ((mode === "register" || requireConsent) && !agreed) {
          errEl.textContent = "請先詳閱並勾選同意《使用者服務條款暨投資風險免責同意書》";
          errEl.style.display = "block";
          showToast("請先勾選同意免責同意書");
          return;
        }

        const origLabel = submitBtn?.textContent || "";
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = mode === "register" ? "驗證信寄送中..." : "登入中...";
        }
        try {
          if (agreed) saveJSON(DISCLAIMER_KEY, DISCLAIMER_VERSION);
          const ep = mode === "register" ? "/auth/register" : "/auth/login";
          const res = await apiFetch(ep, {
            method: "POST",
            body: JSON.stringify({ email, password, display_name, accepted_disclaimer: agreed })
          });
          if (res.requires_email_verification) {
            pendingEmail = res.email || email;
            verifyBanner = res.message || `已寄送 6 位數驗證碼至 ${pendingEmail}，請至信箱查收並於 10 分鐘內完成驗證`;
            resendRemain = Number(res.resend_cooldown_seconds || 60);
            mode = "verify";
            showToast("✉️ 驗證碼已寄出，請至信箱查收");
            draw();
            return;
          }
          setAuthSession(res.access_token, res.user);
          closeModal();
          showToast(`歡迎 ${res.user.display_name}！（免費版已啟用）`);
          switchTab(state.tab);
        } catch (err) {
          const msg = String(err?.message || "登入失敗");
          if (msg.startsWith("EMAIL_NOT_VERIFIED:")) {
            pendingEmail = email;
            verifyBanner = msg.replace(/^EMAIL_NOT_VERIFIED:/, "").trim() || "此信箱尚未完成驗證，請輸入信箱收到的 6 位數驗證碼或點「重新寄送驗證碼」";
            resendRemain = 0;
            mode = "verify";
            showToast("請先完成信箱 6 位數驗證碼驗證");
            draw();
            return;
          }
          errEl.textContent = msg;
          errEl.style.display = "block";
        } finally {
          if (submitBtn && document.body.contains(submitBtn)) {
            submitBtn.disabled = false;
            submitBtn.textContent = origLabel;
          }
        }
      };

      syncConsentVisual();
      mountGoogleButton(0);
    };
    draw();
  }

  /**
   * 批次即時動態報價更新（鉅亨網即時主引擎＋TWSE MIS 輔助，盤中每 5 秒自動刷新，背景絕不中斷排程）
   */
  async function pollLiveQuotes() {
    if (document.hidden) {
      clearTimeout(liveTickerTimer);
      liveTickerTimer = setTimeout(pollLiveQuotes, 10000);
      return;
    }
    const ids = new Set();
    if (state.activeStockId) ids.add(state.activeStockId);
    // 優先收集目前畫面上所有可見的 [data-live-price] 個股（完整涵蓋自選、行情貢獻點數、熱門股、挖寶、個股！）
    document.querySelectorAll("[data-live-price]").forEach((el) => {
      const sid = el.dataset.livePrice;
      if (sid) ids.add(sid);
    });
    const activeGrp = state.groups[Math.min(state.selectedGroupIdx, state.groups.length - 1)];
    if (activeGrp) activeGrp.stockIds.forEach((s) => ids.add(s));
    if (state.ranking.data?.items) {
      state.ranking.data.items.slice(0, 50).forEach((x) => ids.add(x.stock_id));
    }
    if (state.strategy.result?.items) {
      state.strategy.result.items.slice(0, 20).forEach((x) => ids.add(x.stock_id));
    }
    const idParam = Array.from(ids).slice(0, 50).join(",");
    try {
      const res = await fetch(`${API}/quotes/batch?ids=${encodeURIComponent(idParam)}&_t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const batch = await res.json();
      const prevOpen = lastMarketOpen;
      lastMarketOpen = Boolean(batch.is_market_open);
      const liveDate = batch.taiex?.trade_date || "";

      // 偵測「剛開盤 (08:59→09:00)」或「跨新交易日」：立即清除昨日殘留縮圖與盤後快取，絕不顯示昨日舊線圖！
      if ((!prevOpen && lastMarketOpen) || (liveDate && lastLiveTradeDate && liveDate !== lastLiveTradeDate)) {
        Object.keys(liveSparklines).forEach((k) => delete liveSparklines[k]);
        Object.keys(liveSparkMeta).forEach((k) => delete liveSparkMeta[k]);
        Object.keys(swrMem).forEach((k) => {
          if (k.startsWith("/market/") || k.startsWith("/rankings") || k.startsWith("/stocks")) delete swrMem[k];
        });
        saveJSON(SWR_KEY, swrMem);
        lastSparkRefreshAt = 0;
      }
      if (liveDate) lastLiveTradeDate = liveDate;

      // 1. 更新頂部大盤膠囊、首頁大盤卡片（含即時成交額億元）與記憶體大盤總覽
      if (batch.taiex && batch.taiex.price > 0) {
        const tx = batch.taiex;
        liveMarket.taiex = tx;
        liveMarket.updatedTime = tx.updated_time || batch.server_time || "";
        if (state.ranking.overview) {
          state.ranking.overview.taiex_close = tx.price;
          state.ranking.overview.taiex_change = tx.change;
          state.ranking.overview.taiex_change_pct = tx.change_pct;
          if (tx.volume_billion > 0) state.ranking.overview.taiex_volume_billion = tx.volume_billion;
        }
        const up = tx.change >= 0;
        const pill = $("#btn-market-pill");
        if (pill) {
          pill.innerHTML = `${lastMarketOpen ? '<span class="live-dot"></span>' : ""}大盤 ${up ? "▲" : "▼"}${Math.abs(tx.change).toFixed(2)}`;
          pill.classList.toggle("down-pill", !up);
        }
        const txEl = $("#live-taiex-close");
        if (txEl) {
          txEl.textContent = tx.price.toFixed(2);
          txEl.className = `mono ${colorCls(tx.change)}`;
        }
        const txChg = $("#live-taiex-chg");
        if (txChg) {
          txChg.textContent = `${fmtSigned(tx.change)} (${fmtSigned(tx.change_pct, 2, "%")})`;
          txChg.className = `mono ${colorCls(tx.change)}`;
        }
        const txVol = $("#live-taiex-vol");
        if (txVol && tx.volume_billion > 0) {
          txVol.textContent = `${tx.volume_billion.toFixed(1)}億`;
        }
        const dtTag = $("#live-market-date");
        if (dtTag) {
          const hm = (tx.updated_time || "").split(" ")[1]?.slice(0, 5) || "";
          dtTag.innerHTML = lastMarketOpen
            ? `<span class="live-dot"></span>盤中 ${hm}`
            : (tx.trade_date || "");
        }
      }
      if (batch.tpex && batch.tpex.price > 0) {
        const tp = batch.tpex;
        liveMarket.tpex = tp;
        if (state.ranking.overview) {
          state.ranking.overview.tpex_close = tp.price;
          state.ranking.overview.tpex_change = tp.change;
          state.ranking.overview.tpex_change_pct = tp.change_pct;
          if (tp.volume_billion > 0) state.ranking.overview.tpex_volume_billion = tp.volume_billion;
        }
        const tpEl = $("#live-tpex-close");
        if (tpEl) {
          tpEl.textContent = tp.price.toFixed(2);
          tpEl.className = `mono ${colorCls(tp.change)}`;
        }
        const tpChg = $("#live-tpex-chg");
        if (tpChg) {
          tpChg.textContent = `${fmtSigned(tp.change)} (${fmtSigned(tp.change_pct, 2, "%")})`;
          tpChg.className = `mono ${colorCls(tp.change)}`;
        }
        const tpVol = $("#live-tpex-vol");
        if (tpVol && tp.volume_billion > 0) {
          tpVol.textContent = `${tp.volume_billion.toFixed(1)}億`;
        }
      }

      // 2. 局部更新畫面上所有個股價格、漲跌兩行、迷你日K棒與紅綠分界走勢縮圖末點
      const quotes = batch.quotes || {};
      Object.entries(quotes).forEach(([sid, q]) => {
        const prev = liveQuotes[sid];
        const flashCls = prev && q.price !== prev.price ? (q.price > prev.price ? "tick-up" : "tick-down") : "";
        liveQuotes[sid] = q;

        document.querySelectorAll(`[data-live-price="${sid}"]`).forEach((el) => {
          el.innerHTML = fmtPriceBox(q.price, q.change_pct);
          if (flashCls) {
            el.classList.remove("tick-up", "tick-down");
            void el.offsetWidth;
            el.classList.add(flashCls);
          }
        });
        document.querySelectorAll(`[data-live-chg="${sid}"]`).forEach((el) => {
          const dec = q.price >= 500 ? 1 : 2;
          el.textContent = el.dataset.liveFmt === "pct"
            ? fmtSigned(q.change_pct, 2, "%")
            : `${fmtSigned(q.change, dec)} (${fmtSigned(q.change_pct, 2, "%")})`;
          el.className = `mono ${colorCls(q.change)}`;
        });
        document.querySelectorAll(`[data-live-chg-lines="${sid}"]`).forEach((el) => {
          const dec = q.price >= 500 ? 1 : 2;
          const tri = q.change > 0.0001 ? "▲" : (q.change < -0.0001 ? "▼" : "—");
          const cls = colorCls(q.change);
          el.innerHTML = `<div class="wl-chg-main mono ${cls}">${tri} ${Math.abs(q.change).toFixed(dec)}</div><div class="wl-chg-pct mono ${cls}">${fmtSigned(q.change_pct, 2, "%")}</div>`;
        });
        document.querySelectorAll(`[data-live-kbar="${sid}"]`).forEach((el) => {
          el.innerHTML = renderMiniKBarSVG(q.open || q.price, q.high || q.price, q.low || q.price, q.price, q.prev_close || q.price);
        });
        document.querySelectorAll(`[data-live-vol="${sid}"]`).forEach((el) => {
          if (q.volume > 0) el.textContent = `總量 ${q.volume.toLocaleString()}張`;
        });
        // 盤中即時更新走勢縮圖末點
        if (lastMarketOpen && liveSparklines[sid]?.length >= 2 && q.price > 0) {
          const pts = liveSparklines[sid];
          if (pts[pts.length - 1] !== q.price) {
            pts[pts.length - 1] = q.price;
            const prevC = q.prev_close || pts[0];
            document.querySelectorAll(`[data-live-spark="${sid}"]`).forEach((el) => {
              const sw = Number(el.dataset.sw || 66), sh = Number(el.dataset.sh || 34);
              el.innerHTML = renderSparklineSVG(pts, q.change >= 0, prevC, sw, sh);
            });
          }
        }
      });

      // 盤中每 35 秒同步重拉一次完整 1 分線縮圖，讓盤中走勢縮圖持續繪製最新波形
      if (lastMarketOpen && Date.now() - lastSparkRefreshAt > 35000) {
        lastSparkRefreshAt = Date.now();
        const visibleIds = Array.from(document.querySelectorAll("[data-live-spark]")).map((el) => ({ stock_id: el.dataset.liveSpark }));
        if (visibleIds.length) loadLiveSparklines(visibleIds, true);
      }

      // 2.5 盤中即時比對本機快取的到價通知，命中時直接發送 Web Push / Telegram / LINE 推播
      if (state.settings.alerts?.length && Object.keys(quotes).length) {
        const dayKey = new Date().toISOString().slice(0, 10);
        for (const rule of state.settings.alerts) {
          if (!rule.is_enabled) continue;
          const q = quotes[rule.stock_id];
          if (!q || !q.price) continue;
          const dedupKey = `${dayKey}:${rule.id}`;
          if (triggeredAlertsToday.has(dedupKey)) continue;
          let reason = "";
          if (rule.alert_type === "price_above" && q.price >= rule.threshold_value) {
            reason = `突破 ${rule.threshold_value}（現價 ${q.price}）`;
          } else if (rule.alert_type === "price_below" && q.price <= rule.threshold_value) {
            reason = `跌破 ${rule.threshold_value}（現價 ${q.price}）`;
          }
          if (reason) {
            triggeredAlertsToday.add(dedupKey);
            const title = `到價警示：${rule.stock_name || rule.stock_id} (${rule.stock_id})`;
            showToast(`🔔 ${title} ${reason}`);
            if (pushConfig.web_push_enabled && "Notification" in window && Notification.permission === "granted") {
              try { new Notification(title, { body: reason, icon: "/app/icons/icon-192.png" }); } catch { }
            }
            if (auth.token && (pushConfig.telegram_bot_token || pushConfig.line_channel_access_token || pushConfig.webhook_url)) {
              fetch(`${API}/alerts/test-push`, {
                method: "POST",
                headers: { "Content-Type": "application/json", Authorization: `Bearer ${auth.token}` },
                body: JSON.stringify({ ...pushConfig, title, body: reason })
              }).catch(() => { });
            }
          }
        }
      }

      // 3. 盤中自動安排下一次 5 秒更新（盤後改為 60 秒低頻檢查）
      clearTimeout(liveTickerTimer);
      liveTickerTimer = setTimeout(pollLiveQuotes, lastMarketOpen ? 5000 : 60000);
    } catch {
      clearTimeout(liveTickerTimer);
      liveTickerTimer = setTimeout(pollLiveQuotes, 15000);
    }
  }

  function applyThemeAndVIP() {
    document.body.classList.toggle("light-theme", state.theme === "light");
    const banner = $("#freemium-banner");
    const showBanner = !state.isVIP && auth.permissions.free_show_banner !== false;
    banner.classList.toggle("hidden", !showBanner);
    const maxG = Number(auth.permissions.free_watchlist_max_groups || 2);
    const span = banner.querySelector("span");
    if (span) span.textContent = `👑 籌碼追追追免費版：${maxG} 組自選群組・即時分時/K線免費看`;
  }

  function canAccessDetailSection(sec) {
    if (state.isVIP || auth.user?.is_super_admin) return true;
    const p = auth.permissions || DEFAULT_PERMS;
    if (sec === "intraday" || sec === "kline") return p.free_intraday_kline !== false;
    if (sec === "major") return p.free_major_weekly !== false;
    if (sec === "broker_daily" || sec === "broker_mf") return p.free_broker_reports !== false;
    if (sec === "inst" || sec === "margin" || sec === "day_trade" || sec === "sbl" || sec === "dist") return p.free_inst_margin !== false;
    if (sec === "revenue" || sec === "earnings" || sec === "dividend" || sec === "fundamental") return p.free_fundamentals !== false;
    return true;
  }

  function promptWatchlistUpgrade() {
    if (!auth.user) {
      showToast("免費訪客僅提供 5 檔權值股瀏覽，請先登入或升級 VIP 解鎖自建自選股");
      openAuthModal("register");
      return;
    }
    openModal("🔒 自建與編輯自選股（VIP 專屬功能）", `
      <div style="display:grid;gap:12px;font-size:13px;line-height:1.6">
        <div class="card" style="background:rgba(245,181,46,0.1);border-color:rgba(245,181,46,0.4)">
          <div class="gold" style="font-weight:700;margin-bottom:4px">免費版自選股使用說明</div>
          <div>免費會員預設可查看 <strong>台股五大權值股</strong>（2330 台積電、2317 鴻海、2454 聯發科、2308 台達電、2881 富邦金）即時走勢與籌碼分析，<strong>不支援新增、刪除或自建自選分類</strong>。</div>
        </div>
        <div>升級 <strong>VIP 會員</strong>（或由管理員審批核准）後即可解鎖：</div>
        <ul style="margin:0;padding-left:18px;display:grid;gap:4px;color:var(--text-sub)">
          <li>無限組自訂自選分類（依庫存／波段／產業自由分群）</li>
          <li>各頁點擊星星自由加入指定分類、拖曳排序與跨裝置雲端同步</li>
          <li>完整 VIP 多因子策略模型與無廣告介面</li>
        </ul>
        <button id="btn-wl-upg-ok" type="button" class="btn-primary">我知道了</button>
      </div>
    `);
    const okBtn = $("#btn-wl-upg-ok");
    if (okBtn) okBtn.onclick = closeModal;
  }

  function openWatchlistPickerModal(sid, name = "", onChange = null) {
    if (!canEditWatchlist()) {
      promptWatchlistUpgrade();
      return;
    }
    state.groups = normalizeGroups(state.groups);
    const titleLabel = name ? `${name} (${sid})` : sid;
    const drawPicker = () => {
      const canAddNew = state.isVIP || auth.user?.is_super_admin || state.groups.length < Number(auth.permissions.free_watchlist_max_groups || 2);
      openModal(`加入自選分類｜${titleLabel}`, `
        <div style="display:grid;gap:8px">
          <div class="sub" style="font-size:12px">請選擇要存入（或移出）的自選分類清單（可複選）：</div>
          ${state.groups.map((g, idx) => {
        const included = g.stockIds.includes(sid);
        return `
              <button type="button" class="card" data-pick-wl-idx="${idx}" style="display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px;text-align:left;cursor:pointer;border:1px solid ${included ? "rgba(245,181,46,0.65)" : "var(--border)"};background:${included ? "rgba(245,181,46,0.12)" : "var(--bg-elevated)"}">
                <div style="min-width:0;flex:1">
                  <div style="font-size:14px;font-weight:700;color:var(--text)">${esc(g.name)}</div>
                  <div class="sub" style="font-size:11px;margin-top:2px">${esc(g.category || "自訂")}・目前 ${g.stockIds.length} 檔</div>
                </div>
                <span style="font-size:12px;font-weight:700;flex-shrink:0;color:${included ? "var(--gold)" : "var(--text-sub)"}">${included ? "★ 已加入" : "＋ 存入此分類"}</span>
              </button>
            `;
      }).join("")}
          <div style="display:flex;gap:8px;margin-top:4px;padding-top:8px;border-top:1px solid var(--border)">
            <input id="wl-picker-new-name" class="input" style="flex:1;padding:8px 10px;font-size:13px" placeholder="${canAddNew ? "輸入新分類名稱並立即存入..." : "免費版已達分類上限"}" ${canAddNew ? "" : "disabled"} />
            <button id="wl-picker-create" type="button" class="btn-ghost" style="flex-shrink:0;font-weight:700;padding:8px 12px" ${canAddNew ? "" : "disabled"}>＋ 新增</button>
          </div>
          <button id="wl-picker-done" type="button" class="btn-primary" style="margin-top:2px">完成</button>
        </div>
      `);

      $("#modal-body").querySelectorAll("[data-pick-wl-idx]").forEach((btn) => {
        btn.onclick = () => {
          const idx = Number(btn.dataset.pickWlIdx);
          const grp = state.groups[idx];
          if (!grp) return;
          if (grp.stockIds.includes(sid)) {
            grp.stockIds = grp.stockIds.filter((id) => id !== sid);
            showToast(`已自「${grp.name}」移出：${name || sid}`);
          } else {
            grp.stockIds.push(sid);
            state.selectedGroupIdx = idx;
            showToast(`✅ 已存入「${grp.name}」：${name || sid}`);
          }
          syncWatchlistToCloud();
          if (typeof onChange === "function") onChange(isWatched(sid));
          drawPicker();
        };
      });

      const createBtn = $("#wl-picker-create");
      if (createBtn) {
        createBtn.onclick = () => {
          const newName = ($("#wl-picker-new-name")?.value || "").trim();
          if (!newName) { showToast("請先輸入新分類名稱"); return; }
          const maxFree = Number(auth.permissions.free_watchlist_max_groups || 2);
          if (!state.isVIP && !auth.user?.is_super_admin && state.groups.length >= maxFree) {
            showToast(`免費版最多可建 ${maxFree} 組自選分類`);
            return;
          }
          state.groups.push({ id: `g${Date.now()}`, name: newName, category: "自訂", stockIds: [sid] });
          state.selectedGroupIdx = state.groups.length - 1;
          syncWatchlistToCloud();
          showToast(`✅ 已建立「${newName}」並存入 ${name || sid}`);
          if (typeof onChange === "function") onChange(isWatched(sid));
          drawPicker();
        };
      }

      const doneBtn = $("#wl-picker-done");
      if (doneBtn) doneBtn.onclick = closeModal;
    };
    drawPicker();
  }

  function openStock(sid, section = "kline", listContext = null) {
    if (state.tab !== "detail") {
      state.prevTab = state.tab;
      state.prevScrollY = window.scrollY || 0;
    }
    state.activeStockId = sid;
    state.detailSection = section;
    if (Array.isArray(listContext) && listContext.length) {
      state.navStockList = listContext;
    } else if (!state.navStockList.includes(sid)) {
      state.navStockList = [sid, ...state.navStockList.slice(0, 29)];
    }
    switchTab("detail");
  }

  function closeDetailAndGoBack() {
    const backTab = state.prevTab && state.prevTab !== "detail" ? state.prevTab : "ranking";
    const restoreY = state.prevScrollY || 0;
    switchTab(backTab);
    setTimeout(() => { try { window.scrollTo(0, restoreY); } catch { } }, 60);
  }

  function openQuickAlertModal(sid, sname, curP = 0) {
    if (!auth.token) {
      showToast("請先登入會員即可設定個人專屬到價通知");
      openAuthModal("login");
      return;
    }
    const sugUp = curP > 0 ? (curP * 1.03).toFixed(curP >= 500 ? 0 : 1) : "";
    openModal(`快速設定通知｜${sname || sid} (${sid})`, `
      <div style="display:grid;gap:12px">
        <div class="sub mono" style="font-size:13.5px">最新參考價：${curP > 0 ? curP.toFixed(2) : "-"}</div>
        <select id="qal-type" class="select">
          <option value="price_above">股價突破</option>
          <option value="price_below">股價跌破</option>
          <option value="major_chip_jump">大戶單週增持 %</option>
        </select>
        <input id="qal-val" class="input" type="number" step="0.1" value="${sugUp}" placeholder="輸入觸發價格或 %" />
        <button id="qal-save" class="btn-primary">儲存通知規則</button>
      </div>
    `);
    $("#qal-save").onclick = async () => {
      const threshold_value = Number($("#qal-val").value);
      if (!threshold_value) return;
      await apiFetch("/alerts", {
        method: "POST",
        body: JSON.stringify({ stock_id: sid, stock_name: sname || sid, alert_type: $("#qal-type").value, threshold_value })
      });
      try { state.settings.alerts = await apiFetch("/alerts"); } catch { }
      closeModal();
      showToast(`已設定 ${sname || sid} 通知：${threshold_value}`);
    };
  }

  /**
   * 通用左滑加入自選列手勢綁定（不干擾垂直捲動，滑出單顆「+ 自選」金底按鈕）
   */
  function bindBoardSwipeRows(container) {
    if (!container) return;
    let moved = false;
    container.querySelectorAll(".board-swipe-row").forEach((row) => {
      let sx = 0, sy = 0, tracking = false;
      row.addEventListener("touchstart", (e) => {
        if (!e.touches?.length) return;
        sx = e.touches[0].clientX;
        sy = e.touches[0].clientY;
        tracking = true;
        moved = false;
      }, { passive: true });
      row.addEventListener("touchmove", (e) => {
        if (!tracking || !e.touches?.length) return;
        const dx = e.touches[0].clientX - sx;
        const dy = e.touches[0].clientY - sy;
        if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 16) {
          moved = true;
          if (dx < -24) {
            container.querySelectorAll(".board-swipe-row.swiped").forEach((r) => { if (r !== row) r.classList.remove("swiped"); });
            row.classList.add("swiped");
          } else if (dx > 20) {
            row.classList.remove("swiped");
          }
        }
      }, { passive: true });
      row.addEventListener("touchend", () => { tracking = false; }, { passive: true });
      const inner = row.querySelector(".board-row");
      if (inner) {
        inner.dataset.swipeGuard = "1";
        inner.addEventListener("click", (e) => {
          if (moved) { moved = false; e.stopImmediatePropagation(); return; }
          if (row.classList.contains("swiped")) {
            row.classList.remove("swiped");
            e.stopImmediatePropagation();
          }
        }, true);
      }
    });
    container.querySelectorAll("[data-swipe-watch]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const row = btn.closest(".board-swipe-row");
        if (row) row.classList.remove("swiped");
        openWatchlistPickerModal(btn.dataset.swipeWatch, btn.dataset.stockName);
      };
    });
  }

  /**
   * 類股表現熱力圖：7 段紅綠漸深色盤 ＋ Squarified Treemap 面積版面演算法
   */
  function heatmapBgColor(pct) {
    if (pct >= 1.0) return "#5f2329";
    if (pct >= 0.5) return "#8f333a";
    if (pct > 0.05) return "#c73d47";
    if (pct >= -0.05) return "#4a4b4d";
    if (pct > -0.5) return "#53a36d";
    if (pct > -1.0) return "#37744c";
    return "#285038";
  }

  function layoutSquarifiedTreemap(items, W, H) {
    const valid = items.filter((x) => (x.market_cap_yi || 0) > 0);
    if (!valid.length || W <= 0 || H <= 0) return [];
    const totalVal = valid.reduce((a, b) => a + b.market_cap_yi, 0);
    const totalArea = W * H;
    const nodes = valid.map((x) => ({ item: x, area: (x.market_cap_yi / totalVal) * totalArea }));

    const rects = [];
    let x = 0, y = 0, w = W, h = H;
    let remaining = [...nodes];

    const worstAspect = (row, sideLen) => {
      if (!row.length || sideLen <= 0) return Infinity;
      const sum = row.reduce((a, b) => a + b.area, 0);
      const maxA = Math.max(...row.map((r) => r.area));
      const minA = Math.min(...row.map((r) => r.area));
      const s2 = sideLen * sideLen;
      return Math.max((s2 * maxA) / (sum * sum), (sum * sum) / Math.max(1e-6, s2 * minA));
    };

    const placeRow = (row) => {
      const sum = row.reduce((a, b) => a + b.area, 0);
      if (w >= h) {
        const colW = sum / Math.max(1, h);
        let cy = y;
        row.forEach((n) => {
          const rh = n.area / Math.max(1, colW);
          rects.push({ item: n.item, x, y: cy, w: colW, h: rh });
          cy += rh;
        });
        x += colW;
        w = Math.max(0, w - colW);
      } else {
        const rowH = sum / Math.max(1, w);
        let cx = x;
        row.forEach((n) => {
          const rw = n.area / Math.max(1, rowH);
          rects.push({ item: n.item, x: cx, y, w: rw, h: rowH });
          cx += rw;
        });
        y += rowH;
        h = Math.max(0, h - rowH);
      }
    };

    while (remaining.length) {
      const side = Math.min(w, h);
      const row = [remaining.shift()];
      while (remaining.length) {
        const next = remaining[0];
        if (worstAspect([...row, next], side) <= worstAspect(row, side)) {
          row.push(remaining.shift());
        } else {
          break;
        }
      }
      placeRow(row);
    }
    return rects;
  }

  function openModal(title, html) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    $("#modal-backdrop").classList.remove("hidden");
  }
  function closeModal() {
    $("#modal-backdrop").classList.add("hidden");
  }

  let sparkClipUid = 0;

  /**
   * 迷你當日 K 棒圖示（比照《籌碼大股東》自選股最左側：紅漲／綠跌實體與上下影線）
   */
  function renderMiniKBarSVG(open, high, low, close, prevClose = 0) {
    const o = Number(open || close || 0);
    const c = Number(close || o || 0);
    const h = Math.max(Number(high || Math.max(o, c)), o, c);
    const l = Math.min(Number(low || Math.min(o, c)), o, c);
    const isUp = prevClose > 0 ? c >= prevClose : c >= o;
    const col = c === prevClose && c === o ? "#94a3b8" : (isUp ? "#ef4444" : "#22c55e");
    const H = 36, W = 12, pad = 3;
    const span = Math.max(0.01, h - l);
    const yOf = (v) => pad + (1 - (v - l) / span) * (H - pad * 2);
    const yH = yOf(h), yL = yOf(l);
    const yTop = Math.min(yOf(o), yOf(c));
    const bodyH = Math.max(2.5, Math.abs(yOf(o) - yOf(c)));
    return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="flex-shrink:0"><line x1="6" y1="${yH.toFixed(1)}" x2="6" y2="${yL.toFixed(1)}" stroke="${col}" stroke-width="1.6" stroke-linecap="round"/><rect x="2.5" y="${yTop.toFixed(1)}" width="7" height="${bodyH.toFixed(1)}" rx="1" fill="${col}"/></svg>`;
  }

  /**
   * 高精細「昨收紅綠雙色分界」即時走勢縮圖（比照《籌碼大股東》截圖）：
   * 透過 SVG clipPath 以昨收水平參考線切分：高於昨收繪製紅色折線＋微紅漸層，低於昨收繪製綠色折線＋微綠漸層！
   */
  function renderSparklineSVG(values, isUp, prevClose = 0, w = 96, h = 42) {
    if (!values || values.length < 2) {
      return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><line x1="2" y1="${(h / 2).toFixed(1)}" x2="${w - 2}" y2="${(h / 2).toFixed(1)}" stroke="rgba(148,163,184,0.45)" stroke-width="1"/></svg>`;
    }
    const baseVal = prevClose > 0 ? prevClose : values[0];
    const allV = [...values, baseVal];
    const min = Math.min(...allV), max = Math.max(...allV);
    const span = Math.max(0.01, max - min);
    const padY = 3;
    const yOf = (v) => padY + (1 - (v - min) / span) * (h - padY * 2);
    const pts = values.map((v, i) => `${((i / (values.length - 1)) * (w - 4) + 2).toFixed(1)},${yOf(v).toFixed(1)}`);
    const yBase = Math.max(padY, Math.min(h - padY, yOf(baseVal)));
    const firstX = pts[0].split(",")[0];
    const lastX = pts[pts.length - 1].split(",")[0];
    const polyStr = pts.join(" ");
    const areaStr = `${firstX},${yBase.toFixed(1)} ${polyStr} ${lastX},${yBase.toFixed(1)}`;
    const uid = ++sparkClipUid;

    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" style="display:block;overflow:visible">
        <defs>
          <clipPath id="sp-up-${uid}"><rect x="0" y="0" width="${w}" height="${yBase.toFixed(1)}" /></clipPath>
          <clipPath id="sp-dn-${uid}"><rect x="0" y="${yBase.toFixed(1)}" width="${w}" height="${Math.max(0, h - yBase).toFixed(1)}" /></clipPath>
          <linearGradient id="sp-gu-${uid}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#ef4444" stop-opacity="0.22"/>
            <stop offset="100%" stop-color="#ef4444" stop-opacity="0.02"/>
          </linearGradient>
          <linearGradient id="sp-gd-${uid}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#22c55e" stop-opacity="0.02"/>
            <stop offset="100%" stop-color="#22c55e" stop-opacity="0.22"/>
          </linearGradient>
        </defs>
        <line x1="1" y1="${yBase.toFixed(1)}" x2="${w - 1}" y2="${yBase.toFixed(1)}" stroke="rgba(148,163,184,0.52)" stroke-width="0.9" />
        <g clip-path="url(#sp-up-${uid})">
          <polygon fill="url(#sp-gu-${uid})" points="${areaStr}" />
          <polyline fill="none" stroke="#ef4444" stroke-width="1.45" stroke-linejoin="round" points="${polyStr}" />
        </g>
        <g clip-path="url(#sp-dn-${uid})">
          <polygon fill="url(#sp-gd-${uid})" points="${areaStr}" />
          <polyline fill="none" stroke="#22c55e" stroke-width="1.45" stroke-linejoin="round" points="${polyStr}" />
        </g>
      </svg>`;
  }

  let activeSparkController = null;
  let sparkBatchTimer = null;
  let sparkObserver = null;
  let sparkQueuedIds = new Set();

  function applySparklinesMap(map, metaMap, itemsRef = []) {
    Object.entries(metaMap || {}).forEach(([sid, m]) => { liveSparkMeta[sid] = m; });
    Object.entries(map || {}).forEach(([sid, pts]) => {
      if (!Array.isArray(pts) || pts.length < 2) return;
      liveSparklines[sid] = pts;
      const item = itemsRef.find((x) => x.stock_id === sid) || stocksMap[sid];
      const lq = liveQuotes[sid];
      const m = liveSparkMeta[sid];
      const prevC = lq?.prev_close || item?.prev_close || (item ? (item.price - item.change) : pts[0]);
      const isUp = (lq ? lq.change : (item?.change ?? (pts[pts.length - 1] - prevC))) >= 0;
      document.querySelectorAll(`[data-live-spark="${sid}"]`).forEach((el) => {
        const sw = Number(el.dataset.sw || 78), sh = Number(el.dataset.sh || 36);
        el.innerHTML = renderSparklineSVG(pts, isUp, prevC, sw, sh);
      });
      if (m) {
        document.querySelectorAll(`[data-live-kbar="${sid}"]`).forEach((el) => {
          el.innerHTML = renderMiniKBarSVG(lq?.open || m.open, lq?.high || m.high, lq?.low || m.low, lq?.price || m.close, prevC);
        });
      }
    });
  }

  async function fetchSparklineChunk(ids, itemsRef = []) {
    const chunk = Array.from(new Set(ids)).slice(0, 10);
    if (!chunk.length) return;
    if (activeSparkController) {
      try { activeSparkController.abort(); } catch { }
    }
    const ctrl = new AbortController();
    activeSparkController = ctrl;
    try {
      const res = await fetch(`${API}/quotes/sparklines?ids=${encodeURIComponent(chunk.join(","))}`, {
        cache: "no-store",
        signal: ctrl.signal
      });
      if (!res.ok) return;
      const body = await res.json();
      applySparklinesMap(body.sparklines || {}, body.meta || {}, itemsRef);
    } catch { }
  }

  /**
   * 可視區優先懶載入即時走勢縮圖（徹底杜絕一次轟炸 50 檔塞爆 0.1 CPU 伺服器 20 秒！）：
   * 1) 延遲 180ms 讓主清單與即時報價優先完成，先僅抓取首屏前 10 檔
   * 2) 其餘標的透過 IntersectionObserver 在使用者捲動到可視區域時才分批補抓（每次 <= 10 檔）
   */
  function loadLiveSparklines(items, forceRefresh = false) {
    if (sparkObserver) {
      try { sparkObserver.disconnect(); } catch { }
      sparkObserver = null;
    }
    clearTimeout(sparkBatchTimer);
    sparkQueuedIds.clear();
    if (!items || !items.length) return;

    const needed = Array.from(new Set(
      items
        .filter((it) => it?.stock_id && (forceRefresh || !liveSparklines[it.stock_id]?.length))
        .map((it) => it.stock_id)
    ));
    if (!needed.length) return;

    const firstBatch = needed.slice(0, 10);
    sparkBatchTimer = setTimeout(() => {
      fetchSparklineChunk(firstBatch, items);
    }, 180);

    // 捲動可視區懶載入其餘縮圖
    const restSet = new Set(needed.slice(10));
    if (restSet.size && "IntersectionObserver" in window) {
      let lazyTimer = null;
      sparkObserver = new IntersectionObserver((entries) => {
        entries.forEach((en) => {
          if (!en.isIntersecting) return;
          const sid = en.target?.dataset?.liveSpark;
          if (sid && restSet.has(sid) && !liveSparklines[sid]?.length) {
            sparkQueuedIds.add(sid);
            restSet.delete(sid);
            sparkObserver?.unobserve(en.target);
          }
        });
        if (sparkQueuedIds.size) {
          clearTimeout(lazyTimer);
          lazyTimer = setTimeout(() => {
            const batch = Array.from(sparkQueuedIds).slice(0, 10);
            batch.forEach((id) => sparkQueuedIds.delete(id));
            if (batch.length) fetchSparklineChunk(batch, items);
          }, 220);
        }
      }, { rootMargin: "160px 0px" });

      document.querySelectorAll("[data-live-spark]").forEach((el) => {
        const sid = el.dataset.liveSpark;
        if (sid && restSet.has(sid)) sparkObserver.observe(el);
      });
    }
  }

  // 更新頂部常駐大盤膠囊（優先使用即時鉅亨網／TWSE MIS，不被盤後舊快取覆蓋）
  async function refreshMarketPill() {
    try {
      const o = await apiFetch("/market/overview", { cache: "no-store" });
      if (liveMarket.taiex && liveMarket.taiex.price > 0) {
        o.taiex_close = liveMarket.taiex.price;
        o.taiex_change = liveMarket.taiex.change;
        o.taiex_change_pct = liveMarket.taiex.change_pct;
        if (liveMarket.taiex.volume_billion > 0) o.taiex_volume_billion = liveMarket.taiex.volume_billion;
      }
      if (liveMarket.tpex && liveMarket.tpex.price > 0) {
        o.tpex_close = liveMarket.tpex.price;
        o.tpex_change = liveMarket.tpex.change;
        o.tpex_change_pct = liveMarket.tpex.change_pct;
        if (liveMarket.tpex.volume_billion > 0) o.tpex_volume_billion = liveMarket.tpex.volume_billion;
      }
      state.ranking.overview = o;
      const pill = $("#btn-market-pill");
      const up = o.taiex_change >= 0;
      pill.innerHTML = `${lastMarketOpen ? '<span class="live-dot"></span>' : ""}大盤 ${up ? "▲" : "▼"}${Math.abs(o.taiex_change).toFixed(2)}`;
      pill.classList.toggle("down-pill", !up);
    } catch { }
  }

  /**
   * 圖形化大盤／櫃買即時走勢與籌碼視覺儀表彈窗（取代純文字卡片）
   */
  function showMarketDetailModal(initialIndex = "TAIEX") {
    const o = state.ranking.overview;
    if (!o) { showToast("大盤資料載入中..."); return; }
    let activeIdx = (typeof initialIndex === "string" && initialIndex.toUpperCase() === "TPEX") ? "TPEx" : "TAIEX";

    const renderBiBar = (label, val, maxAbs, suffix) => {
      const pct = Math.min(50, (Math.abs(val) / Math.max(1, maxAbs)) * 50);
      const isPos = val >= 0;
      return `
        <div class="mkt-bar-row">
          <span class="sub" style="font-weight:600">${label}</span>
          <div class="mkt-bi-track">
            <div class="mkt-bi-mid"></div>
            <div class="${isPos ? "mkt-bi-pos" : "mkt-bi-neg"}" style="width:${pct.toFixed(1)}%"></div>
          </div>
          <strong class="mono ${colorCls(val)}" style="text-align:right;font-size:13px">${fmtSigned(val, Math.abs(val) >= 100 ? 0 : 1, suffix)}</strong>
        </div>`;
    };

    const totalStocks = Math.max(1, (o.advancing_count || 0) + (o.unchanged_count || 0) + (o.declining_count || 0));
    const upPct = ((o.advancing_count || 0) / totalStocks) * 100;
    const flatPct = ((o.unchanged_count || 0) / totalStocks) * 100;
    const maxInst = Math.max(50, Math.abs(o.foreign_net_billion), Math.abs(o.trust_net_billion), Math.abs(o.dealer_net_billion));

    const mountBody = () => {
      openModal(`大盤即時走勢與籌碼總覽`, `
        <div class="seg-bar" style="margin-bottom:10px">
          <button class="seg-btn ${activeIdx === "TAIEX" ? "active" : ""}" data-mkt-idx="TAIEX">加權指數 (TAIEX)</button>
          <button class="seg-btn ${activeIdx === "TPEx" ? "active" : ""}" data-mkt-idx="TPEx">櫃買指數 (TPEx)</button>
        </div>
        <div id="mkt-live-header" class="card" style="margin-bottom:10px;padding:12px">
          <div style="display:flex;justify-content:space-between;align-items:baseline">
            <strong style="font-size:16px">${activeIdx === "TPEx" ? "櫃買指數" : "加權指數"}</strong>
            <span class="sub mono" style="font-size:12px">${o.trade_date}</span>
          </div>
          <div class="sub" style="font-size:12px;margin-top:4px">載入即時走勢圖中...</div>
        </div>
        <div class="card" style="padding:10px 8px;margin-bottom:10px">
          <div id="mkt-intraday-info" class="mono" style="font-size:11.5px;margin-bottom:6px;min-height:16px;color:var(--text-sub)">觸控拖曳走勢圖可檢視各分鐘點數</div>
          <div id="mkt-intraday-chart" style="min-height:236px"><div class="loading-box" style="padding:36px 10px"><div class="spinner"></div>載入盤中即時走勢圖...</div></div>
        </div>
        <div class="mkt-bar-card" style="margin-bottom:10px">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong style="font-size:13.5px">漲跌家數分佈</strong>
            <span class="sub mono" style="font-size:11.5px">共 ${totalStocks} 檔</span>
          </div>
          <div class="ratio-bar" style="height:12px;margin-bottom:2px">
            <div class="ratio-up" style="width:${upPct.toFixed(1)}%"></div>
            <div class="ratio-flat" style="width:${flatPct.toFixed(1)}%"></div>
            <div class="ratio-down" style="flex:1"></div>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:13px;font-weight:700" class="mono">
            <span class="up">上漲 ${o.advancing_count} (${upPct.toFixed(0)}%)</span>
            <span class="sub">平盤 ${o.unchanged_count}</span>
            <span class="down">下跌 ${o.declining_count}</span>
          </div>
        </div>
        <div class="mkt-bar-card" style="margin-bottom:10px">
          <strong style="font-size:13.5px">三大法人買賣超（億元）</strong>
          ${renderBiBar("外資", o.foreign_net_billion, maxInst, "億")}
          ${renderBiBar("投信", o.trust_net_billion, maxInst, "億")}
          ${renderBiBar("自營商", o.dealer_net_billion, maxInst, "億")}
        </div>
        <div class="mkt-bar-card">
          <strong style="font-size:13.5px">融資融券與期貨籌碼儀表</strong>
          ${renderBiBar("融資增減", o.margin_change_billion, Math.max(30, Math.abs(o.margin_change_billion)), "億")}
          ${renderBiBar("外資期貨", o.tx_foreign_oi_net, Math.max(40000, Math.abs(o.tx_foreign_oi_net)), "口")}
          ${renderBiBar("散戶小台", o.mtx_retail_ratio_pct, Math.max(30, Math.abs(o.mtx_retail_ratio_pct)), "%")}
          <div style="display:flex;justify-content:space-between;font-size:12px;padding-top:4px;border-top:1px solid var(--border)" class="sub mono">
            <span>融資餘額 ${o.margin_balance_billion.toFixed(1)} 億</span>
            <span>融券 ${Number(o.short_balance_lots || 0).toLocaleString()} 張 (${fmtSigned(o.short_change_lots || 0, 0)})</span>
          </div>
        </div>
      `);

      $("#modal-body").querySelectorAll("[data-mkt-idx]").forEach((btn) => {
        btn.onclick = () => {
          activeIdx = btn.dataset.mktIdx;
          mountBody();
        };
      });

      fetch(`${API}/market/intraday?index=${encodeURIComponent(activeIdx)}&_t=${Date.now()}`, { cache: "no-store" })
        .then((res) => res.json())
        .then((data) => {
          const hdrEl = $("#mkt-live-header");
          const chartEl = $("#mkt-intraday-chart");
          const infoEl = $("#mkt-intraday-info");
          if (!hdrEl || !chartEl) return;
          const q = data.quote || {};
          const cls = colorCls(q.change || 0);
          const tri = (q.change || 0) >= 0 ? "▲" : "▼";
          const hm = (q.updated_time || "").split(" ")[1]?.slice(0, 5) || "";
          hdrEl.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px">
              <div style="display:flex;align-items:baseline;gap:8px">
                <strong class="mono ${cls}" style="font-size:26px">${Number(q.price || 0).toFixed(2)}</strong>
                <span class="mono ${cls}" style="font-size:14px;font-weight:700">${tri} ${Math.abs(q.change || 0).toFixed(2)} (${fmtSigned(q.change_pct || 0, 2, "%")})</span>
              </div>
              <span class="sub mono" style="font-size:11.5px">${data.is_market_open ? `<span class="live-dot"></span>盤中 ${hm}` : (q.trade_date || o.trade_date)}</span>
            </div>
            <div class="grid-3 mono" style="margin-top:8px;font-size:12px;border-top:1px solid var(--border);padding-top:7px">
              <div><span class="sub">開 </span><strong>${Number(q.open || 0).toFixed(1)}</strong></div>
              <div><span class="sub">高 </span><strong class="up">${Number(q.high || 0).toFixed(1)}</strong></div>
              <div><span class="sub">低 </span><strong class="down">${Number(q.low || 0).toFixed(1)}</strong></div>
              <div><span class="sub">昨收 </span><strong>${Number(q.prev_close || 0).toFixed(1)}</strong></div>
              <div style="grid-column:span 2"><span class="sub">成交金額 </span><strong class="gold">${Number(q.volume_billion || 0).toFixed(1)} 億元</strong></div>
            </div>
          `;
          if (window.ChipCharts) {
            window.ChipCharts.mountIntradayChart(chartEl, data, infoEl);
          }
        })
        .catch(() => {
          const chartEl = $("#mkt-intraday-chart");
          if (chartEl) chartEl.innerHTML = '<div class="loading-box" style="padding:24px">無法載入即時走勢圖，請稍後再試</div>';
        });
    };

    mountBody();
  }

  // ==================== 1. 自選股（比照《籌碼大股東》大字＋迷你日K＋紅綠分界精細走勢縮圖） ====================

  async function renderWatchlist(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "自選股";
    const main = $("#main-content");
    const editable = canEditWatchlist();
    if (!editable) {
      state.groups = FREE_BLUECHIP_GROUPS();
      state.selectedGroupIdx = 0;
    } else {
      state.groups = normalizeGroups(state.groups);
      if (state.selectedGroupIdx < 0 || state.selectedGroupIdx >= state.groups.length) {
        state.selectedGroupIdx = 0;
      }
    }
    const grp = state.groups[state.selectedGroupIdx];
    const renderView = () => {
      if (mySeq !== tabRenderSeq || state.tab !== "watchlist") return;
      try {
        const groupTabs = state.groups.map((g, idx) => `
          <button class="u-tab-btn ${idx === state.selectedGroupIdx ? "active" : ""}" data-group-idx="${idx}">${esc(g.name)}</button>
        `).join("");

        // 依欄位排序自選清單（預設維持使用者自訂順位）
        const orderedIds = [...(grp?.stockIds || [])];
        if (state.watchlistSort.key) {
          const dir = state.watchlistSort.dir === "asc" ? 1 : -1;
          orderedIds.sort((a, b) => {
            const sa = stocksMap[a], sb = stocksMap[b];
            const la = liveQuotes[a], lb = liveQuotes[b];
            if (state.watchlistSort.key === "stock") return a.localeCompare(b) * dir;
            if (state.watchlistSort.key === "price") return ((la?.price ?? sa?.price ?? 0) - (lb?.price ?? sb?.price ?? 0)) * dir;
            if (state.watchlistSort.key === "pct") return ((la?.change_pct ?? sa?.change_pct ?? 0) - (lb?.change_pct ?? sb?.change_pct ?? 0)) * dir;
            return 0;
          });
        }

        const rowsHtml = orderedIds.length ? orderedIds.map((sid) => {
          const s = stocksMap[sid];
          if (!s) return "";
          const lq = liveQuotes[sid];
          const sm = liveSparkMeta[sid];
          const dispPrice = lq ? lq.price : s.price;
          const dispChg = lq ? lq.change : s.change;
          const dispPct = lq ? lq.change_pct : s.change_pct;
          const prevC = lq?.prev_close || (dispPrice - dispChg);
          const openP = lq?.open || sm?.open || prevC || dispPrice;
          const highP = lq?.high || sm?.high || Math.max(openP, dispPrice);
          const lowP = lq?.low || sm?.low || Math.min(openP, dispPrice);
          const dec = dispPrice >= 500 ? 1 : 2;
          const tri = dispChg > 0.0001 ? "▲" : (dispChg < -0.0001 ? "▼" : "—");
          const cCls = colorCls(dispChg);
          const sparkPts = liveSparklines[sid] || s.sparkline || [];
          const fund = s.fundamental;

          if (state.showFundamentals) {
            return `
            <div class="wl-swipe-row" data-swipe-sid="${s.stock_id}">
              <div class="swipe-actions">
                <button class="swipe-act-btn swipe-act-alert" data-sw-alert="${s.stock_id}" data-stock-name="${esc(s.name)}" data-cur-price="${dispPrice}"><span>🔔</span><span>通知</span></button>
                ${editable ? `<button class="swipe-act-btn swipe-act-del" data-sw-del="${s.stock_id}" data-stock-name="${esc(s.name)}"><span>✕</span><span>移除</span></button>` : ""}
              </div>
              <div class="wl-row-inner" style="display:block" data-open-stock="${s.stock_id}">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
                  <div>
                    <div class="wl-name">${esc(s.name)}</div>
                    <div class="wl-code mono">${s.stock_id} ${marketBadge(s.market)}</div>
                  </div>
                  <div style="text-align:right">
                    <div class="wl-col-price mono" style="padding:0" data-live-price="${s.stock_id}">${fmtPriceBox(dispPrice, dispPct)}</div>
                    <div class="mono ${cCls}" style="font-size:13px;font-weight:700" data-live-chg="${s.stock_id}">${tri} ${Math.abs(dispChg).toFixed(dec)} (${fmtSigned(dispPct, 2, "%")})</div>
                  </div>
                </div>
                ${fund ? `
                <div class="grid-3">
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">單月營收</div><div class="mono" style="font-size:13px;font-weight:700">${fund.monthly_revenue_million.toFixed(0)}M</div></div>
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">毛利率</div><div class="mono" style="font-size:13px;font-weight:700">${fund.gross_margin_pct.toFixed(1)}%</div></div>
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">營益率</div><div class="mono" style="font-size:13px;font-weight:700">${fund.operating_margin_pct.toFixed(1)}%</div></div>
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">淨利率</div><div class="mono" style="font-size:13px;font-weight:700">${fund.net_margin_pct.toFixed(1)}%</div></div>
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">ROE</div><div class="mono" style="font-size:13px;font-weight:700">${fund.roe_pct.toFixed(1)}%</div></div>
                  <div class="card" style="padding:6px 8px;border-radius:8px"><div class="sub" style="font-size:11px">EPS</div><div class="mono" style="font-size:13px;font-weight:700">${Number(fund.eps || 0).toFixed(2)}</div></div>
                </div>` : '<div class="sub" style="font-size:12px">基本面同步中</div>'}
              </div>
            </div>`;
          }

          return `
          <div class="wl-swipe-row" data-swipe-sid="${s.stock_id}">
            <div class="swipe-actions">
              <button class="swipe-act-btn swipe-act-alert" data-sw-alert="${s.stock_id}" data-stock-name="${esc(s.name)}" data-cur-price="${dispPrice}"><span>🔔</span><span>通知</span></button>
              ${editable ? `<button class="swipe-act-btn swipe-act-del" data-sw-del="${s.stock_id}" data-stock-name="${esc(s.name)}"><span>✕</span><span>移除</span></button>` : ""}
            </div>
            <div class="wl-row-inner" data-open-stock="${s.stock_id}">
              <div class="wl-col-stock">
                <div data-live-kbar="${s.stock_id}">${renderMiniKBarSVG(openP, highP, lowP, dispPrice, prevC)}</div>
                <div style="min-width:0">
                  <div class="wl-name">${esc(s.name)}</div>
                  <div class="wl-code mono">${s.stock_id}</div>
                </div>
              </div>
              <div class="wl-col-price mono" data-live-price="${s.stock_id}">${fmtPriceBox(dispPrice, dispPct)}</div>
              <div class="wl-col-chg" data-live-chg-lines="${s.stock_id}">
                <div class="wl-chg-main mono ${cCls}">${tri} ${Math.abs(dispChg).toFixed(dec)}</div>
                <div class="wl-chg-pct mono ${cCls}">${fmtSigned(dispPct, 2, "%")}</div>
              </div>
              <div class="wl-col-spark" data-live-spark="${s.stock_id}" data-sw="98" data-sh="42">
                ${renderSparklineSVG(sparkPts, dispChg >= 0, prevC, 98, 42)}
              </div>
            </div>
          </div>`;
        }).join("") : `<div class="loading-box">此群組尚無自選股，請點上方「+ 搜股加入」或至挖寶排行點星號加入。</div>`;

        const sortArrow = (k) => (state.watchlistSort.key === k ? (state.watchlistSort.dir === "asc" ? "▲" : "▼") : "↕");

        main.innerHTML = `
        <div class="u-tab-bar" style="justify-content:space-between;padding-right:6px">
          <div class="h-scroll" style="flex:1;gap:2px">${groupTabs}</div>
          <div style="display:flex;align-items:center;gap:2px;flex-shrink:0">
            ${editable ? `
              <button id="btn-wl-search-add" class="icon-btn" style="color:var(--gold);font-size:20px" title="搜股加入自選">＋</button>
              <button id="btn-add-group" class="icon-btn" style="font-size:15px" title="新增自選分類">📁</button>
              <button id="btn-edit-group" class="icon-btn" style="font-size:16px" title="編輯自選清單">✎</button>
            ` : `
              <button id="btn-wl-locked-tip" class="gold-link" style="padding:6px 8px;font-size:13px">🔒 VIP</button>
            `}
          </div>
        </div>
        ${!editable ? `
          <div id="wl-readonly-banner" style="padding:8px 14px;border-bottom:1px solid var(--border);background:var(--gold-soft);font-size:12.5px;color:var(--text-sub);cursor:pointer;display:flex;justify-content:space-between;align-items:center">
            <span>🔒 免費版唯讀：預設台股五大權值股</span>
            <span class="gold" style="font-weight:700">升級 VIP 編修 ›</span>
          </div>
        ` : ""}
        <div class="wl-table-header">
          <button class="wl-sort-btn ${state.watchlistSort.key === "stock" ? "active" : ""}" data-wl-sort="stock">股票 <span style="font-size:10px">${sortArrow("stock")}</span></button>
          <button class="wl-sort-btn ${state.watchlistSort.key === "price" ? "active" : ""}" style="justify-content:flex-end;padding-right:6px" data-wl-sort="price">股價 <span style="font-size:10px">${sortArrow("price")}</span></button>
          <button class="wl-sort-btn ${state.watchlistSort.key === "pct" ? "active" : ""}" style="justify-content:flex-end;padding-right:8px" data-wl-sort="pct">漲跌幅 <span style="font-size:10px">${sortArrow("pct")}</span></button>
          <button class="wl-sort-btn" style="justify-content:flex-end;color:${state.showFundamentals ? "var(--gold)" : "var(--text-sub)"}" id="btn-wl-toggle-mode">${state.showFundamentals ? "基本面 ⇄" : "走勢 ⇄"}</button>
        </div>
        <div>${rowsHtml}</div>
      `;

        // 綁定自選卡片 iOS 左滑手勢（不干擾上下捲動，點擊空白處自動收合）
        let swipedMoved = false;
        main.querySelectorAll(".wl-swipe-row").forEach((row) => {
          let sx = 0, sy = 0, tracking = false;
          row.addEventListener("touchstart", (e) => {
            if (!e.touches?.length) return;
            sx = e.touches[0].clientX;
            sy = e.touches[0].clientY;
            tracking = true;
            swipedMoved = false;
          }, { passive: true });
          row.addEventListener("touchmove", (e) => {
            if (!tracking || !e.touches?.length) return;
            const dx = e.touches[0].clientX - sx;
            const dy = e.touches[0].clientY - sy;
            if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 18) {
              swipedMoved = true;
              if (dx < -28) {
                main.querySelectorAll(".wl-swipe-row.swiped,.wl-swipe-row.swiped-one").forEach((r) => { if (r !== row) r.classList.remove("swiped", "swiped-one"); });
                const btnCnt = row.querySelectorAll(".swipe-act-btn").length;
                row.classList.add(btnCnt <= 1 ? "swiped-one" : "swiped");
              } else if (dx > 24) {
                row.classList.remove("swiped", "swiped-one");
              }
            }
          }, { passive: true });
          row.addEventListener("touchend", () => { tracking = false; }, { passive: true });
        });

        main.querySelectorAll("[data-group-idx]").forEach((b) => { b.onclick = () => { state.selectedGroupIdx = Number(b.dataset.groupIdx); renderWatchlist(mySeq); }; });
        main.querySelectorAll("[data-wl-sort]").forEach((b) => {
          b.onclick = () => {
            const k = b.dataset.wlSort;
            if (state.watchlistSort.key === k) {
              if (state.watchlistSort.dir === "desc") state.watchlistSort.dir = "asc";
              else state.watchlistSort.key = null;
            } else {
              state.watchlistSort = { key: k, dir: "desc" };
            }
            renderView();
          };
        });
        const btnToggleMode = $("#btn-wl-toggle-mode");
        if (btnToggleMode) btnToggleMode.onclick = () => { state.showFundamentals = !state.showFundamentals; renderView(); };
        main.querySelectorAll("[data-open-stock]").forEach((c) => {
          c.onclick = () => {
            const parentRow = c.closest(".wl-swipe-row");
            if (swipedMoved) { swipedMoved = false; return; }
            if (parentRow && (parentRow.classList.contains("swiped") || parentRow.classList.contains("swiped-one"))) {
              parentRow.classList.remove("swiped", "swiped-one");
              return;
            }
            openStock(c.dataset.openStock, "intraday", orderedIds);
          };
        });
        main.querySelectorAll("[data-sw-alert]").forEach((b) => {
          b.onclick = (e) => {
            e.stopPropagation();
            if (!auth.token) {
              showToast("請先登入會員即可設定個人專屬到價通知");
              openAuthModal("login");
              return;
            }
            const sid = b.dataset.swAlert, sname = b.dataset.stockName, curP = Number(b.dataset.curPrice || 0);
            const sugUp = curP > 0 ? (curP * 1.03).toFixed(curP >= 500 ? 0 : 1) : "";
            openModal(`快速設定通知：${sname}(${sid})`, `
            <div style="display:grid;gap:10px">
              <div class="sub mono" style="font-size:12px">最新參考價：${curP > 0 ? curP.toFixed(2) : "-"}</div>
              <select id="qal-type" class="select"><option value="price_above">股價突破</option><option value="price_below">股價跌破</option><option value="major_chip_jump">大戶單週增持 %</option></select>
              <input id="qal-val" class="input" type="number" step="0.1" value="${sugUp}" placeholder="輸入觸發價格或 %" />
              <button id="qal-save" class="btn-primary">儲存通知規則</button>
            </div>
          `);
            $("#qal-save").onclick = async () => {
              const threshold_value = Number($("#qal-val").value);
              if (!threshold_value) return;
              await apiFetch("/alerts", { method: "POST", body: JSON.stringify({ stock_id: sid, stock_name: sname, alert_type: $("#qal-type").value, threshold_value }) });
              try { state.settings.alerts = await apiFetch("/alerts"); } catch { }
              closeModal();
              showToast(`已設定 ${sname} 通知：${threshold_value}`);
            };
          };
        });
        main.querySelectorAll("[data-sw-del]").forEach((b) => {
          b.onclick = (e) => {
            e.stopPropagation();
            const sid = b.dataset.swDel, sname = b.dataset.stockName;
            grp.stockIds = grp.stockIds.filter((x) => x !== sid);
            syncWatchlistToCloud();
            showToast(`已移出自選：${sname || sid}`);
            renderView();
          };
        });
        main.querySelectorAll("[data-edit-thr]").forEach((b) => {
          b.onclick = (e) => {
            e.stopPropagation();
            const sid = b.dataset.editThr, sname = b.dataset.stockName, cur = getThr(sid).major;
            openModal(`${sname}(${sid}) 大股東門檻`, `
            <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">
              ${[100, 200, 400, 600, 800, 1000].map((lots) => `
                <button class="btn-ghost" style="padding:12px;font-weight:700;${cur === lots ? "border-color:var(--gold);color:var(--gold)" : ""}" data-pick-thr="${lots}">&gt;${lots}張</button>
              `).join("")}
            </div>
          `);
            $("#modal-body").querySelectorAll("[data-pick-thr]").forEach((btn) => {
              btn.onclick = () => { setThr(sid, { major: Number(btn.dataset.pickThr) }); closeModal(); renderWatchlist(); };
            });
          };
        });
        const btnWlLocked = $("#btn-wl-locked-tip");
        if (btnWlLocked) btnWlLocked.onclick = promptWatchlistUpgrade;
        const wlBanner = $("#wl-readonly-banner");
        if (wlBanner) wlBanner.onclick = promptWatchlistUpgrade;
        const btnWlSearchAdd = $("#btn-wl-search-add");
        if (btnWlSearchAdd) btnWlSearchAdd.onclick = () => openSearchModal();
        const btnAddGroup = $("#btn-add-group");
        if (btnAddGroup) btnAddGroup.onclick = () => {
          if (!canEditWatchlist()) { promptWatchlistUpgrade(); return; }
          const freeMax = Number(auth.permissions.free_watchlist_max_groups || 2);
          const limit = state.isVIP ? 99 : freeMax;
          if (state.groups.length >= limit) { showToast(`免費版上限 ${freeMax} 組群組（升級 VIP 可解鎖無限組）`); return; }
          openModal("新增自選群組", `
          <div style="display:grid;gap:10px">
            <input id="new-grp-name" class="input" placeholder="群組名稱（例：波段強勢股）" />
            <select id="new-grp-cat" class="select"><option>主題</option><option>產業</option><option>波段策略</option><option>持股狀態</option></select>
            <button id="confirm-add-grp" class="btn-primary">建立群組</button>
          </div>
        `);
          $("#confirm-add-grp").onclick = () => {
            const name = $("#new-grp-name").value.trim();
            if (!name) return;
            state.groups.push({ id: `g${Date.now()}`, name, category: $("#new-grp-cat").value, stockIds: [] });
            state.selectedGroupIdx = state.groups.length - 1;
            syncWatchlistToCloud();
            closeModal();
            renderWatchlist(mySeq);
          };
        };
        const btnEditGroup = $("#btn-edit-group");
        if (btnEditGroup) btnEditGroup.onclick = () => {
          if (!canEditWatchlist()) { promptWatchlistUpgrade(); return; }
          if (!grp) return;
          let editTab = "stocks"; // "stocks" | "groups"
          let confirmDelGroupId = null;

          // 通用手機觸控／滑鼠拖曳排序引擎（透過 ☰ 手把上下拖曳即時換位，不關視窗不重載）
          const bindDragSort = (listEl, itemsArr, onOrderChanged) => {
            if (!listEl) return;
            listEl.querySelectorAll(".drag-handle").forEach((handle) => {
              handle.addEventListener("pointerdown", (e) => {
                e.preventDefault();
                const itemEl = handle.closest(".drag-item");
                if (!itemEl) return;
                const dragIdxStart = Number(itemEl.dataset.dragIdx);
                if (Number.isNaN(dragIdxStart)) return;
                let curIdx = dragIdxStart;
                handle.setPointerCapture?.(e.pointerId);
                itemEl.classList.add("dragging");

                const onMove = (ev) => {
                  ev.preventDefault();
                  const rows = Array.from(listEl.querySelectorAll(".drag-item"));
                  for (let i = 0; i < rows.length; i++) {
                    if (i === curIdx) continue;
                    const rect = rows[i].getBoundingClientRect();
                    const midY = rect.top + rect.height / 2;
                    if ((i < curIdx && ev.clientY < midY) || (i > curIdx && ev.clientY > midY)) {
                      const [moved] = itemsArr.splice(curIdx, 1);
                      itemsArr.splice(i, 0, moved);
                      // 即時重排 DOM 節點並更新索引
                      if (i < curIdx) listEl.insertBefore(itemEl, rows[i]);
                      else listEl.insertBefore(itemEl, rows[i].nextSibling);
                      curIdx = i;
                      Array.from(listEl.querySelectorAll(".drag-item")).forEach((el, idx2) => {
                        el.dataset.dragIdx = String(idx2);
                      });
                      break;
                    }
                  }
                };

                const onUp = () => {
                  itemEl.classList.remove("dragging");
                  window.removeEventListener("pointermove", onMove);
                  window.removeEventListener("pointerup", onUp);
                  window.removeEventListener("pointercancel", onUp);
                  if (curIdx !== dragIdxStart) {
                    onOrderChanged();
                  }
                };

                window.addEventListener("pointermove", onMove, { passive: false });
                window.addEventListener("pointerup", onUp);
                window.addEventListener("pointercancel", onUp);
              });
            });
          };

          const renderEditModal = () => {
            if (state.selectedGroupIdx >= state.groups.length) state.selectedGroupIdx = Math.max(0, state.groups.length - 1);
            const curGrp = state.groups[state.selectedGroupIdx];
            if (!curGrp) { closeModal(); return; }

            const stocksTabHtml = `
            <div class="card" style="padding:10px;margin-bottom:10px;background:var(--bg-elevated)">
              <div style="display:flex;gap:6px;align-items:center">
                <input id="edit-grp-name" class="input" style="padding:7px 10px;font-size:13px" value="${esc(curGrp.name)}" placeholder="清單名稱" />
                <button id="btn-save-grp-name" class="btn-ghost" style="white-space:nowrap;padding:7px 10px">改名</button>
                <button id="btn-del-cur-grp" class="btn-danger" style="white-space:nowrap;padding:7px 10px">${confirmDelGroupId === curGrp.id ? "確定刪除？" : "🗑 刪清單"}</button>
              </div>
              <div class="sub" style="font-size:10px;margin-top:6px">💡 按住左側 <strong>☰</strong> 上下拖曳即可調整個股順位；移除後會停留在此畫面方便連續編輯</div>
            </div>
            <div id="edit-stocks-drag-list" class="drag-list">
              ${curGrp.stockIds.map((sid, idx) => `
                <div class="drag-item" data-drag-idx="${idx}">
                  <div style="display:flex;align-items:center;gap:8px;min-width:0">
                    <span class="drag-handle" title="按住上下拖曳調整順位">☰</span>
                    <div style="min-width:0">
                      <strong class="mono" style="font-size:13px">${sid} ${esc(stocksMap[sid]?.name || "")}</strong>
                    </div>
                  </div>
                  <div style="display:flex;gap:5px;flex-shrink:0">
                    <button class="btn-ghost" style="padding:5px 8px" data-mv-up="${idx}" ${idx === 0 ? "disabled" : ""}>↑</button>
                    <button class="btn-ghost" style="padding:5px 8px" data-mv-dn="${idx}" ${idx === curGrp.stockIds.length - 1 ? "disabled" : ""}>↓</button>
                    <button class="btn-danger" data-rm-sid="${sid}">移除</button>
                  </div>
                </div>
              `).join("") || '<div class="sub" style="text-align:center;padding:20px">此清單目前無自選股</div>'}
            </div>
          `;

            const groupsTabHtml = `
            <div class="sub" style="font-size:11px;margin-bottom:8px">💡 按住左側 <strong>☰</strong> 上下拖曳可調整自選清單頁籤順位，或直接刪除不需要的既有清單</div>
            <div id="edit-groups-drag-list" class="drag-list">
              ${state.groups.map((g, idx) => `
                <div class="drag-item" data-drag-idx="${idx}">
                  <div style="display:flex;align-items:center;gap:8px;min-width:0">
                    <span class="drag-handle" title="按住上下拖曳調整清單順位">☰</span>
                    <div style="min-width:0">
                      <div style="font-weight:700;font-size:13px">${esc(g.name)} <span class="sub mono" style="font-size:11px">(${g.stockIds.length}檔)</span></div>
                      <div class="sub" style="font-size:10px">${esc(g.category || "自訂")}</div>
                    </div>
                  </div>
                  <div style="display:flex;gap:5px;flex-shrink:0">
                    <button class="btn-ghost" style="padding:5px 8px" data-gmv-up="${idx}" ${idx === 0 ? "disabled" : ""}>↑</button>
                    <button class="btn-ghost" style="padding:5px 8px" data-gmv-dn="${idx}" ${idx === state.groups.length - 1 ? "disabled" : ""}>↓</button>
                    <button class="btn-danger" data-del-gid="${g.id}" ${state.groups.length <= 1 ? "disabled style='opacity:.4'" : ""}>${confirmDelGroupId === g.id ? "確定刪？" : "刪除"}</button>
                  </div>
                </div>
              `).join("")}
            </div>
          `;

            openModal(`編輯清單：${curGrp.name}`, `
            <div class="seg-bar" style="margin-bottom:10px">
              <button class="seg-btn ${editTab === "stocks" ? "active" : ""}" data-ed-tab="stocks">個股順位／移除（${curGrp.stockIds.length}）</button>
              <button class="seg-btn ${editTab === "groups" ? "active" : ""}" data-ed-tab="groups">全部清單管理（${state.groups.length}）</button>
            </div>
            ${editTab === "stocks" ? stocksTabHtml : groupsTabHtml}
            <button id="btn-edit-done" class="btn-primary" style="margin-top:12px">✓ 完成編輯</button>
          `);

            const persistStay = (toastMsg = "") => {
              syncWatchlistToCloud();
              renderView(); // 靜默更新背景自選清單，不關 Modal、不整頁重載
              renderEditModal(); // 停留在編輯視窗方便繼續操作
              if (toastMsg) showToast(toastMsg);
            };

            const mb = $("#modal-body");
            mb.querySelectorAll("[data-ed-tab]").forEach((b) => {
              b.onclick = () => { editTab = b.dataset.edTab; confirmDelGroupId = null; renderEditModal(); };
            });
            $("#btn-edit-done").onclick = () => { closeModal(); };

            if (editTab === "stocks") {
              const btnSaveName = $("#btn-save-grp-name");
              if (btnSaveName) {
                btnSaveName.onclick = () => {
                  const nm = ($("#edit-grp-name")?.value || "").trim();
                  if (!nm) return;
                  curGrp.name = nm;
                  persistStay(`已將清單更名為「${nm}」`);
                };
              }
              const btnDelCur = $("#btn-del-cur-grp");
              if (btnDelCur) {
                btnDelCur.onclick = () => {
                  if (state.groups.length <= 1) { showToast("至少須保留 1 組自選清單"); return; }
                  if (confirmDelGroupId !== curGrp.id) {
                    confirmDelGroupId = curGrp.id;
                    renderEditModal();
                    showToast("再點一次「確定刪除？」即可刪除整組清單");
                    return;
                  }
                  const delName = curGrp.name;
                  state.groups = state.groups.filter((g) => g.id !== curGrp.id);
                  state.selectedGroupIdx = Math.max(0, Math.min(state.selectedGroupIdx, state.groups.length - 1));
                  confirmDelGroupId = null;
                  syncWatchlistToCloud();
                  showToast(`已刪除清單「${delName}」`);
                  renderWatchlist(mySeq);
                  renderEditModal();
                };
              }
              mb.querySelectorAll("[data-mv-up]").forEach((b) => {
                b.onclick = () => { const i = Number(b.dataset.mvUp);[curGrp.stockIds[i - 1], curGrp.stockIds[i]] = [curGrp.stockIds[i], curGrp.stockIds[i - 1]]; persistStay(); };
              });
              mb.querySelectorAll("[data-mv-dn]").forEach((b) => {
                b.onclick = () => { const i = Number(b.dataset.mvDn);[curGrp.stockIds[i + 1], curGrp.stockIds[i]] = [curGrp.stockIds[i], curGrp.stockIds[i + 1]]; persistStay(); };
              });
              mb.querySelectorAll("[data-rm-sid]").forEach((b) => {
                b.onclick = () => {
                  const sid = b.dataset.rmSid;
                  curGrp.stockIds = curGrp.stockIds.filter((x) => x !== sid);
                  persistStay(`已移除 ${sid} ${stocksMap[sid]?.name || ""}`);
                };
              });
              bindDragSort($("#edit-stocks-drag-list"), curGrp.stockIds, () => {
                syncWatchlistToCloud();
                renderView();
                renderEditModal();
                showToast("已更新個股順位");
              });
            } else {
              mb.querySelectorAll("[data-gmv-up]").forEach((b) => {
                b.onclick = () => {
                  const i = Number(b.dataset.gmvUp);
                  [state.groups[i - 1], state.groups[i]] = [state.groups[i], state.groups[i - 1]];
                  if (state.selectedGroupIdx === i) state.selectedGroupIdx = i - 1;
                  else if (state.selectedGroupIdx === i - 1) state.selectedGroupIdx = i;
                  persistStay();
                };
              });
              mb.querySelectorAll("[data-gmv-dn]").forEach((b) => {
                b.onclick = () => {
                  const i = Number(b.dataset.gmvDn);
                  [state.groups[i + 1], state.groups[i]] = [state.groups[i], state.groups[i + 1]];
                  if (state.selectedGroupIdx === i) state.selectedGroupIdx = i + 1;
                  else if (state.selectedGroupIdx === i + 1) state.selectedGroupIdx = i;
                  persistStay();
                };
              });
              mb.querySelectorAll("[data-del-gid]").forEach((b) => {
                b.onclick = () => {
                  if (state.groups.length <= 1) { showToast("至少須保留 1 組自選清單"); return; }
                  const gid = b.dataset.delGid;
                  const targetG = state.groups.find((g) => g.id === gid);
                  if (!targetG) return;
                  if (confirmDelGroupId !== gid) {
                    confirmDelGroupId = gid;
                    renderEditModal();
                    showToast(`再點一次「確定刪？」確認刪除「${targetG.name}」`);
                    return;
                  }
                  state.groups = state.groups.filter((g) => g.id !== gid);
                  state.selectedGroupIdx = Math.max(0, Math.min(state.selectedGroupIdx, state.groups.length - 1));
                  confirmDelGroupId = null;
                  syncWatchlistToCloud();
                  showToast(`已刪除清單「${targetG.name}」`);
                  renderWatchlist(mySeq);
                  renderEditModal();
                };
              });
              const selectedId = state.groups[state.selectedGroupIdx]?.id;
              bindDragSort($("#edit-groups-drag-list"), state.groups, () => {
                const newIdx = state.groups.findIndex((g) => g.id === selectedId);
                if (newIdx >= 0) state.selectedGroupIdx = newIdx;
                syncWatchlistToCloud();
                renderView();
                renderEditModal();
                showToast("已更新清單順位");
              });
            }
          };

          renderEditModal();
        };
      } catch (renderErr) {
        main.innerHTML = `<div class="loading-box">自選股畫面渲染異常：${esc(renderErr?.message || renderErr)}<br/><button class="btn-ghost" style="margin-top:10px" id="btn-wl-retry">重新載入自選股</button></div>`;
        const retryBtn = $("#btn-wl-retry");
        if (retryBtn) retryBtn.onclick = () => renderWatchlist(mySeq);
      }
    };

    // SWR：若本地有快取先 0.05 秒秒顯畫面，再背景拉最新資料更新
    const wlPath = grp && grp.stockIds.length ? `/stocks?ids=${encodeURIComponent(grp.stockIds.join(","))}&major_threshold_lots=1000` : null;
    const cachedList = wlPath ? swrRead(wlPath) : null;
    if (cachedList) {
      cachedList.forEach((s) => { stocksMap[s.stock_id] = s; });
      renderView();
    } else if (wlPath) {
      main.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入自選股籌碼資料中...</div>`;
    } else {
      renderView();
      return;
    }

    if (wlPath) {
      try {
        const list = await apiFetch(wlPath);
        list.forEach((s) => { stocksMap[s.stock_id] = s; });
        const customIds = grp.stockIds.filter((sid) => getThr(sid).major !== 1000 || getThr(sid).minor !== 10);
        await Promise.all(customIds.map(async (sid) => {
          try {
            const t = getThr(sid);
            const det = await apiFetch(`/stocks/${sid}?major_threshold_lots=${t.major}&minor_threshold_lots=${t.minor}`);
            stocksMap[sid] = det.stock;
          } catch { }
        }));
        if (mySeq === tabRenderSeq && state.tab === "watchlist") renderView();
        pollLiveQuotes();
        loadLiveSparklines(list, lastMarketOpen);
      } catch (e) {
        if (!cachedList && mySeq === tabRenderSeq && state.tab === "watchlist") {
          main.innerHTML = `<div class="loading-box">連線伺服器中，請稍候點右上角重整。<br/><small>${esc(e.message)}</small></div>`;
        }
      }
    }
  }

  // ==================== 1.5 行情（獨立 4 大子分頁：指數｜貢獻點數｜類股表現｜熱門股） ====================

  let marketFetchSeq = 0;

  async function renderMarket(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "行情";
    const main = $("#main-content");
    const mk = state.market;
    const myMkSeq = ++marketFetchSeq;

    const MARKET_SUBTABS = [
      ["index", "指數"],
      ["contrib", "貢獻點數"],
      ["sectors", "類股表現"],
      ["hot", "熱門股"]
    ];

    main.innerHTML = `
      <div class="sticky-filter" style="top:calc(env(safe-area-inset-top) + 52px)">
        <div class="u-tab-bar equal">
          ${MARKET_SUBTABS.map(([k, lbl]) => `<button class="u-tab-btn ${mk.subtab === k ? "active" : ""}" data-mkt-sub="${k}">${lbl}</button>`).join("")}
        </div>
      </div>
      <div id="market-sub-body"><div class="loading-box"><div class="spinner"></div>載入最新台股行情中...</div></div>
    `;

    main.querySelectorAll("[data-mkt-sub]").forEach((b) => {
      b.onclick = () => {
        mk.subtab = b.dataset.mktSub;
        renderMarket(mySeq);
      };
    });

    const body = $("#market-sub-body");
    if (!body) return;

    // ---- 行情 1：指數（加權／櫃買即時走勢＋大盤籌碼＋台指期籌碼） ----
    if (mk.subtab === "index") {
      try {
        const o = await apiFetch("/market/overview", { cache: "no-store" });
        if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market") return;
        state.ranking.overview = o;

        const txUp = o.taiex_change >= 0;
        const tpUp = o.tpex_change >= 0;
        const totInst = Number(o.foreign_net_billion || 0) + Number(o.trust_net_billion || 0) + Number(o.dealer_net_billion || 0);
        const totStocks = Math.max(1, (o.advancing_count || 0) + (o.unchanged_count || 0) + (o.declining_count || 0));
        const upPct = ((o.advancing_count || 0) / totStocks) * 100;
        const flatPct = ((o.unchanged_count || 0) / totStocks) * 100;

        body.innerHTML = `
          <div class="section-pad" style="padding-bottom:6px">
            <div class="seg-bar">
              <button class="seg-btn ${mk.indexChart === "TAIEX" ? "active" : ""}" data-idx-chart="TAIEX">加權指數</button>
              <button class="seg-btn ${mk.indexChart === "TPEx" ? "active" : ""}" data-idx-chart="TPEx">櫃買指數</button>
            </div>
          </div>

          <div class="mkt-index-hero" id="mkt-hero-tap">
            <div>
              <div style="font-size:15px;font-weight:700;margin-bottom:4px">
                ${mk.indexChart === "TPEx" ? "櫃買指數 (TPEx)" : "加權指數 (TAIEX)"}
                <span class="sub mono" style="font-size:13px;font-weight:600;margin-left:6px" id="live-market-date">${lastMarketOpen ? '<span class="live-dot"></span>盤中即時' : esc(o.trade_date)}</span>
              </div>
              <div style="display:flex;align-items:baseline;gap:10px">
                <span class="mono ${colorCls(mk.indexChart === "TPEx" ? o.tpex_change : o.taiex_change)}" style="font-size:32px;font-weight:800" id="${mk.indexChart === "TPEx" ? "live-tpex-close" : "live-taiex-close"}">
                  ${Number(mk.indexChart === "TPEx" ? o.tpex_close : o.taiex_close).toFixed(2)}
                </span>
                <span class="mono ${colorCls(mk.indexChart === "TPEx" ? o.tpex_change : o.taiex_change)}" style="font-size:15.5px;font-weight:700" id="${mk.indexChart === "TPEx" ? "live-tpex-chg" : "live-taiex-chg"}">
                  ${(mk.indexChart === "TPEx" ? tpUp : txUp) ? "▲" : "▼"} ${Math.abs(mk.indexChart === "TPEx" ? o.tpex_change : o.taiex_change).toFixed(2)} (${fmtSigned(mk.indexChart === "TPEx" ? o.tpex_change_pct : o.taiex_change_pct, 2, "%")})
                </span>
              </div>
            </div>
            <div style="text-align:right">
              <div class="sub" style="font-size:12px">成交金額</div>
              <div class="mono gold" style="font-size:17px;font-weight:800" id="${mk.indexChart === "TPEx" ? "live-tpex-vol" : "live-taiex-vol"}">${Number(mk.indexChart === "TPEx" ? o.tpex_volume_billion : o.taiex_volume_billion).toFixed(1)}億</div>
            </div>
          </div>

          <div class="chart-bleed">
            <div id="mkt-tab-intraday-info" class="mono sub" style="font-size:12px;padding:4px 14px 6px;min-height:20px">觸控滑動走勢圖檢視各分鐘點位</div>
            <div id="mkt-tab-intraday-chart" style="min-height:220px"><div class="loading-box" style="padding:32px 10px"><div class="spinner"></div>載入盤中即時走勢圖...</div></div>
          </div>

          <div class="frameless-block">
            <div style="display:flex;justify-content:space-between;font-size:14.5px;font-weight:700;margin-bottom:7px" class="mono">
              <span class="up">上漲 ${o.advancing_count}</span>
              <span class="sub">平盤 ${o.unchanged_count}</span>
              <span class="down">下跌 ${o.declining_count}</span>
            </div>
            <div class="ratio-bar" style="height:10px;margin-bottom:0">
              <div class="ratio-up" style="width:${upPct.toFixed(1)}%"></div>
              <div class="ratio-flat" style="width:${flatPct.toFixed(1)}%"></div>
              <div class="ratio-down" style="flex:1"></div>
            </div>
          </div>

          <div class="sec-accent-title">大盤現貨籌碼</div>
          <div class="mkt-kv-row"><span>外資買賣超</span><span class="mkt-kv-val mono ${colorCls(o.foreign_net_billion)}">${fmtSigned(o.foreign_net_billion, 2, " 億")}</span></div>
          <div class="mkt-kv-row"><span>投信買賣超</span><span class="mkt-kv-val mono ${colorCls(o.trust_net_billion)}">${fmtSigned(o.trust_net_billion, 2, " 億")}</span></div>
          <div class="mkt-kv-row"><span>自營商買賣超</span><span class="mkt-kv-val mono ${colorCls(o.dealer_net_billion)}">${fmtSigned(o.dealer_net_billion, 2, " 億")}</span></div>
          <div class="mkt-kv-row group-end"><span>三大法人買賣超</span><span class="mkt-kv-val mono ${colorCls(totInst)}">${fmtSigned(totInst, 2, " 億")}</span></div>

          <div class="mkt-kv-row"><span>融資變動</span><span class="mkt-kv-val mono ${colorCls(o.margin_change_billion)}">${fmtSigned(o.margin_change_billion, 2, " 億")}</span></div>
          <div class="mkt-kv-row"><span>融券變動</span><span class="mkt-kv-val mono ${colorCls(o.short_change_lots)}">${fmtSigned(o.short_change_lots, 0, " 張")}</span></div>
          <div class="mkt-kv-row group-end"><span>融資餘額</span><span class="mkt-kv-val mono">${Number(o.margin_balance_billion || 0).toFixed(1)} 億</span></div>

          <div class="sec-accent-title">台指期籌碼</div>
          <div class="mkt-kv-row"><span>外資台指淨未平倉</span><span class="mkt-kv-val mono ${colorCls(o.tx_foreign_oi_net)}">${Number(o.tx_foreign_oi_net || 0).toLocaleString()} 口</span></div>
          <div class="mkt-kv-row group-end"><span>外資台指淨未平倉變動</span><span class="mkt-kv-val mono ${colorCls(o.tx_foreign_oi_change)}">(${fmtSigned(o.tx_foreign_oi_change || 0, 0, " 口")})</span></div>
          <div class="mkt-kv-row group-end"><span>散戶小台多空比</span><span class="mkt-kv-val mono ${colorCls(o.mtx_retail_ratio_pct)}">${fmtSigned(o.mtx_retail_ratio_pct || 0, 2, "%")}</span></div>

          <div class="board-footer-note">資料基準日：${esc(o.trade_date)}（盤中即時點數每 5 秒自動更新）</div>
        `;

        body.querySelectorAll("[data-idx-chart]").forEach((b) => {
          b.onclick = () => { mk.indexChart = b.dataset.idxChart; renderMarket(mySeq); };
        });

        const drawMarketIntradayLoop = () => {
          if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market" || mk.subtab !== "index") return;
          fetch(`${API}/market/intraday?index=${encodeURIComponent(mk.indexChart)}&_t=${Date.now()}`, { cache: "no-store" })
            .then((r) => r.json())
            .then((data) => {
              if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market" || mk.subtab !== "index") return;
              const cEl = $("#mkt-tab-intraday-chart");
              const iEl = $("#mkt-tab-intraday-info");
              if (cEl && window.ChipCharts) window.ChipCharts.mountIntradayChart(cEl, data, iEl);
              if (data.is_market_open && !document.hidden) {
                clearTimeout(intradayChartTimer);
                intradayChartTimer = setTimeout(drawMarketIntradayLoop, 15000);
              }
            })
            .catch(() => {
              const cEl = $("#mkt-tab-intraday-chart");
              if (cEl && !cEl.querySelector("canvas")) cEl.innerHTML = '<div class="loading-box" style="padding:20px">暫無盤中走勢資料</div>';
            });
        };
        clearTimeout(intradayChartTimer);
        drawMarketIntradayLoop();
      } catch (e) {
        body.innerHTML = `<div class="loading-box">無法載入大盤指數資料（${esc(e.message)}）</div>`;
      }
      return;
    }

    // ---- 行情 2：貢獻點數（SWR 秒顯 ＋ 上漲/下跌 Top10 對稱比較表 ＋ 加權指數貢獻 Top20） ----
    if (mk.subtab === "contrib") {
      const contribPath = "/market/contributions?limit=20";
      const renderContrib = (res) => {
        if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market") return;
        const topUp = res.top_up || [];
        const topDn = res.top_down || [];
        const maxUpPt = Math.max(1, ...topUp.slice(0, 10).map((x) => Math.abs(x.points)));
        const maxDnPt = Math.max(1, ...topDn.slice(0, 10).map((x) => Math.abs(x.points)));
        const txCls = colorCls(res.taiex_change);
        const txTri = res.taiex_change >= 0 ? "▲" : "▼";

        const symRows = Array.from({ length: Math.min(10, Math.max(topUp.length, topDn.length)) }, (_, i) => {
          const u = topUp[i], d = topDn[i];
          const uw = u ? Math.max(10, (Math.abs(u.points) / maxUpPt) * 100) : 0;
          const dw = d ? Math.max(10, (Math.abs(d.points) / maxDnPt) * 100) : 0;
          return `
            <div class="contrib-sym-row">
              <div style="font-size:16px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer" ${u ? `data-open-stock="${u.stock_id}"` : ""}>${esc(u?.name || "-")}</div>
              <div class="contrib-bar-l">
                ${u ? `<div class="contrib-fill-up" style="width:${uw.toFixed(1)}%"></div><span class="mono up" style="position:relative;z-index:1;font-weight:700">+${u.points.toFixed(2)}</span>` : '<span class="sub">-</span>'}
              </div>
              <div class="contrib-bar-r">
                ${d ? `<div class="contrib-fill-dn" style="width:${dw.toFixed(1)}%"></div><span class="mono down" style="position:relative;z-index:1;font-weight:700">${d.points.toFixed(2)}</span>` : '<span class="sub">-</span>'}
              </div>
              <div style="text-align:right;font-size:16px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer" ${d ? `data-open-stock="${d.stock_id}"` : ""}>${esc(d?.name || "-")}</div>
            </div>
          `;
        }).join("");

        const activeList = mk.contribDir === "down" ? topDn : topUp;
        const stockOrder = activeList.map((x) => x.stock_id);
        const listRows = activeList.map((it) => {
          const lq = liveQuotes[it.stock_id];
          const dispP = lq ? lq.price : it.price;
          const dispChg = lq ? lq.change : it.change;
          const dispPct = lq ? lq.change_pct : it.change_pct;
          const prevC = lq?.prev_close || it.prev_close || (dispP - dispChg);
          const dec = dispP >= 500 ? 1 : 2;
          const tri = dispChg > 0.0001 ? "▲" : (dispChg < -0.0001 ? "▼" : "");
          const pCls = colorCls(dispChg);
          const sparkPts = liveSparklines[it.stock_id] || it.sparkline || [];
          return `
            <div class="board-swipe-row">
              <div class="swipe-actions">
                <button class="swipe-act-btn swipe-act-watch" data-swipe-watch="${it.stock_id}" data-stock-name="${esc(it.name)}"><span>★</span><span>加入自選</span></button>
              </div>
              <div class="board-row" data-open-stock="${it.stock_id}">
                <div class="b-col-stock">
                  <span class="b-rank mono ${it.rank <= 3 ? "top3" : ""}">${it.rank}</span>
                  <div style="min-width:0">
                    <div class="b-name">${esc(it.name)}</div>
                    <div class="b-code-row">
                      <span class="b-code mono">${it.stock_id}</span>
                      ${it.is_disposition ? '<span class="badge badge-warn">處置</span>' : (it.is_attention ? '<span class="badge badge-att">注意</span>' : "")}
                    </div>
                  </div>
                </div>
                <div class="b-col-metric">
                  <div class="b-metric-val mono gold">${it.points >= 0 ? "+" : ""}${it.points.toFixed(2)}</div>
                </div>
                <div class="b-col-price">
                  <div class="b-price-val" data-live-price="${it.stock_id}">${fmtPriceBox(dispP, dispPct)}</div>
                  <div class="b-chg-line mono ${pCls}" data-live-chg="${it.stock_id}">${tri} ${Math.abs(dispChg).toFixed(dec)}(${fmtSigned(dispPct, 2, "%")})</div>
                </div>
                <div class="b-col-spark col-spark" data-live-spark="${it.stock_id}" data-sw="78" data-sh="36">
                  ${renderSparklineSVG(sparkPts, dispChg >= 0, prevC, 78, 36)}
                </div>
              </div>
            </div>
          `;
        }).join("") || '<div class="loading-box">暫無貢獻點數資料</div>';

        body.innerHTML = `
          <div class="mkt-index-hero" id="btn-contrib-taiex">
            <div>
              <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:4px">
                <strong style="font-size:17px">加權指數</strong>
                <span class="sub mono" style="font-size:13px">${esc(res.updated_at || res.trade_date)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:12px">
                <span class="mono ${txCls}" style="font-size:32px;font-weight:800">${Number(res.taiex_close || 0).toFixed(2)}</span>
                <div class="mono ${txCls}" style="font-size:15px;font-weight:700;line-height:1.25">
                  <div>${txTri} ${Math.abs(res.taiex_change || 0).toFixed(2)}</div>
                  <div>${Number(res.taiex_change_pct || 0).toFixed(2)}%</div>
                </div>
              </div>
            </div>
            <div style="text-align:right">
              <div class="sub" style="font-size:13px">更多 ›</div>
              <div class="sub mono" style="font-size:12px;margin-top:6px">總量 ${Number(res.taiex_volume_billion || 0).toFixed(1)}億</div>
            </div>
          </div>

          <div class="contrib-sym-header">
            <span>上漲貢獻 Top10</span>
            <span style="text-align:right;padding-right:6px">上漲點數</span>
            <span style="padding-left:6px">下跌點數</span>
            <span style="text-align:right">下跌貢獻 Top10</span>
          </div>
          <div>${symRows}</div>

          <div style="text-align:center;padding:18px 14px 10px;border-top:6px solid var(--bg-card)">
            <div style="font-size:18px;font-weight:700;color:var(--text-sub);margin-bottom:10px">加權指數貢獻 Top20</div>
            <div class="seg-bar" style="max-width:170px;margin:0 auto">
              <button class="seg-btn ${mk.contribDir === "up" ? "active" : ""}" data-cdir="up">上漲</button>
              <button class="seg-btn ${mk.contribDir === "down" ? "active" : ""}" data-cdir="down">下跌</button>
            </div>
          </div>

          <div class="board-header">
            <span>股票</span>
            <span style="text-align:right;padding-right:8px">貢獻點數</span>
            <span style="text-align:right;padding-right:8px">股價</span>
            <span style="text-align:right">走勢</span>
          </div>
          <div id="contrib-list-box">${listRows}</div>
          <div class="board-footer-note">排行更新時間：${esc(res.updated_at || res.trade_date)}（左滑任一列可快速加入自選）</div>
        `;

        $("#btn-contrib-taiex").onclick = () => showMarketDetailModal("TAIEX");
        body.querySelectorAll("[data-cdir]").forEach((b) => {
          b.onclick = () => { mk.contribDir = b.dataset.cdir; renderContrib(res); };
        });
        bindBoardSwipeRows($("#contrib-list-box"));
        body.querySelectorAll("[data-open-stock]").forEach((el) => {
          el.onclick = () => openStock(el.dataset.openStock, "intraday", stockOrder);
        });
        loadLiveSparklines(activeList);
      };
      const cachedContrib = swrRead(contribPath);
      if (cachedContrib) renderContrib(cachedContrib);
      try {
        const res = await apiFetch(contribPath);
        renderContrib(res);
      } catch (e) {
        if (!cachedContrib) body.innerHTML = `<div class="loading-box">無法載入貢獻點數（${esc(e.message)}）</div>`;
      }
      return;
    }

    // ---- 行情 3：類股表現（上市/上櫃 Squarified Treemap 熱力圖 ＋ 類股大字清單） ----
    if (mk.subtab === "sectors") {
      try {
        const res = await apiFetch(`/market/sectors?market=${mk.sectorMarket}`);
        if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market") return;
        const sectors = res.sectors || [];

        const drawSectorView = () => {
          const sorted = [...sectors];
          if (mk.sectorSort.key === "pct") {
            const d = mk.sectorSort.dir === "asc" ? 1 : -1;
            sorted.sort((a, b) => (a.change_pct - b.change_pct) * d);
          }

          const mapW = Math.min(492, Math.max(320, (main.clientWidth || 375) - 20));
          const mapH = 356;
          const tiles = layoutSquarifiedTreemap(sectors.slice(0, 26), mapW, mapH);

          const tilesHtml = tiles.map((t) => {
            const s = t.item;
            const bg = heatmapBgColor(s.change_pct);
            const showPct = t.w >= 46 && t.h >= 40;
            const fsName = t.w >= 110 && t.h >= 80 ? 18 : (t.w >= 72 && t.h >= 54 ? 15 : (t.w >= 46 ? 12 : 9.5));
            const fsPct = fsName >= 15 ? 13.5 : 10.5;
            return `
              <div class="treemap-tile" data-sec-name="${esc(s.name)}"
                style="left:${t.x.toFixed(1)}px;top:${t.y.toFixed(1)}px;width:${t.w.toFixed(1)}px;height:${t.h.toFixed(1)}px;background:${bg}">
                <div style="font-size:${fsName}px;font-weight:700;line-height:1.15;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:96%">${esc(s.name)}</div>
                ${showPct ? `<div class="mono" style="font-size:${fsPct}px;font-weight:600;margin-top:2px">${fmtSigned(s.change_pct, 2, "%")}</div>` : ""}
              </div>
            `;
          }).join("");

          const rowsHtml = sorted.map((s) => {
            const cls = colorCls(s.change_pct);
            const tri = s.change_pct > 0.0001 ? "▲" : (s.change_pct < -0.0001 ? "▼" : "—");
            const prevP = s.index_price - s.change;
            return `
              <div class="board-row" style="grid-template-columns:28% 24% 24% 24%" data-sec-name="${esc(s.name)}">
                <div style="min-width:0">
                  <div class="b-name" style="font-size:18px">${esc(s.name)}</div>
                  <div class="sub mono" style="font-size:12px;margin-top:2px">${s.stock_count}檔・漲${s.up_count}</div>
                </div>
                <div class="b-price-val mono ${cls}" style="text-align:right;padding-right:8px;font-size:19px">${s.index_price.toFixed(2)}</div>
                <div style="text-align:right;padding-right:8px;line-height:1.25">
                  <div class="mono ${cls}" style="font-size:15.5px;font-weight:700">${tri} ${Math.abs(s.change).toFixed(2)}</div>
                  <div class="mono ${cls}" style="font-size:15.5px;font-weight:700">${fmtSigned(s.change_pct, 2, "%")}</div>
                </div>
                <div class="b-col-spark col-spark" data-live-spark="${s.leader_stock_id}" data-sw="80" data-sh="38">
                  ${renderSparklineSVG(s.sparkline || [], s.change_pct >= 0, prevP, 80, 38)}
                </div>
              </div>
            `;
          }).join("") || '<div class="loading-box">暫無類股資料</div>';

          body.innerHTML = `
            <div class="section-pad" style="padding-bottom:8px">
              <div class="seg-bar" style="max-width:240px;margin:0 auto 12px">
                <button class="seg-btn ${mk.sectorMarket === "TWSE" ? "active" : ""}" data-sec-mkt="TWSE">上市</button>
                <button class="seg-btn ${mk.sectorMarket === "TPEx" ? "active" : ""}" data-sec-mkt="TPEx">上櫃</button>
              </div>
              <div class="treemap-wrap" style="width:${mapW}px;height:${mapH}px;margin:0 auto">${tilesHtml}</div>
              <div style="font-size:12.5px;color:var(--text-sub);margin-top:10px">區塊面積越大表示市值越大，顏色越深表示漲跌幅越多</div>
              <div class="heatmap-legend">
                <div style="background:#5f2329"></div>
                <div style="background:#8f333a"></div>
                <div style="background:#c73d47"></div>
                <div style="background:#4a4b4d"></div>
                <div style="background:#53a36d"></div>
                <div style="background:#37744c"></div>
                <div style="background:#285038"></div>
              </div>
              <div class="heatmap-legend-lbls mono">
                <span>&gt;1%</span><span>0.5~1%</span><span>0~0.5%</span><span>0%</span><span>0~-0.5%</span><span>-0.5~-1%</span><span>&lt;-1%</span>
              </div>
            </div>

            <div class="board-header" style="grid-template-columns:28% 24% 24% 24%">
              <span>類股產業</span>
              <span style="text-align:right;padding-right:8px">均價指標</span>
              <button class="wl-sort-btn ${mk.sectorSort.key === "pct" ? "active" : ""}" id="btn-sec-sort-pct" style="justify-content:flex-end;padding-right:8px">
                漲跌幅 ${mk.sectorSort.key === "pct" ? (mk.sectorSort.dir === "asc" ? "▲" : "▼") : "↕"}
              </button>
              <span style="text-align:right">走勢</span>
            </div>
            <div>${rowsHtml}</div>
            <div class="board-footer-note">點擊任一類股區塊可查看該產業權值代表股</div>
          `;

          body.querySelectorAll("[data-sec-mkt]").forEach((b) => {
            b.onclick = () => { mk.sectorMarket = b.dataset.secMkt; renderMarket(mySeq); };
          });
          const btnSortPct = $("#btn-sec-sort-pct");
          if (btnSortPct) {
            btnSortPct.onclick = () => {
              if (mk.sectorSort.key === "pct") {
                if (mk.sectorSort.dir === "desc") mk.sectorSort.dir = "asc";
                else mk.sectorSort = { key: "mcap", dir: "desc" };
              } else {
                mk.sectorSort = { key: "pct", dir: "desc" };
              }
              drawSectorView();
            };
          }
          body.querySelectorAll("[data-sec-name]").forEach((el) => {
            el.onclick = () => {
              const secObj = sectors.find((x) => x.name === el.dataset.secName);
              if (!secObj) return;
              const topList = secObj.top_stocks || [];
              const sOrder = topList.map((x) => x.stock_id);
              openModal(`${secObj.name}（${secObj.market === "TPEx" ? "上櫃" : "上市"}・${fmtSigned(secObj.change_pct, 2, "%")}）`, `
                <div class="sub" style="font-size:13px;margin-bottom:10px">共 ${secObj.stock_count} 檔（上漲 ${secObj.up_count}／下跌 ${secObj.down_count}）｜依市值排序代表股：</div>
                <div style="display:grid;gap:6px">
                  ${topList.map((st) => `
                    <div class="card" style="display:flex;justify-content:space-between;align-items:center;padding:11px 12px;cursor:pointer" data-sec-pick="${st.stock_id}">
                      <div><strong style="font-size:16px">${esc(st.name)}</strong> <span class="sub mono" style="font-size:13px">${st.stock_id}</span></div>
                      <div style="text-align:right">
                        <div class="mono" style="font-size:17px;font-weight:700">${fmtPriceBox(st.price, st.change_pct)}</div>
                        <div class="mono ${colorCls(st.change_pct)}" style="font-size:13px;font-weight:700">${fmtSigned(st.change_pct, 2, "%")}</div>
                      </div>
                    </div>
                  `).join("")}
                </div>
              `);
              $("#modal-body").querySelectorAll("[data-sec-pick]").forEach((c) => {
                c.onclick = () => { closeModal(); openStock(c.dataset.secPick, "intraday", sOrder); };
              });
            };
          });
        };
        drawSectorView();
      } catch (e) {
        body.innerHTML = `<div class="loading-box">無法載入類股表現（${esc(e.message)}）</div>`;
      }
      return;
    }

    // ---- 行情 4：熱門股（SWR 秒顯 ＋ 漲幅｜跌幅｜成交值｜成交量｜週轉率 ＋ 上市櫃／興櫃） ----
    const showScope = mk.hotKind === "gain" || mk.hotKind === "loss";
    const useScope = showScope ? mk.hotScope : "LISTED";
    const hotPath = `/market/hot?kind=${mk.hotKind}&scope=${useScope}&limit=50`;
    const renderHot = (res, triggerLive = true) => {
      if (mySeq !== tabRenderSeq || myMkSeq !== marketFetchSeq || state.tab !== "market") return;
      const items = res.items || [];
      const stockOrder = items.map((x) => x.stock_id);
      const HOT_KINDS = [
        ["gain", "漲幅"],
        ["loss", "跌幅"],
        ["turnover", "成交值"],
        ["volume", "成交量"],
        ["turnover_rate", "週轉率"]
      ];

      const rowsHtml = items.map((it) => {
        const lq = liveQuotes[it.stock_id];
        const dispP = lq ? lq.price : it.price;
        const dispChg = lq ? lq.change : it.change;
        const dispPct = lq ? lq.change_pct : it.change_pct;
        const prevC = lq?.prev_close || it.prev_close || (dispP - dispChg);
        const dec = dispP >= 500 ? 1 : 2;
        const tri = dispChg > 0.0001 ? "▲" : (dispChg < -0.0001 ? "▼" : "");
        const pCls = colorCls(dispChg);
        const sparkPts = liveSparklines[it.stock_id] || it.sparkline || [];
        return `
          <div class="board-swipe-row">
            <div class="swipe-actions">
              <button class="swipe-act-btn swipe-act-watch" data-swipe-watch="${it.stock_id}" data-stock-name="${esc(it.name)}"><span>★</span><span>加入自選</span></button>
            </div>
            <div class="board-row" data-open-stock="${it.stock_id}">
              <div class="b-col-stock">
                <span class="b-rank mono ${it.rank <= 3 ? "top3" : ""}">${it.rank}</span>
                <div style="min-width:0">
                  <div class="b-name">${esc(it.name)}</div>
                  <div class="b-code-row">
                    <span class="b-code mono">${it.stock_id}</span>
                    ${it.is_disposition ? '<span class="badge badge-warn">處置</span>' : (it.is_attention ? '<span class="badge badge-att">注意</span>' : "")}
                  </div>
                </div>
              </div>
              <div class="b-col-metric">
                <div class="b-metric-val mono gold">${esc(it.metric_display)}</div>
              </div>
              <div class="b-col-price">
                <div class="b-price-val" data-live-price="${it.stock_id}">${fmtPriceBox(dispP, dispPct)}</div>
                <div class="b-chg-line mono ${pCls}" data-live-chg="${it.stock_id}">${tri} ${Math.abs(dispChg).toFixed(dec)}(${fmtSigned(dispPct, 2, "%")})</div>
              </div>
              <div class="b-col-spark col-spark" data-live-spark="${it.stock_id}" data-sw="78" data-sh="36">
                ${renderSparklineSVG(sparkPts, dispChg >= 0, prevC, 78, 36)}
              </div>
            </div>
          </div>
        `;
      }).join("") || '<div class="loading-box">目前無符合排行資料</div>';

      body.innerHTML = `
        <div style="padding:10px 12px 6px">
          <div class="seg-bar">
            ${HOT_KINDS.map(([k, lbl]) => `<button class="seg-btn ${mk.hotKind === k ? "active" : ""}" data-hot-k="${k}">${lbl}</button>`).join("")}
          </div>
        </div>
        ${showScope ? `
          <div class="sub-underline-tabs">
            <button class="sub-u-btn ${mk.hotScope === "LISTED" ? "active" : ""}" data-hot-sc="LISTED">上市櫃</button>
            <button class="sub-u-btn ${mk.hotScope === "EMERGING" ? "active" : ""}" data-hot-sc="EMERGING">興櫃</button>
          </div>
        ` : ""}
        <div class="board-header">
          <span>股票</span>
          <span style="text-align:right;padding-right:8px">${esc(res.metric_label || "指標")}</span>
          <span style="text-align:right;padding-right:8px">股價</span>
          <span style="text-align:right">走勢</span>
        </div>
        <div id="hot-list-box">${rowsHtml}</div>
        <div class="board-footer-note">排行更新時間：${esc(res.updated_at || res.trade_date)}（左滑任一列可快速加入自選）</div>
      `;

      body.querySelectorAll("[data-hot-k]").forEach((b) => {
        b.onclick = () => { mk.hotKind = b.dataset.hotK; renderMarket(mySeq); };
      });
      body.querySelectorAll("[data-hot-sc]").forEach((b) => {
        b.onclick = () => { mk.hotScope = b.dataset.hotSc; renderMarket(mySeq); };
      });
      bindBoardSwipeRows($("#hot-list-box"));
      body.querySelectorAll("[data-open-stock]").forEach((el) => {
        el.onclick = () => openStock(el.dataset.openStock, "intraday", stockOrder);
      });
      if (triggerLive) {
        pollLiveQuotes();
        loadLiveSparklines(items);
      }
    };
    const cachedHot = swrRead(hotPath);
    if (cachedHot) renderHot(cachedHot, false);
    try {
      const res = await apiFetch(hotPath);
      renderHot(res, true);
    } catch (e) {
      if (!cachedHot) body.innerHTML = `<div class="loading-box">無法載入熱門股排行（${esc(e.message)}）</div>`;
    }
  }

  // ==================== 2. 挖寶（整合「熱門排行」16 項大字無框榜單 ＋ 「精選策略」・左滑加自選） ====================

  let rankingFetchSeq = 0;
  let activeRankingController = null;
  let siblingPrefetchTimer = null;

  async function renderRanking(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "挖寶";
    const main = $("#main-content");

    if (state.exploreMode === "strategy") {
      await renderStrategy(mySeq);
      return;
    }

    const r = state.ranking;
    r.market = "ALL"; // 固定全市場，不顯示「全部/上市/上櫃/興櫃」第一列
    r.category = getDimCategory(r.dimension);
    const myRankSeq = ++rankingFetchSeq;

    // 取消前一個尚未完成之排行請求，避免快速連點分類時舊請求佔線卡死
    if (activeRankingController) {
      try { activeRankingController.abort(); } catch { }
    }
    const ctrl = new AbortController();
    activeRankingController = ctrl;

    const rankPath = `/rankings?market=ALL&dimension=${r.dimension}&period_days=${r.periodDays}&sort_order=${r.sortOrder}&exclude_low_volume=${r.excludeLowVolume}&limit=50`;
    const cachedRank = swrRead(rankPath);
    const activeDimMeta = RANKING_DIMS.find((d) => d[0] === r.dimension) || RANKING_DIMS[0];
    const supportsPeriod = activeDimMeta[3];
    const activeCat = RANKING_CATEGORIES.find((c) => c.id === r.category) || RANKING_CATEGORIES[0];

    const metricHeaderLabel =
      r.dimension === "tdcc_major" ? "千張增加%" :
      r.dimension === "gov_bank_net" ? "官股買賣超" :
      r.dimension === "major_broker_net" ? "主力買賣超" :
      r.dimension === "foreign_net" ? "外資買賣超" :
      r.dimension === "trust_net" ? "投信買賣超" : activeDimMeta[1];

    const buildRowsHtml = (rankData) => {
      const items = rankData?.items || [];
      if (!items.length) return '<div class="loading-box">此條件目前無符合標的（資料同步中請稍後重整）</div>';
      return items.map((item) => {
        const lq = liveQuotes[item.stock_id];
        const dispP = lq ? lq.price : item.price;
        const dispChg = lq ? lq.change : item.change;
        const dispPct = lq ? lq.change_pct : item.change_pct;
        const prevC = lq?.prev_close || item.prev_close || (dispP - dispChg);
        const pCls = colorCls(dispChg);
        const mCls = r.dimension === "alert_special" || r.dimension === "disposition" ? "gold" : (r.dimension === "tdcc_major" ? "gold" : colorCls(item.primary_value));
        const sparkPts = liveSparklines[item.stock_id] || item.sparkline || [];
        const chgDec = dispP >= 500 ? 1 : 2;
        const tri = dispChg > 0.0001 ? "▲" : (dispChg < -0.0001 ? "▼" : "");
        return `
          <div class="board-swipe-row">
            <div class="swipe-actions">
              <button class="swipe-act-btn swipe-act-watch" data-swipe-watch="${item.stock_id}" data-stock-name="${esc(item.name)}"><span>★</span><span>加入自選</span></button>
            </div>
            <div class="board-row" data-open-stock="${item.stock_id}" data-target-tab="${item.target_tab}">
              <div class="b-col-stock">
                <span class="b-rank mono ${item.rank <= 3 ? "top3" : ""}">${item.rank}</span>
                <div style="min-width:0">
                  <div class="b-name">${esc(item.name)}</div>
                  <div class="b-code-row">
                    <span class="b-code mono">${item.stock_id}</span>
                    ${item.is_disposition ? '<span class="badge badge-warn">處置</span>' : (item.is_attention ? '<span class="badge badge-att">注意</span>' : "")}
                  </div>
                </div>
              </div>
              <div class="b-col-metric">
                <div class="b-metric-val mono ${mCls}">${esc(item.primary_display)}</div>
                ${item.secondary_display ? `<div class="b-metric-sub mono">${esc(item.secondary_display)}</div>` : ""}
              </div>
              <div class="b-col-price">
                <div class="b-price-val" data-live-price="${item.stock_id}">${fmtPriceBox(dispP, dispPct)}</div>
                <div class="b-chg-line mono ${pCls}" data-live-chg="${item.stock_id}">${tri} ${Math.abs(dispChg).toFixed(chgDec)}(${fmtSigned(dispPct, 2, "%")})</div>
              </div>
              <div class="b-col-spark col-spark" data-live-spark="${item.stock_id}" data-sw="78" data-sh="36">
                ${renderSparklineSVG(sparkPts, dispChg >= 0, prevC, 78, 36)}
              </div>
            </div>
          </div>
        `;
      }).join("");
    };

    const paintRanking = (rankData, isLoading = false) => {
      if (mySeq !== tabRenderSeq || state.tab !== "ranking" || state.exploreMode !== "ranking") return;
      const stockOrder = (rankData?.items || []).map((x) => x.stock_id);
      const dateStr = rankData?.data_date ? String(rankData.data_date).slice(5).replace("-", "/") : "--/--";

      main.innerHTML = `
        <div class="sticky-filter" style="top:calc(env(safe-area-inset-top) + 52px)">
          <div style="padding:6px 14px 4px">
            <div class="seg-bar">
              <button class="seg-btn active" data-exp-mode="ranking">熱門排行</button>
              <button class="seg-btn" data-exp-mode="strategy">精選策略</button>
            </div>
          </div>
          <div class="u-tab-bar" style="padding-right:6px">
            <div class="h-scroll" id="ranking-dim-scroll" style="flex:1;gap:4px">
              ${RANKING_DIMS.map(([val, lbl]) => `<button class="u-tab-btn ${r.dimension === val ? "active" : ""}" data-dim="${val}">${lbl}</button>`).join("")}
            </div>
            <button id="btn-all-dims" class="icon-btn" style="width:34px;height:34px;flex-shrink:0" title="展開全部 ${RANKING_DIMS.length} 項排行">☰</button>
          </div>
          <div class="compact-toolbar">
            ${supportsPeriod ? `
              <div class="period-strip">
                ${[1, 3, 5, 10, 20].map((d) => `<button class="period-btn ${r.periodDays === d ? "active" : ""}" data-rank-days="${d}">${d}日</button>`).join("")}
              </div>
            ` : `<span class="sub mono" style="font-size:13px">${esc(rankData ? rankData.date_label : activeDimMeta[2])}</span>`}
            <div class="buysell-toggle">
              <button class="buysell-btn ${r.sortOrder === "desc" ? "active" : ""}" data-rank-sort="desc">買</button>
              <button class="buysell-btn ${r.sortOrder === "asc" ? "active" : ""}" data-rank-sort="asc">賣</button>
            </div>
          </div>
          <div class="board-header">
            <span>股票</span>
            <span style="text-align:right;padding-right:8px">${esc(metricHeaderLabel)}</span>
            <span style="text-align:right;padding-right:8px">股價</span>
            <span style="text-align:right">走勢</span>
          </div>
        </div>

        <div id="ranking-list-wrap">${isLoading ? `<div class="loading-box"><div class="spinner"></div>載入「${esc(activeDimMeta[1])}」排行中...</div>` : buildRowsHtml(rankData)}</div>
        <div class="board-footer-note">更新日期：${esc(dateStr)}，左滑任一列可加入自選｜此功能無買賣推薦之意</div>
      `;

      // 自動讓選中的分類捲動至中間
      const actBtn = main.querySelector(`[data-dim="${r.dimension}"]`);
      if (actBtn) { try { actBtn.scrollIntoView({ inline: "center", block: "nearest" }); } catch { } }

      main.querySelectorAll("[data-exp-mode]").forEach((b) => {
        b.onclick = () => { state.exploreMode = b.dataset.expMode; renderRanking(mySeq); };
      });
      main.querySelectorAll("[data-dim]").forEach((b) => {
        b.onclick = () => {
          r.dimension = b.dataset.dim;
          r.category = getDimCategory(r.dimension);
          renderRanking(mySeq);
        };
      });
      main.querySelectorAll("[data-rank-days]").forEach((b) => {
        b.onclick = () => { r.periodDays = Number(b.dataset.rankDays); renderRanking(mySeq); };
      });
      main.querySelectorAll("[data-rank-sort]").forEach((b) => {
        b.onclick = () => { r.sortOrder = b.dataset.rankSort; renderRanking(mySeq); };
      });
      $("#btn-all-dims").onclick = () => {
        openModal(`挖寶區・全部 ${RANKING_DIMS.length} 項分類排行`, `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 4px 12px;margin-bottom:10px;border-bottom:1px solid var(--border)">
            <span style="font-size:14.5px;font-weight:700">過濾低流動性標的（&lt;300張）</span>
            <label class="ios-switch"><input id="chk-modal-lowvol" type="checkbox" ${r.excludeLowVolume ? "checked" : ""} /></label>
          </div>
          ${RANKING_CATEGORIES.map((cat) => `
            <div style="margin-bottom:12px">
              <div class="sub" style="font-size:12.5px;font-weight:700;margin-bottom:6px">${esc(cat.label)}</div>
              <div class="grid-3">
                ${cat.dims.map((id) => {
                  const meta = RANKING_DIMS.find((d) => d[0] === id);
                  if (!meta) return "";
                  return `<button class="btn-ghost" style="padding:11px 4px;font-size:13px;font-weight:700;${r.dimension === id ? "border-color:var(--gold);color:var(--gold);background:var(--gold-soft)" : ""}" data-pick-dim="${id}">${meta[1]}</button>`;
                }).join("")}
              </div>
            </div>
          `).join("")}
        `);
        const chkLv = $("#chk-modal-lowvol");
        if (chkLv) chkLv.onchange = () => { r.excludeLowVolume = chkLv.checked; closeModal(); renderRanking(mySeq); };
        $("#modal-body").querySelectorAll("[data-pick-dim]").forEach((b) => {
          b.onclick = () => { r.dimension = b.dataset.pickDim; r.category = getDimCategory(r.dimension); closeModal(); renderRanking(mySeq); };
        });
      };

      bindBoardSwipeRows($("#ranking-list-wrap"));
      main.querySelectorAll("[data-open-stock]").forEach((row) => {
        row.onclick = () => openStock(row.dataset.openStock, row.dataset.targetTab === "technical" ? "kline" : "major", stockOrder);
      });
    };

    // 立即切換分類高亮：命中 SWR 快取 0.05s 秒顯，未命中則立即顯示載入動畫
    if (cachedRank) {
      r.data = cachedRank;
      paintRanking(cachedRank, false);
    } else {
      r.data = null;
      paintRanking(null, true);
    }

    try {
      const rank = await apiFetch(rankPath, { signal: ctrl.signal });
      if (mySeq !== tabRenderSeq || myRankSeq !== rankingFetchSeq || state.tab !== "ranking" || state.exploreMode !== "ranking") return;
      r.data = rank;
      paintRanking(rank, false);
      pollLiveQuotes();
      loadLiveSparklines(rank.items || []);

      // 延遲 2.5 秒後才背景輕量預載最多 1 個相鄰子分類，絕不與使用者點擊或縮圖搶佔 0.1 CPU 連線
      clearTimeout(siblingPrefetchTimer);
      const siblingDims = activeCat.dims.filter((d) => d !== r.dimension).slice(0, 1);
      siblingPrefetchTimer = setTimeout(() => {
        if (mySeq !== tabRenderSeq || myRankSeq !== rankingFetchSeq || state.tab !== "ranking") return;
        siblingDims.forEach((sibDim) => {
          const sibPath = `/rankings?market=ALL&dimension=${sibDim}&period_days=${r.periodDays}&sort_order=${r.sortOrder}&exclude_low_volume=${r.excludeLowVolume}&limit=50`;
          if (!swrRead(sibPath)) {
            apiFetch(sibPath).catch(() => { });
          }
        });
      }, 2500);
    } catch (e) {
      if (e && e.name === "AbortError") return;
      if (!cachedRank && mySeq === tabRenderSeq && myRankSeq === rankingFetchSeq && state.tab === "ranking") {
        const wrap = $("#ranking-list-wrap");
        if (wrap) wrap.innerHTML = `<div class="loading-box">無法取得排行資料（${esc(e.message)}），請點右上角重整。</div>`;
      }
    }
  }

  // ==================== 2.5 新聞（焦點財經｜自選新聞） ====================

  async function renderNews(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "新聞";
    const main = $("#main-content");
    const activeGrp = state.groups[Math.min(state.selectedGroupIdx, state.groups.length - 1)] || state.groups[0];
    const wlIds = (activeGrp?.stockIds || []).slice(0, 8).join(",");

    main.innerHTML = `
      <div class="sticky-filter" style="top:calc(env(safe-area-inset-top) + 52px)">
        <div class="u-tab-bar" style="display:grid;grid-template-columns:1fr 1fr">
          <button class="u-tab-btn ${state.newsTab === "focus" ? "active" : ""}" data-news-t="focus">焦點財經</button>
          <button class="u-tab-btn ${state.newsTab === "watchlist" ? "active" : ""}" data-news-t="watchlist">自選新聞</button>
        </div>
      </div>
      <div id="news-feed-body"><div class="loading-box"><div class="spinner"></div>載入最新台股財經報導...</div></div>
    `;

    main.querySelectorAll("[data-news-t]").forEach((b) => {
      b.onclick = () => { state.newsTab = b.dataset.newsT; renderNews(mySeq); };
    });

    try {
      const res = await apiFetch(`/market/news?tab=${state.newsTab}&ids=${encodeURIComponent(wlIds)}&limit=24`);
      if (mySeq !== tabRenderSeq || state.tab !== "news") return;
      const items = res.items || [];
      const box = $("#news-feed-body");
      if (!box) return;
      box.innerHTML = items.map((n) => `
        <a class="news-item" href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:12.5px;margin-bottom:6px">
            <div style="display:flex;align-items:center;gap:6px">
              <span class="badge ${n.category === "重訊" ? "badge-warn" : (n.category === "營收" ? "badge-att" : "badge-twse")}">${esc(n.category || "財經")}</span>
              <span class="gold" style="font-weight:700">${esc(n.source)}</span>
            </div>
            <span class="sub mono">${esc(n.published_at)} ↗</span>
          </div>
          <div style="font-size:16.5px;font-weight:700;line-height:1.45;color:var(--text)">${esc(n.title)}</div>
          ${n.summary ? `<div class="sub" style="font-size:13.5px;margin-top:5px;line-height:1.45">${esc(n.summary)}</div>` : ""}
        </a>
      `).join("") || '<div class="loading-box">暫無最新財經新聞</div>';
    } catch (e) {
      const box = $("#news-feed-body");
      if (box && mySeq === tabRenderSeq && state.tab === "news") {
        box.innerHTML = `<div class="loading-box">新聞載入失敗（${esc(e.message)}）</div>`;
      }
    }
  }

  // ==================== 3. 精選策略（2 欄卡片網格，全模型一眼掌握免橫向拖曳） ====================

  async function renderStrategy(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "挖寶";
    const main = $("#main-content");
    const st = state.strategy;
    main.innerHTML = `
      <div class="sticky-filter" style="top:calc(env(safe-area-inset-top) + 52px)">
        <div style="padding:6px 14px 8px">
          <div class="seg-bar">
            <button class="seg-btn" data-exp-mode="ranking">熱門排行</button>
            <button class="seg-btn active" data-exp-mode="strategy">精選策略</button>
          </div>
        </div>
      </div>
      <div class="loading-box"><div class="spinner"></div>執行多因子籌碼策略運算中...</div>
    `;
    main.querySelectorAll("[data-exp-mode]").forEach((b) => {
      b.onclick = () => { state.exploreMode = b.dataset.expMode; renderRanking(mySeq); };
    });

    try {
      if (!st.presets.length) st.presets = await apiFetch("/strategies/presets");
      const payload = st.customMode ? st.custom : { preset_id: st.selectedPresetId, market: "ALL" };
      st.result = await apiFetch("/strategies/screen", { method: "POST", body: JSON.stringify(payload) });
    } catch (e) {
      if (mySeq === tabRenderSeq && (state.tab === "strategy" || (state.tab === "ranking" && state.exploreMode === "strategy"))) {
        main.innerHTML = `<div class="loading-box">策略運算失敗（${esc(e.message)}）</div>`;
      }
      return;
    }
    if (mySeq !== tabRenderSeq || (state.tab !== "strategy" && !(state.tab === "ranking" && state.exploreMode === "strategy"))) return;

    const presetsHtml = st.presets.map((p) => {
      const locked = p.is_vip_only && !state.isVIP && !auth.permissions.free_vip_strategies;
      const active = !st.customMode && st.selectedPresetId === p.id;
      return `
        <div class="strategy-card ${active ? "active" : ""}" style="opacity:${locked ? 0.68 : 1}" data-preset-id="${p.id}" data-locked="${locked ? "1" : "0"}">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;font-size:10px;margin-bottom:5px;gap:4px">
              <span class="gold" style="font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${active ? "✓ " : ""}${esc(p.subtitle)}</span>
              <span class="mono" style="flex-shrink:0;font-weight:700">${locked ? "🔒 VIP" : `${p.match_count}檔`}</span>
            </div>
            <div style="font-size:13px;font-weight:700;margin-bottom:5px;line-height:1.35">${esc(p.name)}</div>
            <div class="sub" style="font-size:11px;margin-bottom:8px;line-height:1.35">${esc(p.description)}</div>
          </div>
          <div style="display:flex;gap:4px;flex-wrap:wrap">${p.tags.map((t) => `<span class="badge" style="background:var(--bg-elevated);color:var(--text-sub)">${esc(t)}</span>`).join("")}</div>
        </div>
      `;
    }).join("");

    const customPanelHtml = `
      <div class="card" style="display:grid;gap:10px;font-size:13px">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span>大股東張數門檻</span>
          <select id="st-lots" class="select" style="width:130px;padding:6px">
            ${[100, 200, 400, 600, 800, 1000].map((v) => `<option value="${v}" ${st.custom.major_threshold_lots === v ? "selected" : ""}>&gt;${v} 張</option>`).join("")}
          </select>
        </div>
        <label style="display:flex;justify-content:space-between;align-items:center"><span>散戶同步減持</span><input id="st-minor" type="checkbox" ${st.custom.require_minor_down ? "checked" : ""} /></label>
        <label style="display:flex;justify-content:space-between;align-items:center"><span>董監持股穩定</span><input id="st-insider" type="checkbox" ${st.custom.require_insider_stable ? "checked" : ""} /></label>
        <div style="display:flex;justify-content:space-between;align-items:center"><span>外投連買天數下限</span><input id="st-ftdays" class="input" type="number" min="0" max="5" value="${st.custom.min_foreign_trust_buy_days}" style="width:80px;padding:6px;text-align:center" /></div>
        <button id="btn-run-custom" class="btn-primary">執行複合策略篩選</button>
      </div>
    `;

    const matchedIds = (st.result?.items || []).map((x) => x.stock_id);
    const itemsHtml = (st.result?.items || []).map((it) => {
      const lq = liveQuotes[it.stock_id];
      const dispP = lq ? lq.price : it.price;
      const dispPct = lq ? lq.change_pct : it.change_pct;
      const watched = isWatched(it.stock_id);
      return `
      <div class="card" style="margin-bottom:10px;cursor:pointer" data-open-stock="${it.stock_id}">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
          <div><div style="display:flex;align-items:center;gap:6px"><strong>${esc(it.name)}</strong><span class="sub mono" style="font-size:12px">${it.stock_id}</span>${marketBadge(it.market)}</div><div class="sub" style="font-size:11px;margin-top:2px">${esc(it.industry)}・董監 ${it.insider_holding_pct.toFixed(1)}%</div></div>
          <div style="display:flex;align-items:center;gap:8px">
            <div style="text-align:right"><div style="font-weight:700" data-live-price="${it.stock_id}">${fmtPriceBox(dispP, dispPct)}</div><div class="mono ${colorCls(dispPct)}" style="font-size:11px;margin-top:2px" data-live-chg="${it.stock_id}" data-live-fmt="pct">${fmtSigned(dispPct, 2, "%")}</div></div>
            <button type="button" class="icon-btn" style="width:28px;height:28px;font-size:14px;flex-shrink:0;color:${watched ? "var(--gold)" : "var(--text-sub)"}" data-strategy-star="${it.stock_id}" data-stock-name="${esc(it.name)}">${watched ? "★" : "☆"}</button>
          </div>
        </div>
        <div style="display:flex;gap:12px;font-size:12px;margin:8px 0" class="mono">
          <span class="${colorCls(it.major_ratio_wow)}">大戶 ${it.major_ratio_pct.toFixed(1)}% (${fmtSigned(it.major_ratio_wow, 2, "%")})</span>
          <span class="${colorCls(it.inst_5d_net)}">法人5日 ${it.inst_5d_net >= 0 ? "+" : ""}${it.inst_5d_net}張</span>
        </div>
        <div style="display:flex;gap:5px;flex-wrap:wrap">${it.matched_reasons.map((r) => `<span class="badge" style="background:rgba(245,181,46,0.16);color:var(--gold)">${esc(r)}</span>`).join("")}</div>
      </div>
    `;
    }).join("") || '<div class="loading-box">目前條件無符合標的</div>';

    main.innerHTML = `
      <div class="sticky-filter" style="top:calc(env(safe-area-inset-top) + 52px)">
        <div style="padding:6px 14px 8px">
          <div class="seg-bar">
            <button class="seg-btn" data-exp-mode="ranking">熱門排行</button>
            <button class="seg-btn active" data-exp-mode="strategy">精選策略</button>
          </div>
        </div>
      </div>
      <div class="section-pad">
        <div class="seg-bar" style="margin-bottom:12px">
          <button class="seg-btn ${!st.customMode ? "active" : ""}" data-st-mode="preset">精選策略模型（${st.presets.length}）</button>
          <button class="seg-btn ${st.customMode ? "active" : ""}" data-st-mode="custom">自訂複合條件</button>
        </div>
        ${!st.customMode ? `<div class="strategy-grid">${presetsHtml}</div>` : `<div style="margin-bottom:14px">${customPanelHtml}</div>`}
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
          <strong style="font-size:16px">符合條件標的（${st.result?.total_matched || 0} 檔）</strong>
          <span class="sub mono" style="font-size:12.5px">集保：${st.result?.tdcc_date || "-"}</span>
        </div>
        ${itemsHtml}
      </div>
    `;

    main.querySelectorAll("[data-exp-mode]").forEach((b) => {
      b.onclick = () => { state.exploreMode = b.dataset.expMode; renderRanking(mySeq); };
    });

    main.querySelectorAll("[data-st-mode]").forEach((b) => { b.onclick = () => { st.customMode = b.dataset.stMode === "custom"; renderStrategy(mySeq); }; });
    main.querySelectorAll("[data-preset-id]").forEach((c) => {
      c.onclick = () => {
        if (c.dataset.locked === "1") { showToast("此為 VIP 進階策略，可至「設定通知」開啟 VIP 體驗！"); return; }
        st.selectedPresetId = c.dataset.presetId;
        renderStrategy(mySeq);
      };
    });
    const runBtn = $("#btn-run-custom");
    if (runBtn) runBtn.onclick = () => {
      st.custom.major_threshold_lots = Number($("#st-lots").value);
      st.custom.require_minor_down = $("#st-minor").checked;
      st.custom.require_insider_stable = $("#st-insider").checked;
      st.custom.min_foreign_trust_buy_days = Number($("#st-ftdays").value || 0);
      renderStrategy(mySeq);
    };
    main.querySelectorAll("[data-strategy-star]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        openWatchlistPickerModal(btn.dataset.strategyStar, btn.dataset.stockName, (nowWatched) => {
          btn.textContent = nowWatched ? "★" : "☆";
          btn.style.color = nowWatched ? "var(--gold)" : "var(--text-sub)";
        });
      };
    });
    main.querySelectorAll("[data-open-stock]").forEach((c) => { c.onclick = () => openStock(c.dataset.openStock, "kline", matchedIds); });
    pollLiveQuotes();
  }

  // ==================== 4. 個股全螢幕看盤（40px 主報價＋右上 🔔★＋滿版無框圖表） ====================

  async function renderDetail(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "個股看盤";
    const main = $("#main-content");
    const sid = state.activeStockId;
    const thr = getThr(sid);

    main.innerHTML = `
      <div class="detail-topbar">
        <button id="btn-det-back-loading" class="icon-btn back-btn" aria-label="返回">
          <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6" /></svg>
        </button>
        <strong class="detail-stock-title mono">${esc(sid)}</strong>
        <div style="width:72px"></div>
      </div>
      <div class="loading-box"><div class="spinner"></div>載入 ${esc(sid)} 即時行情與籌碼分析...</div>
    `;
    const bkLoading = $("#btn-det-back-loading");
    if (bkLoading) bkLoading.onclick = closeDetailAndGoBack;

    let info;
    try {
      info = await apiFetch(`/stocks/${sid}?major_threshold_lots=${thr.major}&minor_threshold_lots=${thr.minor}`);
    } catch (e) {
      if (mySeq === tabRenderSeq && state.tab === "detail") {
        main.innerHTML = `
          <div class="detail-topbar">
            <button id="btn-det-back-err" class="icon-btn back-btn" aria-label="返回">‹</button>
            <strong class="detail-stock-title">${esc(sid)}</strong>
            <div style="width:36px"></div>
          </div>
          <div class="loading-box">找不到 ${esc(sid)} 或伺服器載入中（${esc(e.message)}）</div>
        `;
        const bke = $("#btn-det-back-err");
        if (bke) bke.onclick = closeDetailAndGoBack;
      }
      return;
    }
    if (mySeq !== tabRenderSeq || state.tab !== "detail") return;

    const s = info.stock;
    const lq = liveQuotes[s.stock_id];
    const dispP = lq ? lq.price : s.price;
    const dispChg = lq ? lq.change : s.change;
    const dispPct = lq ? lq.change_pct : s.change_pct;
    const dispVol = lq?.volume || s.volume || 0;
    const dec = dispP >= 500 ? 1 : 2;
    const tri = dispChg > 0.0001 ? "▲" : (dispChg < -0.0001 ? "▼" : "—");
    const cCls = colorCls(dispChg);
    const watched = isWatched(s.stock_id);
    const listIdx = state.navStockList.indexOf(sid);
    const canNav = state.navStockList.length > 1;
    const mktText = s.market === "TWSE" ? "上市" : (s.market === "TPEx" ? "上櫃" : "興櫃");

    main.innerHTML = `
      <div class="detail-topbar">
        <button id="btn-det-back" class="icon-btn back-btn" title="返回" aria-label="返回">
          <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6" /></svg>
        </button>
        <div class="detail-nav-center">
          ${canNav ? `<button id="btn-prev-stock" class="icon-btn" style="width:30px;height:30px;font-size:13px;color:var(--text-sub)">◀</button>` : ""}
          <span class="detail-stock-title"><span class="mono" style="margin-right:5px">${s.stock_id}</span>${esc(s.name)}</span>
          ${canNav ? `<button id="btn-next-stock" class="icon-btn" style="width:30px;height:30px;font-size:13px;color:var(--text-sub)">▶</button>` : ""}
        </div>
        <div style="display:flex;align-items:center;gap:2px">
          <button id="btn-det-alert" class="icon-btn" title="快速設定到價通知" aria-label="設定通知">
            <svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
              <path d="M13.73 21a2 2 0 0 1-3.46 0" />
            </svg>
          </button>
          <button id="btn-det-star" class="icon-btn" style="font-size:22px;color:${watched ? "var(--gold)" : "var(--text)"}" title="加入自選分類" aria-label="加入自選">${watched ? "★" : "☆"}</button>
        </div>
      </div>

      <div class="detail-hero">
        <div style="display:flex;align-items:center;gap:12px">
          <div class="detail-price-big" data-live-price="${s.stock_id}">${fmtPriceBox(dispP, dispPct)}</div>
          <div class="detail-chg-stack" data-live-chg-lines="${s.stock_id}">
            <div class="mono ${cCls}">${tri} ${Math.abs(dispChg).toFixed(dec)}</div>
            <div class="mono ${cCls}">${fmtSigned(dispPct, 2, "%")}</div>
          </div>
        </div>
        <div style="text-align:right">
          <div class="sub mono" style="font-size:13px" data-live-vol="${s.stock_id}">總量 ${dispVol.toLocaleString()}張</div>
          <div style="display:flex;justify-content:flex-end;gap:5px;margin-top:6px">
            <span class="outline-chip">${mktText}</span>
            <span class="outline-chip">${esc(s.industry)}</span>
          </div>
        </div>
      </div>

      <div class="u-tab-bar" style="padding-right:6px">
        <div class="h-scroll" style="flex:1;gap:4px" id="detail-subtab-scroll">
          ${DETAIL_TABS.map(([k, lbl]) => `<button class="u-tab-btn ${state.detailSection === k ? "active" : ""}" data-det-sec="${k}">${lbl}</button>`).join("")}
        </div>
        <button id="btn-all-subtabs" class="icon-btn" style="width:34px;height:34px;flex-shrink:0" title="展開全部分頁">☰</button>
      </div>

      <div id="detail-body">
        <div class="loading-box"><div class="spinner"></div>載入分頁圖表中...</div>
      </div>
    `;

    // 綁定頂部互動
    $("#btn-det-back").onclick = closeDetailAndGoBack;
    $("#btn-det-alert").onclick = () => openQuickAlertModal(s.stock_id, s.name, liveQuotes[s.stock_id]?.price ?? s.price);
    $("#btn-det-star").onclick = () => {
      openWatchlistPickerModal(s.stock_id, s.name, (nowWatched) => {
        const starBtn = $("#btn-det-star");
        if (starBtn) {
          starBtn.textContent = nowWatched ? "★" : "☆";
          starBtn.style.color = nowWatched ? "var(--gold)" : "var(--text)";
        }
      });
    };
    if (canNav) {
      $("#btn-prev-stock").onclick = () => {
        const nextIdx = (listIdx <= 0 ? state.navStockList.length - 1 : listIdx - 1);
        state.activeStockId = state.navStockList[nextIdx];
        renderDetail();
      };
      $("#btn-next-stock").onclick = () => {
        const nextIdx = (listIdx + 1) % state.navStockList.length;
        state.activeStockId = state.navStockList[nextIdx];
        renderDetail();
      };
    }
    main.querySelectorAll("[data-det-sec]").forEach((b) => {
      b.onclick = () => { state.detailSection = b.dataset.detSec; renderDetailBody(info); highlightActiveSubtab(); };
    });
    $("#btn-all-subtabs").onclick = () => {
      openModal("切換個股分析分頁", `
        <div class="grid-3">
          ${DETAIL_TABS.map(([k, lbl]) => `
            <button class="btn-ghost" style="padding:12px 6px;font-size:13px;font-weight:700;${state.detailSection === k ? "border-color:var(--gold);color:var(--gold)" : ""}" data-pick-sec="${k}">${lbl}</button>
          `).join("")}
        </div>
      `);
      $("#modal-body").querySelectorAll("[data-pick-sec]").forEach((b) => {
        b.onclick = () => { state.detailSection = b.dataset.pickSec; closeModal(); renderDetailBody(info); highlightActiveSubtab(); };
      });
    };

    function highlightActiveSubtab() {
      main.querySelectorAll("[data-det-sec]").forEach((b) => {
        const isAct = b.dataset.detSec === state.detailSection;
        b.classList.toggle("active", isAct);
        if (isAct) b.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
      });
    }
    highlightActiveSubtab();
    pollLiveQuotes();
    await renderDetailBody(info, mySeq);
  }

  async function renderDetailBody(info, mySeq = tabRenderSeq) {
    if (mySeq !== tabRenderSeq || state.tab !== "detail") return;
    const body = $("#detail-body");
    if (!body) return;
    const sid = state.activeStockId;
    const sec = state.detailSection;
    if (!canAccessDetailSection(sec)) {
      body.innerHTML = `
        <div class="card" style="text-align:center;padding:28px 16px">
          <div style="font-size:28px;margin-bottom:8px">🔒</div>
          <div style="font-weight:700;font-size:15px;margin-bottom:6px">此進階分析功能目前限 VIP 會員使用</div>
          <div class="sub" style="font-size:12px;line-height:1.5;margin-bottom:12px">即時分時走勢與多週期 K 線為免費基本功能，您可以自由切換檢視；如需開通 VIP 權限請洽管理員審批升級。</div>
          <button class="btn-primary" style="max-width:200px" id="btn-back-kline">返回 K 線看盤</button>
        </div>
      `;
      const bk = $("#btn-back-kline");
      if (bk) bk.onclick = () => { state.detailSection = "kline"; renderDetailBody(info, mySeq); };
      return;
    }
    body.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入資料與繪製圖表中...</div>`;

    try {
      if (sec === "intraday") {
        await renderSubIntraday(body, sid);
      } else if (sec === "kline") {
        await renderSubKLine(body, sid);
      } else if (sec === "major") {
        await renderSubMajorWeekly(body, sid);
      } else if (sec === "broker_daily") {
        await renderSubBrokerDaily(body, sid);
      } else if (sec === "broker_mf") {
        await renderSubBrokerMainForce(body, sid);
      } else if (sec === "inst") {
        await renderSubInstitutional(body, sid);
      } else if (sec === "margin") {
        await renderSubMargin(body, sid);
      } else if (sec === "day_trade") {
        await renderSubDayTrade(body, sid);
      } else if (sec === "sbl") {
        await renderSubSBL(body, sid);
      } else if (sec === "dist") {
        await renderSubDistribution(body, sid);
      } else if (sec === "news") {
        await renderSubNews(body, sid);
      } else if (sec === "revenue") {
        await renderSubRevenue(body, sid);
      } else if (sec === "earnings") {
        await renderSubEarnings(body, sid);
      } else if (sec === "dividend") {
        await renderSubDividend(body, sid);
      } else {
        renderSubFundamental(body, info.stock);
      }
    } catch (e) {
      body.innerHTML = `<div class="loading-box">分頁載入失敗：${esc(e.message)}</div>`;
    }
  }

  // ---- 4-1. 走勢（即時分時＋十字線＋五檔委買賣） ----
  async function renderSubIntraday(body, sid) {
    const data = await apiFetch(`/stocks/${sid}/intraday`);
    const q = data.quote;
    const bids = q.bids || [];
    const asks = q.asks || [];
    const maxObVol = Math.max(1, ...bids.map((x) => x.volume), ...asks.map((x) => x.volume));
    const totBid = bids.reduce((a, b) => a + b.volume, 0);
    const totAsk = asks.reduce((a, b) => a + b.volume, 0);

    const obRows = [0, 1, 2, 3, 4].map((i) => {
      const b = bids[i], a = asks[i];
      const bw = b ? Math.max(6, (b.volume / maxObVol) * 100) : 0;
      const aw = a ? Math.max(6, (a.volume / maxObVol) * 100) : 0;
      return `
        <div class="orderbook-row mono">
          <span style="text-align:right">${b ? b.volume : "-"}</span>
          <div class="ob-bar-wrap-l"><div class="ob-bar-bid" style="width:${bw}%"></div></div>
          <span class="up" style="text-align:right;font-weight:700">${b ? b.price.toFixed(2) : "-"}</span>
          <span class="down" style="text-align:left;font-weight:700">${a ? a.price.toFixed(2) : "-"}</span>
          <div class="ob-bar-wrap-r"><div class="ob-bar-ask" style="width:${aw}%"></div></div>
          <span>${a ? a.volume : "-"}</span>
        </div>
      `;
    }).join("");

    body.innerHTML = `
      <div class="chart-bleed">
        <div id="intraday-info" style="font-size:12.5px;padding:4px 14px 6px;min-height:20px" class="sub">手指點擊或左右滑動可查看分時十字價量</div>
        <div id="intraday-chart-box"></div>
        <div style="display:flex;justify-content:space-between;font-size:11.5px;padding:6px 14px 0" class="sub mono">
          <span>來源：${q.source === "twse_mis_cnyes_1m" ? "TWSE MIS 五檔＋每分鐘走勢" : (q.source === "twse_mis" ? "TWSE MIS 即時五檔" : "盤後資料庫")}</span>
          <span>${esc(q.updated_time)}</span>
        </div>
      </div>

      <div class="frameless-block">
        <div style="display:flex;justify-content:space-between;font-size:14.5px;margin-bottom:10px" class="mono">
          <span>開 <strong class="${colorCls(q.open - q.prev_close)}">${q.open.toFixed(2)}</strong></span>
          <span>高 <strong class="up">${q.high.toFixed(2)}</strong></span>
          <span>低 <strong class="down">${q.low.toFixed(2)}</strong></span>
          <span>振幅 <strong>${q.amplitude_pct.toFixed(2)}%</strong></span>
        </div>
        ${(q.inner_ratio_pct > 0 || q.outer_ratio_pct > 0) ? `
        <div class="ratio-bar" style="height:10px;margin-bottom:5px">
          <div class="ratio-down" style="width:${q.inner_ratio_pct}%"></div>
          <div class="ratio-up" style="flex:1"></div>
        </div>
        <div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:12px" class="mono">
          <span class="down">內盤比 ${q.inner_ratio_pct.toFixed(1)}%</span>
          <span class="up">外盤比 ${q.outer_ratio_pct.toFixed(1)}%</span>
        </div>` : '<div class="sub" style="font-size:12.5px;margin-bottom:10px">目前無即時內外盤五檔明細</div>'}
        <div style="display:grid;grid-template-columns:1fr 1fr;font-size:13px;margin-bottom:6px" class="sub">
          <span>委買量　　　買價</span><span style="text-align:right">賣價　　　委賣量</span>
        </div>
        ${obRows}
        <div style="display:flex;justify-content:space-between;font-size:14.5px;border-top:1px solid var(--border);padding-top:8px;margin-top:6px" class="mono">
          <span>委買合計 <strong class="up">${totBid}</strong></span>
          <span>委賣合計 <strong class="down">${totAsk}</strong></span>
        </div>
      </div>
    `;

    ChipCharts.mountIntradayChart($("#intraday-chart-box"), data, $("#intraday-info"));
    // 盤中每 15 秒自動靜默重繪即時分時走勢與五檔委買賣，零閃爍持續推進！
    clearTimeout(intradayChartTimer);
    if (data.is_market_open) {
      intradayChartTimer = setTimeout(() => {
        if (!document.hidden && state.tab === "detail" && state.activeStockId === sid && state.detailSection === "intraday" && document.body.contains(body)) {
          renderSubIntraday(body, sid).catch(() => { });
        }
      }, 15000);
    }
  }

  // ---- 4-2. K線（日/週/月/60/30/15/5/1分 + 還原 + KD + MACD + 手指十字標線） ----
  async function renderSubKLine(body, sid) {
    const kl = state.kline;
    const isMin = kl.interval.endsWith("m");
    const minOpts = [["60m", "60分"], ["30m", "30分"], ["15m", "15分"], ["5m", "5分"], ["1m", "1分"]];

    body.innerHTML = `
      <div style="display:flex;align-items:center;gap:10px;padding:10px 12px 6px">
        <div class="seg-bar" style="flex:1">
          <button class="seg-btn ${kl.interval === "1d" ? "active" : ""}" data-kl-int="1d">日線</button>
          <button class="seg-btn ${kl.interval === "1wk" ? "active" : ""}" data-kl-int="1wk">週線</button>
          <button class="seg-btn ${kl.interval === "1mo" ? "active" : ""}" data-kl-int="1mo">月線</button>
          <select id="kl-min-sel" class="seg-btn ${isMin ? "active" : ""}" style="border:none;outline:none;text-align:center">
            ${minOpts.map(([v, l]) => `<option value="${v}" ${kl.minutePick === v ? "selected" : ""}>${l}▾</option>`).join("")}
          </select>
        </div>
        <label class="ios-switch">
          <span>還原</span>
          <input id="kl-adj" type="checkbox" ${kl.adjusted ? "checked" : ""} />
        </label>
      </div>

      <div class="chart-bleed">
        <div id="kl-header" style="padding:2px 12px 6px;min-height:38px"></div>
        <div id="kl-canvas"><div class="loading-box"><div class="spinner"></div>載入 ${kl.interval} K 線與 KD/MACD...</div></div>
      </div>
    `;

    body.querySelectorAll("[data-kl-int]").forEach((b) => {
      b.onclick = () => { kl.interval = b.dataset.klInt; renderSubKLine(body, sid); };
    });
    const minSel = $("#kl-min-sel");
    minSel.onchange = () => { kl.minutePick = minSel.value; kl.interval = minSel.value; renderSubKLine(body, sid); };
    minSel.onclick = () => { if (!kl.interval.endsWith("m")) { kl.interval = kl.minutePick; renderSubKLine(body, sid); } };
    $("#kl-adj").onchange = (e) => { kl.adjusted = e.target.checked; renderSubKLine(body, sid); };

    const res = await apiFetch(`/stocks/${sid}/kline?interval=${kl.interval}&adjusted=${kl.adjusted}&limit=180`);
    const subPanels = [
      {
        type: "kd",
        title: "KD",
        formatValue: (b) => `K(9): ${b.k != null ? b.k.toFixed(2) : "-"}   D(9): ${b.d != null ? b.d.toFixed(2) : "-"}`,
        valueColor: () => "#ef4444"
      },
      {
        type: "macd",
        title: "MACD",
        formatValue: (b) => `DIF: ${b.dif.toFixed(2)}  MACD: ${b.macd.toFixed(2)}  D-M: ${b.osc.toFixed(2)}`,
        valueColor: (b) => (b.osc >= 0 ? "#ef4444" : "#22c55e")
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#kl-canvas"), res.bars, subPanels, $("#kl-header"));
  }

  // ---- 4-3. 大股東週報（6x6 彈性張數選擇＋雙圖同步十字線＋近 10 週大小股東持股明細＆VIP 持股人數） ----
  async function renderSubMajorWeekly(body, sid) {
    const thr = getThr(sid);
    const majorOpts = [100, 200, 400, 600, 800, 1000];
    const minorOpts = [10, 20, 30, 40, 50, 100];
    const reqDays = state.majorChart.days || 240;
    const exclOdd = state.majorChart.excludeOddLots !== false;
    const isVipUser = Boolean(state.isVIP || auth.user?.is_super_admin);
    if (state.majorChart.tableTab === "holders" && !isVipUser) {
      state.majorChart.tableTab = "ratio";
    }
    const activeTab = state.majorChart.tableTab || "ratio";

    body.innerHTML = `<div class="loading-box"><div class="spinner"></div>載入近 1 年官方集保大股東週報...</div>`;

    // 併發同時拉取 aligned 與 chips（冷門股由後端 0ms 背景補齊 52 週 TDCC，前端先秒顯既有歷史並在 4.5 秒後靜默刷新！）
    const [aligned, chips] = await Promise.all([
      apiFetch(`/stocks/${sid}/charts/aligned?major_threshold_lots=${thr.major}&minor_threshold_lots=${thr.minor}&days=${reqDays}&exclude_odd_lots=${exclOdd}`),
      apiFetch(`/stocks/${sid}/chips?major_threshold_lots=${thr.major}&minor_threshold_lots=${thr.minor}&exclude_odd_lots=${exclOdd}`)
    ]);
    const isBackfilling = Boolean(aligned._backfilling || chips._backfilling);

    // 整理近 10 週（最新週在最上方）並計算與前一週之比例／人數增減
    const histAll = chips.history || [];
    const recent10 = [];
    for (let i = histAll.length - 1; i >= 0 && recent10.length < 10; i--) {
      const cur = histAll[i];
      const prev = i > 0 ? histAll[i - 1] : null;
      recent10.push({
        dateLabel: String(cur.data_date || "").slice(5).replace("-", "/"),
        majorRatio: Number(cur.major_ratio_pct || 0),
        majorRatioWow: prev ? Number((cur.major_ratio_pct - prev.major_ratio_pct).toFixed(2)) : 0,
        majorHolders: Number(cur.major_holders || 0),
        majorHoldersWow: prev ? (cur.major_holders - prev.major_holders) : 0,
        minorRatio: Number(cur.minor_ratio_pct || 0),
        minorRatioWow: prev ? Number((cur.minor_ratio_pct - prev.minor_ratio_pct).toFixed(2)) : 0,
        minorHolders: Number(cur.minor_holders || 0),
        minorHoldersWow: prev ? (cur.minor_holders - prev.minor_holders) : 0,
        totalHolders: Number(cur.total_holders || 0),
        totalHoldersWow: prev ? (cur.total_holders - prev.total_holders) : 0
      });
    }

    const fmtWowInt = (v) => (v > 0 ? `+${v.toLocaleString()}` : (v < 0 ? v.toLocaleString() : "+0"));
    const wowCls = (v) => (v > 0.0001 ? "up" : (v < -0.0001 ? "down" : "flat"));

    const buildTableHtml = () => {
      if (!recent10.length) {
        return '<div class="frameless-block sub" style="text-align:center;padding:24px">該股尚無集保週報紀錄（週五盤後自動更新全市場集保資料）</div>';
      }
      if (state.majorChart.tableTab === "holders") {
        return `
          <div class="data-table-head" style="grid-template-columns:22% 24% 27% 27%;text-align:right;line-height:1.35">
            <span style="text-align:left">日期</span>
            <span>大股東<br/>持股人數</span>
            <span>小股東<br/>持股人數</span>
            <span>股東<br/>總人數</span>
          </div>
          ${recent10.map((r) => `
            <div class="data-table-row mono" style="grid-template-columns:22% 24% 27% 27%;padding:12px 14px">
              <span style="font-size:16px;color:var(--text)">${esc(r.dateLabel)}</span>
              <div style="text-align:right;line-height:1.3">
                <div style="font-size:18px;font-weight:700" class="${r.majorHoldersWow === 0 ? "" : wowCls(r.majorHoldersWow)}">${r.majorHolders.toLocaleString()}</div>
                <div style="font-size:13px;margin-top:2px" class="${wowCls(r.majorHoldersWow)}">${fmtWowInt(r.majorHoldersWow)}</div>
              </div>
              <div style="text-align:right;line-height:1.3">
                <div style="font-size:18px;font-weight:700" class="${r.minorHoldersWow === 0 ? "" : wowCls(r.minorHoldersWow)}">${r.minorHolders.toLocaleString()}</div>
                <div style="font-size:13px;margin-top:2px" class="${wowCls(r.minorHoldersWow)}">${fmtWowInt(r.minorHoldersWow)}</div>
              </div>
              <div style="text-align:right;line-height:1.3">
                <div style="font-size:18px;font-weight:700" class="${r.totalHoldersWow === 0 ? "" : wowCls(r.totalHoldersWow)}">${r.totalHolders.toLocaleString()}</div>
                <div style="font-size:13px;margin-top:2px" class="${wowCls(r.totalHoldersWow)}">${fmtWowInt(r.totalHoldersWow)}</div>
              </div>
            </div>
          `).join("")}
        `;
      }
      return `
        <div class="data-table-head" style="grid-template-columns:18% 22% 22% 18% 20%;text-align:right;line-height:1.35">
          <span style="text-align:left">日期</span>
          <span>大股東<br/>持股比例(%)</span>
          <span>大股東<br/>持股變動(%)</span>
          <span>大股東<br/>持股人數</span>
          <span>小股東<br/>持股比例(%)</span>
        </div>
        ${recent10.map((r) => `
          <div class="data-table-row mono" style="grid-template-columns:18% 22% 22% 18% 20%;padding:13px 14px;font-size:16.5px">
            <span style="color:var(--text)">${esc(r.dateLabel)}</span>
            <span style="text-align:right;font-weight:700" class="${r.majorRatioWow === 0 ? "" : wowCls(r.majorRatioWow)}">${r.majorRatio.toFixed(2)}</span>
            <span style="text-align:right;font-weight:700" class="${wowCls(r.majorRatioWow)}">${fmtSigned(r.majorRatioWow, 2)}</span>
            <span style="text-align:right;font-weight:700" class="${wowCls(r.majorHoldersWow)}">${r.majorHolders.toLocaleString()}</span>
            <span style="text-align:right;font-weight:700" class="${r.minorRatioWow === 0 ? "" : wowCls(r.minorRatioWow)}">${r.minorRatio.toFixed(2)}</span>
          </div>
        `).join("")}
      `;
    };

    body.innerHTML = `
      <div class="thr-bar">
        <span class="thr-lbl">大股東 &gt;</span>
        ${majorOpts.map((v) => `<button class="thr-u-btn mono ${thr.major === v ? "active" : ""}" data-set-maj="${v}">${v}</button>`).join("")}
      </div>
      <div class="thr-bar">
        <span class="thr-lbl">小股東 &lt;</span>
        ${minorOpts.map((v) => `<button class="thr-u-btn mono ${thr.minor === v ? "active-cyan" : ""}" data-set-min="${v}">${v}</button>`).join("")}
      </div>

      <div class="chart-bleed">
        ${isBackfilling ? `<div style="padding:5px 14px;font-size:12px;color:var(--gold);background:var(--gold-soft);border-bottom:1px solid var(--border)">⏳ 正在背景補齊近 1 年官方集保 52 週完整明細，數秒後將自動更新...</div>` : ""}
        <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 14px 4px;font-size:13px">
          <span><span class="up">■ 股價</span>　<span class="gold">■ 大股東持股%</span></span>
          <label class="ios-switch" style="font-size:12.5px">
            <span>固定刻度</span>
            <input id="chk-fixed-scale" type="checkbox" ${state.majorChart.fixedScale ? "checked" : ""} />
          </label>
        </div>
        <div id="dual-chip-canvas"></div>
      </div>

      <div style="padding:16px 14px 10px">
        <div style="text-align:center;font-size:16.5px;font-weight:700;color:var(--text-sub);margin-bottom:12px">近 10 週大小股東持股明細</div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px">
          <div class="seg-bar" style="flex:1;max-width:280px">
            <button class="seg-btn ${activeTab === "ratio" ? "active" : ""}" data-maj-tbl="ratio">持股比例</button>
            <button class="seg-btn ${activeTab === "holders" ? "active" : ""}" data-maj-tbl="holders">持股人數 <sup class="gold" style="font-size:10px;font-style:italic;font-weight:800">VIP</sup></button>
          </div>
          <label class="ios-switch" style="flex-direction:column;align-items:center;gap:4px;font-size:12px">
            <span>剔除零股</span>
            <input id="chk-excl-odd" type="checkbox" ${exclOdd ? "checked" : ""} />
          </label>
        </div>
      </div>
      <div id="major-10w-table">${buildTableHtml()}</div>
    `;

    body.querySelectorAll("[data-set-maj]").forEach((b) => {
      b.onclick = () => { setThr(sid, { major: Number(b.dataset.setMaj) }); renderSubMajorWeekly(body, sid); };
    });
    body.querySelectorAll("[data-set-min]").forEach((b) => {
      b.onclick = () => { setThr(sid, { minor: Number(b.dataset.setMin) }); renderSubMajorWeekly(body, sid); };
    });
    $("#chk-fixed-scale").onchange = (e) => { state.majorChart.fixedScale = e.target.checked; renderSubMajorWeekly(body, sid); };
    $("#chk-excl-odd").onchange = (e) => {
      state.majorChart.excludeOddLots = e.target.checked;
      renderSubMajorWeekly(body, sid);
    };
    body.querySelectorAll("[data-maj-tbl]").forEach((b) => {
      b.onclick = () => {
        const nextTab = b.dataset.majTbl;
        if (nextTab === "holders" && !(state.isVIP || auth.user?.is_super_admin)) {
          openModal("🔒 持股人數週變動明細（VIP 專屬）", `
            <div style="display:grid;gap:12px;font-size:13.5px;line-height:1.6">
              <div class="card" style="background:var(--gold-soft);border-color:rgba(223,186,118,0.45)">
                <div class="gold" style="font-weight:800;margin-bottom:4px">大股東／小股東／總股東人數追蹤</div>
                <div>升級 <strong>VIP 會員</strong> 即可切換檢視近 10 週大股東人數、小股東人數與股東總人數的每週增減變化（支援一鍵剔除零股），精準掌握籌碼集中度！</div>
              </div>
              <button id="btn-vip-holders-ok" type="button" class="btn-primary">我知道了</button>
            </div>
          `);
          const okB = $("#btn-vip-holders-ok");
          if (okB) okB.onclick = closeModal;
          return;
        }
        state.majorChart.tableTab = nextTab;
        body.querySelectorAll("[data-maj-tbl]").forEach((btn) => btn.classList.toggle("active", btn.dataset.majTbl === nextTab));
        const tblBox = $("#major-10w-table");
        if (tblBox) tblBox.innerHTML = buildTableHtml();
      };
    });

    ChipCharts.mountDualChipChart($("#dual-chip-canvas"), aligned.points, thr.major, thr.minor, state.majorChart.fixedScale);
    if (isBackfilling && !body.dataset.bfRetryMajor) {
      body.dataset.bfRetryMajor = sid;
      setTimeout(() => {
        if (state.tab === "detail" && state.activeStockId === sid && state.detailSection === "major" && document.body.contains(body)) {
          renderSubMajorWeekly(body, sid);
        }
      }, 4800);
    }
  }

  // ---- 4-4. 分點日報（天數 1/3/5/10/20/60/120 日 + 買賣 Top10 對稱表） ----
  async function renderSubBrokerDaily(body, sid) {
    const days = state.brokerDaily.days;
    const dayOpts = [1, 3, 5, 10, 20, 60, 120];
    const rep = await apiFetch(`/stocks/${sid}/brokers/report?days=${days}`);
    const hasData = (rep.buy_top10?.length || 0) > 0 || (rep.sell_top10?.length || 0) > 0;
    const maxNet = Math.max(1, ...(rep.buy_top10 || []).map((x) => x.net_lots), ...(rep.sell_top10 || []).map((x) => x.net_lots));

    const rowsHtml = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((i) => {
      const b = rep.buy_top10[i], s = rep.sell_top10[i];
      const bw = b ? Math.max(12, (b.net_lots / maxNet) * 100) : 0;
      const sw = s ? Math.max(12, (s.net_lots / maxNet) * 100) : 0;
      return `
        <div class="broker-sym-row">
          <div style="cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" data-track-code="${b?.broker_code || ""}" data-track-name="${esc(b?.broker_name || "")}">
            ${b?.is_tracked ? "📌 " : ""}${esc(b?.broker_name || "-")}
          </div>
          <div class="broker-bar-cell" style="justify-content:flex-end">
            <div class="broker-bar-bg" style="right:0;width:${bw}%;background:rgba(239,68,68,0.28)"></div>
            <strong class="mono up" style="position:relative;z-index:1">${b ? b.net_lots.toLocaleString() : "-"}</strong>
          </div>
          <div class="broker-bar-cell" style="justify-content:flex-start">
            <div class="broker-bar-bg" style="left:0;width:${sw}%;background:rgba(34,197,94,0.28)"></div>
            <strong class="mono down" style="position:relative;z-index:1">${s ? s.net_lots.toLocaleString() : "-"}</strong>
          </div>
          <div style="text-align:right;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" data-track-code="${s?.broker_code || ""}" data-track-name="${esc(s?.broker_name || "")}">
            ${esc(s?.broker_name || "-")}${s?.is_tracked ? " 📌" : ""}
          </div>
        </div>
      `;
    }).join("");

    const totAll = Math.max(1, rep.total_buy_top10 + rep.total_sell_top10);
    const buyPct = (rep.total_buy_top10 / totAll) * 100;

    body.innerHTML = `
      <div class="thr-bar">
        <span class="thr-lbl" style="width:46px">天數</span>
        ${dayOpts.map((d) => `<button class="thr-u-btn mono ${days === d ? "active" : ""}" data-bd-days="${d}">${d}日</button>`).join("")}
      </div>

      ${hasData ? `
      <div class="frameless-block">
        <div class="broker-sym-row sub" style="font-size:12.5px;padding-top:0">
          <span>買超 Top10</span><span style="text-align:right">買超(張)</span><span>賣超(張)</span><span style="text-align:right">賣超 Top10</span>
        </div>
        ${rowsHtml}
        <div style="margin-top:14px">
          <div style="display:flex;justify-content:space-between;font-size:14px;margin-bottom:5px" class="mono">
            <span class="up">Top10 總買超 <strong>${rep.total_buy_top10.toLocaleString()}</strong></span>
            <span class="down">Top10 總賣超 <strong>${rep.total_sell_top10.toLocaleString()}</strong></span>
          </div>
          <div class="ratio-bar" style="height:10px">
            <div class="ratio-up" style="width:${buyPct.toFixed(1)}%"></div>
            <div class="ratio-down" style="flex:1"></div>
          </div>
          <div class="sub" style="font-size:12px;margin-top:8px">💡 點擊任一券商分點可加入個人「追蹤分點」・${esc(rep.note)}</div>
        </div>
      </div>` : `
      <div class="section-pad">
        <div class="card" style="text-align:center;padding:28px 16px">
          <div style="font-size:28px;margin-bottom:8px">🏦</div>
          <div style="font-weight:700;font-size:16px;margin-bottom:6px">暫無真實券商分點日報資料</div>
          <div class="sub" style="font-size:13.5px;line-height:1.5">${esc(rep.note || "此標的暫無公開分點進出紀錄（如興櫃個股或資料尚未公布）")}</div>
        </div>
      </div>`}
    `;

    body.querySelectorAll("[data-bd-days]").forEach((b) => {
      b.onclick = () => { state.brokerDaily.days = Number(b.dataset.bdDays); renderSubBrokerDaily(body, sid); };
    });
    body.querySelectorAll("[data-track-code]").forEach((el) => {
      el.onclick = async () => {
        const code = el.dataset.trackCode, name = el.dataset.trackName;
        if (!code || !name) return;
        if (!auth.token) {
          showToast("請先登入會員即可儲存個人專屬追蹤分點");
          openAuthModal("login");
          return;
        }
        await apiFetch("/tracked-brokers", { method: "POST", body: JSON.stringify({ broker_code: code, broker_name: name, note: `${sid} 分點日報加入` }) });
        showToast(`已追蹤分點：${name}`);
        renderSubBrokerDaily(body, sid);
      };
    });
  }

  // ---- 4-5. 分點主力（Top3 / Top5 / Top10 / Top15 / Top20 + 聯動十字線副圖，零假數據） ----
  async function renderSubBrokerMainForce(body, sid) {
    const topN = state.brokerMF.topN;
    const res = await apiFetch(`/stocks/${sid}/brokers/main-force?top_n=${topN}&days=80`);

    if (!res.points || !res.points.length || res.data_mode === "unavailable") {
      body.innerHTML = `
        <div class="section-pad">
          <div class="card" style="text-align:center;padding:28px 16px">
            <div style="font-size:28px;margin-bottom:8px">📊</div>
            <div style="font-weight:700;font-size:16px;margin-bottom:6px">逐日分點主力走勢待串接進階分點源</div>
            <div class="sub" style="font-size:13.5px;line-height:1.55;margin-bottom:14px">${esc(res.note || "本系統嚴格採用真實公開資料源，絕不生成示範假線圖。逐日 TopN 分點集中度需串接 FinMind Sponsor 付費分點金鑰。")}</div>
            <button class="btn-primary" style="max-width:240px" id="btn-goto-broker-daily">前往「分點日報」看免費真實 Top10 →</button>
          </div>
        </div>
      `;
      const goBtn = $("#btn-goto-broker-daily");
      if (goBtn) {
        goBtn.onclick = () => {
          state.detailSection = "broker_daily";
          renderSubBrokerDaily(body, sid);
          document.querySelectorAll("[data-det-sec]").forEach((b) => b.classList.toggle("active", b.dataset.detSec === "broker_daily"));
        };
      }
      return;
    }

    body.innerHTML = `
      <div style="padding:10px 14px 4px">
        <div class="seg-bar">
          ${[3, 5, 10, 15, 20].map((n) => `<button class="seg-btn ${topN === n ? "active" : ""}" data-mf-top="${n}">Top${n}</button>`).join("")}
        </div>
      </div>
      <div class="chart-bleed">
        <div id="mf-header" style="padding:4px 12px 6px;min-height:36px"></div>
        <div id="mf-canvas"></div>
        <div class="sub" style="font-size:12px;padding:6px 14px 0">📌 手指滑動十字線同步檢視每日收盤、Top${topN} 主力買賣超、1/20日集中度與分點買賣家數差</div>
      </div>
    `;

    body.querySelectorAll("[data-mf-top]").forEach((b) => {
      b.onclick = () => { state.brokerMF.topN = Number(b.dataset.mfTop); renderSubBrokerMainForce(body, sid); };
    });

    const subPanels = [
      {
        type: "bar",
        key: "mf_net",
        title: `Top${topN}主力`,
        formatValue: (b) => `累計:${b.mf_cum >= 0 ? "+" : ""}${b.mf_cum}張  當日:${b.mf_net >= 0 ? "+" : ""}${b.mf_net}張`,
        valueColor: (b) => (b.mf_net >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "dual_line",
        key: "conc_1d",
        key2: "conc_20d",
        color: "#ef4444",
        color2: "#e5b869",
        title: `Top${topN}集中度`,
        formatValue: (b) => `1日:${b.conc_1d.toFixed(1)}%  20日:${b.conc_20d.toFixed(1)}%`,
        valueColor: (b) => (b.conc_1d >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "bar",
        key: "branch_diff",
        title: "分點買賣家數差",
        formatValue: (b) => `累計:${b.branch_diff_cum}家  家數差:${b.branch_diff}家`,
        valueColor: (b) => (b.branch_diff <= 0 ? "#ef4444" : "#22c55e")
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#mf-canvas"), res.points, subPanels, $("#mf-header"));
  }

  // ---- 4-6. 三大法人（外資／投信／自營商聯動十字標線・滿版無框） ----
  async function renderSubInstitutional(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/chips-series?days=120`);
    body.innerHTML = `
      <div class="chart-bleed">
        <div id="inst-header" style="padding:6px 12px;min-height:36px"></div>
        <div id="inst-canvas"></div>
      </div>
    `;
    const subPanels = [
      {
        type: "bar",
        key: "foreign_net",
        title: "外資",
        formatValue: (b) => `累計:${b.foreign_cum >= 0 ? "+" : ""}${b.foreign_cum.toLocaleString()}張  當日:${b.foreign_net >= 0 ? "+" : ""}${b.foreign_net.toLocaleString()}張`,
        valueColor: (b) => (b.foreign_net >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "bar",
        key: "trust_net",
        title: "投信",
        formatValue: (b) => `累計:${b.trust_cum >= 0 ? "+" : ""}${b.trust_cum.toLocaleString()}張  當日:${b.trust_net >= 0 ? "+" : ""}${b.trust_net.toLocaleString()}張`,
        valueColor: (b) => (b.trust_net >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "bar",
        key: "dealer_net",
        title: "自營商",
        formatValue: (b) => `累計:${b.dealer_cum >= 0 ? "+" : ""}${b.dealer_cum.toLocaleString()}張  當日:${b.dealer_net >= 0 ? "+" : ""}${b.dealer_net.toLocaleString()}張`,
        valueColor: (b) => (b.dealer_net >= 0 ? "#ef4444" : "#22c55e")
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#inst-canvas"), res.points, subPanels, $("#inst-header"));
  }

  // ---- 4-7. 資券（融資／融券／券資比聯動十字標線・滿版無框） ----
  async function renderSubMargin(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/chips-series?days=120`);
    body.innerHTML = `
      <div class="chart-bleed">
        <div id="margin-header" style="padding:6px 12px;min-height:36px"></div>
        <div id="margin-canvas"></div>
      </div>
    `;
    const subPanels = [
      {
        type: "bar",
        key: "margin_change",
        title: "融資",
        formatValue: (b) => `餘額:${b.margin_balance.toLocaleString()}張  變動:${b.margin_change >= 0 ? "+" : ""}${b.margin_change}張`,
        valueColor: (b) => (b.margin_change >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "bar",
        key: "short_change",
        title: "融券",
        formatValue: (b) => `餘額:${b.short_balance.toLocaleString()}張  變動:${b.short_change >= 0 ? "+" : ""}${b.short_change}張`,
        valueColor: (b) => (b.short_change >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "line",
        key: "short_margin_ratio",
        color: "#e5b869",
        title: "券資比",
        formatValue: (b) => `券資比: ${b.short_margin_ratio.toFixed(1)}%`,
        valueColor: () => "#e5b869"
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#margin-canvas"), res.points, subPanels, $("#margin-header"));
  }

  // ---- 4-7b. 當沖（張數／當沖率／當沖損益聯動十字標線・滿版無框） ----
  async function renderSubDayTrade(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/chips-series?days=120`);
    body.innerHTML = `
      <div class="chart-bleed">
        <div id="dt-header" style="padding:6px 12px;min-height:36px"></div>
        <div id="dt-canvas"></div>
      </div>
    `;
    const subPanels = [
      {
        type: "bar",
        key: "day_trade_volume",
        title: "現股當沖",
        formatValue: (b) => `當沖張數: ${(b.day_trade_volume || 0).toLocaleString()} 張`,
        valueColor: () => "#e5b869"
      },
      {
        type: "line",
        key: "day_trade_ratio",
        color: "#e5b869",
        title: "現股當沖率",
        formatValue: (b) => `當沖率: ${(b.day_trade_ratio || 0).toFixed(1)}%`,
        valueColor: () => "#e5b869"
      },
      {
        type: "bar",
        key: "day_trade_pnl_10k",
        title: "當沖損益",
        formatValue: (b) => `當沖損益: ${fmtSigned(b.day_trade_pnl_10k || 0, 1, " 萬")}`,
        valueColor: (b) => ((b.day_trade_pnl_10k || 0) >= 0 ? "#ef4444" : "#22c55e")
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#dt-canvas"), res.points, subPanels, $("#dt-header"));
  }

  // ---- 4-7c. 借券（借券變動／借券賣出餘額聯動十字標線・滿版無框） ----
  async function renderSubSBL(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/chips-series?days=120`);
    body.innerHTML = `
      <div class="chart-bleed">
        <div id="sbl-header" style="padding:6px 12px;min-height:36px"></div>
        <div id="sbl-canvas"></div>
      </div>
    `;
    const subPanels = [
      {
        type: "bar",
        key: "sbl_change",
        title: "借券",
        formatValue: (b) => `借券變動: ${(b.sbl_change || 0) >= 0 ? "+" : ""}${(b.sbl_change || 0).toLocaleString()} 張`,
        valueColor: (b) => ((b.sbl_change || 0) >= 0 ? "#ef4444" : "#22c55e")
      },
      {
        type: "line",
        key: "sbl_balance",
        color: "#e5b869",
        title: "借券賣出餘額",
        formatValue: (b) => `餘額: ${(b.sbl_balance || 0).toLocaleString()} 張`,
        valueColor: () => "#e5b869"
      }
    ];
    ChipCharts.mountLinkedKLineChart($("#sbl-canvas"), res.points, subPanels, $("#sbl-header"));
  }

  // ---- 4-7d. 籌碼分布（Donut 環形圖＋持股身份明細表） ----
  async function renderSubDistribution(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/chips-series?days=30`);
    const dist = res.distribution || { total_lots: 0, slices: [] };
    const slices = dist.slices || [];
    const r = 64, cx = 90, cy = 90, circ = 2 * Math.PI * r;
    let offset = 0;

    const arcs = slices.filter((sl) => sl.pct > 0).map((sl) => {
      const len = (sl.pct / 100) * circ;
      const seg = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${sl.color}" stroke-width="26" stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" />`;
      offset += len;
      return seg;
    }).join("");

    body.innerHTML = `
      <div class="frameless-block" style="border-bottom:none;padding-bottom:6px">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
          <strong style="font-size:17px">籌碼持股分布</strong>
          <span class="sub mono" style="font-size:13.5px">總張數：${(dist.total_lots || 0).toLocaleString()} 張</span>
        </div>
        <div style="display:flex;justify-content:center;margin:10px 0 8px">
          <svg width="200" height="200" viewBox="0 0 180 180">
            <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--bg-elevated)" stroke-width="26" />
            ${arcs}
            <text x="${cx}" y="${cy - 5}" text-anchor="middle" fill="var(--text-sub)" font-size="11">基準日</text>
            <text x="${cx}" y="${cy + 14}" text-anchor="middle" fill="var(--text)" font-size="13" font-weight="700">${esc(dist.trade_date || "-")}</text>
          </svg>
        </div>
      </div>
      <div class="data-table-head" style="grid-template-columns:1.35fr 0.78fr 0.9fr 0.68fr">
        <span>持股身份</span><span style="text-align:right">當日變動</span><span style="text-align:right">持股張數</span><span style="text-align:right">比例</span>
      </div>
      ${slices.map((sl) => {
      const chgHtml = sl.change_text
        ? `<span class="sub" style="text-align:right;font-size:13px">${esc(sl.change_text)}</span>`
        : `<span class="${colorCls(sl.change_lots)}" style="text-align:right">${sl.change_lots === 0 ? "-" : `${sl.change_lots > 0 ? "+" : ""}${sl.change_lots.toLocaleString()}`}</span>`;
      return `
        <div class="data-table-row mono" style="grid-template-columns:1.35fr 0.78fr 0.9fr 0.68fr">
          <span style="display:flex;align-items:center;gap:8px;font-weight:600"><span style="width:10px;height:10px;border-radius:50%;background:${sl.color};display:inline-block;flex-shrink:0"></span>${esc(sl.label)}</span>
          ${chgHtml}
          <span style="text-align:right">${sl.lots > 0 ? sl.lots.toLocaleString() : "-"}</span>
          <span style="text-align:right;font-weight:800">${sl.pct.toFixed(2)}%</span>
        </div>
      `;
    }).join("")}
      ${dist.note ? `<div class="board-footer-note" style="text-align:left">※ ${esc(dist.note)}</div>` : ""}
    `;
  }

  // ---- 4-8. 近況（各大電子財經媒體即時新聞連結・無框大字） ----
  async function renderSubNews(body, sid) {
    const res = await apiFetch(`/stocks/${sid}/news?limit=15`);
    const items = res.items || [];
    body.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 14px 6px;font-size:13px;border-bottom:1px solid var(--border)" class="sub">
        <span>📰 台灣各大財經媒體最新報導（點擊直達原文）</span>
        <span>${items.length} 則</span>
      </div>
      ${items.map((n) => `
        <a class="news-card" href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:12.5px;margin-bottom:6px">
            <div style="display:flex;align-items:center;gap:6px">
              <span class="badge ${n.category === "重訊" ? "badge-warn" : (n.category === "營收" ? "badge-att" : "badge-twse")}">${esc(n.category || "財經")}</span>
              <span class="gold" style="font-weight:700">${esc(n.source)}</span>
            </div>
            <span class="sub mono">${esc(n.published_at)} ↗</span>
          </div>
          <div style="font-size:16px;font-weight:700;line-height:1.45">${esc(n.title)}</div>
          ${n.summary ? `<div class="sub" style="font-size:13.5px;margin-top:5px;line-height:1.45">${esc(n.summary)}</div>` : ""}
        </a>
      `).join("") || '<div class="loading-box">暫無相關財經報導</div>'}
    `;
  }

  // ---- 4-8b. 營收（近 36 月雙軸圖 ＋ 今年與前兩年年度明細切換） ----
  async function renderSubRevenue(body, sid) {
    const mode = state.fundUI.revMode;
    const res = await apiFetch(`/stocks/${sid}/fundamentals/revenue?mode=${mode}`);
    if (res.source === "unavailable" || !(res.points || []).length) {
      body.innerHTML = `<div class="card" style="text-align:center;padding:28px 16px"><div style="font-weight:700;margin-bottom:6px">暫無公開歷史月營收資料</div><div class="sub" style="font-size:12px">${esc(res.note || "可能為新掛牌個股或資料源同步中")}</div></div>`;
      return;
    }
    const fmtPct = (v) => (v == null ? "-" : `<span class="${colorCls(v)}">${fmtSigned(v, 1, "%")}</span>`);
    const years = res.years?.length ? res.years : [res.latest_year];
    if (!state.fundUI.revYear || !years.includes(state.fundUI.revYear)) {
      state.fundUI.revYear = years[0];
    }
    const selYear = state.fundUI.revYear;
    const activeRows = (res.tables_by_year && res.tables_by_year[String(selYear)]) || res.table || [];

    body.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 14px 4px">
        <span style="font-size:13.5px"><span class="up">■ 股價</span>　<span class="gold">■ ${mode === "year" ? "年營收(億)" : "近36月營收(億)"}</span></span>
        <div class="seg-bar" style="width:116px">
          <button class="seg-btn ${mode === "month" ? "active" : ""}" data-rev-m="month">月</button>
          <button class="seg-btn ${mode === "year" ? "active" : ""}" data-rev-m="year">年</button>
        </div>
      </div>

      <div class="chart-bleed">
        <div id="rev-dual-canvas"></div>
      </div>

      <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 14px 6px">
        <strong style="font-size:16.5px">${selYear} 年度月營收明細</strong>
        <div style="display:flex;gap:5px">
          ${years.map((y) => `<button class="zoom-btn ${selYear === y ? "active" : ""}" data-rev-yr="${y}">${y}</button>`).join("")}
        </div>
      </div>
      <div class="data-table-head" style="grid-template-columns:36px 1fr 1fr 1fr 1fr">
        <span>月</span><span style="text-align:right">營收(億)</span><span style="text-align:right">月增</span><span style="text-align:right">年增</span><span style="text-align:right">累計年增</span>
      </div>
      ${activeRows.map((r) => `
        <div class="data-table-row mono" style="grid-template-columns:36px 1fr 1fr 1fr 1fr">
          <span>${r.month}</span>
          <strong style="text-align:right">${r.revenue_billion.toFixed(2)}</strong>
          <span style="text-align:right">${fmtPct(r.mom_pct)}</span>
          <span style="text-align:right">${fmtPct(r.yoy_pct)}</span>
          <span style="text-align:right">${fmtPct(r.cum_yoy_pct)}</span>
        </div>
      `).join("")}
    `;

    body.querySelectorAll("[data-rev-m]").forEach((b) => {
      b.onclick = () => { state.fundUI.revMode = b.dataset.revM; renderSubRevenue(body, sid); };
    });
    body.querySelectorAll("[data-rev-yr]").forEach((b) => {
      b.onclick = () => { state.fundUI.revYear = Number(b.dataset.revYr); renderSubRevenue(body, sid); };
    });

    ChipCharts.mountBarLineDualChart($("#rev-dual-canvas"), res.points || [], {
      barKey: "revenue_billion",
      lineKey: "price",
      tooltipLines: (p) => [
        ...(p.price != null ? [[`股價   ${p.price.toFixed(2)}`, "#ef4444"]] : []),
        [`營收   ${p.revenue_billion.toFixed(2)} 億`, "#e5b869"],
        ...(p.yoy_pct != null ? [[`年增   ${fmtSigned(p.yoy_pct, 1, "%")}`, p.yoy_pct >= 0 ? "#ef4444" : "#22c55e"]] : [])
      ]
    });
  }

  // ---- 4-8c. 獲利（EPS / 三率 ＋ 季 / 年雙軸圖 ＋ 跨年度 Q1~Q4 比較表） ----
  async function renderSubEarnings(body, sid) {
    const mode = state.fundUI.earnMode;
    const metric = state.fundUI.earnMetric;
    const res = await apiFetch(`/stocks/${sid}/fundamentals/earnings?mode=${mode}`);
    if (res.source === "unavailable" || !(res.points || []).length) {
      body.innerHTML = `<div class="card" style="text-align:center;padding:28px 16px"><div style="font-weight:700;margin-bottom:6px">暫無公開季報獲利資料</div><div class="sub" style="font-size:12px">${esc(res.note || "可能為新掛牌個股或資料源同步中")}</div></div>`;
      return;
    }
    const yrs = res.years || [2026, 2025, 2024];

    body.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 14px 4px">
        <div class="seg-bar" style="flex:1">
          <button class="seg-btn ${metric === "eps" ? "active" : ""}" data-em="eps">EPS</button>
          <button class="seg-btn ${metric === "margin" ? "active" : ""}" data-em="margin">毛利/營益率</button>
        </div>
        <div class="seg-bar" style="width:106px">
          <button class="seg-btn ${mode === "quarter" ? "active" : ""}" data-emod="quarter">季</button>
          <button class="seg-btn ${mode === "year" ? "active" : ""}" data-emod="year">年</button>
        </div>
      </div>

      <div class="chart-bleed">
        <div style="font-size:13px;padding:4px 14px 4px">
          <span class="up">■ 股價</span>　<span class="gold">■ ${metric === "eps" ? (mode === "year" ? "年 EPS(元)" : "季 EPS(元)") : "毛利率(%)"}</span>
        </div>
        <div id="earn-dual-canvas"></div>
      </div>

      <div class="sec-accent-title">跨年度季 EPS 比較表（元）</div>
      <div class="data-table-head" style="grid-template-columns:36px repeat(${yrs.length},1fr) 74px">
        <span>季</span>${yrs.map((y) => `<span style="text-align:right">${y}</span>`).join("")}<span style="text-align:right">年增</span>
      </div>
      ${(res.cross_year_table || []).map((row) => `
        <div class="data-table-row mono" style="grid-template-columns:36px repeat(${yrs.length},1fr) 74px">
          <strong>${row.quarter}</strong>
          ${yrs.map((y) => {
      const v = row.values[String(y)];
      return `<span style="text-align:right" class="${v == null ? "sub" : colorCls(v)}">${v == null ? "-" : v.toFixed(2)}</span>`;
    }).join("")}
          <span style="text-align:right;font-weight:700" class="${row.yoy_text.startsWith("+") || row.yoy_text === "虧轉盈" ? "up" : (row.yoy_text.startsWith("-") || row.yoy_text === "持續虧損" ? "down" : "sub")}">${esc(row.yoy_text)}</span>
        </div>
      `).join("")}

      ${(res.quarterly_table || []).length ? `
        <div class="sec-accent-title">近 3 年各季三率與 EPS 明細</div>
        <div class="data-table-head" style="grid-template-columns:64px 1fr 1fr 1fr 1fr">
          <span>季別</span><span style="text-align:right">EPS</span><span style="text-align:right">毛利率</span><span style="text-align:right">營益率</span><span style="text-align:right">淨利率</span>
        </div>
        ${res.quarterly_table.map((q) => `
          <div class="data-table-row mono" style="grid-template-columns:64px 1fr 1fr 1fr 1fr">
            <strong>${esc(q.label)}</strong>
            <span style="text-align:right;font-weight:700" class="${colorCls(q.eps)}">${q.eps.toFixed(2)}</span>
            <span style="text-align:right">${q.gross_margin_pct.toFixed(1)}%</span>
            <span style="text-align:right">${q.operating_margin_pct.toFixed(1)}%</span>
            <span style="text-align:right">${q.net_margin_pct.toFixed(1)}%</span>
          </div>
        `).join("")}` : ""}
    `;

    body.querySelectorAll("[data-em]").forEach((b) => { b.onclick = () => { state.fundUI.earnMetric = b.dataset.em; renderSubEarnings(body, sid); }; });
    body.querySelectorAll("[data-emod]").forEach((b) => { b.onclick = () => { state.fundUI.earnMode = b.dataset.emod; renderSubEarnings(body, sid); }; });

    ChipCharts.mountBarLineDualChart($("#earn-dual-canvas"), res.points || [], {
      barKey: metric === "eps" ? "eps" : "gross_margin_pct",
      lineKey: "price",
      tooltipLines: (p) => metric === "eps"
        ? [...(p.price != null ? [[`股價   ${p.price.toFixed(2)}`, "#ef4444"]] : []), [`EPS   ${p.eps.toFixed(2)} 元`, "#e5b869"]]
        : [[`毛利率 ${p.gross_margin_pct.toFixed(1)}%`, "#e5b869"], [`營益率 ${p.operating_margin_pct.toFixed(1)}%`, "#38bdf8"], [`淨利率 ${p.net_margin_pct.toFixed(1)}%`, "#2dd4bf"]]
    });
  }

  // ---- 4-8d. 股利（現金＋股票股利 × 現金殖利率雙軸圖 ＋ 殖利率／除權息表） ----
  async function renderSubDividend(body, sid) {
    const tab = state.fundUI.divTab;
    const res = await apiFetch(`/stocks/${sid}/fundamentals/dividends`);
    if (res.source === "unavailable" || !(res.points || []).length) {
      body.innerHTML = `<div class="card" style="text-align:center;padding:28px 16px"><div style="font-weight:700;margin-bottom:6px">暫無歷年配息紀錄</div><div class="sub" style="font-size:12px">${esc(res.note || "此標的尚無公開配息紀錄或資料源同步中")}</div></div>`;
      return;
    }

    body.innerHTML = `
      <div class="chart-bleed">
        <div style="font-size:13px;padding:6px 14px 4px">
          <span class="gold">■ 現金股利</span>　<span style="color:#fb923c">■ 股票股利</span>　<span class="up">― 現金殖利率(%)</span>
        </div>
        <div id="div-dual-canvas"></div>
      </div>

      <div style="padding:10px 14px 4px">
        <div class="seg-bar">
          <button class="seg-btn ${tab === "yield" ? "active" : ""}" data-dt="yield">歷年殖利率</button>
          <button class="seg-btn ${tab === "schedule" ? "active" : ""}" data-dt="schedule">除權息日程</button>
        </div>
      </div>

      ${tab === "yield" ? `
        <div class="data-table-head" style="grid-template-columns:54px 1fr 1fr 0.85fr 1.1fr">
          <span>年度</span><span style="text-align:right">每股盈餘</span><span style="text-align:right">現金股利</span><span style="text-align:right">股票</span><span style="text-align:right">現金殖利率</span>
        </div>
        ${(res.table || []).map((r) => `
          <div class="data-table-row mono" style="grid-template-columns:54px 1fr 1fr 0.85fr 1.1fr">
            <strong>${r.year}${r.is_partial_year ? '<span class="sub" style="font-size:10px">*</span>' : ""}</strong>
            <span style="text-align:right" class="${r.eps == null ? "sub" : colorCls(r.eps)}">${r.eps == null ? "-" : r.eps.toFixed(2)}</span>
            <span style="text-align:right">${r.cash_dividend.toFixed(2)}</span>
            <span style="text-align:right">${r.stock_dividend.toFixed(2)}</span>
            <strong style="text-align:right" class="gold">${r.cash_yield_pct.toFixed(2)}%</strong>
          </div>
        `).join("")}
        <div class="board-footer-note" style="text-align:left">※ ${esc(res.yield_formula || "依所屬盈餘年度對齊，現金殖利率＝現金股利 ÷ 除息前一日收盤價")}（* 標記表當年度尚未結算之已公告累計值）</div>
      ` : `
        <div class="data-table-head" style="grid-template-columns:1fr 66px 90px 90px">
          <span>所屬期間</span><span style="text-align:right">現金</span><span style="text-align:right">除息日</span><span style="text-align:right">發放日</span>
        </div>
        ${(res.schedule || []).map((r) => `
          <div class="data-table-row mono" style="grid-template-columns:1fr 66px 90px 90px;font-size:13.5px">
            <span>${esc(r.period)}</span>
            <strong style="text-align:right" class="gold">${r.cash_dividend.toFixed(2)}</strong>
            <span style="text-align:right">${esc(r.ex_date)}</span>
            <span style="text-align:right">${esc(r.pay_date)}</span>
          </div>
        `).join("") || '<div class="loading-box">暫無除權息明細</div>'}
      `}
    `;

    body.querySelectorAll("[data-dt]").forEach((b) => { b.onclick = () => { state.fundUI.divTab = b.dataset.dt; renderSubDividend(body, sid); }; });

    ChipCharts.mountBarLineDualChart($("#div-dual-canvas"), res.points || [], {
      barKey: "cash_dividend",
      barKey2: "stock_dividend",
      lineKey: "cash_yield_pct",
      lineSuffix: "%",
      tooltipLines: (p) => [
        ...(p.eps != null ? [[`每股盈餘 ${p.eps.toFixed(2)} 元`, "#38bdf8"]] : []),
        [`現金股利 ${p.cash_dividend.toFixed(2)} 元`, "#e5b869"],
        [`股票股利 ${p.stock_dividend.toFixed(2)} 元`, "#fb923c"],
        ...(p.ex_ref_price != null ? [[`除息前價 ${p.ex_ref_price.toFixed(2)} 元`, "#94a3b8"]] : []),
        [`殖利率   ${p.cash_yield_pct.toFixed(2)}%`, "#ef4444"]
      ]
    });
  }

  // ---- 4-9. 基本面（無框大字清單） ----
  function renderSubFundamental(body, s) {
    const f = s.fundamental;
    body.innerHTML = f ? `
      <div class="sec-accent-title">基本速覽與獲利能力（${esc(f.period)}）</div>
      <div class="mkt-kv-row"><span>單月營收</span><span class="mkt-kv-val mono">${f.monthly_revenue_million.toFixed(0)} 百萬 <span class="${colorCls(f.revenue_yoy_pct)}" style="font-size:14px">(${fmtSigned(f.revenue_yoy_pct, 1, "%")})</span></span></div>
      <div class="mkt-kv-row"><span>EPS / 本益比</span><span class="mkt-kv-val mono">${f.eps.toFixed(2)} 元 <span class="sub" style="font-size:14px">PE ${f.pe_ratio.toFixed(1)}x</span></span></div>
      <div class="mkt-kv-row"><span>毛利率</span><span class="mkt-kv-val mono">${f.gross_margin_pct.toFixed(1)}%</span></div>
      <div class="mkt-kv-row"><span>營益率</span><span class="mkt-kv-val mono">${f.operating_margin_pct.toFixed(1)}%</span></div>
      <div class="mkt-kv-row"><span>稅後淨利率</span><span class="mkt-kv-val mono">${f.net_margin_pct.toFixed(1)}%</span></div>
      <div class="mkt-kv-row"><span>ROE / ROA</span><span class="mkt-kv-val mono">${f.roe_pct.toFixed(1)}% <span class="sub" style="font-size:14px">/ ${f.roa_pct.toFixed(1)}%</span></span></div>
      <div class="mkt-kv-row group-end"><span>全體董監持股（月申報）</span><span class="mkt-kv-val mono">${f.insider_holding_pct.toFixed(2)}% <span class="${colorCls(f.insider_change_pct)}" style="font-size:14px">(${fmtSigned(f.insider_change_pct, 2, "%")})</span></span></div>
    ` : `
      <div class="sec-accent-title">個股基本資訊</div>
      <div class="mkt-kv-row"><span>產業別</span><span class="mkt-kv-val">${esc(s.industry)}</span></div>
      <div class="mkt-kv-row"><span>市場別</span><span class="mkt-kv-val">${esc(s.market)}</span></div>
      <div class="mkt-kv-row group-end"><span>股本</span><span class="mkt-kv-val mono">${s.capital_billion > 0 ? `${s.capital_billion.toFixed(1)} 億` : "待同步"}</span></div>
    `;
  }

  // ==================== 5. 設定與通知 ====================

  async function renderSettings(mySeq = tabRenderSeq) {
    $("#nav-title").textContent = "設定";
    const main = $("#main-content");
    main.innerHTML = `<div class="loading-box"><div class="spinner"></div>同步雲端通知與追蹤分點中...</div>`;

    try {
      const [alerts, brokers, health] = await Promise.all([
        auth.token ? apiFetch("/alerts").catch(() => []) : Promise.resolve([]),
        auth.token ? apiFetch("/tracked-brokers").catch(() => []) : Promise.resolve([]),
        apiFetch("/health"),
        checkAppVersionUpdate({ showPrompt: false, manual: false })
      ]);
      state.settings = { alerts, brokers, health };
    } catch { }
    if (mySeq !== tabRenderSeq || state.tab !== "settings") return;

    const { alerts, brokers, health } = state.settings;
    const upd = state.appUpdate || { latestVersion: PWA_VERSION, hasUpdate: false };
    const isStandalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone;
    // 即時手機推播通道（Telegram/LINE/Web Push）：預設鎖定，僅系統總管可見；須總管於後台手動開啟後一般與 VIP 會員方可見
    const canSeePushChannels = Boolean(auth.user?.is_super_admin || auth.permissions?.enable_push_channels === true);

    main.innerHTML = `
      <div class="section-pad" style="display:grid;gap:12px">
        ${!isStandalone ? `
          <div class="card" style="border-color:rgba(245,181,46,0.45);background:rgba(245,181,46,0.08)">
            <div class="gold" style="font-weight:700;font-size:14px;margin-bottom:4px">📱 將《籌碼追追追》加入主畫面</div>
            <div style="font-size:12px;line-height:1.5">在 iPhone <strong>Safari / Chrome</strong> 點「分享 ⬆ → <strong>加入主畫面</strong>」，即可全螢幕獨立開啟！</div>
          </div>` : ""}

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
            <strong>👤 會員帳號與方案</strong>
            <span class="badge ${state.isVIP ? "badge-warn" : "badge-twse"}">${state.isVIP ? "👑 VIP" : "免費版 Free"}</span>
          </div>
          ${auth.user ? `
            <div style="display:flex;justify-content:space-between;align-items:center;padding-bottom:10px;border-bottom:1px solid var(--border)">
              <div>
                <div style="font-weight:700;font-size:14px">${esc(auth.user.display_name)}</div>
                <div class="sub mono" style="font-size:11px">${esc(auth.user.email)}・${auth.user.auth_provider === "google" ? "Google 認證" : "Email 帳號"}</div>
              </div>
              <button id="btn-logout" class="btn-danger">登出</button>
            </div>
          ` : `
            <div style="padding-bottom:10px;border-bottom:1px solid var(--border)">
              <div class="sub" style="font-size:12px;margin-bottom:8px">尚未登入帳號（目前為訪客免費模式，登入後可雲端同步自選清單）</div>
              <div class="grid-2">
                <button id="btn-open-login" class="btn-primary">會員登入</button>
                <button id="btn-open-reg" class="btn-ghost" style="font-weight:700">首次註冊 / Google</button>
              </div>
            </div>
          `}
          <div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:12px">
            <div>目前權限：<strong>${auth.user?.is_super_admin ? "🛡️ 超級總管（完整權限）" : (state.isVIP ? (auth.user?.vip_source === "admin_approved" ? "👑 VIP 會員（總管審批特准免繳費）" : "👑 VIP 專業版") : "免費版（預設）")}</strong></div>
            <div class="sub" style="font-size:11px;margin-top:2px">${state.isVIP ? "已解鎖無限自選群組、VIP 進階策略與無廣告介面" : "VIP 進階策略與無限群組可由管理員審批升級，或於商用上架後訂閱"}</div>
          </div>
          ${auth.user?.is_super_admin ? `
            <div style="padding:10px 0;border-bottom:1px solid var(--border)">
              <a href="/admin" class="btn-primary" style="display:block;text-align:center;text-decoration:none">🛡️ 開啟超級總管管理後台（會員審批／VIP升級） ↗</a>
            </div>
          ` : ""}
          <label class="ios-switch" style="justify-content:space-between;width:100%;padding:10px 0 2px;font-size:14.5px;color:var(--text)">
            <span>深色模式（護眼暖黑）</span>
            <input id="chk-dark" type="checkbox" ${state.theme === "dark" ? "checked" : ""} />
          </label>
        </div>

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>🔔 到價與大戶通知（${alerts.length}）</strong>
            ${auth.token ? `<div style="display:flex;gap:6px">
              <button id="btn-eval-alerts" class="btn-ghost">立即掃描</button>
              <button id="btn-add-alert" class="btn-ghost">+ 新增</button>
            </div>` : '<button id="btn-login-for-alerts" class="btn-ghost">登入啟用</button>'}
          </div>
          ${!auth.token
            ? '<div class="sub" style="font-size:12px;line-height:1.5">🔒 登入會員帳號後，即可獨立保存您的個人專屬到價通知規則（與其他用戶完全隔離，不互看互刪）。</div>'
            : (alerts.map((a) => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border);font-size:13px">
              <div><strong>${esc(a.stock_name)} (${a.stock_id})</strong><div class="sub mono" style="font-size:11px">${a.alert_type === "price_above" ? "股價突破" : a.alert_type === "price_below" ? "股價跌破" : "大戶週增達"} ${a.threshold_value}</div></div>
              <button class="btn-danger" data-del-alert="${a.id}">刪除</button>
            </div>
          `).join("") || '<div class="sub" style="font-size:12px">尚無通知規則（亦可在「自選股」左滑卡片快速新增）</div>')}
        </div>

        ${canSeePushChannels ? `
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px">
            <strong>📲 即時手機推播通道（Telegram / LINE / Web Push）</strong>
            ${auth.user?.is_super_admin ? `<span class="badge ${auth.permissions?.enable_push_channels ? "badge-twse" : "badge-warn"}">${auth.permissions?.enable_push_channels ? "已開放會員" : "🛡️ 僅總管可見"}</span>` : ""}
          </div>
          <div class="sub" style="font-size:11px;line-height:1.45;margin-bottom:10px">免等 App Store 上架即可接收即時手機通知！（註：LINE Notify 官方已停服，建議使用免費最穩定的 Telegram Bot 或 LINE Messaging API）</div>
          <div style="display:grid;gap:8px;font-size:12px">
            <label style="display:flex;justify-content:space-between;align-items:center;padding-bottom:6px;border-bottom:1px solid var(--border)">
              <span>本機瀏覽器 / PWA 系統通知</span>
              <button id="btn-web-push" class="btn-ghost">${pushConfig.web_push_enabled && ("Notification" in window) && Notification.permission === "granted" ? "🟢 已開啟" : "點此授權"}</button>
            </label>
            <input id="push-tg-token" class="input" style="font-size:12px;padding:8px" placeholder="Telegram Bot Token（向 @BotFather 取得）" value="${esc(pushConfig.telegram_bot_token)}" />
            <input id="push-tg-chat" class="input" style="font-size:12px;padding:8px" placeholder="Telegram Chat ID（向 @userinfobot 取得）" value="${esc(pushConfig.telegram_chat_id)}" />
            <input id="push-line-token" class="input" style="font-size:12px;padding:8px" placeholder="LINE Messaging API Channel Access Token（選填）" value="${esc(pushConfig.line_channel_access_token)}" />
            <input id="push-line-uid" class="input" style="font-size:12px;padding:8px" placeholder="LINE User ID（選填）" value="${esc(pushConfig.line_user_id)}" />
            <input id="push-webhook" class="input" style="font-size:12px;padding:8px" placeholder="自訂 Webhook URL（Discord / n8n / Make，選填）" value="${esc(pushConfig.webhook_url)}" />
            <div class="grid-2" style="margin-top:2px">
              <button id="btn-save-push" class="btn-primary">儲存推播設定</button>
              <button id="btn-test-push" class="btn-ghost" style="font-weight:700">📨 發送測試推播</button>
            </div>
          </div>
        </div>` : ""}

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong>📌 自訂追蹤券商分點（${brokers.length}）</strong>
            ${auth.token ? '<button id="btn-add-broker" class="btn-ghost">+ 新增</button>' : '<button id="btn-login-for-brokers" class="btn-ghost">登入啟用</button>'}
          </div>
          ${!auth.token
            ? '<div class="sub" style="font-size:12px;line-height:1.5">🔒 登入會員帳號後，即可獨立保存您的個人追蹤分點，於分點日報自動標記 📌。</div>'
            : (brokers.map((b) => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border);font-size:13px">
              <div><strong>${esc(b.broker_name)}</strong> <span class="sub mono">(${esc(b.broker_code)})</span>${b.note ? `<div class="sub" style="font-size:11px">${esc(b.note)}</div>` : ""}</div>
              <button class="btn-danger" data-del-broker="${b.id}">移除</button>
            </div>
          `).join("") || '<div class="sub" style="font-size:12px">尚無追蹤分點</div>')}
        </div>

        <div class="card" style="font-size:13px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">
            <strong>☁️ 《籌碼追追追》系統版本與狀態</strong>
            <span class="badge ${upd.hasUpdate ? "badge-warn" : "badge-twse"}">${upd.hasUpdate ? `🆕 可升級 ${esc(upd.latestVersion)}` : `✅ 已是最新`}</span>
          </div>
          <div class="sub mono" style="font-size:12.5px;line-height:1.6">
            <div>目前版本：<strong style="color:var(--text)">PWA ${PWA_VERSION}</strong>　｜　雲端最新：<strong class="${upd.hasUpdate ? "gold" : ""}" style="${upd.hasUpdate ? "" : "color:var(--text)"}">PWA ${esc(upd.latestVersion)}</strong></div>
            <div>雲端連線：${health?.status === "ok" ? "🟢 正常" : "🔴 離線"}（API v${esc(health?.version || "2.0.0")}・${health?.stock_count || 0} 檔）</div>
            <div>行情基準：${health?.latest_trade_date || "-"}　｜　集保基準：${health?.latest_tdcc_date || "-"}</div>
          </div>
          ${upd.hasUpdate && upd.releaseNotes ? `<div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--gold-soft);font-size:12px;line-height:1.45;color:var(--text)">✨ 新版亮點（${esc(upd.latestVersion)}）：${esc(upd.releaseNotes)}</div>` : ""}
          <button id="btn-upgrade-latest" class="${upd.hasUpdate ? "btn-primary" : "btn-ghost"}" style="margin-top:12px;width:100%;font-weight:700">
            ${upd.hasUpdate ? `🚀 升級至最新版本（${PWA_VERSION} → ${esc(upd.latestVersion)}）` : `🚀 升級至最新版本（目前 ${PWA_VERSION}・點擊檢查）`}
          </button>
          <div style="text-align:center;margin-top:8px">
            <button id="btn-force-update" class="gold-link" style="font-size:11.5px;color:var(--text-sub)">若畫面異常可點此強制重新載入快取</button>
          </div>
        </div>
      </div>
    `;

    const btnLogout = $("#btn-logout");
    if (btnLogout) btnLogout.onclick = logoutUser;
    const btnOpenLogin = $("#btn-open-login");
    if (btnOpenLogin) btnOpenLogin.onclick = () => openAuthModal("login");
    const btnOpenReg = $("#btn-open-reg");
    if (btnOpenReg) btnOpenReg.onclick = () => openAuthModal("register");
    $("#chk-dark").onchange = (e) => { state.theme = e.target.checked ? "dark" : "light"; syncPreferencesToCloud(); applyThemeAndVIP(); };
    const btnUpgradeLatest = $("#btn-upgrade-latest");
    if (btnUpgradeLatest) {
      btnUpgradeLatest.onclick = async () => {
        if (state.appUpdate?.hasUpdate) {
          await performAppUpgrade(state.appUpdate.latestVersion);
          return;
        }
        showToast("正在檢查雲端最新版本...");
        const latest = await checkAppVersionUpdate({ showPrompt: true, manual: true });
        if (latest?.hasUpdate) {
          renderSettings(mySeq);
        }
      };
    }
    const btnForceUpdate = $("#btn-force-update");
    if (btnForceUpdate) {
      btnForceUpdate.onclick = () => performAppUpgrade(state.appUpdate?.latestVersion || PWA_VERSION);
    }
    main.querySelectorAll("[data-del-alert]").forEach((b) => { b.onclick = async () => { await apiFetch(`/alerts/${b.dataset.delAlert}`, { method: "DELETE" }); showToast("已刪除通知"); renderSettings(mySeq); }; });
    main.querySelectorAll("[data-del-broker]").forEach((b) => { b.onclick = async () => { await apiFetch(`/tracked-brokers/${b.dataset.delBroker}`, { method: "DELETE" }); showToast("已移除分點"); renderSettings(mySeq); }; });

    const collectPushInputs = () => ({
      ...pushConfig,
      telegram_bot_token: $("#push-tg-token") ? ($("#push-tg-token").value || "").trim() : pushConfig.telegram_bot_token,
      telegram_chat_id: $("#push-tg-chat") ? ($("#push-tg-chat").value || "").trim() : pushConfig.telegram_chat_id,
      line_channel_access_token: $("#push-line-token") ? ($("#push-line-token").value || "").trim() : pushConfig.line_channel_access_token,
      line_user_id: $("#push-line-uid") ? ($("#push-line-uid").value || "").trim() : pushConfig.line_user_id,
      webhook_url: $("#push-webhook") ? ($("#push-webhook").value || "").trim() : pushConfig.webhook_url
    });
    const btnWebPush = $("#btn-web-push");
    if (btnWebPush) {
      btnWebPush.onclick = async () => {
        if (!("Notification" in window)) {
          showToast("此瀏覽器不支援 Web Notification（iPhone 請先加入主畫面開啟）");
          return;
        }
        const perm = await Notification.requestPermission();
        pushConfig.web_push_enabled = perm === "granted";
        saveJSON(pushKeyFor(), pushConfig);
        if (perm === "granted") {
          try { new Notification("《籌碼追追追》通知已開啟", { body: "盤中觸及您設定的到價門檻時將立即提醒！", icon: "/app/icons/icon-192.png" }); } catch { }
          showToast("已開啟系統通知！");
        } else {
          showToast("通知權限未允許，可至手機設定調整");
        }
        renderSettings(mySeq);
      };
    }
    const btnSavePush = $("#btn-save-push");
    if (btnSavePush) {
      btnSavePush.onclick = () => {
        pushConfig = collectPushInputs();
        saveJSON(pushKeyFor(), pushConfig);
        showToast("已儲存推播通道設定！");
      };
    }
    const btnLoginAlerts = $("#btn-login-for-alerts");
    if (btnLoginAlerts) btnLoginAlerts.onclick = () => openAuthModal("login");
    const btnLoginBrokers = $("#btn-login-for-brokers");
    if (btnLoginBrokers) btnLoginBrokers.onclick = () => openAuthModal("login");
    const btnTestPush = $("#btn-test-push");
    if (btnTestPush) {
      btnTestPush.onclick = async () => {
        if (!auth.token) {
          showToast("請先登入會員帳號再發送測試推播");
          openAuthModal("login");
          return;
        }
        pushConfig = collectPushInputs();
        saveJSON(pushKeyFor(), pushConfig);
        try {
          const res = await apiFetch("/alerts/test-push", { method: "POST", body: JSON.stringify(pushConfig) });
          if (!res.configured_channels?.length) {
            showToast("請先填寫 Telegram / LINE / Webhook 其中一組設定");
          } else {
            const okList = res.configured_channels.filter((k) => res.delivery[k]?.ok);
            showToast(okList.length ? `✅ 測試推播已送出：${okList.join(", ")}` : `推播發送失敗，請檢查 Token/ID`);
          }
        } catch (err) {
          showToast(`測試失敗：${err.message}`);
        }
      };
    }
    const btnEvalAlerts = $("#btn-eval-alerts");
    if (btnEvalAlerts) {
      btnEvalAlerts.onclick = async () => {
        pushConfig = collectPushInputs();
        try {
          const res = await apiFetch("/alerts/evaluate", {
            method: "POST",
            body: JSON.stringify({ ...pushConfig, dispatch: true })
          });
          showToast(res.triggered_count > 0 ? `🔔 觸發 ${res.triggered_count} 則通知並已推播！` : "目前尚無達標規則");
        } catch (err) {
          showToast(`掃描失敗：${err.message}`);
        }
      };
    }

    const btnAddAlert = $("#btn-add-alert");
    if (btnAddAlert) btnAddAlert.onclick = () => {
      openModal("新增到價／大戶通知", `
        <div style="display:grid;gap:10px">
          <input id="al-sid" class="input" placeholder="股票代號（如 2330）" value="${state.activeStockId}" />
          <select id="al-type" class="select"><option value="price_above">股價突破</option><option value="price_below">股價跌破</option><option value="major_chip_jump">大戶單週增持 %</option></select>
          <input id="al-val" class="input" type="number" step="0.1" placeholder="觸發門檻數值" />
          <button id="al-save" class="btn-primary">儲存通知規則</button>
        </div>
      `);
      $("#al-save").onclick = async () => {
        const stock_id = $("#al-sid").value.trim(), threshold_value = Number($("#al-val").value);
        if (!stock_id || !threshold_value) return;
        await apiFetch("/alerts", { method: "POST", body: JSON.stringify({ stock_id, alert_type: $("#al-type").value, threshold_value }) });
        closeModal(); showToast("已儲存通知規則"); renderSettings();
      };
    };

    const btnAddBroker = $("#btn-add-broker");
    if (btnAddBroker) btnAddBroker.onclick = () => {
      openModal("新增追蹤券商分點", `
        <div style="display:grid;gap:10px">
          <input id="br-code" class="input" placeholder="分點代號（如 9268）" />
          <input id="br-name" class="input" placeholder="分點名稱（如 凱基-台北）" />
          <input id="br-note" class="input" placeholder="備註（選填）" />
          <button id="br-save" class="btn-primary">加入追蹤</button>
        </div>
      `);
      $("#br-save").onclick = async () => {
        const broker_code = $("#br-code").value.trim(), broker_name = $("#br-name").value.trim();
        if (!broker_code || !broker_name) return;
        await apiFetch("/tracked-brokers", { method: "POST", body: JSON.stringify({ broker_code, broker_name, note: $("#br-note").value.trim() }) });
        closeModal(); showToast("已加入追蹤分點"); renderSettings();
      };
    };
  }

  // ==================== 全域個股搜尋（防抖 + AbortController + 一鍵加入指定自選清單） ====================

  async function openSearchModal() {
    const editable = canEditWatchlist();
    state.groups = editable ? normalizeGroups(state.groups) : FREE_BLUECHIP_GROUPS();
    let targetGroupIdx = Math.min(Math.max(0, state.selectedGroupIdx), state.groups.length - 1);

    openModal("搜尋台股標的", `
      <input id="global-q" class="input" placeholder="輸入代號、名稱或產業（如 2330、台積電、6191）" style="margin-bottom:8px" />
      ${editable ? `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;font-size:12px">
          <span class="sub" style="white-space:nowrap">一鍵加入清單：</span>
          <select id="search-target-grp" class="select" style="padding:6px 10px;font-size:12px">
            ${state.groups.map((g, idx) => `<option value="${idx}" ${idx === targetGroupIdx ? "selected" : ""}>${esc(g.name)} (${g.stockIds.length}檔)</option>`).join("")}
          </select>
        </div>
      ` : `
        <div class="sub" style="font-size:11.5px;margin-bottom:10px">🔒 免費版可搜尋並查看所有台股完整分析（自建自選股為 VIP 專屬）</div>
      `}
      <div id="global-q-list" style="display:grid;gap:6px"></div>
    `);

    let searchSeq = 0;
    let activeController = null;
    let debounceTimer = null;
    let lastList = [];

    const renderList = () => {
      const box = $("#global-q-list");
      if (!box) return;
      const tgtGrp = state.groups[targetGroupIdx] || state.groups[0];
      const ids = lastList.map((x) => x.stock_id);
      box.innerHTML = lastList.map((s) => {
        const inTarget = editable && tgtGrp ? tgtGrp.stockIds.includes(s.stock_id) : false;
        return `
          <div class="card" style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px;cursor:pointer" data-pick-sid="${s.stock_id}">
            <div style="min-width:0;flex:1">
              <div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis"><strong>${esc(s.name)}</strong> <span class="sub mono">${s.stock_id}</span> ${marketBadge(s.market)}</div>
              <div class="sub" style="font-size:11px;margin-top:2px">${esc(s.industry)}</div>
            </div>
            <div style="text-align:right;flex-shrink:0">
              <div style="font-weight:700">${fmtPriceBox(s.price, s.change_pct)}</div>
              <div class="mono ${colorCls(s.change)}" style="font-size:11px">${fmtSigned(s.change_pct, 2, "%")}</div>
            </div>
            <button class="btn-ghost" data-search-watch="${s.stock_id}" data-stock-name="${esc(s.name)}" style="flex-shrink:0;padding:6px 10px;font-size:12px;font-weight:700;${inTarget ? "border-color:var(--gold);color:var(--gold);background:rgba(245,181,46,0.16)" : ""}">
              ${editable ? (inTarget ? "★ 已加入" : "+ 自選") : "🔒 自選"}
            </button>
          </div>
        `;
      }).join("") || '<div class="sub" style="text-align:center;padding:16px">查無符合標的</div>';

      box.querySelectorAll("[data-pick-sid]").forEach((el) => {
        el.onclick = () => { closeModal(); openStock(el.dataset.pickSid, "kline", ids); };
      });
      box.querySelectorAll("[data-search-watch]").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          if (!canEditWatchlist()) {
            promptWatchlistUpgrade();
            return;
          }
          const sid = btn.dataset.searchWatch;
          const sname = btn.dataset.stockName;
          const grpObj = state.groups[targetGroupIdx];
          if (!grpObj) return;
          const exists = grpObj.stockIds.includes(sid);
          if (exists) {
            grpObj.stockIds = grpObj.stockIds.filter((x) => x !== sid);
            showToast(`已自「${grpObj.name}」移除：${sname || sid}`);
          } else {
            grpObj.stockIds.push(sid);
            const found = lastList.find((x) => x.stock_id === sid);
            if (found) stocksMap[sid] = found;
            showToast(`✅ 已加入「${grpObj.name}」：${sname || sid}`);
          }
          syncWatchlistToCloud();
          // 更新下拉選單檔數、按鈕狀態，並同步背景自選頁（不關閉搜尋窗方便繼續加股！）
          const sel = $("#search-target-grp");
          if (sel && sel.options[targetGroupIdx]) {
            sel.options[targetGroupIdx].textContent = `${grpObj.name} (${grpObj.stockIds.length}檔)`;
          }
          renderList();
          if (state.tab === "watchlist") renderWatchlist(tabRenderSeq);
        };
      });
    };

    const run = async (q) => {
      const mySeq = ++searchSeq;
      if (activeController) {
        try { activeController.abort(); } catch { }
      }
      activeController = new AbortController();
      const box = $("#global-q-list");
      if (!box) return;
      box.innerHTML = '<div class="sub" style="padding:12px;text-align:center">搜尋中...</div>';
      try {
        const res = await fetch(`${API}/stocks?q=${encodeURIComponent(q)}`, { signal: activeController.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const list = await res.json();
        // 丟棄過期回應（杜絕慢回來的 "61" 覆蓋快回來的 "6191"！）
        if (mySeq !== searchSeq || !$("#global-q-list")) return;
        lastList = list;
        renderList();
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (mySeq === searchSeq && $("#global-q-list")) {
          box.innerHTML = '<div class="sub" style="text-align:center;padding:16px">搜尋失敗，請稍後再試</div>';
        }
      }
    };

    const selGrp = $("#search-target-grp");
    if (selGrp) {
      selGrp.onchange = () => {
        targetGroupIdx = Number(selGrp.value);
        state.selectedGroupIdx = targetGroupIdx;
        renderList();
      };
    }

    const inp = $("#global-q");
    inp.oninput = (e) => {
      const val = e.target.value.trim();
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => run(val), 220);
    };
    inp.focus();
    run("");
  }

  // ==================== 導覽與初始化 ====================

  function switchTab(tab) {
    const mySeq = ++tabRenderSeq;
    // 切換分頁立即中止背景縮圖、分時輪詢與預載，把 100% 網路與伺服器連線讓給新頁面！
    clearTimeout(sparkBatchTimer);
    clearTimeout(siblingPrefetchTimer);
    clearTimeout(intradayChartTimer);
    if (activeSparkController) { try { activeSparkController.abort(); } catch { } }
    if (sparkObserver) { try { sparkObserver.disconnect(); } catch { } sparkObserver = null; }
    state.tab = tab;
    document.body.classList.toggle("in-detail-view", tab === "detail");
    const activeNavTab = tab === "strategy" ? "ranking" : tab;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === activeNavTab));
    try { window.scrollTo(0, 0); } catch { }
    if (tab === "watchlist") renderWatchlist(mySeq);
    else if (tab === "market") renderMarket(mySeq);
    else if (tab === "ranking") renderRanking(mySeq);
    else if (tab === "strategy") { state.exploreMode = "strategy"; state.tab = "ranking"; renderRanking(mySeq); }
    else if (tab === "news") renderNews(mySeq);
    else if (tab === "detail") renderDetail(mySeq);
    else renderSettings(mySeq);
  }

  document.querySelectorAll(".tab-btn").forEach((b) => { b.onclick = () => switchTab(b.dataset.tab); });
  const btnNavBack = $("#btn-nav-back");
  if (btnNavBack) btnNavBack.onclick = closeDetailAndGoBack;
  $("#btn-auth-account").onclick = () => (auth.user ? switchTab("settings") : openAuthModal("login"));
  $("#btn-market-pill").onclick = () => { state.market.subtab = "index"; switchTab("market"); };
  $("#btn-search-global").onclick = openSearchModal;
  $("#btn-refresh").onclick = () => { showToast("更新最新資料中..."); refreshMarketPill(); switchTab(state.tab); };
  $("#btn-go-vip").onclick = () => (auth.user ? showToast("VIP 訂閱將於商用上架後開放！") : openAuthModal("register"));
  $("#modal-close").onclick = closeModal;
  $("#modal-backdrop").onclick = (e) => { if (e.target.id === "modal-backdrop") closeModal(); };

  if ("serviceWorker" in navigator) {
    let swReloaded = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (swReloaded) return;
      swReloaded = true;
      window.location.reload();
    });
    navigator.serviceWorker.register("/app/sw.js", { updateViaCache: "none" }).then((reg) => {
      reg.update().catch(() => { });
    }).catch(() => { });
  }

  async function initAuthAndBoot() {
    updateAuthUI();
    try {
      const cfg = await apiFetch("/auth/config");
      auth.googleEnabled = Boolean(cfg.google_enabled);
      auth.googleClientId = cfg.google_client_id || "";
      if (cfg.free_permissions) {
        auth.permissions = { ...DEFAULT_PERMS, ...cfg.free_permissions };
        saveJSON("chip_free_perms_v1", auth.permissions);
        applyThemeAndVIP();
      }
    } catch { }
    if (auth.token) {
      try {
        const me = await apiFetch("/auth/me");
        if (me?.user) {
          setAuthSession(auth.token, me.user);
          if (state.tab === "watchlist" || state.tab === "settings") switchTab(state.tab);
        }
      } catch {
        setAuthSession("", null);
      }
    } else {
      loadUserScopedState(null);
      if (!sessionStorage.getItem("chip_guest_ok")) {
        // 首次開啟引導註冊／登入（亦可點「先以免費訪客身分體驗」）
        setTimeout(() => { if (!auth.user) openAuthModal("register"); }, 450);
      }
    }
  }

  initAuthAndBoot().then(() => {
    setTimeout(() => checkAppVersionUpdate({ showPrompt: true, manual: false }), 1200);
  });
  refreshMarketPill();
  if (auth.token) {
    apiFetch("/alerts").then((a) => { state.settings.alerts = a; }).catch(() => { });
  }
  pollLiveQuotes();
  const onResumeLive = () => {
    if (!document.hidden) {
      refreshMarketPill();
      pollLiveQuotes();
      checkAppVersionUpdate({ showPrompt: true, manual: false });
    }
  };
  document.addEventListener("visibilitychange", onResumeLive);
  window.addEventListener("focus", onResumeLive);
  window.addEventListener("pageshow", onResumeLive);
  switchTab("ranking");
})();
