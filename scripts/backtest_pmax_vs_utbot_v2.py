#!/usr/bin/env python3
"""
Head-to-Head Backtest: PMax (Classic & 3/4 Body Beyond Blue MAvg) vs UT Bot V2.1
Instruments: MGC1! ($10/pt) & MNQ1! ($2/pt), 5m, Oct-Dec 2026
2 Contracts, Hard SL $200, $5/RT fee, Asian (08:00-14:30 SGT) & 24h
Tests both No-TSL (Signal-to-Signal) and Auto TSL 50/25/15.
"""
import json
import math
import datetime
from pathlib import Path
from backtest_v3_body_clearance import load_bars, compute_indicators, is_asian_sgt, rma

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def ema(values, length):
    out = [math.nan] * len(values)
    if len(values) < length:
        return out
    alpha = 2.0 / (length + 1.0)
    acc = sum(values[:length]) / length
    out[length - 1] = acc
    for i in range(length, len(values)):
        acc = alpha * values[i] + (1.0 - alpha) * acc
        out[i] = acc
    return out


def body_3q_above(o, c, ref):
    if math.isnan(ref):
        return False
    bt, bb = max(o, c), min(o, c)
    bl = bt - bb
    if bl == 0.0:
        return c > ref
    if bb >= ref:
        return True
    if bt <= ref:
        return False
    return ((bt - ref) / bl) >= 0.75


def body_3q_below(o, c, ref):
    if math.isnan(ref):
        return False
    bt, bb = max(o, c), min(o, c)
    bl = bt - bb
    if bl == 0.0:
        return c < ref
    if bt <= ref:
        return True
    if bb >= ref:
        return False
    return ((ref - bb) / bl) >= 0.75


def compute_pmax_signals(bars, periods=10, mult=3.0, ma_len=10):
    """Exact Pine v4 PMax (src=hl2, EMA(10), ATR(10), Mult=3.0)."""
    n = len(bars)
    O = [b[1] for b in bars]
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]
    src = [0.5 * (H[i] + L[i]) for i in range(n)]

    tr = [0.0] * n
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = rma(tr, periods)
    mavg = ema(src, ma_len)

    long_stop = [math.nan] * n
    short_stop = [math.nan] * n
    direction = [1] * n
    pmax = [math.nan] * n

    for i in range(n):
        if math.isnan(mavg[i]) or math.isnan(atr[i]):
            continue
        ls = mavg[i] - mult * atr[i]
        ls_prev = long_stop[i - 1] if (i > 0 and not math.isnan(long_stop[i - 1])) else ls
        long_stop[i] = max(ls, ls_prev) if mavg[i] > ls_prev else ls

        ss = mavg[i] + mult * atr[i]
        ss_prev = short_stop[i - 1] if (i > 0 and not math.isnan(short_stop[i - 1])) else ss
        short_stop[i] = min(ss, ss_prev) if mavg[i] < ss_prev else ss

        prev_d = direction[i - 1] if i > 0 else 1
        if prev_d == -1 and mavg[i] > ss_prev:
            d = 1
        elif prev_d == 1 and mavg[i] < ls_prev:
            d = -1
        else:
            d = prev_d
        direction[i] = d
        pmax[i] = long_stop[i] if d == 1 else short_stop[i]

    # Variant A: Classic PMax (MAvg crosses PMax)
    cls_buy = [False] * n
    cls_sell = [False] * n

    # Variant B: PMax Regime + 3/4 Body Beyond Blue Line (MAvg)
    #   Bull regime (dir==1): enter Long on first bar where body >= 3/4 above MAvg (and exit/short when dir==-1 & body >= 3/4 below MAvg)
    reg3q_buy = [False] * n
    reg3q_sell = [False] * n
    reg_state = 0

    # Variant C: Pure Blue Line (MAvg) 3/4 Body Flip (enter Long when body >= 3/4 above MAvg, flip Short when body >= 3/4 below MAvg)
    blue3q_buy = [False] * n
    blue3q_sell = [False] * n
    blue_state = 0

    for i in range(1, n):
        if math.isnan(mavg[i]) or math.isnan(pmax[i]) or math.isnan(mavg[i - 1]) or math.isnan(pmax[i - 1]):
            continue

        if mavg[i - 1] <= pmax[i - 1] and mavg[i] > pmax[i]:
            cls_buy[i] = True
        elif mavg[i - 1] >= pmax[i - 1] and mavg[i] < pmax[i]:
            cls_sell[i] = True

        above = body_3q_above(O[i], C[i], mavg[i])
        below = body_3q_below(O[i], C[i], mavg[i])

        if direction[i] == 1 and above and reg_state != 1:
            reg3q_buy[i] = True
            reg_state = 1
        elif direction[i] == -1 and below and reg_state != -1:
            reg3q_sell[i] = True
            reg_state = -1

        if above and blue_state != 1:
            blue3q_buy[i] = True
            blue_state = 1
        elif below and blue_state != -1:
            blue3q_sell[i] = True
            blue_state = -1

    return {
        "PMax_Classic": {"buy": cls_buy, "sell": cls_sell, "exit_long": cls_sell, "exit_short": cls_buy},
        "PMax_Regime_Blue3Q": {"buy": reg3q_buy, "sell": reg3q_sell, "exit_long": reg3q_sell, "exit_short": reg3q_buy},
        "PMax_PureBlue_3Q": {"buy": blue3q_buy, "sell": blue3q_sell, "exit_long": blue3q_sell, "exit_short": blue3q_buy},
    }


def compute_utbot_v2_signals(bars):
    """Exact UT Bot V2.1 (Preset 4: 2.5/3.0, c=10, Ichimoku TK; Preset 3: 2.5/3.0, c=10, None; + Fibo 78.6%/23.6% Hollow TP)."""
    ind = compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0)
    n = len(bars)
    C = ind["C"]
    es, xs = ind["entry_stop"], ind["exit_stop"]
    dist = ind["dist_atr"]
    tk, kj = ind["tenkan"], ind["kijun"]

    fib_long_lvl = -2.5 + 5.0 * 0.786
    fib_short_lvl = -2.5 + 5.0 * 0.236

    p4_buy = [False] * n
    p4_sell = [False] * n
    p3_buy = [False] * n
    p3_sell = [False] * n
    ex_long = [False] * n
    ex_short = [False] * n
    fibo_dn = [False] * n
    fibo_up = [False] * n

    leg_dir = 0
    for i in range(1, n):
        if math.isnan(es[i - 1]) or math.isnan(es[i]):
            continue
        rb = C[i - 1] <= es[i - 1] and C[i] > es[i]
        rs = C[i - 1] >= es[i - 1] and C[i] < es[i]
        p3_buy[i] = rb
        p3_sell[i] = rs

        t_bull = not math.isnan(tk[i]) and not math.isnan(kj[i]) and tk[i] > kj[i]
        t_bear = not math.isnan(tk[i]) and not math.isnan(kj[i]) and tk[i] < kj[i]
        if rb and t_bull:
            p4_buy[i] = True
        elif rs and t_bear:
            p4_sell[i] = True

        if not math.isnan(xs[i - 1]) and not math.isnan(xs[i]):
            ex_long[i] = C[i - 1] >= xs[i - 1] and C[i] < xs[i]
            ex_short[i] = C[i - 1] <= xs[i - 1] and C[i] > xs[i]

        if rb:
            leg_dir = 1
        elif rs:
            leg_dir = -1
        else:
            if not math.isnan(dist[i]) and not math.isnan(dist[i - 1]):
                if leg_dir == 1 and dist[i - 1] > fib_long_lvl and dist[i] <= fib_long_lvl:
                    fibo_dn[i] = True
                elif leg_dir == -1 and dist[i - 1] < fib_short_lvl and dist[i] >= fib_short_lvl:
                    fibo_up[i] = True

    p4_ex_l = [p3_sell[i] or ex_long[i] or fibo_dn[i] for i in range(n)]
    p4_ex_s = [p3_buy[i] or ex_short[i] or fibo_up[i] for i in range(n)]
    p3_ex_l = [p3_sell[i] or ex_long[i] or fibo_dn[i] for i in range(n)]
    p3_ex_s = [p3_buy[i] or ex_short[i] or fibo_up[i] for i in range(n)]

    return {
        "UTv2_P4_FiboTP": {"buy": p4_buy, "sell": p4_sell, "exit_long": p4_ex_l, "exit_short": p4_ex_s},
        "UTv2_P3_FiboTP": {"buy": p3_buy, "sell": p3_sell, "exit_long": p3_ex_l, "exit_short": p3_ex_s},
    }


def simulate(bars, sig, pv, qty=2, sl_usd=200.0, tsl=None, session="asian", fee_per_c_rt=2.50):
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_px = 0.0
    peak_usd = 0.0
    trades = []
    mult = pv * qty
    fee_rt = fee_per_c_rt * qty
    sl_pts = (sl_usd / mult) if sl_usd > 0 else None

    for i in range(1, n):
        ts, o, h, l, c = bars[i]
        in_sess = is_asian_sgt(ts) if session == "asian" else True

        if pos != 0:
            exited = False
            ex_px = c
            if pos == 1 and sl_px > 0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
            elif pos == -1 and sl_px > 0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True

            if not exited and tsl is not None:
                trig, trail, step = tsl
                best_px = h if pos == 1 else l
                best_pnl = (best_px - entry) * mult if pos == 1 else (entry - best_px) * mult
                if best_pnl > peak_usd:
                    peak_usd = best_pnl
                if peak_usd >= trig:
                    steps = math.floor((peak_usd - trig) / step) if step > 0 else 0
                    lock_usd = trail + steps * step
                    new_sl = entry + lock_usd / mult if pos == 1 else entry - lock_usd / mult
                    sl_px = max(sl_px, new_sl) if pos == 1 else (min(sl_px, new_sl) if sl_px > 0 else new_sl)

            if not exited:
                sig_ex = (pos == 1 and sig["exit_long"][i]) or (pos == -1 and sig["exit_short"][i])
                if sig_ex or not in_sess:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                trades.append(pnl)
                pos = 0
                entry = sl_px = peak_usd = 0.0

        if in_sess and pos == 0:
            if sig["buy"][i]:
                pos = 1
                entry = c
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
            elif sig["sell"][i]:
                pos = -1
                entry = c
                sl_px = (entry + sl_pts) if sl_pts else 0.0
                peak_usd = 0.0

    total = sum(trades)
    wins = sum(1 for x in trades if x > 0)
    gw = sum(x for x in trades if x > 0)
    gl = abs(sum(x for x in trades if x < 0))
    pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
    eq = pk = dd = 0.0
    for x in trades:
        eq += x
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq
    return {
        "trades": len(trades),
        "win_rate": round(100.0 * wins / len(trades), 1) if trades else 0.0,
        "net_pnl": round(total, 2),
        "pf": pf,
        "max_dd": round(dd, 2),
    }


def main():
    datasets = {
        "MGC1!": {"pv": 10.0, "bars": load_bars(["bars_mgc_5m_oct_dec26.json", "mgc1_5m_oct_dec19_2026.json"])},
        "MNQ1!": {"pv": 2.0,  "bars": load_bars(["bars_mnq_5m_oct_dec26.json", "tv_max_MNQ1_5m.json"])},
    }

    out = {}
    for sym, cfg in datasets.items():
        bars = cfg["bars"]
        pv = cfg["pv"]
        t0 = datetime.datetime.fromtimestamp(bars[0][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        t1 = datetime.datetime.fromtimestamp(bars[-1][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")

        all_sigs = {}
        all_sigs.update(compute_pmax_signals(bars))
        all_sigs.update(compute_utbot_v2_signals(bars))

        sym_out = {"range": f"{t0} to {t1}", "bars": len(bars), "results": {}}
        for sess in ["asian", "24h"]:
            sym_out["results"][sess] = {}
            for name, sig in all_sigs.items():
                sym_out["results"][sess][name] = {
                    "NoTSL_SL200": simulate(bars, sig, pv, qty=2, sl_usd=200.0, tsl=None, session=sess),
                    "TSL_50_25_15": simulate(bars, sig, pv, qty=2, sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
                }
        out[sym] = sym_out

    p = REPORTS / "pmax_vs_utbot_v2_results.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"Saved -> {p}\n")

    for sym, d in out.items():
        print(f"=== {sym} 5m | {d['range']} ({d['bars']} bars) | 2 Contracts | SL $200 | $5/RT fee ===")
        for sess in ["asian", "24h"]:
            print(f"\n  [{sess.upper()}]")
            for name, modes in d["results"][sess].items():
                for mname, r in modes.items():
                    print(f"    {name:20s} | {mname:12s} | Trades: {r['trades']:4d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+10.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:8.2f}")
        print()


if __name__ == "__main__":
    main()
