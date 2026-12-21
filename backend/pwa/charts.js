/* 《籌碼追追追》雙層 Retina Canvas 聯動十字標線圖表引擎 */
window.ChipCharts = (() => {
  const COL = {
    up: "#ef4444",
    down: "#22c55e",
    gold: "#e5b869",
    ma5: "#38bdf8",
    ma10: "#c084fc",
    ma20: "#f43f5e",
    ma60: "#f59e0b",
    cyan: "#2dd4bf",
    grid: "rgba(148, 163, 184, 0.16)",
    cross: "rgba(241, 245, 249, 0.65)",
    textSub: "#94a3b8",
    pillBg: "#0f172a",
    pillText: "#f8fafc",
    pillBorder: "rgba(248, 250, 252, 0.35)"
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
    ctx.font = "600 10px -apple-system, BlinkMacSystemFont, monospace";
    const padX = 5;
    const w = ctx.measureText(text).width + padX * 2;
    const h = 16;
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

  // ==================== 1. 即時分時走勢圖（含十字線） ====================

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
    const H = 228;
    const padL = 46, padR = 12, padT = 14, priceH = 144, volTop = 166, volH = 40;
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
      prevC * 0.015
    );
    const hi = Math.min(limitU, prevC + maxDev * 1.25);
    const lo = Math.max(limitD, prevC - maxDev * 1.25);
    const span = Math.max(0.01, hi - lo);
    const maxVol = Math.max(1, ...pts.map((p) => p.volume || 0));

    const yOf = (v) => padT + (1 - (v - lo) / span) * priceH;
    const xOf = (i) => padL + (pts.length > 1 ? (i / (pts.length - 1)) * plotW : plotW / 2);

    // 網格與參考線（漲停 / 昨收 / 跌停）
    ctx.strokeStyle = COL.grid;
    ctx.lineWidth = 1;
    [0, 0.25, 0.5, 0.75, 1].forEach((t) => {
      const y = padT + t * priceH;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
    });

    // 昨收虛線
    const yPrev = yOf(prevC);
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = "rgba(148,163,184,0.6)";
    ctx.beginPath();
    ctx.moveTo(padL, yPrev);
    ctx.lineTo(W - padR, yPrev);
    ctx.stroke();
    ctx.restore();

    // 左軸三價標註
    drawPill(ctx, fmtNum(hi), 2, padT + 4, "left", COL.up, "#fff");
    drawPill(ctx, fmtNum(prevC), 2, yPrev, "left", "#334155", "#f8fafc");
    drawPill(ctx, fmtNum(lo), 2, padT + priceH - 4, "left", COL.down, "#fff");

    // 畫分時折線＋填充＋均價線＋量柱
    if (pts.length >= 2) {
      const lastUp = pts[pts.length - 1].price >= prevC;
      const lineCol = lastUp ? COL.up : COL.down;

      // 面積漸層
      const grad = ctx.createLinearGradient(0, padT, 0, padT + priceH);
      grad.addColorStop(0, lastUp ? "rgba(239,68,68,0.22)" : "rgba(34,197,94,0.22)");
      grad.addColorStop(1, "rgba(0,0,0,0)");
      ctx.beginPath();
      pts.forEach((p, i) => {
        const x = xOf(i), y = yOf(p.price);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.lineTo(xOf(pts.length - 1), yPrev);
      ctx.lineTo(xOf(0), yPrev);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // 均價線（白／銀色）
      ctx.beginPath();
      ctx.strokeStyle = "rgba(226,232,240,0.75)";
      ctx.lineWidth = 1.2;
      pts.forEach((p, i) => {
        const x = xOf(i), y = yOf(p.avg_price || p.price);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      // 分時價線
      ctx.beginPath();
      ctx.strokeStyle = lineCol;
      ctx.lineWidth = 1.8;
      pts.forEach((p, i) => {
        const x = xOf(i), y = yOf(p.price);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      // 分時量柱
      const barW = Math.max(1.2, plotW / pts.length * 0.7);
      ctx.fillStyle = "rgba(229,184,105,0.75)";
      pts.forEach((p, i) => {
        const vh = ((p.volume || 0) / maxVol) * volH;
        if (vh > 0) ctx.fillRect(xOf(i) - barW / 2, volTop + volH - vh, barW, vh);
      });
    } else {
      ctx.fillStyle = COL.textSub;
      ctx.font = "12px -apple-system, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("非盤中或尚無當日分時明細（顯示最新收盤五檔）", padL + plotW / 2, padT + priceH / 2);
    }

    // X 軸時間刻度
    ctx.fillStyle = COL.textSub;
    ctx.font = "10px monospace";
    ctx.textAlign = "center";
    ["09:00", "10:00", "11:00", "12:00", "13:30"].forEach((lbl, idx) => {
      const x = padL + (idx / 4) * plotW;
      ctx.fillText(lbl, x, H - 5);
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
      octx.arc(cx, cy, 3.5, 0, Math.PI * 2);
      octx.fill();

      drawPill(octx, fmtNum(p.price), W - padR, cy, "right");
      drawPill(octx, p.time, Math.min(W - 26, Math.max(padL + 22, cx)), H - 10, "center");

      if (infoEl) {
        const chg = p.price - prevC;
        const pct = prevC > 0 ? (chg / prevC) * 100 : 0;
        const cls = chg > 0 ? "up" : chg < 0 ? "down" : "flat";
        infoEl.innerHTML = `<span class="mono sub">${p.time}</span> 價 <strong class="mono ${cls}">${fmtNum(p.price)}</strong> <span class="mono ${cls}">${fmtSigned(chg)} (${fmtSigned(pct)}%)</span> 量 <strong class="mono">${fmtInt(p.volume)}張</strong> 均 <span class="mono">${fmtNum(p.avg_price)}</span>`;
      }
    }

    if (pts.length) {
      renderCross(pts.length - 1);
      attachCrosshairGesture(overC, pts.length, padL, plotW, renderCross);
    }
  }

  // ==================== 2. 聯動 K 線＋多副圖十字標線引擎 ====================

  function mountLinkedKLineChart(containerEl, bars, subPanels, mainHeaderEl) {
    containerEl.innerHTML = "";
    if (!bars || !bars.length) {
      containerEl.innerHTML = '<div class="loading-box">暫無歷史走勢資料</div>';
      return;
    }

    const W = Math.max(300, containerEl.clientWidth || 340);
    const padL = 6, padR = 46;
    const plotW = W - padL - padR;

    const mainTop = 10, mainH = 165, volTop = 180, volH = 38, dateAxisH = 20;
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
    containerEl.appendChild(wrap);

    const ctx = setupRetinaCanvas(baseC, W, totalH);
    const octx = setupRetinaCanvas(overC, W, totalH);

    const n = bars.length;
    const step = plotW / n;
    const candleW = Math.max(2, Math.min(7.5, step * 0.66));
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
      ctx.globalAlpha = 0.72;
      ctx.fillRect(cx - candleW / 2, volTop + volH - vh, candleW, vh);
      ctx.globalAlpha = 1;
    });

    // 5/10/20/60 均線
    [["ma5", COL.ma5], ["ma10", COL.ma10], ["ma20", COL.ma20], ["ma60", COL.ma60]].forEach(([k, color]) => {
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2;
      let started = false;
      bars.forEach((b, i) => {
        if (b[k] != null) {
          const x = xOf(i), y = yPrice(b[k]);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
    });

    // 標註區間最高／最低價
    ctx.font = "600 10px monospace";
    ctx.textAlign = "center";
    ctx.fillStyle = COL.up;
    ctx.fillText(fmtNum(bars[maxIdx].high), Math.min(W - padR - 18, Math.max(20, xOf(maxIdx))), Math.max(mainTop + 10, yPrice(bars[maxIdx].high) - 4));
    ctx.fillStyle = COL.down;
    ctx.fillText(fmtNum(bars[minIdx].low), Math.min(W - padR - 18, Math.max(20, xOf(minIdx))), Math.min(mainTop + mainH - 2, yPrice(bars[minIdx].low) + 11));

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

      // 分隔線
      ctx.strokeStyle = COL.grid;
      ctx.beginPath();
      ctx.moveTo(padL, topY - 2);
      ctx.lineTo(W - padR, topY - 2);
      ctx.stroke();

      // 副圖標題左側金條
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

      // 垂直貫穿線（從主圖直達最底副圖）＋主圖收盤價水平線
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

      // 右軸收盤價膠囊＋底部日期膠囊
      drawPill(octx, fmtNum(b.close, b.close >= 500 ? 1 : 2), W - padR + 2, cy, "left");
      drawPill(octx, String(b.time), Math.min(W - padR - 36, Math.max(36, cx)), volTop + volH + 10, "center");

      // 更新每個副圖的動態標題數值（直接畫在 overlay 對應標題列！）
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

      // 更新上方 OHLC + 5/10/20/60MA 資訊條
      if (mainHeaderEl) {
        const cCls = b.change > 0 ? "up" : b.change < 0 ? "down" : "flat";
        mainHeaderEl.innerHTML = `
          <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;font-size:11px" class="mono">
            <span>開 ${fmtNum(b.open)} 高 ${fmtNum(b.high)} 低 ${fmtNum(b.low)} 收 <strong class="${cCls}">${fmtNum(b.close)}</strong></span>
            <span class="${cCls}">${fmtSigned(b.change)} (${fmtSigned(b.change_pct)}%) 量 ${fmtInt(b.volume)}</span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;font-size:10px;margin-top:3px" class="mono">
            <span class="sub">${b.time}</span>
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

    // 上圖範圍：左軸大戶%、右軸股價
    const majors = points.map((p) => p.major_ratio_pct ?? 50);
    const minors = points.map((p) => p.minor_ratio_pct ?? 10);
    const prices = points.map((p) => p.close);

    const mMin = fixedScale ? 0 : Math.max(0, Math.min(...majors) - 2);
    const mMax = fixedScale ? 100 : Math.min(100, Math.max(...majors) + 2);
    const pMin = Math.min(...prices) * 0.96;
    const pMax = Math.max(...prices) * 1.04;

    const yMajorTop = (v) => 16 + (1 - (v - mMin) / Math.max(0.5, mMax - mMin)) * (topH - 22);
    const yPriceTop = (v) => 16 + (1 - (v - pMin) / Math.max(0.5, pMax - pMin)) * (topH - 22);

    // 下圖範圍：大戶% vs 小戶%
    const botTop = topH + gap;
    const miMin = fixedScale ? 0 : Math.max(0, Math.min(...minors) - 1.5);
    const miMax = fixedScale ? 100 : Math.min(100, Math.max(...minors) + 1.5);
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
      const y = yMajorTop(p.major_ratio_pct ?? mMin);
      ctx.fillRect(xOf(i) - barW / 2, y, barW, (topH - 6) - y);
    });

    ctx.beginPath(); ctx.strokeStyle = COL.up; ctx.lineWidth = 2;
    points.forEach((p, i) => {
      const x = xOf(i), y = yPriceTop(p.close);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 下圖標題與雙曲線（大股東金線 vs 小股東青線）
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
    points.forEach((p, i) => {
      const x = xOf(i), y = yMajorBot(p.major_ratio_pct ?? mMin);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.beginPath(); ctx.strokeStyle = COL.cyan; ctx.lineWidth = 1.8;
    points.forEach((p, i) => {
      const x = xOf(i), y = yMinorBot(p.minor_ratio_pct ?? miMin);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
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

      // 上圖浮動數值框
      const boxX = cx > W / 2 ? padL + 6 : W - padR - 122;
      octx.fillStyle = "rgba(15,23,42,0.92)";
      octx.strokeStyle = COL.pillBorder;
      octx.beginPath(); octx.roundRect(boxX, 20, 118, 48, 6); octx.fill(); octx.stroke();
      octx.font = "600 10px monospace"; octx.textAlign = "left";
      octx.fillStyle = "#f8fafc"; octx.fillText(p.tdcc_date || p.trade_date, boxX + 7, 33);
      octx.fillStyle = COL.up; octx.fillText(`股價  ${fmtNum(p.close)}`, boxX + 7, 47);
      octx.fillStyle = COL.gold; octx.fillText(`大戶  ${fmtNum(p.major_ratio_pct)}%`, boxX + 7, 61);

      // 下圖浮動數值框
      octx.fillStyle = "rgba(15,23,42,0.92)";
      octx.beginPath(); octx.roundRect(boxX, botTop + 6, 118, 36, 6); octx.fill(); octx.stroke();
      octx.fillStyle = COL.gold; octx.fillText(`大股東 ${fmtNum(p.major_ratio_pct)}%`, boxX + 7, botTop + 20);
      octx.fillStyle = COL.cyan; octx.fillText(`小股東 ${fmtNum(p.minor_ratio_pct)}%`, boxX + 7, botTop + 34);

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

    const lineVals = points.map((p) => Number(p[cfg.lineKey] || 0));
    const lMin = Math.min(...lineVals) * 0.92;
    const lMax = Math.max(0.1, ...lineVals) * 1.08;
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

    // 折線
    ctx.beginPath(); ctx.strokeStyle = COL.up; ctx.lineWidth = 1.9;
    points.forEach((p, i) => {
      const x = xOf(i), y = yLine(Number(p[cfg.lineKey] || 0));
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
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
      const boxW = 132, boxH = 18 + lines.length * 14;
      const boxX = cx > W / 2 ? padL + 6 : W - padR - boxW - 6;
      octx.fillStyle = "rgba(15,23,42,0.94)";
      octx.strokeStyle = COL.pillBorder;
      octx.beginPath(); octx.roundRect(boxX, padT + 2, boxW, boxH, 6); octx.fill(); octx.stroke();

      octx.font = "600 10px monospace"; octx.textAlign = "left";
      octx.fillStyle = "#f8fafc";
      octx.fillText(String(p.label), boxX + 8, padT + 14);
      lines.forEach(([txt, col], li) => {
        octx.fillStyle = col;
        octx.fillText(txt, boxX + 8, padT + 28 + li * 14);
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
