#!/usr/bin/env python3
"""
Backtest UT Bot V3 IchiBaseLineGate: Full Body (100%) vs 3/4 Body (75%) Clearance
Instruments: MGC1! ($10/pt) & MNQ1! ($2/pt), 5m, Asian session (08:00-14:30 SGT)
Period: Oct 2026 to latest available bars in reports/
"""
import json
import math
import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def load_bars(paths):
    by_ts = {}
    for p in paths:
        d = json.loads((REPORTS / p).read_text())
        raw = d if isinstance(d, list) else d.get("bars", d.get("data", []))
        for b in raw:
            if isinstance(b, list):
                ts, o, h, l, c = b[0], b[1], b[2], b[3], b[4]
            else:
                ts = b.get("time") or b.get("t")
                o, h, l, c = b["open"], b["high"], b["low"], b["close"]
            if ts > 1e12:
                ts = ts / 1000.0
            by_ts[int(ts)] = (int(ts), float(o), float(h), float(l), float(c))
    return [by_ts[k] for k in sorted(by_ts.keys())]


def rma(values, length):
    out = [math.nan] * len(values)
    if len(values) < length:
        return out
    acc = sum(values[:length]) / length
    out[length - 1] = acc
    alpha = 1.0 / length
    for i in range(length, len(values)):
        acc = alpha * values[i] + (1.0 - alpha) * acc
        out[i] = acc
    return out


def compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0, tenkan_len=9, kijun_len=26):
    n = len(bars)
    O = [b[1] for b in bars]
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]

    # True Range & Wilder ATR
    tr = [0.0] * n
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = rma(tr, atr_len)

    # DMI(14, 14) matching Pine ta.dmi(14, 14)
    up_dm = [0.0] * n
    dn_dm = [0.0] * n
    for i in range(1, n):
        u = H[i] - H[i - 1]
        d = L[i - 1] - L[i]
        up_dm[i] = u if (u > d and u > 0) else 0.0
        dn_dm[i] = d if (d > u and d > 0) else 0.0
    tr14 = rma(tr, 14)
    plus_dm = rma(up_dm, 14)
    minus_dm = rma(dn_dm, 14)
    di_plus = [math.nan] * n
    di_minus = [math.nan] * n
    for i in range(n):
        if not math.isnan(tr14[i]) and tr14[i] > 0:
            di_plus[i] = 100.0 * plus_dm[i] / tr14[i]
            di_minus[i] = 100.0 * minus_dm[i] / tr14[i]

    # Ichimoku Tenkan / Kijun
    tenkan = [math.nan] * n
    kijun = [math.nan] * n
    for i in range(n):
        if i >= tenkan_len - 1:
            tenkan[i] = 0.5 * (max(H[i - tenkan_len + 1:i + 1]) + min(L[i - tenkan_len + 1:i + 1]))
        if i >= kijun_len - 1:
            kijun[i] = 0.5 * (max(H[i - kijun_len + 1:i + 1]) + min(L[i - kijun_len + 1:i + 1]))

    # UT Bot Entry & Exit Stops
    entry_stop = [math.nan] * n
    exit_stop = [math.nan] * n
    for i in range(n):
        if not math.isnan(atr[i]):
            n_ent = entry_a * atr[i]
            n_ext = exit_a * atr[i]
            if i == 0 or math.isnan(entry_stop[i - 1]):
                entry_stop[i] = C[i] - n_ent
                exit_stop[i] = C[i] - n_ext
            else:
                ps = entry_stop[i - 1]
                if C[i] > ps and C[i - 1] > ps:
                    entry_stop[i] = max(ps, C[i] - n_ent)
                elif C[i] < ps and C[i - 1] < ps:
                    entry_stop[i] = min(ps, C[i] + n_ent)
                elif C[i] > ps:
                    entry_stop[i] = C[i] - n_ent
                else:
                    entry_stop[i] = C[i] + n_ent

                pe = exit_stop[i - 1]
                if C[i] > pe and C[i - 1] > pe:
                    exit_stop[i] = max(pe, C[i] - n_ext)
                elif C[i] < pe and C[i - 1] < pe:
                    exit_stop[i] = min(pe, C[i] + n_ext)
                elif C[i] > pe:
                    exit_stop[i] = C[i] - n_ext
                else:
                    exit_stop[i] = C[i] + n_ext

    dist_atr = [math.nan] * n
    for i in range(n):
        if not math.isnan(atr[i]) and atr[i] > 0 and not math.isnan(entry_stop[i]):
            dist_atr[i] = (C[i] - entry_stop[i]) / atr[i]

    return {
        "O": O, "H": H, "L": L, "C": C,
        "atr": atr, "entry_stop": entry_stop, "exit_stop": exit_stop,
        "dist_atr": dist_atr, "tenkan": tenkan, "kijun": kijun,
        "di_plus": di_plus, "di_minus": di_minus,
    }


def generate_signals(bars, ind, clearance_ratio=1.0, ichi_mode="both", di_filter=True, di_max_gap=5.0, confirm_win=5, preset="P4"):
    """
    clearance_ratio: 1.0 = Full Body (100%), 0.75 = 3/4 Body (75%)
    ichi_mode: 'both' (Tenkan+Kijun) or 'tenkan'
    """
    n = len(bars)
    O, C = ind["O"], ind["C"]
    es, xs = ind["entry_stop"], ind["exit_stop"]
    dist = ind["dist_atr"]
    tk, kj = ind["tenkan"], ind["kijun"]
    dp, dm = ind["di_plus"], ind["di_minus"]

    fib_high = 2.5
    fib_low = -2.5
    fib_rng = fib_high - fib_low
    fib_long_lvl = fib_low + fib_rng * 0.786   # +1.43
    fib_short_lvl = fib_low + fib_rng * 0.236  # -1.32

    fib_leg_dir = 0
    fib_pend_long = 0
    fib_pend_short = 0

    buy_sig = [False] * n
    sell_sig = [False] * n
    any_buy = [False] * n
    any_sell = [False] * n
    exit_long = [False] * n
    exit_short = [False] * n
    hollow_sell = [False] * n  # ▽ (Long TP / Hollow Sell)
    hollow_buy = [False] * n   # △ (Short TP / Hollow Buy)

    for i in range(1, n):
        # Crossovers
        if not math.isnan(es[i - 1]) and not math.isnan(es[i]):
            raw_buy = C[i - 1] <= es[i - 1] and C[i] > es[i]
            raw_sell = C[i - 1] >= es[i - 1] and C[i] < es[i]
        else:
            raw_buy = raw_sell = False

        if not math.isnan(xs[i - 1]) and not math.isnan(xs[i]):
            exit_long[i] = C[i - 1] >= xs[i - 1] and C[i] < xs[i]
            exit_short[i] = C[i - 1] <= xs[i - 1] and C[i] > xs[i]

        if preset == "P4":
            t_bull = not math.isnan(tk[i]) and not math.isnan(kj[i]) and tk[i] > kj[i]
            t_bear = not math.isnan(tk[i]) and not math.isnan(kj[i]) and tk[i] < kj[i]
        else:
            t_bull = t_bear = True

        if raw_buy and t_bull:
            buy_sig[i] = True
        elif raw_sell and t_bear:
            sell_sig[i] = True

        any_buy[i] = raw_buy
        any_sell[i] = raw_sell

        if any_buy[i]:
            fib_leg_dir = 1
            fib_pend_long = 0
            fib_pend_short = 0
        elif any_sell[i]:
            fib_leg_dir = -1
            fib_pend_long = 0
            fib_pend_short = 0

        same_bar = any_buy[i] or any_sell[i]
        fib_touch_dn = (not math.isnan(dist[i]) and not math.isnan(dist[i - 1])
                        and dist[i - 1] > fib_long_lvl and dist[i] <= fib_long_lvl)
        fib_touch_up = (not math.isnan(dist[i]) and not math.isnan(dist[i - 1])
                        and dist[i - 1] < fib_short_lvl and dist[i] >= fib_short_lvl)

        # Ichimoku body clearance check
        b_top = max(O[i], C[i])
        b_bot = min(O[i], C[i])
        b_len = b_top - b_bot
        if ichi_mode == "both":
            bear_ref = min(tk[i], kj[i]) if (not math.isnan(tk[i]) and not math.isnan(kj[i])) else math.nan
            bull_ref = max(tk[i], kj[i]) if (not math.isnan(tk[i]) and not math.isnan(kj[i])) else math.nan
        else:
            bear_ref = tk[i]
            bull_ref = tk[i]

        if math.isnan(bear_ref):
            body_below = False
        elif b_len == 0.0:
            body_below = C[i] < bear_ref
        elif b_top <= bear_ref:
            body_below = True
        elif b_bot >= bear_ref:
            body_below = False
        else:
            body_below = ((bear_ref - b_bot) / b_len) >= clearance_ratio

        if math.isnan(bull_ref):
            body_above = False
        elif b_len == 0.0:
            body_above = C[i] > bull_ref
        elif b_bot >= bull_ref:
            body_above = True
        elif b_top <= bull_ref:
            body_above = False
        else:
            body_above = ((b_top - bull_ref) / b_len) >= clearance_ratio

        # DI Close / Cross
        sp = (dp[i] - dm[i]) if (not math.isnan(dp[i]) and not math.isnan(dm[i])) else math.nan
        sp_prev = (dp[i - 1] - dm[i - 1]) if (not math.isnan(dp[i - 1]) and not math.isnan(dm[i - 1])) else math.nan
        di_bear = (not di_filter) or (
            not math.isnan(sp) and (
                sp <= 0.0 or (di_max_gap > 0.0 and sp <= di_max_gap and not math.isnan(sp_prev) and sp < sp_prev)
            )
        )
        di_bull = (not di_filter) or (
            not math.isnan(sp) and (
                sp >= 0.0 or (di_max_gap > 0.0 and -sp <= di_max_gap and not math.isnan(sp_prev) and sp > sp_prev)
            )
        )

        # Long leg -> Hollow Sell (▽)
        if not same_bar and fib_leg_dir == 1:
            if fib_touch_dn:
                if body_below and di_bear:
                    hollow_sell[i] = True
                    fib_pend_long = 0
                elif confirm_win > 0:
                    fib_pend_long = confirm_win
            elif fib_pend_long > 0:
                if not math.isnan(dist[i]) and dist[i] > fib_long_lvl:
                    fib_pend_long = 0
                elif not math.isnan(dist[i]) and dist[i] <= fib_long_lvl and body_below and di_bear:
                    hollow_sell[i] = True
                    fib_pend_long = 0
                else:
                    fib_pend_long -= 1
        elif fib_pend_long > 0:
            fib_pend_long = 0

        # Short leg -> Hollow Buy (△)
        if not same_bar and fib_leg_dir == -1:
            if fib_touch_up:
                if body_above and di_bull:
                    hollow_buy[i] = True
                    fib_pend_short = 0
                elif confirm_win > 0:
                    fib_pend_short = confirm_win
            elif fib_pend_short > 0:
                if not math.isnan(dist[i]) and dist[i] < fib_short_lvl:
                    fib_pend_short = 0
                elif not math.isnan(dist[i]) and dist[i] >= fib_short_lvl and body_above and di_bull:
                    hollow_buy[i] = True
                    fib_pend_short = 0
                else:
                    fib_pend_short -= 1
        elif fib_pend_short > 0:
            fib_pend_short = 0

    return {
        "buy_sig": buy_sig, "sell_sig": sell_sig,
        "any_buy": any_buy, "any_sell": any_sell,
        "exit_long": exit_long, "exit_short": exit_short,
        "hollow_buy": hollow_buy, "hollow_sell": hollow_sell,
    }


def is_asian_sgt(ts):
    # SGT = UTC + 8; Asian session = 08:00 to 14:30 SGT = 00:00 to 06:30 UTC
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    mins = dt.hour * 60 + dt.minute
    return 0 <= mins < 390  # 00:00..06:25 UTC -> 08:00..14:25 SGT


def simulate(bars, sigs, pv, mode="hollow_only", sl_usd=150.0, tsl=None, fee_rt=2.50):
    """
    mode:
      'hollow_only'  -> Option 5: enter/reverse on hollow_buy (△) / hollow_sell (▽)
      'p4_hollow_tp' -> Option 1: enter on Color Buy/Sell, exit on opposite flip/exit OR hollow arrow
    tsl: None or (trigger_usd, trail_usd, step_usd)
    Entries restricted to Asian session (08:00-14:30 SGT); open trades closed at session end (14:30 SGT) or signal/SL/TSL.
    """
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_px = 0.0
    peak_usd = 0.0
    tsl_armed = False
    trades = []

    sl_pts = sl_usd / pv if sl_usd > 0 else None

    for i in range(1, n):
        ts, o, h, l, c = bars[i]
        in_asia = is_asian_sgt(ts)

        # Manage open position
        if pos != 0:
            exited = False
            ex_px = c
            # 1) Check SL / TSL intrabar
            if pos == 1 and sl_px > 0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
            elif pos == -1 and sl_px > 0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True

            # 2) Update stepped monotonic TSL if still open
            if not exited and tsl is not None:
                trig, trail, step = tsl
                best_px = h if pos == 1 else l
                best_pnl = (best_px - entry) * pv if pos == 1 else (entry - best_px) * pv
                if best_pnl > peak_usd:
                    peak_usd = best_pnl
                if peak_usd >= trig:
                    tsl_armed = True
                    steps = math.floor((peak_usd - trig) / step) if step > 0 else 0
                    lock_usd = trail + steps * step
                    new_sl = entry + lock_usd / pv if pos == 1 else entry - lock_usd / pv
                    if pos == 1:
                        sl_px = max(sl_px, new_sl)
                    else:
                        sl_px = min(sl_px, new_sl) if sl_px > 0 else new_sl

            # 3) Signal exit on bar close
            if not exited:
                if mode == "hollow_only":
                    sig_exit = (pos == 1 and sigs["hollow_sell"][i]) or (pos == -1 and sigs["hollow_buy"][i])
                else:
                    sig_exit = (pos == 1 and (sigs["any_sell"][i] or sigs["exit_long"][i] or sigs["hollow_sell"][i])) or \
                               (pos == -1 and (sigs["any_buy"][i] or sigs["exit_short"][i] or sigs["hollow_buy"][i]))
                if sig_exit or not in_asia:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * pv if pos == 1 else (entry - ex_px) * pv) - fee_rt
                trades.append(pnl)
                pos = 0
                entry = 0.0
                sl_px = 0.0
                peak_usd = 0.0
                tsl_armed = False

        # New entries during Asian session
        if in_asia and pos == 0:
            if mode == "hollow_only":
                eb = sigs["hollow_buy"][i]
                es = sigs["hollow_sell"][i]
            else:
                eb = sigs["buy_sig"][i]
                es = sigs["sell_sig"][i]

            if eb:
                pos = 1
                entry = c
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
                tsl_armed = False
            elif es:
                pos = -1
                entry = c
                sl_px = (entry + sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
                tsl_armed = False

    total = sum(trades)
    wins = sum(1 for x in trades if x > 0)
    gross_w = sum(x for x in trades if x > 0)
    gross_l = abs(sum(x for x in trades if x < 0))
    pf = round(gross_w / gross_l, 2) if gross_l > 0 else (99.0 if gross_w > 0 else 0.0)
    # Max DD
    eq = 0.0
    pk = 0.0
    dd = 0.0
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
        "MGC1!": {
            "pv": 10.0,
            "bars": load_bars(["bars_mgc_5m_oct_dec26.json", "mgc1_5m_oct_dec19_2026.json"]),
        },
        "MNQ1!": {
            "pv": 2.0,
            "bars": load_bars(["bars_mnq_5m_oct_dec26.json", "tv_max_MNQ1_5m.json"]),
        },
    }

    results = {}
    for sym, cfg in datasets.items():
        bars = cfg["bars"]
        pv = cfg["pv"]
        t0 = datetime.datetime.fromtimestamp(bars[0][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        t1 = datetime.datetime.fromtimestamp(bars[-1][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        ind = compute_indicators(bars)
        sym_res = {"range": f"{t0} to {t1}", "bars": len(bars), "scenarios": {}}

        for ichi_mode in ["both", "tenkan"]:
            for clr_name, clr_val in [("Full_100%", 1.0), ("3/4_75%", 0.75)]:
                sigs = generate_signals(bars, ind, clearance_ratio=clr_val, ichi_mode=ichi_mode, di_filter=True, di_max_gap=5.0, confirm_win=5, preset="P4")
                h_count = sum(sigs["hollow_buy"]) + sum(sigs["hollow_sell"])
                key = f"{ichi_mode}_{clr_name}"
                sym_res["scenarios"][key] = {
                    "total_hollow_signals": h_count,
                    "hollow_only_SL150": simulate(bars, sigs, pv, mode="hollow_only", sl_usd=150.0, tsl=None),
                    "hollow_only_TSL_50_20_15": simulate(bars, sigs, pv, mode="hollow_only", sl_usd=150.0, tsl=(50.0, 20.0, 15.0)),
                    "hollow_only_TSL_100_50_25": simulate(bars, sigs, pv, mode="hollow_only", sl_usd=150.0, tsl=(100.0, 50.0, 25.0)),
                    "P4_label_plus_hollowTP_SL150": simulate(bars, sigs, pv, mode="p4_hollow_tp", sl_usd=150.0, tsl=None),
                    "P4_label_plus_hollowTP_TSL_100_50_25": simulate(bars, sigs, pv, mode="p4_hollow_tp", sl_usd=150.0, tsl=(100.0, 50.0, 25.0)),
                }
        results[sym] = sym_res

    out_path = REPORTS / "utbot_v3_full_vs_3q_body_asian_backtest.json"
    out_path.write_text(json.dumps(results, indent=2))
    print(f"Saved results to {out_path}\n")

    for sym, data in results.items():
        print(f"=== {sym} 5m Asian (08:00-14:30 SGT) | {data['range']} ({data['bars']} bars) | 1 Contract, $2.50 RT fee ===")
        for sc_name, sc in data["scenarios"].items():
            print(f"\n  [{sc_name}] (Total 24h Hollow Signals: {sc['total_hollow_signals']})")
            for m_name, r in sc.items():
                if m_name == "total_hollow_signals":
                    continue
                print(f"    {m_name:36s} | Trades: {r['trades']:3d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+8.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:6.2f}")
        print()


if __name__ == "__main__":
    main()
