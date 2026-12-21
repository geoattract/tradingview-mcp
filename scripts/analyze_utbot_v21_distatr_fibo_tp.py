#!/usr/bin/env python3
"""
Feasibility backtest: Adding Fibo lines & hollow take-profit arrows on
UT Bot [V2.1 IchiTK] subpane (distAtr = (close - entryStop) / ATR(10)).

Tests MGC1! 5m (24h & Asian 08:00-14:30 SGT) and MNQ1! 5m (Asian & 24h),
Oct 5 -> Dec 16/19 2026, 1x contract, $150 Hard SL, IBKR fees.
"""
import json
import math
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))


def load_bars_mgc():
    d = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))
    return [(b[0], b[1], b[2], b[3], b[4]) for b in d["bars"]]


def load_bars_mnq():
    b1 = json.load(open("reports/bars_mnq_5m_oct_dec26.json"))
    b2 = json.load(open("reports/tv_max_MNQ1_5m.json"))["bars"]
    merged = {}
    for b in b1:
        merged[b[0]] = (b[0], b[1], b[2], b[3], b[4])
    for b in b2:
        merged[b["time"]] = (b["time"], b["open"], b["high"], b["low"], b["close"])
    return [merged[k] for k in sorted(merged.keys())]


def is_asian_sgt(ts):
    dt = datetime.fromtimestamp(ts, tz=SGT)
    hm = dt.hour * 60 + dt.minute
    return 8 * 60 <= hm < 14 * 60 + 30


def compute_indicators(bars, a_entry=2.5, a_exit=3.0, atr_len=10, tk_len=9, kj_len=26):
    n = len(bars)
    ts = [b[0] for b in bars]
    op = [b[1] for b in bars]
    hi = [b[2] for b in bars]
    lo = [b[3] for b in bars]
    cl = [b[4] for b in bars]

    # True Range & Wilder RMA ATR
    tr = [0.0] * n
    for i in range(n):
        if i == 0:
            tr[i] = hi[i] - lo[i]
        else:
            tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))

    atr = [None] * n
    if n >= atr_len:
        atr[atr_len - 1] = sum(tr[:atr_len]) / atr_len
        for i in range(atr_len, n):
            atr[i] = (atr[i - 1] * (atr_len - 1) + tr[i]) / atr_len

    # Entry and Exit trailing stops (exact Pine V2.1 logic)
    entry_stop = [None] * n
    exit_stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        nl_e = a_entry * atr[i]
        nl_x = a_exit * atr[i]
        if i == 0 or entry_stop[i - 1] is None:
            entry_stop[i] = cl[i] - nl_e
            exit_stop[i] = cl[i] - nl_x
        else:
            ps = entry_stop[i - 1]
            if cl[i] > ps and cl[i - 1] > ps:
                entry_stop[i] = max(ps, cl[i] - nl_e)
            elif cl[i] < ps and cl[i - 1] < ps:
                entry_stop[i] = min(ps, cl[i] + nl_e)
            elif cl[i] > ps:
                entry_stop[i] = cl[i] - nl_e
            else:
                entry_stop[i] = cl[i] + nl_e

            pe = exit_stop[i - 1]
            if cl[i] > pe and cl[i - 1] > pe:
                exit_stop[i] = max(pe, cl[i] - nl_x)
            elif cl[i] < pe and cl[i - 1] < pe:
                exit_stop[i] = min(pe, cl[i] + nl_x)
            elif cl[i] > pe:
                exit_stop[i] = cl[i] - nl_x
            else:
                exit_stop[i] = cl[i] + nl_x

    # Ichimoku Tenkan / Kijun
    tenkan = [None] * n
    kijun = [None] * n
    for i in range(n):
        if i >= tk_len - 1:
            tenkan[i] = 0.5 * (max(hi[i - tk_len + 1 : i + 1]) + min(lo[i - tk_len + 1 : i + 1]))
        if i >= kj_len - 1:
            kijun[i] = 0.5 * (max(hi[i - kj_len + 1 : i + 1]) + min(lo[i - kj_len + 1 : i + 1]))

    # distAtr
    dist_atr = [None] * n
    for i in range(n):
        if atr[i] is not None and atr[i] > 0 and entry_stop[i] is not None:
            dist_atr[i] = (cl[i] - entry_stop[i]) / atr[i]

    # Signals
    raw_buy = [False] * n
    raw_sell = [False] * n
    exit_long = [False] * n
    exit_short = [False] * n
    buy_sig = [False] * n
    sell_sig = [False] * n

    for i in range(1, n):
        if entry_stop[i] is not None and entry_stop[i - 1] is not None:
            if cl[i] > entry_stop[i] and cl[i - 1] <= entry_stop[i - 1]:
                raw_buy[i] = True
            if cl[i] < entry_stop[i] and cl[i - 1] >= entry_stop[i - 1]:
                raw_sell[i] = True
        if exit_stop[i] is not None and exit_stop[i - 1] is not None:
            if cl[i] < exit_stop[i] and cl[i - 1] >= exit_stop[i - 1]:
                exit_long[i] = True
            if cl[i] > exit_stop[i] and cl[i - 1] <= exit_stop[i - 1]:
                exit_short[i] = True

        tk_bull = tenkan[i] is not None and kijun[i] is not None and tenkan[i] > kijun[i]
        tk_bear = tenkan[i] is not None and kijun[i] is not None and tenkan[i] < kijun[i]
        if raw_buy[i] and tk_bull:
            buy_sig[i] = True
        elif raw_sell[i] and tk_bear:
            sell_sig[i] = True

    return {
        "n": n, "ts": ts, "op": op, "hi": hi, "lo": lo, "cl": cl,
        "atr": atr, "entry_stop": entry_stop, "exit_stop": exit_stop,
        "dist_atr": dist_atr, "raw_buy": raw_buy, "raw_sell": raw_sell,
        "exit_long": exit_long, "exit_short": exit_short,
        "buy_sig": buy_sig, "sell_sig": sell_sig,
    }


def run_backtest(ind, point_val, fee_rt, sl_usd=150.0, asian_only=False, tp_rule=None):
    """
    tp_rule: None (baseline) or dict:
      - mode:
          'turn_from_peak': arm when dist_atr >= arm_lvl (long) / <= -arm_lvl (short),
                            fire when dist_atr < prev - drop_delta (or dist_atr < cross_lvl)
          'cross_back':     arm when dist_atr >= arm_lvl (long) / <= -arm_lvl (short),
                            fire when dist_atr crosses under cross_lvl (long) / over -cross_lvl (short)
          'peak_pullback':  track max dist_atr during leg; once max >= arm_lvl,
                            fire if dist_atr <= max_dist - drop_delta
      - arm_lvl: float (e.g. 2.45, 2.50, 2.00, 1.43)
      - cross_lvl: float (for cross_back)
      - drop_delta: float (for turn_from_peak / peak_pullback)
      - min_pnl_usd: float or None (optional profit gate)
      - min_bars: int (minimum bars held before PT can fire)
    """
    n = ind["n"]
    ts, hi, lo, cl = ind["ts"], ind["hi"], ind["lo"], ind["cl"]
    dist = ind["dist_atr"]
    buy_sig, sell_sig = ind["buy_sig"], ind["sell_sig"]
    raw_buy, raw_sell = ind["raw_buy"], ind["raw_sell"]
    exit_long, exit_short = ind["exit_long"], ind["exit_short"]

    sl_pts = sl_usd / point_val if sl_usd > 0 else None

    pos = 0
    entry_px = 0.0
    entry_bar = -1
    armed = False
    peak_dist = 0.0
    trades = []

    for i in range(1, n):
        # 1) Manage open position
        if pos != 0:
            exited = False
            ex_px = cl[i]
            ex_reason = ""

            # Check Hard SL intrabar first
            if sl_pts is not None:
                if pos == 1 and lo[i] <= entry_px - sl_pts:
                    exited = True
                    ex_px = entry_px - sl_pts
                    ex_reason = "SL"
                elif pos == -1 and hi[i] >= entry_px + sl_pts:
                    exited = True
                    ex_px = entry_px + sl_pts
                    ex_reason = "SL"

            # Check normal flip / exit trail
            if not exited:
                if pos == 1 and (raw_sell[i] or exit_long[i]):
                    exited = True
                    ex_px = cl[i]
                    ex_reason = "FLIP"
                elif pos == -1 and (raw_buy[i] or exit_short[i]):
                    exited = True
                    ex_px = cl[i]
                    ex_reason = "FLIP"

            # Check Fibo distAtr Take Profit on bar close
            if not exited and tp_rule is not None and dist[i] is not None and dist[i - 1] is not None:
                d_cur = dist[i]
                d_prev = dist[i - 1]
                signed_cur = d_cur if pos == 1 else -d_cur
                signed_prev = d_prev if pos == 1 else -d_prev
                if signed_cur > peak_dist:
                    peak_dist = signed_cur
                if signed_cur >= tp_rule["arm_lvl"]:
                    armed = True

                bars_held = i - entry_bar
                cur_pnl = ((cl[i] - entry_px) * pos) * point_val - fee_rt
                min_pnl = tp_rule.get("min_pnl_usd")
                pnl_ok = (min_pnl is None) or (cur_pnl >= min_pnl)
                bars_ok = bars_held >= tp_rule.get("min_bars", 1)

                fire_pt = False
                if armed and pnl_ok and bars_ok:
                    mode = tp_rule["mode"]
                    if mode == "turn_from_peak":
                        delta = tp_rule.get("drop_delta", 0.0)
                        if signed_cur < signed_prev - delta:
                            fire_pt = True
                    elif mode == "cross_back":
                        lvl = tp_rule["cross_lvl"]
                        if signed_prev >= lvl and signed_cur < lvl:
                            fire_pt = True
                    elif mode == "peak_pullback":
                        delta = tp_rule["drop_delta"]
                        if signed_cur <= peak_dist - delta:
                            fire_pt = True

                if fire_pt:
                    exited = True
                    ex_px = cl[i]
                    ex_reason = "FIBO_PT"

            if exited:
                pnl = (ex_px - entry_px) * pos * point_val - fee_rt
                dt_exit = datetime.fromtimestamp(ts[i], tz=SGT).strftime("%Y-%m-%d")
                trades.append({
                    "dir": pos,
                    "entry_ts": ts[entry_bar],
                    "exit_ts": ts[i],
                    "day": dt_exit,
                    "bars": i - entry_bar,
                    "pnl": pnl,
                    "reason": ex_reason,
                    "peak_dist": peak_dist,
                })
                pos = 0
                armed = False
                peak_dist = 0.0

        # 2) Check new entry (only when flat, and matching session)
        if pos == 0:
            if asian_only and not is_asian_sgt(ts[i]):
                continue
            if buy_sig[i]:
                pos = 1
                entry_px = cl[i]
                entry_bar = i
                d0 = dist[i] if dist[i] is not None else 0.0
                peak_dist = d0
                armed = (tp_rule is not None and d0 >= tp_rule["arm_lvl"])
            elif sell_sig[i]:
                pos = -1
                entry_px = cl[i]
                entry_bar = i
                d0 = -dist[i] if dist[i] is not None else 0.0
                peak_dist = d0
                armed = (tp_rule is not None and d0 >= tp_rule["arm_lvl"])

    return summarize(trades)


def summarize(trades):
    if not trades:
        return {"n": 0, "net": 0.0}
    net = sum(t["pnl"] for t in trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.0
    wr = len(wins) / len(trades) * 100.0

    # Max DD & Worst Day
    eq = 0.0
    peak = 0.0
    mdd = 0.0
    daily = {}
    for t in trades:
        eq += t["pnl"]
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
        daily[t["day"]] = daily.get(t["day"], 0.0) + t["pnl"]
    worst_day = min(daily.values()) if daily else 0.0

    pt_trades = [t for t in trades if t["reason"] == "FIBO_PT"]
    pt_wins = sum(1 for t in pt_trades if t["pnl"] > 0)
    pt_losses = sum(1 for t in pt_trades if t["pnl"] <= 0)
    pt_avg = sum(t["pnl"] for t in pt_trades) / len(pt_trades) if pt_trades else 0.0
    avg_win = gw / len(wins) if wins else 0.0
    avg_loss = gl / len(losses) if losses else 0.0

    return {
        "n": len(trades),
        "net": round(net, 2),
        "pf": round(pf, 2),
        "wr": round(wr, 1),
        "mdd": round(mdd, 2),
        "worst_day": round(worst_day, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "pt_count": len(pt_trades),
        "pt_win_pct": round(pt_wins / len(pt_trades) * 100.0, 1) if pt_trades else 0.0,
        "pt_loss_count": pt_losses,
        "pt_avg_pnl": round(pt_avg, 2),
    }


def dist_stats(ind):
    vals = [v for v in ind["dist_atr"] if v is not None]
    vals_s = sorted(vals)
    n = len(vals_s)
    pct = lambda p: round(vals_s[min(n - 1, int(n * p))], 3)
    at_cap_pos = sum(1 for v in vals if v >= 2.45) / n * 100.0
    at_cap_neg = sum(1 for v in vals if v <= -2.45) / n * 100.0
    above_255 = sum(1 for v in vals if abs(v) > 2.55) / n * 100.0
    return {
        "count": n,
        "min": round(vals_s[0], 3),
        "p05": pct(0.05),
        "p10": pct(0.10),
        "p25": pct(0.25),
        "p50": pct(0.50),
        "p75": pct(0.75),
        "p90": pct(0.90),
        "p95": pct(0.95),
        "max": round(vals_s[-1], 3),
        "pct_ge_pos245": round(at_cap_pos, 1),
        "pct_le_neg245": round(at_cap_neg, 1),
        "pct_abs_gt_255": round(above_255, 1),
    }


def main():
    mgc_bars = load_bars_mgc()
    mnq_bars = load_bars_mnq()
    mgc_ind = compute_indicators(mgc_bars)
    mnq_ind = compute_indicators(mnq_bars)

    print("=== distAtr DISTRIBUTION (Preset 4: a_entry=2.5, c=10) ===")
    print("MGC1! 5m:", dist_stats(mgc_ind))
    print("MNQ1! 5m:", dist_stats(mnq_ind))

    # Note: On -2.50 to +2.50 range (span = 5.0):
    #   100.0% = +2.50 | 78.6% = +1.43 | 61.8% = +0.59 | 50.0% = 0.00
    #   38.2%  = -0.59 | 23.6% = -1.43 |  0.0% = -2.50
    rules = [
        ("0. Baseline (No Fibo PT — V2.1 Preset 4)", None),
        ("1. Turn immediately from 100% (>=2.45, drops any)", {"mode": "turn_from_peak", "arm_lvl": 2.45, "drop_delta": 0.0}),
        ("2. Turn from 100% (>=2.45, drops >=0.25 ATR)", {"mode": "turn_from_peak", "arm_lvl": 2.45, "drop_delta": 0.25}),
        ("3. Turn from 100% (>=2.45, drops >=0.50 ATR)", {"mode": "turn_from_peak", "arm_lvl": 2.45, "drop_delta": 0.50}),
        ("4. Cross back 78.6% (+1.43) after hitting 100% (>=2.45)", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 1.43}),
        ("5. Cross back 61.8% (+0.59) after hitting 100% (>=2.45)", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 0.59}),
        ("6. Cross back 61.8% (+0.59) after hitting 78.6% (>=1.43)", {"mode": "cross_back", "arm_lvl": 1.43, "cross_lvl": 0.59}),
        ("7. Peak pullback -1.00 ATR after hitting >=2.45", {"mode": "peak_pullback", "arm_lvl": 2.45, "drop_delta": 1.00}),
        ("8. Peak pullback -1.50 ATR after hitting >=2.45", {"mode": "peak_pullback", "arm_lvl": 2.45, "drop_delta": 1.50}),
        ("9. Turn from 100% (>=2.45) + Profit > $0 gate", {"mode": "turn_from_peak", "arm_lvl": 2.45, "drop_delta": 0.0, "min_pnl_usd": 0.0}),
        ("10. Cross back 78.6% (+1.43) + Profit > $0 gate", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 1.43, "min_pnl_usd": 0.0}),
        ("11. Cross back 78.6% (+1.43) + Profit >= $100 gate", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 1.43, "min_pnl_usd": 100.0}),
        ("12. Cross back 61.8% (+0.59) + Profit >= $100 gate", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 0.59, "min_pnl_usd": 100.0}),
        ("13. Cross back 61.8% (+0.59) + Profit >= $150 gate", {"mode": "cross_back", "arm_lvl": 2.45, "cross_lvl": 0.59, "min_pnl_usd": 150.0}),
    ]

    scenarios = [
        ("MGC1! 5m 24h (1x, $150 SL)", mgc_ind, 10.0, 4.18, False),
        ("MGC1! 5m Asian (1x, $150 SL)", mgc_ind, 10.0, 4.18, True),
        ("MNQ1! 5m Asian (1x, $150 SL)", mnq_ind, 2.0, 2.66, True),
    ]

    out = {"dist_stats": {"MGC1": dist_stats(mgc_ind), "MNQ1": dist_stats(mnq_ind)}, "results": {}}
    for s_name, ind, pv, fee, asian in scenarios:
        print(f"\n=== {s_name} ===")
        print(f"{'Rule':<56} | {'N':>3} | {'Net $':>8} | {'PF':>4} | {'WR%':>5} | {'MDD $':>7} | {'WDay':>6} | {'PT#':>3} | {'PT Win%':>7}")
        print("-" * 118)
        out["results"][s_name] = []
        for r_name, r_cfg in rules:
            res = run_backtest(ind, pv, fee, sl_usd=150.0, asian_only=asian, tp_rule=r_cfg)
            out["results"][s_name].append({"rule": r_name, **res})
            print(f"{r_name:<56} | {res['n']:>3} | {res['net']:>8.1f} | {res['pf']:>4.2f} | {res['wr']:>5.1f} | {res['mdd']:>7.1f} | {res['worst_day']:>6.0f} | {res['pt_count']:>3} | {res['pt_win_pct']:>6.1f}%")

    with open("reports/utbot_v21_distatr_fibo_tp_feasibility.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/utbot_v21_distatr_fibo_tp_feasibility.json")


if __name__ == "__main__":
    main()
