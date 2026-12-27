#!/usr/bin/env python3
"""
Backtest: Bar Close vs Mid-Candle (hl2) vs Intrabar Live Touch on UT Bot V3
Exact live TV settings: Preset 3 (2.5/3.0, c=10), Both Tenkan+Kijun, 3/4 Body,
DI Gap=3, Win=5, 2 Contracts, Hard SL $200, $5/RT fee.
Includes honest wick-fakeout simulation (intrabar triggers execute even if candle snaps back!).
"""
import json
import math
import datetime
from pathlib import Path
from backtest_v3_body_clearance import load_bars, compute_indicators, generate_signals, is_asian_sgt, rma

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def compute_indicators_hl2(bars, atr_len=10, entry_a=2.5, exit_a=3.0, tenkan_len=9, kijun_len=26):
    """Same as compute_indicators, but uses hl2 = (H+L)/2 as src for UT Bot trailing stop."""
    n = len(bars)
    O = [b[1] for b in bars]
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]
    HL2 = [0.5 * (H[i] + L[i]) for i in range(n)]

    tr = [0.0] * n
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = rma(tr, atr_len)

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

    tenkan = [math.nan] * n
    kijun = [math.nan] * n
    for i in range(n):
        if i >= tenkan_len - 1:
            tenkan[i] = 0.5 * (max(H[i - tenkan_len + 1:i + 1]) + min(L[i - tenkan_len + 1:i + 1]))
        if i >= kijun_len - 1:
            kijun[i] = 0.5 * (max(H[i - kijun_len + 1:i + 1]) + min(L[i - kijun_len + 1:i + 1]))

    entry_stop = [math.nan] * n
    exit_stop = [math.nan] * n
    for i in range(n):
        if not math.isnan(atr[i]):
            n_ent = entry_a * atr[i]
            n_ext = exit_a * atr[i]
            if i == 0 or math.isnan(entry_stop[i - 1]):
                entry_stop[i] = HL2[i] - n_ent
                exit_stop[i] = HL2[i] - n_ext
            else:
                ps = entry_stop[i - 1]
                if HL2[i] > ps and HL2[i - 1] > ps:
                    entry_stop[i] = max(ps, HL2[i] - n_ent)
                elif HL2[i] < ps and HL2[i - 1] < ps:
                    entry_stop[i] = min(ps, HL2[i] + n_ent)
                elif HL2[i] > ps:
                    entry_stop[i] = HL2[i] - n_ent
                else:
                    entry_stop[i] = HL2[i] + n_ent

                pe = exit_stop[i - 1]
                if HL2[i] > pe and HL2[i - 1] > pe:
                    exit_stop[i] = max(pe, HL2[i] - n_ext)
                elif HL2[i] < pe and HL2[i - 1] < pe:
                    exit_stop[i] = min(pe, HL2[i] + n_ext)
                elif HL2[i] > pe:
                    exit_stop[i] = HL2[i] - n_ext
                else:
                    exit_stop[i] = HL2[i] + n_ext

    dist_atr = [math.nan] * n
    for i in range(n):
        if not math.isnan(atr[i]) and atr[i] > 0 and not math.isnan(entry_stop[i]):
            dist_atr[i] = (HL2[i] - entry_stop[i]) / atr[i]

    return {
        "O": O, "H": H, "L": L, "C": C, "HL2": HL2,
        "atr": atr, "entry_stop": entry_stop, "exit_stop": exit_stop,
        "dist_atr": dist_atr, "tenkan": tenkan, "kijun": kijun,
        "di_plus": di_plus, "di_minus": di_minus,
    }


def generate_intrabar_signals(bars, ind, trigger_type="exact_touch", clearance_ratio=0.75, di_max_gap=3.0, confirm_win=5):
    """
    trigger_type:
      'bar_close'   : standard confirmed bar-close fill at C[i]
      'hl2_source'  : hl2 as UT Bot src on bar-close, filled at C[i] (broker realistic)
      'hl2_live'    : triggers when hl2[i] crosses stop/fibo, filled at hl2[i] (mid-candle)
      'exact_touch' : triggers live intrabar on exact stop/fibo touch (H>=stop / L<=stop),
                      filled at max(O, trig) / min(O, trig) — INCLUDES wick fakeouts!
    """
    n = len(bars)
    O, H, L, C = ind["O"], ind["H"], ind["L"], ind["C"]
    HL2 = [0.5 * (H[i] + L[i]) for i in range(n)]
    es, xs = ind["entry_stop"], ind["exit_stop"]
    atr = ind["atr"]
    dist = ind["dist_atr"]
    tk, kj = ind["tenkan"], ind["kijun"]
    dp, dm = ind["di_plus"], ind["di_minus"]

    fib_long_lvl = -2.5 + 5.0 * 0.786   # +1.43
    fib_short_lvl = -2.5 + 5.0 * 0.236  # -1.32

    fib_leg_dir = 0
    fib_pend_long = 0
    fib_pend_short = 0

    any_buy = [False] * n
    any_sell = [False] * n
    buy_px = [math.nan] * n
    sell_px = [math.nan] * n
    hollow_buy = [False] * n
    hollow_sell = [False] * n
    hbuy_px = [math.nan] * n
    hsell_px = [math.nan] * n
    wick_fakeouts = 0

    for i in range(1, n):
        # 1) UT Bot Label triggers
        rb = rs = False
        bpx = spx = C[i]
        if not math.isnan(es[i - 1]) and not math.isnan(es[i]):
            if trigger_type == "bar_close":
                rb = C[i - 1] <= es[i - 1] and C[i] > es[i]
                rs = C[i - 1] >= es[i - 1] and C[i] < es[i]
            elif trigger_type == "hl2_source":
                rb = HL2[i - 1] <= es[i - 1] and HL2[i] > es[i]
                rs = HL2[i - 1] >= es[i - 1] and HL2[i] < es[i]
                bpx = spx = C[i]  # real broker fills at bar close!
            elif trigger_type == "hl2_live":
                rb = C[i - 1] <= es[i - 1] and HL2[i] > es[i - 1]
                rs = C[i - 1] >= es[i - 1] and HL2[i] < es[i - 1]
                bpx = spx = HL2[i]
                if rb and C[i] <= es[i]:
                    wick_fakeouts += 1
                if rs and C[i] >= es[i]:
                    wick_fakeouts += 1
            elif trigger_type == "exact_touch":
                rb = C[i - 1] <= es[i - 1] and H[i] >= es[i - 1]
                rs = C[i - 1] >= es[i - 1] and L[i] <= es[i - 1]
                bpx = max(O[i], es[i - 1])
                spx = min(O[i], es[i - 1])
                if rb and C[i] <= es[i]:
                    wick_fakeouts += 1
                if rs and C[i] >= es[i]:
                    wick_fakeouts += 1

        any_buy[i] = rb
        any_sell[i] = rs
        buy_px[i] = bpx
        sell_px[i] = spx

        # Track confirmed leg direction for Hollow Arrows
        conf_buy = (not math.isnan(es[i - 1]) and not math.isnan(es[i]) and C[i - 1] <= es[i - 1] and C[i] > es[i])
        conf_sell = (not math.isnan(es[i - 1]) and not math.isnan(es[i]) and C[i - 1] >= es[i - 1] and C[i] < es[i])
        if conf_buy:
            fib_leg_dir = 1
            fib_pend_long = 0
            fib_pend_short = 0
        elif conf_sell:
            fib_leg_dir = -1
            fib_pend_long = 0
            fib_pend_short = 0

        same_bar = conf_buy or conf_sell
        trig_px_long = (es[i - 1] + fib_long_lvl * atr[i - 1]) if (not math.isnan(es[i - 1]) and not math.isnan(atr[i - 1])) else math.nan
        trig_px_short = (es[i - 1] + fib_short_lvl * atr[i - 1]) if (not math.isnan(es[i - 1]) and not math.isnan(atr[i - 1])) else math.nan

        if trigger_type == "exact_touch":
            fib_dn = not math.isnan(dist[i - 1]) and dist[i - 1] > fib_long_lvl and not math.isnan(trig_px_long) and L[i] <= trig_px_long
            fib_up = not math.isnan(dist[i - 1]) and dist[i - 1] < fib_short_lvl and not math.isnan(trig_px_short) and H[i] >= trig_px_short
            f_dn_px = min(O[i], trig_px_long) if not math.isnan(trig_px_long) else C[i]
            f_up_px = max(O[i], trig_px_short) if not math.isnan(trig_px_short) else C[i]
        elif trigger_type == "hl2_live":
            fib_dn = not math.isnan(dist[i - 1]) and dist[i - 1] > fib_long_lvl and not math.isnan(trig_px_long) and HL2[i] <= trig_px_long
            fib_up = not math.isnan(dist[i - 1]) and dist[i - 1] < fib_short_lvl and not math.isnan(trig_px_short) and HL2[i] >= trig_px_short
            f_dn_px = HL2[i]
            f_up_px = HL2[i]
        else:
            fib_dn = not math.isnan(dist[i]) and not math.isnan(dist[i - 1]) and dist[i - 1] > fib_long_lvl and dist[i] <= fib_long_lvl
            fib_up = not math.isnan(dist[i]) and not math.isnan(dist[i - 1]) and dist[i - 1] < fib_short_lvl and dist[i] >= fib_short_lvl
            f_dn_px = C[i]
            f_up_px = C[i]

        # Ichimoku body clearance (using O[i] and exec price for live, or C[i] for close)
        eval_c_dn = f_dn_px if trigger_type in ("hl2_live", "exact_touch") else C[i]
        eval_c_up = f_up_px if trigger_type in ("hl2_live", "exact_touch") else C[i]
        bear_ref = min(tk[i], kj[i]) if (not math.isnan(tk[i]) and not math.isnan(kj[i])) else math.nan
        bull_ref = max(tk[i], kj[i]) if (not math.isnan(tk[i]) and not math.isnan(kj[i])) else math.nan

        def check_below(px, ref):
            if math.isnan(ref): return False
            bt, bb = max(O[i], px), min(O[i], px)
            bl = bt - bb
            if bl == 0.0: return px < ref
            if bt <= ref: return True
            if bb >= ref: return False
            return ((ref - bb) / bl) >= clearance_ratio

        def check_above(px, ref):
            if math.isnan(ref): return False
            bt, bb = max(O[i], px), min(O[i], px)
            bl = bt - bb
            if bl == 0.0: return px > ref
            if bb >= ref: return True
            if bt <= ref: return False
            return ((bt - ref) / bl) >= clearance_ratio

        body_below = check_below(eval_c_dn, bear_ref)
        body_above = check_above(eval_c_up, bull_ref)

        sp = (dp[i] - dm[i]) if (not math.isnan(dp[i]) and not math.isnan(dm[i])) else math.nan
        sp_prev = (dp[i - 1] - dm[i - 1]) if (not math.isnan(dp[i - 1]) and not math.isnan(dm[i - 1])) else math.nan
        di_bear = not math.isnan(sp) and (sp <= 0.0 or (sp <= di_max_gap and not math.isnan(sp_prev) and sp < sp_prev))
        di_bull = not math.isnan(sp) and (sp >= 0.0 or (-sp <= di_max_gap and not math.isnan(sp_prev) and sp > sp_prev))

        if not same_bar and fib_leg_dir == 1:
            if fib_dn:
                if body_below and di_bear:
                    hollow_sell[i] = True
                    hsell_px[i] = f_dn_px
                    fib_pend_long = 0
                elif confirm_win > 0:
                    fib_pend_long = confirm_win
            elif fib_pend_long > 0:
                if not math.isnan(dist[i]) and dist[i] > fib_long_lvl:
                    fib_pend_long = 0
                elif not math.isnan(dist[i]) and dist[i] <= fib_long_lvl and check_below(C[i], bear_ref) and di_bear:
                    hollow_sell[i] = True
                    hsell_px[i] = HL2[i] if trigger_type == "hl2_live" else C[i]
                    fib_pend_long = 0
                else:
                    fib_pend_long -= 1
        elif fib_pend_long > 0:
            fib_pend_long = 0

        if not same_bar and fib_leg_dir == -1:
            if fib_up:
                if body_above and di_bull:
                    hollow_buy[i] = True
                    hbuy_px[i] = f_up_px
                    fib_pend_short = 0
                elif confirm_win > 0:
                    fib_pend_short = confirm_win
            elif fib_pend_short > 0:
                if not math.isnan(dist[i]) and dist[i] < fib_short_lvl:
                    fib_pend_short = 0
                elif not math.isnan(dist[i]) and dist[i] >= fib_short_lvl and check_above(C[i], bull_ref) and di_bull:
                    hollow_buy[i] = True
                    hbuy_px[i] = HL2[i] if trigger_type == "hl2_live" else C[i]
                    fib_pend_short = 0
                else:
                    fib_pend_short -= 1
        elif fib_pend_short > 0:
            fib_pend_short = 0

    return {
        "any_buy": any_buy, "any_sell": any_sell,
        "buy_px": buy_px, "sell_px": sell_px,
        "hollow_buy": hollow_buy, "hollow_sell": hollow_sell,
        "hbuy_px": hbuy_px, "hsell_px": hsell_px,
        "wick_fakeouts": wick_fakeouts,
    }


def sim_exec(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=None, session="asian", fee_per_c_rt=2.50):
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_px = 0.0
    peak_usd = 0.0
    trades = []
    mult = pv * qty
    fee_rt = fee_per_c_rt * qty
    sl_pts = sl_usd / mult if sl_usd > 0 else None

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
                if entry_mode == "hollow":
                    if pos == 1 and sigs["hollow_sell"][i]:
                        ex_px = sigs["hsell_px"][i]
                        exited = True
                    elif pos == -1 and sigs["hollow_buy"][i]:
                        ex_px = sigs["hbuy_px"][i]
                        exited = True
                else:
                    if pos == 1 and sigs["any_sell"][i]:
                        ex_px = sigs["sell_px"][i]
                        exited = True
                    elif pos == -1 and sigs["any_buy"][i]:
                        ex_px = sigs["buy_px"][i]
                        exited = True
                if not exited and not in_sess:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                trades.append(pnl)
                pos = 0
                entry = sl_px = peak_usd = 0.0

        if in_sess and pos == 0:
            if entry_mode == "hollow":
                eb, es = sigs["hollow_buy"][i], sigs["hollow_sell"][i]
                epb, eps = sigs["hbuy_px"][i], sigs["hsell_px"][i]
            else:
                eb, es = sigs["any_buy"][i], sigs["any_sell"][i]
                epb, eps = sigs["buy_px"][i], sigs["sell_px"][i]

            if eb:
                pos = 1
                entry = epb
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
            elif es:
                pos = -1
                entry = eps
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
        if eq > pk: pk = eq
        if pk - eq > dd: dd = pk - eq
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
        ind_c = compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0)
        ind_hl2 = compute_indicators_hl2(bars, atr_len=10, entry_a=2.5, exit_a=3.0)

        modes = {
            "1_BarClose_Current":     generate_intrabar_signals(bars, ind_c,   "bar_close"),
            "2_HL2_Source_BarClose":  generate_intrabar_signals(bars, ind_hl2, "hl2_source"),
            "3_HL2_Live_MidCandle":   generate_intrabar_signals(bars, ind_c,   "hl2_live"),
            "4_Intrabar_ExactTouch":  generate_intrabar_signals(bars, ind_c,   "exact_touch"),
        }

        sym_out = {}
        for mname, sigs in modes.items():
            sym_out[mname] = {
                "wick_fakeouts_24h": sigs["wick_fakeouts"],
                "hollow_asian_NoTSL": sim_exec(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=None, session="asian"),
                "hollow_asian_TSL50": sim_exec(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session="asian"),
                "hollow_24h_TSL50":   sim_exec(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session="24h"),
                "label_asian_NoTSL":  sim_exec(bars, sigs, pv, qty=2, entry_mode="p3",     sl_usd=200.0, tsl=None, session="asian"),
            }
        out[sym] = sym_out

    p = REPORTS / "v3_barclose_vs_midcandle_results.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"Saved -> {p}\n")

    for sym, d in out.items():
        print(f"=== {sym} 5m | 2 Contracts | Hard SL $200 | $5/RT fee ===")
        for mname, res in d.items():
            print(f"\n  [{mname}] (24h label wick-fakeouts: {res['wick_fakeouts_24h']})")
            for k in ["hollow_asian_NoTSL", "hollow_asian_TSL50", "hollow_24h_TSL50", "label_asian_NoTSL"]:
                r = res[k]
                print(f"    {k:20s} | Trades: {r['trades']:3d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+9.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:7.2f}")
        print()


if __name__ == "__main__":
    main()
