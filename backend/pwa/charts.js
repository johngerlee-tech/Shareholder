/* 《籌碼追追追》雙層 Retina Canvas 聯動十字標線圖表引擎 */
window.ChipCharts = (() => {
  const COL = {
    up: "#ef4444",
    down: "#22c55e",
    gold: "#dfba76",
    ma5: "#38bdf8",
    ma10: "#c084fc",
    ma20: "#f43f5e",
    ma60: "#f59e0b",
    cyan: "#2dd4bf",
    grid: "rgba(255, 255, 255, 0.08)",
    cross: "rgba(245, 244, 240, 0.65)",
    textSub: "#8f8c86",
    pillBg: "#1d1c1a",
    pillText: "#f5f4f0",
    pillBorder: "rgba(223, 186, 118, 0.45)"
  };

  const fmtNum = (v, d = 2) => (v == null || Number.isNaN(v) ? "-" : Number(v).toFixed(d));
  const fmtInt = (v) => (v == null || Number.isNaN(v) ? "-" : Math.round(v).toLocaleString());
  const fmtSigned = (v, d = 2) => (v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}`);
  const fmtSignedInt = (v) => (v == null ? "-" : `${v > 0 ? "+" : ""}${Math.round(v).toLocaleString()}`);

  function setupRetinaCanvas(canvas, cssW, cssH) {
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    canvas.style.width = `${cssW}px`;
    canvas.style.height = `${cssH}px`;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }

  function drawPill(ctx, text, x, y, align = "left", bg = COL.pillBg, fg = COL.pillText) {
    ctx.save();
    ctx.font = "700 11px -apple-system, BlinkMacSystemFont, monospace";
    const padX = 6;
    const w = ctx.measureText(text).width + padX * 2;
    const h = 18;
    let rx = x;
    if (align === "center") rx = x - w / 2;
    else if (align === "right") rx = x - w;
    const ry = y - h / 2;
    ctx.fillStyle = bg;
    ctx.strokeStyle = COL.pillBorder;
    ctx.lineWidth = 0.8;
    ctx.beginPath();
    ctx.roundRect(rx, ry, w, h, 3);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = fg;
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.fillText(text, rx + padX, y + 0.5);
    ctx.restore();
  }

  /**
   * 綁定智慧觸控／滑鼠十字標線手勢（支援手機逐日滑動且不卡垂直捲動）
   */
  function attachCrosshairGesture(overlayCanvas, count, padL, plotW, onSelectIdx) {
    if (count <= 0) return;
    let active = false;
    let startX = 0;
    let startY = 0;

    const indexFromClientX = (clientX) => {
      const rect = overlayCanvas.getBoundingClientRect();
      const relX = clientX - rect.left - padL;
      const ratio = Math.max(0, Math.min(1, relX / Math.max(1, plotW)));
      return Math.min(count - 1, Math.max(0, Math.round(ratio * (count - 1))));
    };

    overlayCanvas.addEventListener("pointerdown", (e) => {
      active = true;
      startX = e.clientX;
      startY = e.clientY;
      onSelectIdx(indexFromClientX(e.clientX));
    });

    overlayCanvas.addEventListener("pointermove", (e) => {
      if (!active && e.pointerType === "touch") return;
      if (e.pointerType === "touch") {
        const dx = Math.abs(e.clientX - startX);
        const dy = Math.abs(e.clientY - startY);
        if (dx > dy && dx > 4) {
          e.preventDefault();
        }
      }
      if (active || e.pointerType === "mouse") {
        onSelectIdx(indexFromClientX(e.clientX));
      }
    }, { passive: false });

    const end = () => { active = false; };
    overlayCanvas.addEventListener("pointerup", end);
    overlayCanvas.addEventListener("pointercancel", end);
  }

  // ==================== 1. 即時分時走勢圖（固定 09:00–13:30 270分鐘座標軸＋雙軸漲跌幅＋紅綠量柱＋十字線） ====================

  function timeToTradingRatio(timeStr) {
    const m = String(timeStr || "").match(/(\d{1,2}):(\d{2})/);
    if (!m) return null;
    const mins = parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
    // 台股常規交易時間 09:00 (540) ~ 13:30 (810) 共 270 分鐘
    return Math.max(0, Math.min(1, (mins - 540) / 270));
  }

  function mountIntradayChart(containerEl, data, infoEl) {
    const q = data.quote || {};
    const pts = data.points || [];
    containerEl.innerHTML = "";

    const wrap = document.createElement("div");
    wrap.style.cssText = "position:relative;width:100%;user-select:none;touch-action:pan-y;";
    const baseC = document.createElement("canvas");
    const overC = document.createElement("canvas");
    overC.style.cssText = "position:absolute;inset:0;cursor:crosshair;";
    wrap.appendChild(baseC);
    wrap.appendChild(overC);
    containerEl.appendChild(wrap);

    const W = Math.max(300, containerEl.clientWidth || 340);
    const H = 236;
    const padL = 48, padR = 42, padT = 14, priceH = 148, volTop = 170, volH = 42;
    const plotW = W - padL - padR;

    const ctx = setupRetinaCanvas(baseC, W, H);
    const octx = setupRetinaCanvas(overC, W, H);

    const prevC = q.prev_close || (pts[0]?.price || q.price || 100);
    const limitU = q.limit_up || prevC * 1.1;
    const limitD = q.limit_down || prevC * 0.9;

    const allP = pts.length ? pts.map((p) => p.price) : [prevC];
    const maxDev = Math.max(
      Math.abs(Math.max(...allP) - prevC),
      Math.abs(Math.min(...allP) - prevC),
      prevC * 0.012
    );
    const hi = Math.min(limitU, prevC + maxDev * 1.22);
    const lo = Math.max(limitD, prevC - maxDev * 1.22);
    const span = Math.max(0.01, hi - lo);
    const maxVol = Math.max(1, ...pts.map((p) => p.volume || 0));

    // 預先計算每個點的真實時間 X 座標（09:00~13:30 固定 270 分鐘，盤中不會拉滿全圖）
    const hasClock = pts.length >= 2 && timeToTradingRatio(pts[0].time) !== null;
    const ptXs = pts.map((p, i) => {
      if (hasClock) {
        const r = timeToTradingRatio(p.time);
        if (r !== null) return padL + r * plotW;
      }
      return padL + (pts.length > 1 ? (i / (pts.length - 1)) * plotW : plotW / 2);
    });

    const yOf = (v) => padT + (1 - (v - lo) / span) * priceH;
    const xOf = (i) => ptXs[i] ?? (padL + plotW / 2);

    // 水平網格與垂直整點格線（10:00 / 11:00 / 12:00 / 13:00）
    ctx.strokeStyle = COL.grid;
    ctx.lineWidth = 1;
    [0, 0.25, 0.5, 0.75, 1].forEach((t) => {
      const y = padT + t * priceH;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
    });
    [60, 120, 180, 240].forEach((mOff) => {
      const gx = padL + (mOff / 270) * plotW;
      ctx.beginPath();
      ctx.moveTo(gx, padT);
      ctx.lineTo(gx, volTop + volH);
      ctx.stroke();
    });

    // 昨收水平虛線
    const yPrev = yOf(prevC);
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = "rgba(148,163,184,0.7)";
    ctx.beginPath();
    ctx.moveTo(padL, yPrev);
    ctx.lineTo(W - padR, yPrev);
    ctx.stroke();
    ctx.restore();

    // 左軸三價＋右軸對應漲跌幅百分比（專業看盤雙軸！）
    const hiPct = prevC > 0 ? ((hi - prevC) / prevC) * 100 : 0;
    const loPct = prevC > 0 ? ((lo - prevC) / prevC) * 100 : 0;
    drawPill(ctx, fmtNum(hi, hi >= 500 ? 1 : 2), 2, padT + 4, "left", COL.up, "#fff");
    drawPill(ctx, fmtNum(prevC, prevC >= 500 ? 1 : 2), 2, yPrev, "left", "#334155", "#f8fafc");
    drawPill(ctx, fmtNum(lo, lo >= 500 ? 1 : 2), 2, padT + priceH - 4, "left", COL.down, "#fff");

    ctx.font = "600 9px monospace";
    ctx.textAlign = "left";
    ctx.fillStyle = COL.up;
    ctx.fillText(`+${hiPct.toFixed(1)}%`, W - padR + 4, padT + 7);
    ctx.fillStyle = COL.textSub;
    ctx.fillText("0.0%", W - padR + 4, yPrev + 3);
    ctx.fillStyle = COL.down;
    ctx.fillText(`${loPct.toFixed(1)}%`, W - padR + 4, padT + priceH - 1);

    // 畫分時折線＋紅綠雙色分界填充（以昨收 yPrev 為界：上方紅色、下方綠色）＋均價線＋量柱＋最新價脈衝點
    if (pts.length >= 2) {
      const lastPt = pts[pts.length - 1];
      const lastUp = lastPt.price >= prevC;
      const lineCol = lastUp ? COL.up : COL.down;

      const traceLinePath = () => {
        ctx.beginPath();
        pts.forEach((p, i) => {
          const x = xOf(i), y = yOf(p.price);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
      };

      const traceAreaPath = () => {
        traceLinePath();
        ctx.lineTo(xOf(pts.length - 1), yPrev);
        ctx.lineTo(xOf(0), yPrev);
        ctx.closePath();
      };

      // 上半部（高於昨收）：紅色線＋紅色漸層面積
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT - 4, plotW + 2, Math.max(0, yPrev - (padT - 4)));
      ctx.clip();
      const gradUp = ctx.createLinearGradient(0, padT, 0, yPrev);
      gradUp.addColorStop(0, "rgba(239,68,68,0.28)");
      gradUp.addColorStop(1, "rgba(239,68,68,0.03)");
      traceAreaPath();
      ctx.fillStyle = gradUp;
      ctx.fill();
      traceLinePath();
      ctx.strokeStyle = COL.up;
      ctx.lineWidth = 1.9;
      ctx.stroke();
      ctx.restore();

      // 下半部（低於昨收）：綠色線＋綠色漸層面積
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, yPrev, plotW + 2, Math.max(0, padT + priceH + 4 - yPrev));
      ctx.clip();
      const gradDn = ctx.createLinearGradient(0, yPrev, 0, padT + priceH);
      gradDn.addColorStop(0, "rgba(34,197,94,0.04)");
      gradDn.addColorStop(1, "rgba(34,197,94,0.28)");
      traceAreaPath();
      ctx.fillStyle = gradDn;
      ctx.fill();
      traceLinePath();
      ctx.strokeStyle = COL.down;
      ctx.lineWidth = 1.9;
      ctx.stroke();
      ctx.restore();

      // 均價線（VWAP 金色）
      ctx.beginPath();
      ctx.strokeStyle = "rgba(245,181,46,0.85)";
      ctx.lineWidth = 1.25;
      pts.forEach((p, i) => {
        const x = xOf(i), y = yOf(p.avg_price || p.price);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      // 最新成交價光暈點
      const lx = xOf(pts.length - 1), ly = yOf(lastPt.price);
      ctx.fillStyle = lastUp ? "rgba(239,68,68,0.28)" : "rgba(34,197,94,0.28)";
      ctx.beginPath();
      ctx.arc(lx, ly, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = lineCol;
      ctx.beginPath();
      ctx.arc(lx, ly, 2.8, 0, Math.PI * 2);
      ctx.fill();

      // 分時量柱（依當分較前分漲跌紅綠上色）
      const barW = Math.max(1.2, (plotW / 270) * 0.85);
      pts.forEach((p, i) => {
        const vh = ((p.volume || 0) / maxVol) * volH;
        if (vh <= 0) return;
        const prevP = i > 0 ? pts[i - 1].price : prevC;
        ctx.fillStyle = p.price > prevP ? "rgba(239,68,68,0.78)" : (p.price < prevP ? "rgba(34,197,94,0.78)" : "rgba(229,184,105,0.72)");
        ctx.fillRect(xOf(i) - barW / 2, volTop + volH - vh, barW, vh);
      });
      ctx.fillStyle = COL.textSub;
      ctx.font = "9px monospace";
      ctx.textAlign = "left";
      ctx.fillText(`${fmtInt(maxVol)}張`, W - padR + 4, volTop + 9);
    } else {
      ctx.fillStyle = COL.textSub;
      ctx.font = "12px -apple-system, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("非盤中或尚無當日分時明細（顯示最新收盤五檔）", padL + plotW / 2, padT + priceH / 2);
    }

    // X 軸固定台股交易時間刻度
    ctx.fillStyle = COL.textSub;
    ctx.font = "10px monospace";
    ctx.textAlign = "center";
    [["09:00", 0], ["10:00", 60 / 270], ["11:00", 120 / 270], ["12:00", 180 / 270], ["13:30", 1]].forEach(([lbl, r]) => {
      ctx.fillText(lbl, padL + r * plotW, H - 5);
    });

    function renderCross(idx) {
      octx.clearRect(0, 0, W, H);
      if (!pts.length) return;
      const p = pts[idx];
      const cx = xOf(idx);
      const cy = yOf(p.price);

      octx.save();
      octx.strokeStyle = COL.cross;
      octx.lineWidth = 1;
      octx.setLineDash([3, 3]);
      octx.beginPath();
      octx.moveTo(cx, padT);
      octx.lineTo(cx, volTop + volH);
      octx.moveTo(padL, cy);
      octx.lineTo(W - padR, cy);
      octx.stroke();
      octx.restore();

      octx.fillStyle = p.price >= prevC ? COL.up : COL.down;
      octx.beginPath();
      octx.arc(cx, cy, 3.6, 0, Math.PI * 2);
      octx.fill();

      drawPill(octx, fmtNum(p.price, p.price >= 500 ? 1 : 2), W - padR + 2, cy, "left");
      drawPill(octx, p.time, Math.min(W - padR - 22, Math.max(padL + 22, cx)), H - 10, "center");

      if (infoEl) {
        const chg = p.price - prevC;
        const pct = prevC > 0 ? (chg / prevC) * 100 : 0;
        const avgP = p.avg_price || p.price;
        const vwapDiff = avgP > 0 ? ((p.price - avgP) / avgP) * 100 : 0;
        const cls = chg > 0 ? "up" : chg < 0 ? "down" : "flat";
        infoEl.innerHTML = `<span class="mono sub">${p.time}</span> 價 <strong class="mono ${cls}">${fmtNum(p.price)}</strong> <span class="mono ${cls}">${fmtSigned(chg)} (${fmtSigned(pct)}%)</span> 量 <strong class="mono">${fmtInt(p.volume)}張</strong> 均 <span class="mono gold">${fmtNum(avgP)}</span> <span class="mono sub">(${fmtSigned(vwapDiff)}%)</span>`;
      }
    }

    if (pts.length) {
      renderCross(pts.length - 1);
      // 十字線依實際 X 座標吸附至最近真實分鐘點
      let active = false, startX = 0, startY = 0;
      const nearestIdx = (clientX) => {
        const rect = overC.getBoundingClientRect();
        const x = clientX - rect.left;
        let best = 0, bestD = Infinity;
        for (let i = 0; i < ptXs.length; i++) {
          const d = Math.abs(ptXs[i] - x);
          if (d < bestD) { bestD = d; best = i; }
        }
        return best;
      };
      overC.addEventListener("pointerdown", (e) => { active = true; startX = e.clientX; startY = e.clientY; renderCross(nearestIdx(e.clientX)); });
      overC.addEventListener("pointermove", (e) => {
        if (!active && e.pointerType === "touch") return;
        if (e.pointerType === "touch" && Math.abs(e.clientX - startX) > Math.abs(e.clientY - startY) && Math.abs(e.clientX - startX) > 4) e.preventDefault();
        if (active || e.pointerType === "mouse") renderCross(nearestIdx(e.clientX));
      }, { passive: false });
      const end = () => { active = false; };
      overC.addEventListener("pointerup", end);
      overC.addEventListener("pointercancel", end);
    }
  }

  // ==================== 2. 聯動 K 線＋多副圖十字標線引擎（支援縮放根數＋歷史平移＋現價線＋量比） ====================

  function mountLinkedKLineChart(containerEl, allBars, subPanels, mainHeaderEl) {
    containerEl.innerHTML = "";
    if (!allBars || !allBars.length) {
      containerEl.innerHTML = '<div class="loading-box">暫無歷史走勢資料</div>';
      return;
    }

    const totalN = allBars.length;
    let visibleCount = Math.min(totalN, totalN > 80 ? 80 : totalN);
    let endOffset = 0; // 0 = 最右側最新一根

    const zoomBar = document.createElement("div");
    zoomBar.className = "chart-zoom-bar";
    const chartStage = document.createElement("div");
    if (totalN > 35) containerEl.appendChild(zoomBar);
    containerEl.appendChild(chartStage);

    function renderSlice() {
      const endIdx = Math.max(visibleCount, totalN - endOffset);
      const startIdx = Math.max(0, endIdx - visibleCount);
      const bars = allBars.slice(startIdx, endIdx);

      if (totalN > 35) {
        const presets = [30, 60, 100, totalN].filter((v, idx, arr) => v <= totalN && arr.indexOf(v) === idx);
        zoomBar.innerHTML = `
          <div style="display:flex;gap:4px">
            ${presets.map((v) => `<button class="zoom-btn ${visibleCount === v ? "active" : ""}" data-zv="${v}">${v === totalN ? `全(${v})` : `${v}根`}</button>`).join("")}
          </div>
          <div style="display:flex;gap:4px">
            <button class="zoom-btn" id="kl-pan-left" ${startIdx <= 0 ? "disabled" : ""}>◀ 較早</button>
            <button class="zoom-btn" id="kl-pan-right" ${endOffset <= 0 ? "disabled" : ""}>最新 ▶</button>
          </div>
        `;
        zoomBar.querySelectorAll("[data-zv]").forEach((b) => {
          b.onclick = () => { visibleCount = Number(b.dataset.zv); endOffset = Math.min(endOffset, Math.max(0, totalN - visibleCount)); renderSlice(); };
        });
        const btnL = zoomBar.querySelector("#kl-pan-left");
        const btnR = zoomBar.querySelector("#kl-pan-right");
        if (btnL) btnL.onclick = () => { endOffset = Math.min(totalN - visibleCount, endOffset + Math.max(10, Math.round(visibleCount * 0.4))); renderSlice(); };
        if (btnR) btnR.onclick = () => { endOffset = Math.max(0, endOffset - Math.max(10, Math.round(visibleCount * 0.4))); renderSlice(); };
      }

      chartStage.innerHTML = "";
      const W = Math.max(300, containerEl.clientWidth || 340);
      const padL = 6, padR = 48;
      const plotW = W - padL - padR;

      const mainTop = 10, mainH = 168, volTop = 184, volH = 40, dateAxisH = 20;
      const subHeaderH = 22, subBodyH = 68, subGap = 8;
      const subStartY = volTop + volH + dateAxisH + 4;
      const totalH = subStartY + subPanels.length * (subHeaderH + subBodyH + subGap) + 8;

      const wrap = document.createElement("div");
      wrap.style.cssText = "position:relative;width:100%;user-select:none;touch-action:pan-y;";
      const baseC = document.createElement("canvas");
      const overC = document.createElement("canvas");
      overC.style.cssText = "position:absolute;inset:0;cursor:crosshair;";
      wrap.appendChild(baseC);
      wrap.appendChild(overC);
      chartStage.appendChild(wrap);

      const ctx = setupRetinaCanvas(baseC, W, totalH);
      const octx = setupRetinaCanvas(overC, W, totalH);

      const n = bars.length;
      const step = plotW / n;
      const candleW = Math.max(2, Math.min(9.5, step * 0.68));
      const xOf = (i) => padL + i * step + step / 2;

      // 主圖價格範圍（含均線）
      let lo = Infinity, hi = -Infinity, maxIdx = 0, minIdx = 0;
      bars.forEach((b, i) => {
        if (b.high > hi) { hi = b.high; maxIdx = i; }
        if (b.low < lo) { lo = b.low; minIdx = i; }
        ["ma5", "ma10", "ma20", "ma60"].forEach((k) => {
          if (b[k] != null) { hi = Math.max(hi, b[k]); lo = Math.min(lo, b[k]); }
        });
      });
      const padPrice = Math.max(0.05, (hi - lo) * 0.08);
      hi += padPrice;
      lo = Math.max(0, lo - padPrice);
      const pSpan = Math.max(0.01, hi - lo);
      const yPrice = (v) => mainTop + (1 - (v - lo) / pSpan) * mainH;
      const maxVol = Math.max(1, ...bars.map((b) => b.volume || 0));

      // 主圖網格與右軸價格刻度
      ctx.strokeStyle = COL.grid;
      ctx.lineWidth = 1;
      ctx.fillStyle = COL.textSub;
      ctx.font = "10px monospace";
      ctx.textAlign = "left";
      [0, 0.25, 0.5, 0.75, 1].forEach((t) => {
        const y = mainTop + t * mainH;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(W - padR, y);
        ctx.stroke();
        ctx.fillText(fmtNum(hi - t * pSpan, hi >= 500 ? 0 : 2), W - padR + 4, y + 3);
      });

      // 最新收盤價水平虛線（讓投資人一眼對照歷史高低壓撐）
      const lastBar = bars[n - 1];
      const yLast = yPrice(lastBar.close);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(245, 181, 46, 0.55)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, yLast);
      ctx.lineTo(W - padR, yLast);
      ctx.stroke();
      ctx.restore();

      // K 棒與成交量
      bars.forEach((b, i) => {
        const cx = xOf(i);
        const isUp = b.close >= b.open;
        const col = isUp ? COL.up : COL.down;
        ctx.strokeStyle = col;
        ctx.fillStyle = col;
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.moveTo(cx, yPrice(b.high));
        ctx.lineTo(cx, yPrice(b.low));
        ctx.stroke();

        const top = yPrice(Math.max(b.open, b.close));
        const bot = yPrice(Math.min(b.open, b.close));
        ctx.fillRect(cx - candleW / 2, top, candleW, Math.max(1.4, bot - top));

        // 成交量柱
        const vh = ((b.volume || 0) / maxVol) * volH;
        ctx.globalAlpha = 0.74;
        ctx.fillRect(cx - candleW / 2, volTop + volH - vh, candleW, vh);
        ctx.globalAlpha = 1;
      });

      // 成交量右軸最大量標示
      ctx.fillStyle = COL.textSub;
      ctx.font = "9px monospace";
      ctx.textAlign = "left";
      ctx.fillText(maxVol >= 10000 ? `${(maxVol / 1000).toFixed(0)}K` : fmtInt(maxVol), W - padR + 4, volTop + 9);

      // 5/10/20/60 均線
      [["ma5", COL.ma5], ["ma10", COL.ma10], ["ma20", COL.ma20], ["ma60", COL.ma60]].forEach(([k, color]) => {
        ctx.beginPath();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.25;
        let started = false;
        bars.forEach((b, i) => {
          if (b[k] != null) {
            const x = xOf(i), y = yPrice(b[k]);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          }
        });
        ctx.stroke();
      });

      // 標註區間最高／最低價（含箭頭極值標記）
      ctx.font = "600 10px monospace";
      ctx.textAlign = "center";
      ctx.fillStyle = COL.up;
      ctx.fillText(`▼${fmtNum(bars[maxIdx].high)}`, Math.min(W - padR - 24, Math.max(26, xOf(maxIdx))), Math.max(mainTop + 10, yPrice(bars[maxIdx].high) - 4));
      ctx.fillStyle = COL.down;
      ctx.fillText(`▲${fmtNum(bars[minIdx].low)}`, Math.min(W - padR - 24, Math.max(26, xOf(minIdx))), Math.min(mainTop + mainH - 2, yPrice(bars[minIdx].low) + 11));

      // X 軸日期刻度
      ctx.fillStyle = COL.textSub;
      ctx.font = "10px monospace";
      [0.12, 0.37, 0.62, 0.88].forEach((r) => {
        const idx = Math.min(n - 1, Math.floor(r * (n - 1)));
        ctx.fillText(String(bars[idx].time).slice(5), xOf(idx), volTop + volH + 14);
      });

      // 畫各副圖（靜態部分）並記錄其幾何位置
      const subRects = [];
      subPanels.forEach((sp, sIdx) => {
        const topY = subStartY + sIdx * (subHeaderH + subBodyH + subGap);
        const bodyTop = topY + subHeaderH;
        subRects.push({ sp, topY, bodyTop, bodyH: subBodyH });

        ctx.strokeStyle = COL.grid;
        ctx.beginPath();
        ctx.moveTo(padL, topY - 2);
        ctx.lineTo(W - padR, topY - 2);
        ctx.stroke();

        ctx.fillStyle = COL.gold;
        ctx.fillRect(padL, topY + 4, 3, 12);

        if (sp.type === "kd") {
          const yKD = (v) => bodyTop + (1 - v / 100) * subBodyH;
          [20, 80].forEach((lv) => {
            ctx.strokeStyle = COL.grid;
            ctx.beginPath(); ctx.moveTo(padL, yKD(lv)); ctx.lineTo(W - padR, yKD(lv)); ctx.stroke();
            ctx.fillStyle = lv === 80 ? COL.up : COL.down;
            ctx.font = "9px monospace"; ctx.textAlign = "left";
            ctx.fillText(String(lv), W - padR + 4, yKD(lv) + 3);
          });
          [["k", COL.up], ["d", COL.gold]].forEach(([k, col]) => {
            ctx.beginPath(); ctx.strokeStyle = col; ctx.lineWidth = 1.3;
            let st = false;
            bars.forEach((b, i) => {
              if (b[k] != null) { const x = xOf(i), y = yKD(b[k]); if (!st) { ctx.moveTo(x, y); st = true; } else ctx.lineTo(x, y); }
            });
            ctx.stroke();
          });
        } else if (sp.type === "macd") {
          const vals = bars.flatMap((b) => [b.dif || 0, b.macd || 0, b.osc || 0]);
          const maxAbs = Math.max(0.05, ...vals.map((v) => Math.abs(v))) * 1.15;
          const yM = (v) => bodyTop + (0.5 - v / (2 * maxAbs)) * subBodyH;
          const y0 = yM(0);
          ctx.strokeStyle = COL.grid;
          ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(W - padR, y0); ctx.stroke();
          bars.forEach((b, i) => {
            const osc = b.osc || 0;
            const yv = yM(osc);
            ctx.fillStyle = osc >= 0 ? COL.up : COL.down;
            ctx.fillRect(xOf(i) - candleW / 2, Math.min(y0, yv), candleW, Math.max(1, Math.abs(yv - y0)));
          });
          [["dif", COL.gold], ["macd", COL.ma5]].forEach(([k, col]) => {
            ctx.beginPath(); ctx.strokeStyle = col; ctx.lineWidth = 1.2;
            bars.forEach((b, i) => { const x = xOf(i), y = yM(b[k] || 0); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
            ctx.stroke();
          });
        } else if (sp.type === "bar") {
          const vals = bars.map((b) => Number(b[sp.key] || 0));
          const maxAbs = Math.max(1, ...vals.map((v) => Math.abs(v))) * 1.15;
          const yB = (v) => bodyTop + (0.5 - v / (2 * maxAbs)) * subBodyH;
          const y0 = yB(0);
          ctx.strokeStyle = COL.grid;
          ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(W - padR, y0); ctx.stroke();
          ctx.fillStyle = COL.textSub; ctx.font = "9px monospace"; ctx.textAlign = "left";
          ctx.fillText(fmtInt(maxAbs), W - padR + 4, bodyTop + 8);
          ctx.fillText(fmtInt(-maxAbs), W - padR + 4, bodyTop + subBodyH - 2);
          bars.forEach((b, i) => {
            const v = Number(b[sp.key] || 0);
            const yv = yB(v);
            ctx.fillStyle = v >= 0 ? COL.up : COL.down;
            ctx.fillRect(xOf(i) - candleW / 2, Math.min(y0, yv), candleW, Math.max(1, Math.abs(yv - y0)));
          });
        } else if (sp.type === "line" || sp.type === "dual_line") {
          const keys = sp.type === "dual_line" ? [sp.key, sp.key2] : [sp.key];
          const vals = bars.flatMap((b) => keys.map((k) => Number(b[k] || 0)));
          const sMin = Math.min(...vals, 0);
          const sMax = Math.max(...vals, 1);
          const sSpan = Math.max(0.5, sMax - sMin);
          const yL = (v) => bodyTop + (1 - (v - sMin) / sSpan) * subBodyH;
          ctx.strokeStyle = COL.grid;
          ctx.beginPath(); ctx.moveTo(padL, yL(0)); ctx.lineTo(W - padR, yL(0)); ctx.stroke();
          ctx.fillStyle = COL.textSub; ctx.font = "9px monospace"; ctx.textAlign = "left";
          ctx.fillText(fmtNum(sMax, 1), W - padR + 4, bodyTop + 8);
          ctx.fillText(fmtNum(sMin, 1), W - padR + 4, bodyTop + subBodyH - 2);

          const colors = [sp.color || COL.up, sp.color2 || COL.gold];
          keys.forEach((k, ki) => {
            ctx.beginPath(); ctx.strokeStyle = colors[ki]; ctx.lineWidth = 1.3;
            bars.forEach((b, i) => {
              const x = xOf(i), y = yL(Number(b[k] || 0));
              if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            });
            ctx.stroke();
          });
        }
      });

      function maArrow(idx, key) {
        const cur = bars[idx]?.[key];
        const prev = idx > 0 ? bars[idx - 1]?.[key] : cur;
        if (cur == null) return "-";
        const arrow = prev != null && cur > prev ? "↑" : (prev != null && cur < prev ? "↓" : "");
        return `${fmtNum(cur)}${arrow}`;
      }

      function renderCross(idx) {
        octx.clearRect(0, 0, W, totalH);
        const b = bars[idx];
        const cx = xOf(idx);
        const cy = yPrice(b.close);

        octx.save();
        octx.strokeStyle = COL.cross;
        octx.lineWidth = 1;
        octx.setLineDash([3, 3]);
        octx.beginPath();
        octx.moveTo(cx, mainTop);
        octx.lineTo(cx, totalH - 6);
        octx.moveTo(padL, cy);
        octx.lineTo(W - padR, cy);
        octx.stroke();
        octx.restore();

        drawPill(octx, fmtNum(b.close, b.close >= 500 ? 1 : 2), W - padR + 2, cy, "left");
        drawPill(octx, String(b.time), Math.min(W - padR - 36, Math.max(36, cx)), volTop + volH + 10, "center");

        subRects.forEach(({ sp, topY }) => {
          octx.font = "600 11px -apple-system, BlinkMacSystemFont, monospace";
          octx.textBaseline = "middle";
          octx.textAlign = "left";
          octx.fillStyle = "#f1f5f9";
          octx.fillText(sp.title, padL + 7, topY + 10);

          const summaryText = sp.formatValue ? sp.formatValue(b, idx) : "";
          octx.textAlign = "right";
          octx.fillStyle = sp.valueColor ? sp.valueColor(b) : COL.gold;
          octx.fillText(summaryText, W - padR, topY + 10);
        });

        if (mainHeaderEl) {
          const cCls = b.change > 0 ? "up" : b.change < 0 ? "down" : "flat";
          const prevRef = b.close - (b.change || 0);
          const ampPct = prevRef > 0 ? ((b.high - b.low) / prevRef) * 100 : 0;
          const vSlice = bars.slice(Math.max(0, idx - 5), idx);
          const avg5v = vSlice.length ? vSlice.reduce((a, x) => a + (x.volume || 0), 0) / vSlice.length : 0;
          const volRatio = avg5v > 0 ? ((b.volume || 0) / avg5v).toFixed(1) : "-";
          mainHeaderEl.innerHTML = `
            <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;font-size:11px" class="mono">
              <span>開 ${fmtNum(b.open)} 高 ${fmtNum(b.high)} 低 ${fmtNum(b.low)} 收 <strong class="${cCls}">${fmtNum(b.close)}</strong></span>
              <span class="${cCls}">${fmtSigned(b.change)} (${fmtSigned(b.change_pct)}%)</span>
            </div>
            <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;font-size:10px;margin-top:2px" class="mono sub">
              <span>${b.time}・量 <strong style="color:var(--text)">${fmtInt(b.volume)}張</strong> (量比 ${volRatio}x)</span>
              <span>振幅 ${ampPct.toFixed(1)}%</span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;font-size:10px;margin-top:2px" class="mono">
              <span style="color:${COL.ma5}">5MA ${maArrow(idx, "ma5")}</span>
              <span style="color:${COL.ma10}">10MA ${maArrow(idx, "ma10")}</span>
              <span style="color:${COL.ma20}">20MA ${maArrow(idx, "ma20")}</span>
              <span style="color:${COL.ma60}">60MA ${maArrow(idx, "ma60")}</span>
            </div>
          `;
        }
      }

      renderCross(n - 1);
      attachCrosshairGesture(overC, n, padL, plotW, renderCross);
    }

    renderSlice();
  }

  // ==================== 3. 大股東週報雙圖同步十字標線引擎 ====================

  function mountDualChipChart(containerEl, points, majorLots, minorLots, fixedScale = false) {
    containerEl.innerHTML = "";
    if (!points || points.length < 2) {
      containerEl.innerHTML = '<div class="loading-box">暫無集保週報歷史資料</div>';
      return;
    }

    const W = Math.max(300, containerEl.clientWidth || 340);
    const padL = 40, padR = 40, topH = 165, gap = 36, botH = 125;
    const totalH = topH + gap + botH + 22;
    const plotW = W - padL - padR;

    const wrap = document.createElement("div");
    wrap.style.cssText = "position:relative;width:100%;user-select:none;touch-action:pan-y;";
    const baseC = document.createElement("canvas");
    const overC = document.createElement("canvas");
    overC.style.cssText = "position:absolute;inset:0;cursor:crosshair;";
    wrap.appendChild(baseC);
    wrap.appendChild(overC);
    containerEl.appendChild(wrap);

    const ctx = setupRetinaCanvas(baseC, W, totalH);
    const octx = setupRetinaCanvas(overC, W, totalH);

    const n = points.length;
    const xOf = (i) => padL + (i / (n - 1)) * plotW;

    // 上圖範圍：左軸大戶%、右軸股價（嚴格只採真實非空集保點位，絕不補假水平線）
    const validMajors = points.map((p) => p.major_ratio_pct).filter((v) => v != null);
    const validMinors = points.map((p) => p.minor_ratio_pct).filter((v) => v != null);
    const prices = points.map((p) => p.close);

    const mMin = fixedScale ? 0 : (validMajors.length ? Math.max(0, Math.min(...validMajors) - 2) : 0);
    const mMax = fixedScale ? 100 : (validMajors.length ? Math.min(100, Math.max(...validMajors) + 2) : 100);
    const pMin = Math.min(...prices) * 0.96;
    const pMax = Math.max(...prices) * 1.04;

    const yMajorTop = (v) => 16 + (1 - (v - mMin) / Math.max(0.5, mMax - mMin)) * (topH - 22);
    const yPriceTop = (v) => 16 + (1 - (v - pMin) / Math.max(0.5, pMax - pMin)) * (topH - 22);

    // 下圖範圍：大戶% vs 小戶%
    const botTop = topH + gap;
    const miMin = fixedScale ? 0 : (validMinors.length ? Math.max(0, Math.min(...validMinors) - 1.5) : 0);
    const miMax = fixedScale ? 100 : (validMinors.length ? Math.min(100, Math.max(...validMinors) + 1.5) : 100);
    const yMajorBot = (v) => botTop + (1 - (v - mMin) / Math.max(0.5, mMax - mMin)) * botH;
    const yMinorBot = (v) => botTop + (1 - (v - miMin) / Math.max(0.5, miMax - miMin)) * botH;

    // 繪製上圖網格與柱狀大戶%＋紅線股價
    ctx.strokeStyle = COL.grid; ctx.lineWidth = 1;
    [0, 0.5, 1].forEach((t) => {
      const y = 16 + t * (topH - 22);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.font = "9px monospace";
      ctx.textAlign = "right"; ctx.fillStyle = COL.gold;
      ctx.fillText(fmtNum(mMax - t * (mMax - mMin), 1) + "%", padL - 4, y + 3);
      ctx.textAlign = "left"; ctx.fillStyle = COL.up;
      ctx.fillText(fmtNum(pMax - t * (pMax - pMin), 0), W - padR + 4, y + 3);
    });

    const barW = Math.max(2, Math.min(8, plotW / n * 0.55));
    ctx.fillStyle = "rgba(229,184,105,0.45)";
    points.forEach((p, i) => {
      if (p.major_ratio_pct == null) return;
      const y = yMajorTop(p.major_ratio_pct);
      ctx.fillRect(xOf(i) - barW / 2, y, barW, (topH - 6) - y);
    });

    ctx.beginPath(); ctx.strokeStyle = COL.up; ctx.lineWidth = 2;
    points.forEach((p, i) => {
      const x = xOf(i), y = yPriceTop(p.close);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 下圖標題與雙曲線（大股東金線 vs 小股東青線，跳過 null 缺口不連假線）
    ctx.font = "600 10px -apple-system, sans-serif";
    ctx.textAlign = "left"; ctx.fillStyle = COL.gold;
    ctx.fillText(`■ 大股東(>${majorLots}張)%`, padL, botTop - 8);
    ctx.textAlign = "right"; ctx.fillStyle = COL.cyan;
    ctx.fillText(`■ 小股東(<${minorLots}張)%`, W - padR, botTop - 8);

    [0, 0.5, 1].forEach((t) => {
      const y = botTop + t * botH;
      ctx.strokeStyle = COL.grid;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.font = "9px monospace";
      ctx.textAlign = "right"; ctx.fillStyle = COL.gold;
      ctx.fillText(fmtNum(mMax - t * (mMax - mMin), 1), padL - 4, y + 3);
      ctx.textAlign = "left"; ctx.fillStyle = COL.cyan;
      ctx.fillText(fmtNum(miMax - t * (miMax - miMin), 1), W - padR + 4, y + 3);
    });

    ctx.beginPath(); ctx.strokeStyle = COL.gold; ctx.lineWidth = 2;
    let majStarted = false;
    points.forEach((p, i) => {
      if (p.major_ratio_pct == null) { majStarted = false; return; }
      const x = xOf(i), y = yMajorBot(p.major_ratio_pct);
      if (!majStarted) { ctx.moveTo(x, y); majStarted = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.beginPath(); ctx.strokeStyle = COL.cyan; ctx.lineWidth = 1.8;
    let minStarted = false;
    points.forEach((p, i) => {
      if (p.minor_ratio_pct == null) { minStarted = false; return; }
      const x = xOf(i), y = yMinorBot(p.minor_ratio_pct);
      if (!minStarted) { ctx.moveTo(x, y); minStarted = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();

    function renderCross(idx) {
      octx.clearRect(0, 0, W, totalH);
      const p = points[idx];
      const cx = xOf(idx);
      octx.save();
      octx.strokeStyle = COL.cross;
      octx.setLineDash([3, 3]);
      octx.beginPath();
      octx.moveTo(cx, 16);
      octx.lineTo(cx, botTop + botH);
      octx.stroke();
      octx.restore();

      // 上圖浮動數值框（暖黑大字版）
      const boxX = cx > W / 2 ? padL + 6 : W - padR - 134;
      octx.fillStyle = "rgba(20,20,19,0.94)";
      octx.strokeStyle = COL.pillBorder;
      octx.beginPath(); octx.roundRect(boxX, 20, 128, 54, 6); octx.fill(); octx.stroke();
      octx.font = "700 11.5px monospace"; octx.textAlign = "left";
      octx.fillStyle = "#f5f4f0"; octx.fillText(p.tdcc_date || p.trade_date, boxX + 8, 35);
      octx.fillStyle = COL.up; octx.fillText(`股價  ${fmtNum(p.close)}`, boxX + 8, 51);
      octx.fillStyle = COL.gold; octx.fillText(`大戶  ${fmtNum(p.major_ratio_pct)}%`, boxX + 8, 67);

      // 下圖浮動數值框
      octx.fillStyle = "rgba(20,20,19,0.94)";
      octx.beginPath(); octx.roundRect(boxX, botTop + 6, 128, 40, 6); octx.fill(); octx.stroke();
      octx.fillStyle = COL.gold; octx.fillText(`大股東 ${fmtNum(p.major_ratio_pct)}%`, boxX + 8, botTop + 22);
      octx.fillStyle = COL.cyan; octx.fillText(`小股東 ${fmtNum(p.minor_ratio_pct)}%`, boxX + 8, botTop + 38);

      drawPill(octx, p.tdcc_date || p.trade_date, Math.min(W - 44, Math.max(44, cx)), topH + 10, "center");
    }

    renderCross(n - 1);
    attachCrosshairGesture(overC, n, padL, plotW, renderCross);
  }

  // ==================== 4. 通用基本面雙軸圖（金柱 × 紅線 ＋ 手指浮動數值框） ====================

  function mountBarLineDualChart(containerEl, points, cfg) {
    containerEl.innerHTML = "";
    if (!points || !points.length) {
      containerEl.innerHTML = '<div class="loading-box">暫無歷史財務資料</div>';
      return;
    }

    const W = Math.max(300, containerEl.clientWidth || 340);
    const H = 205;
    const padL = 42, padR = 40, padT = 18, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const wrap = document.createElement("div");
    wrap.style.cssText = "position:relative;width:100%;user-select:none;touch-action:pan-y;";
    const baseC = document.createElement("canvas");
    const overC = document.createElement("canvas");
    overC.style.cssText = "position:absolute;inset:0;cursor:crosshair;";
    wrap.appendChild(baseC);
    wrap.appendChild(overC);
    containerEl.appendChild(wrap);

    const ctx = setupRetinaCanvas(baseC, W, H);
    const octx = setupRetinaCanvas(overC, W, H);

    const n = points.length;
    const step = plotW / n;
    const barW = Math.max(6, Math.min(22, step * 0.6));
    const xOf = (i) => padL + i * step + step / 2;

    const barVals = points.map((p) => Number(p[cfg.barKey] || 0) + (cfg.barKey2 ? Number(p[cfg.barKey2] || 0) : 0));
    const bMin = Math.min(0, ...barVals);
    const bMax = Math.max(0.1, ...barVals) * 1.15;
    const bSpan = Math.max(0.1, bMax - bMin);
    const yBar = (v) => padT + (1 - (v - bMin) / bSpan) * plotH;
    const yZero = yBar(0);

    const rawLineVals = points.map((p) => p[cfg.lineKey]).filter((v) => v != null && Number(v) > 0).map(Number);
    const lMin = rawLineVals.length ? Math.min(...rawLineVals) * 0.92 : 0;
    const lMax = rawLineVals.length ? Math.max(...rawLineVals) * 1.08 : 1;
    const lSpan = Math.max(0.1, lMax - lMin);
    const yLine = (v) => padT + (1 - (v - lMin) / lSpan) * plotH;

    // 網格與左右軸刻度
    ctx.strokeStyle = COL.grid; ctx.lineWidth = 1;
    [0, 0.5, 1].forEach((t) => {
      const y = padT + t * plotH;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.font = "9px monospace";
      ctx.textAlign = "right"; ctx.fillStyle = COL.gold;
      ctx.fillText(fmtNum(bMax - t * bSpan, bMax >= 100 ? 0 : 1), padL - 4, y + 3);
      ctx.textAlign = "left"; ctx.fillStyle = COL.up;
      ctx.fillText(fmtNum(lMax - t * lSpan, lMax >= 100 ? 0 : 1) + (cfg.lineSuffix || ""), W - padR + 4, y + 3);
    });

    // 零軸線
    ctx.strokeStyle = "rgba(148,163,184,0.35)";
    ctx.beginPath(); ctx.moveTo(padL, yZero); ctx.lineTo(W - padR, yZero); ctx.stroke();

    // 柱狀（支援正負柱與雙層堆疊股利柱）
    points.forEach((p, i) => {
      const cx = xOf(i);
      const v1 = Number(p[cfg.barKey] || 0);
      const v2 = cfg.barKey2 ? Number(p[cfg.barKey2] || 0) : 0;
      const y1 = yBar(v1);
      ctx.fillStyle = v1 >= 0 ? "rgba(196,162,101,0.82)" : "rgba(148,118,70,0.65)";
      ctx.fillRect(cx - barW / 2, Math.min(yZero, y1), barW, Math.max(1.5, Math.abs(y1 - yZero)));
      if (v2 > 0) {
        const y2 = yBar(v1 + v2);
        ctx.fillStyle = "rgba(245,181,46,0.95)";
        ctx.fillRect(cx - barW / 2, y2, barW, Math.max(1.5, y1 - y2));
      }
    });

    // 折線（跳過無股價／null 之早年點位，避免折線驟降至 0）
    ctx.beginPath(); ctx.strokeStyle = COL.up; ctx.lineWidth = 1.9;
    let lineStarted = false;
    points.forEach((p, i) => {
      const lv = p[cfg.lineKey];
      if (lv == null || Number(lv) <= 0) { lineStarted = false; return; }
      const x = xOf(i), y = yLine(Number(lv));
      if (!lineStarted) { ctx.moveTo(x, y); lineStarted = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // X 軸刻度
    ctx.fillStyle = COL.textSub; ctx.font = "9px monospace"; ctx.textAlign = "center";
    const tickIdxs = n <= 4 ? points.map((_, i) => i) : [0, Math.floor(n / 3), Math.floor((2 * n) / 3), n - 1];
    tickIdxs.forEach((idx) => ctx.fillText(String(points[idx].label), xOf(idx), H - 7));

    function renderCross(idx) {
      octx.clearRect(0, 0, W, H);
      const p = points[idx];
      const cx = xOf(idx);

      octx.save();
      octx.strokeStyle = COL.cross;
      octx.setLineDash([3, 3]);
      octx.beginPath(); octx.moveTo(cx, padT); octx.lineTo(cx, padT + plotH); octx.stroke();
      octx.restore();

      const lines = cfg.tooltipLines(p);
      const boxW = 144, boxH = 20 + lines.length * 16;
      const boxX = cx > W / 2 ? padL + 6 : W - padR - boxW - 6;
      octx.fillStyle = "rgba(20,20,19,0.94)";
      octx.strokeStyle = COL.pillBorder;
      octx.beginPath(); octx.roundRect(boxX, padT + 2, boxW, boxH, 6); octx.fill(); octx.stroke();

      octx.font = "700 11.5px monospace"; octx.textAlign = "left";
      octx.fillStyle = "#f5f4f0";
      octx.fillText(String(p.label), boxX + 8, padT + 16);
      lines.forEach(([txt, col], li) => {
        octx.fillStyle = col;
        octx.fillText(txt, boxX + 8, padT + 32 + li * 16);
      });

      drawPill(octx, String(p.label), Math.min(W - padR - 24, Math.max(padL + 24, cx)), H - 11, "center");
    }

    renderCross(n - 1);
    attachCrosshairGesture(overC, n, padL, plotW, renderCross);
  }

  return {
    mountIntradayChart,
    mountLinkedKLineChart,
    mountDualChipChart,
    mountBarLineDualChart
  };
})();
