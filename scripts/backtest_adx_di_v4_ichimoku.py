"""
Backtest: ADX & DI Universal [V4 Ichimoku]
Datasets (5m, 1x contract, $150 Hard SL, 2026-10-05 -> latest):
  1. MGC1!: reports/mgc1_5m_oct_dec19_2026.json ($10/pt, tick 0.1, comm $2.09/side = $4.18 RT)
  2. MNQ1!: reports/bars_mnq_5m_oct_dec26.json + reports/tv_max_MNQ1_5m.json ($2/pt, tick 0.25, comm $1.33/side = $2.66 RT)

Sessions tested:
  - Asian Hours: 08:00-14:30 SGT entries only (exits allowed anytime)
  - All-Hours: 24h entries & exits

Outputs:
  - reports/adx_di_v4_ichimoku_results.json
"""

import json
import math
from datetime import datetime, timezone, timedelta
from collections import defaultdict

SGT = timezone(timedelta(hours=8))
START_TS = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())

# Static Fibo on 0..50
FIBO_ALL4 = (11.8, 19.1, 30.9, 39.3)   # 23.6%, 38.2%, 61.8%, 78.6% (50% = 25.0 is reference midline)
FIBO_OUTER = (30.9, 39.3)              # 61.8%, 78.6%


def norm_bar(b):
    if isinstance(b, dict):
        return [
            int(b["time"]),
            float(b["open"]),
            float(b["high"]),
            float(b["low"]),
            float(b["close"]),
            float(b.get("volume", 0.0)),
        ]
    return [
        int(b[0]),
        float(b[1]),
        float(b[2]),
        float(b[3]),
        float(b[4]),
        float(b[5] if len(b) > 5 else 0.0),
    ]


def load_bars(files):
    by_ts = {}
    for fn in files:
        with open(fn) as f:
            d = json.load(f)
        arr = d if isinstance(d, list) else (d.get("bars") or d.get("data") or [])
        for b in arr:
            v = norm_bar(b)
            by_ts[v[0]] = v
    return [by_ts[t] for t in sorted(by_ts)]


def round_tick(px, tick, mode="nearest"):
    q = px / tick
    if mode == "floor":
        return math.floor(q + 1e-9) * tick
    if mode == "ceil":
        return math.ceil(q - 1e-9) * tick
    return round(q) * tick


def calc_rma(vals, length):
    """Wilder RMA seeded with SMA of first `length` non-None values (matches Pine ta.rma)."""
    n = len(vals)
    out = [None] * n
    alpha = 1.0 / length
    first_valid = None
    buf = []
    for i, v in enumerate(vals):
        if v is None:
            continue
        if first_valid is None:
            buf.append(v)
            if len(buf) == length:
                out[i] = sum(buf) / length
                first_valid = i
        else:
            out[i] = alpha * v + (1.0 - alpha) * out[i - 1]
    return out


def calc_sma(vals, length):
    """Simple Moving Average matching Pine ta.sma."""
    n = len(vals)
    out = [None] * n
    buf = []
    s = 0.0
    for i, v in enumerate(vals):
        if v is None:
            buf.clear()
            s = 0.0
            continue
        buf.append(v)
        s += v
        if len(buf) > length:
            s -= buf.pop(0)
        if len(buf) == length:
            out[i] = s / length
    return out


def calc_adx_di(bars, length=14, smooth_mode="Wilder"):
    n = len(bars)
    tr_raw = [0.0] * n
    dm_plus = [0.0] * n
    dm_min = [0.0] * n

    for i in range(n):
        h, l, c = bars[i][2], bars[i][3], bars[i][4]
        if i == 0:
            tr_raw[i] = h - l
            dm_plus[i] = 0.0
            dm_min[i] = 0.0
        else:
            ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
            tr_raw[i] = max(h - l, abs(h - pc), abs(l - pc))
            up = h - ph
            dn = pl - l
            dm_plus[i] = up if (up > dn and up > 0.0) else 0.0
            dm_min[i] = dn if (dn > up and dn > 0.0) else 0.0

    smoother = calc_rma if smooth_mode == "Wilder" else calc_sma
    tr_sm = smoother(tr_raw, length)
    dmp_sm = smoother(dm_plus, length)
    dmm_sm = smoother(dm_min, length)

    di_plus = [None] * n
    di_minus = [None] * n
    dx = [None] * n
    for i in range(n):
        if tr_sm[i] is not None and tr_sm[i] > 0 and dmp_sm[i] is not None and dmm_sm[i] is not None:
            p = 100.0 * dmp_sm[i] / tr_sm[i]
            m = 100.0 * dmm_sm[i] / tr_sm[i]
            di_plus[i] = p
            di_minus[i] = m
            s = p + m
            dx[i] = 100.0 * abs(p - m) / s if s > 0.0 else 0.0

    adx_val = smoother(dx, length)
    return di_plus, di_minus, dx, adx_val


def calc_ichimoku(bars, tenkan_len=9, kijun_len=26, span_b_len=52, cloud_shift=25):
    n = len(bars)
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]

    def donch_mid(length):
        out = [None] * n
        for i in range(length - 1, n):
            out[i] = 0.5 * (max(H[i - length + 1 : i + 1]) + min(L[i - length + 1 : i + 1]))
        return out

    tenkan = donch_mid(tenkan_len)
    kijun = donch_mid(kijun_len)
    span_b_raw = donch_mid(span_b_len)
    span_a_raw = [
        None if (tenkan[i] is None or kijun[i] is None) else 0.5 * (tenkan[i] + kijun[i])
        for i in range(n)
    ]

    cloud_top = [None] * n
    cloud_bot = [None] * n
    in_cloud = [False] * n
    above_cloud = [False] * n
    below_cloud = [False] * n

    for i in range(cloud_shift, n):
        a = span_a_raw[i - cloud_shift]
        b = span_b_raw[i - cloud_shift]
        if a is not None and b is not None:
            top = max(a, b)
            bot = min(a, b)
            cloud_top[i] = top
            cloud_bot[i] = bot
            in_cloud[i] = bot <= C[i] <= top
            above_cloud[i] = C[i] > top
            below_cloud[i] = C[i] < bot

    return {
        "cloud_top": cloud_top,
        "cloud_bot": cloud_bot,
        "in_cloud": in_cloud,
        "above_cloud": above_cloud,
        "below_cloud": below_cloud,
    }


def is_asia_sgt(ts):
    d = datetime.fromtimestamp(ts, tz=SGT)
    hm = d.hour * 60 + d.minute
    return 8 * 60 <= hm < 14 * 60 + 30


def percentile(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (k - f) * (sorted_vals[c] - sorted_vals[f])


def di_distribution_stats(bars, di_plus, di_minus):
    # Filter to Oct 5 -> latest
    p_vals = sorted(di_plus[i] for i in range(len(bars)) if bars[i][0] >= START_TS and di_plus[i] is not None)
    m_vals = sorted(di_minus[i] for i in range(len(bars)) if bars[i][0] >= START_TS and di_minus[i] is not None)

    def stats(vals):
        n = len(vals)
        return {
            "n": n,
            "mean": round(sum(vals) / n, 2),
            "p10": round(percentile(vals, 10), 2),
            "p25": round(percentile(vals, 25), 2),
            "p50": round(percentile(vals, 50), 2),
            "p75": round(percentile(vals, 75), 2),
            "p90": round(percentile(vals, 90), 2),
            "p95": round(percentile(vals, 95), 2),
            "max": round(vals[-1], 2),
            "pct_above_30_9": round(100.0 * sum(1 for v in vals if v > 30.9) / n, 2),
            "pct_above_39_3": round(100.0 * sum(1 for v in vals if v > 39.3) / n, 2),
            "pct_above_50": round(100.0 * sum(1 for v in vals if v > 50.0) / n, 2),
        }

    return {"diPlus": stats(p_vals), "diMinus": stats(m_vals)}


def simulate_v4(bars, indicators, spec, cfg, asia_only=False):
    """
    Faithful bar-by-bar simulation of ADX & DI Universal [V4 Ichimoku].
    cfg keys:
      ichi_mode: 'ICHI_INSIDE' | 'ICHI_STRICT' | 'ICHI_OFF'
      cooldown: int (default 6)
      pt_mode: 'OFF' | 'ALL4' | 'ALL4_PROFIT_ONLY' | 'OUTER_SYMMETRIC' | 'OUTER_SYMMETRIC_PROFIT_ONLY'
      grey_exit: bool (default True)
      min_adx: float (default 0.0)
      sl_usd: float (default 150.0)
      tsl: None or dict(trigger_usd, dist_usd, step_usd)
    """
    n = len(bars)
    pt_val = spec["PT_VAL"]
    tick = spec["TICK"]
    comm_rt = spec["COMM"] * 2.0

    di_p = indicators["di_plus"]
    di_m = indicators["di_minus"]
    adx = indicators["adx"]
    ichi = indicators["ichi"]
    asia_flags = indicators["asia"]

    ichi_mode = cfg["ichi_mode"]
    cooldown = cfg.get("cooldown", 6)
    pt_mode = cfg.get("pt_mode", "ALL4")
    grey_exit = cfg.get("grey_exit", True)
    min_adx = cfg.get("min_adx", 0.0)
    sl_usd = cfg.get("sl_usd", 150.0)
    tsl_cfg = cfg.get("tsl", None)

    def calc_sl(entry_px, side):
        pts = sl_usd / pt_val
        return round_tick(entry_px - side * pts, tick, "floor" if side == 1 else "ceil")

    # Pine indicator state machine
    active_dir = 0
    last_entry_bar = None

    # Broker position state (1x contract)
    pos = 0
    entry_px = 0.0
    entry_i = -1
    entry_ts = 0
    sl_px = None
    high_water = 0.0
    tsl_moves = 0

    trades = []

    def close_pos(ts, exit_px, reason):
        nonlocal pos, sl_px, high_water, tsl_moves
        gross = (exit_px - entry_px) * pos * pt_val
        net = gross - comm_rt
        trades.append({
            "entry_ts": entry_ts,
            "exit_ts": ts,
            "side": pos,
            "entry": entry_px,
            "exit": exit_px,
            "pnl": net,
            "gross": gross,
            "reason": reason,
            "tsl_moves": tsl_moves,
        })
        pos = 0
        sl_px = None
        high_water = 0.0
        tsl_moves = 0

    def open_pos(i, ts, c, side):
        nonlocal pos, entry_px, entry_i, entry_ts, sl_px, high_water, tsl_moves
        pos = side
        entry_px = c
        entry_i = i
        entry_ts = ts
        sl_px = calc_sl(c, side)
        high_water = c
        tsl_moves = 0

    for i in range(1, n):
        ts, o, h, l, c, _ = bars[i]

        # ------------------------------------------------------------------
        # 1. Conservative intrabar SL / TSL check strictly AFTER entry bar
        # ------------------------------------------------------------------
        closed_intrabar = False
        if pos != 0 and i > entry_i:
            if sl_px is not None:
                sl_hit = (l <= sl_px) if pos == 1 else (h >= sl_px)
                if sl_hit:
                    rsn = "TRAILING_SL" if tsl_moves > 0 else "HARD_SL"
                    close_pos(ts, sl_px, rsn)
                    closed_intrabar = True

            # Update watermark & stepped TSL for NEXT bar (exact repo convention)
            if not closed_intrabar and tsl_cfg is not None:
                if pos == 1:
                    if h > high_water:
                        high_water = h
                else:
                    if l < high_water:
                        high_water = l
                peak_usd = (high_water - entry_px) * pos * pt_val
                if peak_usd >= tsl_cfg["trigger_usd"]:
                    target_locked_usd = peak_usd - tsl_cfg["dist_usd"]
                    raw_sl = entry_px + pos * (target_locked_usd / pt_val)
                    cand_sl = round_tick(raw_sl, tick, "floor" if pos == 1 else "ceil")
                    imp_usd = (cand_sl - sl_px) * pos * pt_val
                    if imp_usd > 0 and (tsl_moves == 0 or imp_usd >= tsl_cfg["step_usd"]):
                        if (pos == 1 and cand_sl < c - tick) or (pos == -1 and cand_sl > c + tick):
                            sl_px = cand_sl
                            tsl_moves += 1

        # ------------------------------------------------------------------
        # 2. Evaluate V4 Ichimoku signals at bar close
        # ------------------------------------------------------------------
        p_now, p_prev = di_p[i], di_p[i - 1]
        m_now, m_prev = di_m[i], di_m[i - 1]
        if p_now is None or p_prev is None or m_now is None or m_prev is None:
            continue

        # Need cloud availability when Ichimoku is enabled
        if ichi_mode != "ICHI_OFF" and ichi["cloud_top"][i] is None:
            continue

        if ichi_mode == "ICHI_OFF":
            cloud_long_ok = True
            cloud_short_ok = True
        elif ichi_mode == "ICHI_INSIDE":
            cloud_long_ok = not ichi["in_cloud"][i]
            cloud_short_ok = not ichi["in_cloud"][i]
        elif ichi_mode == "ICHI_STRICT":
            cloud_long_ok = ichi["above_cloud"][i]
            cloud_short_ok = ichi["below_cloud"][i]
        else:
            raise ValueError(f"Unknown ichi_mode: {ichi_mode}")

        adx_ok = (min_adx <= 0.0) or (adx[i] is not None and adx[i] >= min_adx)
        cd_ok = (last_entry_bar is None) or (cooldown <= 0) or ((i - last_entry_bar) >= cooldown)

        di_cross_up = (p_now > m_now) and (p_prev <= m_prev)
        di_cross_dn = (p_now < m_now) and (p_prev >= m_prev)

        arrow_up_sig = di_cross_up and cloud_long_ok and adx_ok and cd_ok and (active_dir != 1)
        arrow_dn_sig = di_cross_dn and cloud_short_ok and adx_ok and cd_ok and (active_dir != -1)

        grey_exit_long = grey_exit and (active_dir == 1) and di_cross_dn and (not arrow_dn_sig)
        grey_exit_short = grey_exit and (active_dir == -1) and di_cross_up and (not arrow_up_sig)

        # PT signals
        pt_dn_sig = False
        pt_up_sig = False
        if pt_mode in ("ALL4", "ALL4_PROFIT_ONLY"):
            if active_dir == 1:
                for lvl in FIBO_ALL4:
                    if p_now < lvl and p_prev >= lvl:
                        pt_dn_sig = True
                        break
            elif active_dir == -1:
                for lvl in FIBO_ALL4:
                    if p_now > lvl and p_prev <= lvl:
                        pt_up_sig = True
                        break
        elif pt_mode in ("OUTER_SYMMETRIC", "OUTER_SYMMETRIC_PROFIT_ONLY"):
            # Long: diPlus crosses under 61.8% (30.9) or 78.6% (39.3)
            # Short: diMinus crosses under 61.8% (30.9) or 78.6% (39.3)
            if active_dir == 1:
                for lvl in FIBO_OUTER:
                    if p_now < lvl and p_prev >= lvl:
                        pt_dn_sig = True
                        break
            elif active_dir == -1:
                for lvl in FIBO_OUTER:
                    if m_now < lvl and m_prev >= lvl:
                        pt_up_sig = True
                        break

        # Profit-only gating for PT modes
        if pt_mode in ("ALL4_PROFIT_ONLY", "OUTER_SYMMETRIC_PROFIT_ONLY"):
            if pt_dn_sig:
                if pos != 1 or ((c - entry_px) * pt_val - comm_rt) <= 0.0:
                    pt_dn_sig = False
            if pt_up_sig:
                if pos != -1 or ((entry_px - c) * pt_val - comm_rt) <= 0.0:
                    pt_up_sig = False

        # ------------------------------------------------------------------
        # 3. Close-based exits (allowed anytime, even outside Asian hours)
        # ------------------------------------------------------------------
        if pos == 1:
            if arrow_dn_sig:
                close_pos(ts, c, "FLIP")
            elif grey_exit_long:
                close_pos(ts, c, "GREY_EXIT")
            elif pt_dn_sig:
                close_pos(ts, c, "PT")
            elif (not grey_exit) and di_cross_dn:
                close_pos(ts, c, "OPPOSITE_CROSS")
        elif pos == -1:
            if arrow_up_sig:
                close_pos(ts, c, "FLIP")
            elif grey_exit_short:
                close_pos(ts, c, "GREY_EXIT")
            elif pt_up_sig:
                close_pos(ts, c, "PT")
            elif (not grey_exit) and di_cross_up:
                close_pos(ts, c, "OPPOSITE_CROSS")

        # ------------------------------------------------------------------
        # 4. Update Pine indicator state machine (LOCK_LEG resets activeDir=0)
        # ------------------------------------------------------------------
        if arrow_up_sig:
            active_dir = 1
            last_entry_bar = i
        elif arrow_dn_sig:
            active_dir = -1
            last_entry_bar = i
        elif grey_exit_long or grey_exit_short:
            active_dir = 0
        elif pt_dn_sig or pt_up_sig:
            active_dir = 0  # LOCK_LEG

        # ------------------------------------------------------------------
        # 5. Entries at bar close (gated by Asian session if asia_only=True)
        # ------------------------------------------------------------------
        sess_ok = (not asia_only) or asia_flags[i]
        if sess_ok:
            if arrow_up_sig and pos != 1:
                open_pos(i, ts, c, 1)
            elif arrow_dn_sig and pos != -1:
                open_pos(i, ts, c, -1)

    # Filter trades to Oct 5 -> latest (by entry_ts, matching repo convention)
    return [t for t in trades if t["entry_ts"] >= START_TS]


def summarize(trades):
    n = len(trades)
    if n == 0:
        return {
            "n": 0, "wr": 0.0, "net": 0.0, "pf": 0.0, "aw": 0.0, "al": 0.0,
            "mdd": 0.0, "worst_day": 0.0, "worst_day_date": "",
            "months": {"10": 0, "11": 0, "12": 0}, "reasons": {}, "pt_diag": {},
        }

    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    net = sum(pnls)
    gp = sum(wins)
    gl = abs(sum(losses))
    pf = gp / gl if gl > 0 else float("inf")
    aw = gp / len(wins) if wins else 0.0
    al = gl / len(losses) if losses else 0.0

    eq = 0.0
    peak = 0.0
    mdd = 0.0
    for p in pnls:
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd

    months = defaultdict(float)
    days = defaultdict(float)
    reasons = defaultdict(int)
    for t in trades:
        d = datetime.fromtimestamp(t["exit_ts"], tz=SGT)
        months[d.strftime("%m")] += t["pnl"]
        days[d.strftime("%Y-%m-%d")] += t["pnl"]
        reasons[t["reason"]] += 1

    worst_day_date = min(days, key=days.get)
    worst_day = days[worst_day_date]

    pt_trades = [t for t in trades if t["reason"] == "PT"]
    pt_wins = [t for t in pt_trades if t["pnl"] > 0]
    pt_losses = [t for t in pt_trades if t["pnl"] <= 0]
    pt_diag = {
        "pt_total": len(pt_trades),
        "pt_profit_cnt": len(pt_wins),
        "pt_loss_cnt": len(pt_losses),
        "pt_loss_pct": round(100.0 * len(pt_losses) / len(pt_trades), 1) if pt_trades else 0.0,
        "pt_net": round(sum(t["pnl"] for t in pt_trades), 1),
        "pt_avg_win": round(sum(t["pnl"] for t in pt_wins) / len(pt_wins), 1) if pt_wins else 0.0,
        "pt_avg_loss": round(sum(t["pnl"] for t in pt_losses) / len(pt_losses), 1) if pt_losses else 0.0,
    }

    return {
        "n": n,
        "wr": round(100.0 * len(wins) / n, 1),
        "net": round(net, 1),
        "pf": round(pf, 2) if pf != float("inf") else 99.99,
        "aw": round(aw, 1),
        "al": round(al, 1),
        "mdd": round(mdd, 1),
        "worst_day": round(worst_day, 1),
        "worst_day_date": worst_day_date,
        "months": {m: round(months.get(m, 0.0), 1) for m in ("10", "11", "12")},
        "reasons": dict(reasons),
        "pt_diag": pt_diag,
    }


def main():
    datasets = [
        (
            "MGC1!",
            ["reports/mgc1_5m_oct_dec19_2026.json"],
            {"PT_VAL": 10.0, "TICK": 0.1, "COMM": 2.09},
        ),
        (
            "MNQ1!",
            ["reports/bars_mnq_5m_oct_dec26.json", "reports/tv_max_MNQ1_5m.json"],
            {"PT_VAL": 2.0, "TICK": 0.25, "COMM": 1.33},
        ),
    ]

    variants = [
        # (name, smooth_mode, cfg)
        ("V4_Default", "Wilder", dict(ichi_mode="ICHI_INSIDE", cooldown=6, pt_mode="ALL4", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_StrictCloud", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="ALL4", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_NoCloud", "Wilder", dict(ichi_mode="ICHI_OFF", cooldown=6, pt_mode="ALL4", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_NoPT_HoldFlip", "Wilder", dict(ichi_mode="ICHI_INSIDE", cooldown=6, pt_mode="OFF", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_Strict_NoPT", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OFF", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_Strict_NoPT_ADX20", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OFF", grey_exit=True, min_adx=20.0, sl_usd=150.0)),
        ("V4_Strict_TSL", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OFF", grey_exit=True, min_adx=0.0, sl_usd=150.0, tsl=dict(trigger_usd=125.0, dist_usd=50.0, step_usd=25.0))),
        ("V4_PT_ProfitOnly", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="ALL4_PROFIT_ONLY", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_PT_OuterFibs", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OUTER_SYMMETRIC", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_PT_OuterFibs_Prof", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OUTER_SYMMETRIC_PROFIT_ONLY", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_CD0", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=0, pt_mode="OFF", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_CD12", "Wilder", dict(ichi_mode="ICHI_STRICT", cooldown=12, pt_mode="OFF", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_SMA_Default", "SMA", dict(ichi_mode="ICHI_INSIDE", cooldown=6, pt_mode="ALL4", grey_exit=True, min_adx=0.0, sl_usd=150.0)),
        ("V4_SMA_Strict_ADX20", "SMA", dict(ichi_mode="ICHI_STRICT", cooldown=6, pt_mode="OFF", grey_exit=True, min_adx=20.0, sl_usd=150.0)),
    ]

    out = {"datasets": {}, "di_distributions": {}, "results": {}}

    for sym, files, spec in datasets:
        bars = load_bars(files)
        fmt = lambda t: datetime.fromtimestamp(t, tz=SGT).strftime("%Y-%m-%d %H:%M")
        out["datasets"][sym] = {
            "bars": len(bars),
            "first_sgt": fmt(bars[0][0]),
            "last_sgt": fmt(bars[-1][0]),
            "spec": spec,
        }
        print(f"\n=========================================================================================================")
        print(f" {sym} 5m | {len(bars)} bars | {fmt(bars[0][0])} -> {fmt(bars[-1][0])} SGT | 1x, $150 Hard SL, RT comm ${spec['COMM']*2:.2f}")
        print(f"=========================================================================================================")

        ichi = calc_ichimoku(bars, 9, 26, 52, 25)
        asia_flags = [is_asia_sgt(b[0]) for b in bars]

        ind_cache = {}
        for sm in ("Wilder", "SMA"):
            di_p, di_m, dx, adx = calc_adx_di(bars, 14, sm)
            ind_cache[sm] = {
                "di_plus": di_p,
                "di_minus": di_m,
                "dx": dx,
                "adx": adx,
                "ichi": ichi,
                "asia": asia_flags,
            }

        dist = di_distribution_stats(bars, ind_cache["Wilder"]["di_plus"], ind_cache["Wilder"]["di_minus"])
        out["di_distributions"][sym] = dist
        print(f"\n[DI Distribution (Wilder 14, Oct 5 -> latest)]")
        for k in ("diPlus", "diMinus"):
            s = dist[k]
            print(f"  {k:<7}: mean={s['mean']:5.2f} | p10={s['p10']:5.2f} p25={s['p25']:5.2f} p50={s['p50']:5.2f} p75={s['p75']:5.2f} p90={s['p90']:5.2f} p95={s['p95']:5.2f} max={s['max']:5.2f} | >30.9: {s['pct_above_30_9']:4.1f}% | >39.3: {s['pct_above_39_3']:4.1f}% | >50: {s['pct_above_50']:4.1f}%")

        out["results"][sym] = {}
        for sess_name, asia_only in (("Asian_0800_1430_SGT", True), ("All_Hours_24h", False)):
            out["results"][sym][sess_name] = {}
            print(f"\n--- {sym} | {sess_name} ---")
            print(f"{'Variant':<22} {'N':>4} {'WR%':>5} {'Net$':>8} {'PF':>5} {'AvgW':>6} {'AvgL':>6} {'MDD$':>7} {'WrstDay':>8} | {'Oct':>7} {'Nov':>7} {'Dec':>7} | Exits")
            for vname, sm, cfg in variants:
                trades = simulate_v4(bars, ind_cache[sm], spec, cfg, asia_only=asia_only)
                st = summarize(trades)
                out["results"][sym][sess_name][vname] = st
                m = st["months"]
                rsn_str = " ".join(f"{k}:{v}" for k, v in sorted(st["reasons"].items()))
                print(
                    f"{vname:<22} {st['n']:>4} {st['wr']:>5.1f} {st['net']:>8.1f} {st['pf']:>5.2f} "
                    f"{st['aw']:>6.1f} {st['al']:>6.1f} {st['mdd']:>7.1f} {st['worst_day']:>8.1f} | "
                    f"{m['10']:>7.0f} {m['11']:>7.0f} {m['12']:>7.0f} | {rsn_str}"
                )
            ptd = out["results"][sym][sess_name]["V4_Default"]["pt_diag"]
            print(
                f"  -> V4_Default PT Diagnostic: total={ptd['pt_total']} | "
                f"Profit={ptd['pt_profit_cnt']} (avg +${ptd['pt_avg_win']:.1f}) | "
                f"Loss={ptd['pt_loss_cnt']} ({ptd['pt_loss_pct']:.1f}%, avg ${ptd['pt_avg_loss']:.1f}) | "
                f"PT Net=${ptd['pt_net']:.1f}"
            )

    with open("reports/adx_di_v4_ichimoku_results.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/adx_di_v4_ichimoku_results.json")


if __name__ == "__main__":
    main()
