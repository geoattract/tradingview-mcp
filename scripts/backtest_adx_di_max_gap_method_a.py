#!/usr/bin/env python3
"""
Backtest: ADX & DI Max-Gap Exhaustion (Method A — Running Leg Max |DI+ - DI-| + % Contraction)
Zero-repaint bar-close simulation across MGC1! (5m) and MNQ1! (5m), Asian (08:00-14:30 SGT) and 24h.

Evaluates:
  Role 1: Standalone counter-trend reversal entries (Short on bullish gap peak contraction,
          Long on bearish gap peak contraction), with Hard SL + optional Fixed TP / Stepped TSL.
  Role 2: Early Take-Profit exit layered onto UT Bot V2.1 Preset 4 (Asia Core + Tenkan/Kijun 9/26).
"""

import json
import math
import datetime
from pathlib import Path

SGT = datetime.timezone(datetime.timedelta(hours=8))


def load_bars(path):
    raw = json.load(open(path, "r", encoding="utf-8"))
    arr = raw if isinstance(raw, list) else (raw.get("bars") or raw.get("data") or [])
    bars = []
    for row in arr:
        if isinstance(row, dict):
            t = int(row["time"])
            if t > 1e12:
                t //= 1000
            bars.append({
                "time": t,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
            })
        else:
            t = int(row[0])
            if t > 1e12:
                t //= 1000
            bars.append({
                "time": t,
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
            })
    return bars


def is_asian_sgt(ts):
    dt = datetime.datetime.fromtimestamp(ts, tz=SGT)
    mins = dt.hour * 60 + dt.minute
    return (8 * 60) <= mins < (14 * 60 + 30)


def date_sgt(ts):
    return datetime.datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d")


def compute_adx_di(bars, length=14):
    n = len(bars)
    tr = [0.0] * n
    dmp = [0.0] * n
    dmm = [0.0] * n
    for i in range(n):
        h, l, c = bars[i]["high"], bars[i]["low"], bars[i]["close"]
        pc = bars[i - 1]["close"] if i > 0 else c
        ph = bars[i - 1]["high"] if i > 0 else h
        pl = bars[i - 1]["low"] if i > 0 else l
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up = h - ph
        dn = pl - l
        dmp[i] = max(up, 0.0) if up > dn else 0.0
        dmm[i] = max(dn, 0.0) if dn > up else 0.0

    def rma(arr, p):
        out = [0.0] * len(arr)
        s = 0.0
        for i, v in enumerate(arr):
            if i < p:
                s += v
                out[i] = s / (i + 1)
            else:
                out[i] = (out[i - 1] * (p - 1) + v) / p
        return out

    sm_tr = rma(tr, length)
    sm_p = rma(dmp, length)
    sm_m = rma(dmm, length)
    di_p = [(sm_p[i] / sm_tr[i] * 100.0 if sm_tr[i] > 0 else 0.0) for i in range(n)]
    di_m = [(sm_m[i] / sm_tr[i] * 100.0 if sm_tr[i] > 0 else 0.0) for i in range(n)]
    dx = [(abs(di_p[i] - di_m[i]) / (di_p[i] + di_m[i]) * 100.0 if (di_p[i] + di_m[i]) > 0 else 0.0) for i in range(n)]
    adx = rma(dx, length)
    return di_p, di_m, adx


def generate_method_a_signals(di_p, di_m, min_gap=12.0, pullback_pct=0.20, one_shot=True):
    """
    Zero-repaint Method A signals on bar close:
      +1 = Bearish max-gap exhaustion (DI- > DI+ climax contracted by pullback_pct -> LONG entry / Short TP)
      -1 = Bullish max-gap exhaustion (DI+ > DI- climax contracted by pullback_pct -> SHORT entry / Long TP)
       0 = None
    """
    n = len(di_p)
    sigs = [0] * n
    leg_dir = 0      # +1 when DI+ >= DI-, -1 when DI- > DI+
    leg_max = 0.0
    fired = False

    for i in range(28, n):
        gap = di_p[i] - di_m[i]
        cur_dir = 1 if gap >= 0 else -1
        abs_gap = abs(gap)

        if cur_dir != leg_dir:
            leg_dir = cur_dir
            leg_max = abs_gap
            fired = False
            continue

        if abs_gap > leg_max:
            leg_max = abs_gap
            if not one_shot:
                fired = False

        if not fired and leg_max >= min_gap:
            if abs_gap <= leg_max * (1.0 - pullback_pct):
                # Contraction confirmed on bar close!
                sigs[i] = -leg_dir  # Bull leg climax -> -1 (SHORT / Long TP); Bear leg climax -> +1 (LONG / Short TP)
                fired = True

    return sigs


def compute_utbot_p4(bars):
    """
    UT Bot V2.1 Preset 4: Entry a=2.5, Exit a=3.0, ATR c=10 + Ichimoku Tenkan(9)/Kijun(26) anchor.
    Returns arrays: color_sig (+1 buy, -1 sell, 0 none), any_sig (+1/-1/0).
    """
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        h, l, c = bars[i]["high"], bars[i]["low"], bars[i]["close"]
        pc = bars[i - 1]["close"] if i > 0 else c
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    atr = [0.0] * n
    c_len = 10
    s = 0.0
    for i in range(n):
        if i < c_len:
            s += tr[i]
            atr[i] = s / (i + 1)
        else:
            atr[i] = (atr[i - 1] * (c_len - 1) + tr[i]) / c_len

    # Tenkan(9) / Kijun(26)
    tenkan = [0.0] * n
    kijun = [0.0] * n
    for i in range(n):
        lo9 = min(bars[j]["low"] for j in range(max(0, i - 8), i + 1))
        hi9 = max(bars[j]["high"] for j in range(max(0, i - 8), i + 1))
        tenkan[i] = 0.5 * (lo9 + hi9)
        lo26 = min(bars[j]["low"] for j in range(max(0, i - 25), i + 1))
        hi26 = max(bars[j]["high"] for j in range(max(0, i - 25), i + 1))
        kijun[i] = 0.5 * (lo26 + hi26)

    # Decoupled UT Bot trail: Entry a=2.5, Exit a=3.0
    trail = [0.0] * n
    pos_dir = [0] * n
    color_sig = [0] * n
    any_sig = [0] * n

    for i in range(1, n):
        src = bars[i]["close"]
        psrc = bars[i - 1]["close"]
        prev_t = trail[i - 1]
        in_long = psrc > prev_t
        in_short = psrc < prev_t
        nloss_e = 2.5 * atr[i]
        nloss_x = 3.0 * atr[i]

        if src > prev_t and psrc > prev_t:
            trail[i] = max(prev_t, src - nloss_x)
        elif src < prev_t and psrc < prev_t:
            trail[i] = min(prev_t, src + nloss_x)
        elif src > prev_t:
            trail[i] = src - nloss_e
        else:
            trail[i] = src + nloss_e

        buy_flip = psrc <= prev_t and src > trail[i]
        sell_flip = psrc >= prev_t and src < trail[i]
        if i >= 30:
            if buy_flip:
                any_sig[i] = 1
                if tenkan[i] >= kijun[i]:
                    color_sig[i] = 1
            elif sell_flip:
                any_sig[i] = -1
                if tenkan[i] <= kijun[i]:
                    color_sig[i] = -1

    return color_sig, any_sig


def eval_trades(trades):
    if not trades:
        return {"trades": 0, "net": 0.0, "wr": 0.0, "pf": 0.0, "mdd": 0.0, "wday": 0.0}
    net = sum(t["pnl"] for t in trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    wr = len(wins) / len(trades) * 100.0
    gp = sum(wins)
    gl = abs(sum(losses))
    pf = gp / gl if gl > 0 else (99.0 if gp > 0 else 0.0)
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
        d = t["date"]
        daily[d] = daily.get(d, 0.0) + t["pnl"]
    wday = min(daily.values()) if daily else 0.0
    return {
        "trades": len(trades),
        "net": round(net, 2),
        "wr": round(wr, 1),
        "pf": round(pf, 2),
        "mdd": round(mdd, 2),
        "wday": round(wday, 2),
    }


def run_standalone_method_a(bars, sigs, pv, sl_usd=150.0, tp_usd=0.0, tsl=None, asian_only=True):
    """
    Enter on bar close when sigs[i] != 0 (filtered by session if asian_only).
    Manage intrabar SL, TP, or stepped TSL (trigger, trail, step), plus opposite signal reversal.
    1x contract, gross USD P&L.
    """
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_price = 0.0
    tp_price = 0.0
    peak_pnl = 0.0
    trades = []

    for i in range(30, n):
        b = bars[i]
        in_sess = (not asian_only) or is_asian_sgt(b["time"])

        # 1. Manage open position intrabar
        if pos != 0:
            # Check SL first (conservative)
            hit_sl = (pos == 1 and b["low"] <= sl_price) or (pos == -1 and b["high"] >= sl_price)
            hit_tp = tp_usd > 0 and ((pos == 1 and b["high"] >= tp_price) or (pos == -1 and b["low"] <= tp_price))

            if hit_sl:
                pnl = (sl_price - entry) * pos * pv
                trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "SL"})
                pos = 0
            elif hit_tp:
                pnl = (tp_price - entry) * pos * pv
                trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "TP"})
                pos = 0
            else:
                # Update stepped TSL on bar close
                if tsl is not None:
                    trig, trail, step = tsl
                    fav_pnl = ((b["high"] - entry) if pos == 1 else (entry - b["low"])) * pv
                    if fav_pnl > peak_pnl:
                        peak_pnl = fav_pnl
                    if peak_pnl >= trig:
                        extra = math.floor((peak_pnl - trig) / step) * step if step > 0 else (peak_pnl - trig)
                        lock_usd = (trig - trail) + extra
                        new_sl = entry + (lock_usd / pv) * pos
                        if pos == 1 and new_sl > sl_price:
                            sl_price = new_sl
                        elif pos == -1 and new_sl < sl_price:
                            sl_price = new_sl

                # Session-end flatten for Asian-only
                if asian_only and not in_sess:
                    pnl = (b["close"] - entry) * pos * pv
                    trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "EOD"})
                    pos = 0

        # 2. Check bar-close Method A signal
        sig = sigs[i]
        if sig != 0:
            if pos != 0 and sig == -pos:
                pnl = (b["close"] - entry) * pos * pv
                trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "REV"})
                pos = 0
            if pos == 0 and in_sess:
                pos = sig
                entry = b["close"]
                sl_price = entry - (sl_usd / pv) * pos
                tp_price = entry + (tp_usd / pv) * pos if tp_usd > 0 else 0.0
                peak_pnl = 0.0

    return eval_trades(trades)


def run_utbot_with_method_a_tp(bars, color_sig, any_sig, ma_sigs, pv, sl_usd=150.0, use_ma_tp=False, in_profit_only=True, asian_only=True):
    """
    UT Bot V2.1 Preset 4 (Color Buy/Sell entries, opposite Any flip exits, $150 SL)
    optionally adding Method A max-gap contraction as early Take-Profit exit.
    """
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_price = 0.0
    trades = []

    for i in range(30, n):
        b = bars[i]
        in_sess = (not asian_only) or is_asian_sgt(b["time"])

        if pos != 0:
            hit_sl = (pos == 1 and b["low"] <= sl_price) or (pos == -1 and b["high"] >= sl_price)
            if hit_sl:
                pnl = (sl_price - entry) * pos * pv
                trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "SL"})
                pos = 0
            elif asian_only and not in_sess:
                pnl = (b["close"] - entry) * pos * pv
                trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "EOD"})
                pos = 0

        # Check Method A early TP exit on bar close
        if pos != 0 and use_ma_tp and ma_sigs[i] == -pos:
            cur_pnl = (b["close"] - entry) * pos * pv
            if (not in_profit_only) or cur_pnl > 0:
                trades.append({"pnl": cur_pnl, "date": date_sgt(b["time"]), "reason": "MA_TP"})
                pos = 0

        # Check UT Bot opposite exit / entry
        if pos != 0 and any_sig[i] == -pos:
            pnl = (b["close"] - entry) * pos * pv
            trades.append({"pnl": pnl, "date": date_sgt(b["time"]), "reason": "FLIP"})
            pos = 0

        if pos == 0 and color_sig[i] != 0 and in_sess:
            pos = color_sig[i]
            entry = b["close"]
            sl_price = entry - (sl_usd / pv) * pos

    return eval_trades(trades)


def main():
    datasets = [
        ("MGC1!", "reports/mgc1_5m_oct_dec19_2026.json", 10.0),
        ("MNQ1!", "reports/tv_full_MNQ1_5m.json", 2.0),
    ]

    results = {}
    for sym, path, pv in datasets:
        bars = load_bars(path)
        di_p, di_m, _ = compute_adx_di(bars, 14)
        color_sig, any_sig = compute_utbot_p4(bars)

        results[sym] = {}
        for sess_name, asian_only in [("Asian (08:00-14:30 SGT)", True), ("24h", False)]:
            # Role 1: Standalone Method A Reversal Entry
            role1_rows = []
            for min_gap in [10, 12, 15, 20, 25]:
                for pb in [0.15, 0.20, 0.25, 0.30]:
                    sigs = generate_method_a_signals(di_p, di_m, min_gap=min_gap, pullback_pct=pb, one_shot=True)
                    r_rev = run_standalone_method_a(bars, sigs, pv, sl_usd=150.0, tp_usd=0.0, tsl=None, asian_only=asian_only)
                    r_tp100 = run_standalone_method_a(bars, sigs, pv, sl_usd=150.0, tp_usd=100.0, tsl=None, asian_only=asian_only)
                    r_tsl = run_standalone_method_a(bars, sigs, pv, sl_usd=150.0, tp_usd=0.0, tsl=(100.0, 50.0, 25.0), asian_only=asian_only)
                    role1_rows.append({
                        "minGap": min_gap,
                        "pullbackPct": int(pb * 100),
                        "reverseOnly": r_rev,
                        "fixedTp100": r_tp100,
                        "tsl100_50_25": r_tsl,
                    })

            # Role 2: UT Bot Preset 4 Baseline vs + Method A Early TP
            base_ut = run_utbot_with_method_a_tp(bars, color_sig, any_sig, [0] * len(bars), pv, sl_usd=150.0, use_ma_tp=False, asian_only=asian_only)
            role2_rows = []
            for min_gap in [12, 15, 20, 25]:
                for pb in [0.15, 0.20, 0.25]:
                    sigs = generate_method_a_signals(di_p, di_m, min_gap=min_gap, pullback_pct=pb, one_shot=True)
                    r_prof = run_utbot_with_method_a_tp(bars, color_sig, any_sig, sigs, pv, sl_usd=150.0, use_ma_tp=True, in_profit_only=True, asian_only=asian_only)
                    r_all = run_utbot_with_method_a_tp(bars, color_sig, any_sig, sigs, pv, sl_usd=150.0, use_ma_tp=True, in_profit_only=False, asian_only=asian_only)
                    role2_rows.append({
                        "minGap": min_gap,
                        "pullbackPct": int(pb * 100),
                        "inProfitOnly": r_prof,
                        "allExits": r_all,
                    })

            results[sym][sess_name] = {
                "role1_standalone_top_rev": sorted(role1_rows, key=lambda x: x["reverseOnly"]["net"], reverse=True)[:5],
                "role1_standalone_top_tp100": sorted(role1_rows, key=lambda x: x["fixedTp100"]["net"], reverse=True)[:5],
                "role1_standalone_top_tsl": sorted(role1_rows, key=lambda x: x["tsl100_50_25"]["net"], reverse=True)[:5],
                "role2_utbot_baseline": base_ut,
                "role2_utbot_top_in_profit": sorted(role2_rows, key=lambda x: x["inProfitOnly"]["net"], reverse=True)[:5],
            }

            print(f"\n================ {sym} | {sess_name} (1x, $150 SL) ================")
            best_rev = results[sym][sess_name]["role1_standalone_top_rev"][0]
            best_tp = results[sym][sess_name]["role1_standalone_top_tp100"][0]
            best_tsl = results[sym][sess_name]["role1_standalone_top_tsl"][0]
            print(f"  [Role 1 Standalone - Reverse Only] Best: minGap={best_rev['minGap']}, pb={best_rev['pullbackPct']}% -> {best_rev['reverseOnly']}")
            print(f"  [Role 1 Standalone - Fixed TP $100] Best: minGap={best_tp['minGap']}, pb={best_tp['pullbackPct']}% -> {best_tp['fixedTp100']}")
            print(f"  [Role 1 Standalone - TSL 100/50/25] Best: minGap={best_tsl['minGap']}, pb={best_tsl['pullbackPct']}% -> {best_tsl['tsl100_50_25']}")
            # Also print default minGap=12, pb=20%
            d12 = [r for r in role1_rows if r["minGap"] == 12 and r["pullbackPct"] == 20][0]
            print(f"  [Role 1 Default minGap=12, pb=20%] Rev={d12['reverseOnly']} | TP100={d12['fixedTp100']} | TSL={d12['tsl100_50_25']}")
            print(f"  [Role 2 UT Bot P4 Baseline]        {base_ut}")
            best_r2 = results[sym][sess_name]["role2_utbot_top_in_profit"][0]
            print(f"  [Role 2 UT Bot P4 + Method A TP]   Best: minGap={best_r2['minGap']}, pb={best_r2['pullbackPct']}% -> {best_r2['inProfitOnly']}")

    out_path = Path("reports/adx_di_max_gap_method_a_results.json")
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved full results to {out_path}")


if __name__ == "__main__":
    main()
