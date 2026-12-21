from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime


def _sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = []
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= period:
            running -= values[i - period]
        if i >= period - 1:
            out.append(round(running / period, 2))
        else:
            out.append(None)
    return out


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def compute_kd(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 9,
) -> tuple[list[float | None], list[float | None]]:
    """台股標準 KD(9,3,3)：K = 2/3*prev_K + 1/3*RSV, D = 2/3*prev_D + 1/3*K"""
    n = len(closes)
    ks: list[float | None] = [None] * n
    ds: list[float | None] = [None] * n
    k_val = 50.0
    d_val = 50.0

    for i in range(n):
        if i < period - 1:
            continue
        hi = max(highs[i - period + 1 : i + 1])
        lo = min(lows[i - period + 1 : i + 1])
        rsv = 50.0 if hi == lo else ((closes[i] - lo) / (hi - lo)) * 100.0
        k_val = (2.0 / 3.0) * k_val + (1.0 / 3.0) * rsv
        d_val = (2.0 / 3.0) * d_val + (1.0 / 3.0) * k_val
        ks[i] = round(k_val, 2)
        ds[i] = round(d_val, 2)
    return ks, ds


def compute_macd(
    closes: list[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[list[float], list[float], list[float]]:
    """標準 MACD(12, 26, 9)：回傳 (DIF, MACD, D-M 柱狀)"""
    if not closes:
        return [], [], []
    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)
    dif = [round(f - s, 2) for f, s in zip(ema_fast, ema_slow)]
    macd_line = [round(v, 2) for v in _ema(dif, signal)]
    osc = [round(d - m, 2) for d, m in zip(dif, macd_line)]
    return dif, macd_line, osc


def resample_ohlcv(bars: list[dict], freq: str) -> list[dict]:
    """將日 K 列表重採樣為週線 (1wk) 或月線 (1mo)"""
    if freq not in ("1wk", "1mo") or not bars:
        return bars

    buckets: OrderedDict[str, list[dict]] = OrderedDict()
    for b in bars:
        raw_d = str(b["time"])[:10]
        try:
            dt = date.fromisoformat(raw_d)
        except ValueError:
            continue
        if freq == "1wk":
            iso = dt.isocalendar()
            key = f"{iso.year}-W{iso.week:02d}"
        else:
            key = f"{dt.year}-{dt.month:02d}"
        buckets.setdefault(key, []).append(b)

    out: list[dict] = []
    for group in buckets.values():
        last = group[-1]
        out.append(
            {
                "time": last["time"],
                "open": group[0]["open"],
                "high": max(x["high"] for x in group),
                "low": min(x["low"] for x in group),
                "close": last["close"],
                "volume": sum(int(x.get("volume", 0)) for x in group),
            }
        )
    return out


def enrich_kline_bars(bars: list[dict]) -> list[dict]:
    """為 K 線序列計算漲跌、5/10/20/60MA、KD(9,3,3) 與 MACD(12,26,9)"""
    if not bars:
        return []

    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]

    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    ks, ds = compute_kd(highs, lows, closes, period=9)
    dif, macd, osc = compute_macd(closes)

    enriched: list[dict] = []
    for i, b in enumerate(bars):
        prev_close = closes[i - 1] if i > 0 else float(b["open"])
        chg = round(closes[i] - prev_close, 2)
        chg_pct = round((chg / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        enriched.append(
            {
                "time": b["time"],
                "open": round(float(b["open"]), 2),
                "high": round(float(b["high"]), 2),
                "low": round(float(b["low"]), 2),
                "close": round(closes[i], 2),
                "volume": int(b.get("volume", 0)),
                "change": chg,
                "change_pct": chg_pct,
                "ma5": ma5[i],
                "ma10": ma10[i],
                "ma20": ma20[i],
                "ma60": ma60[i],
                "k": ks[i],
                "d": ds[i],
                "dif": dif[i],
                "macd": macd[i],
                "osc": osc[i],
            }
        )
    return enriched
