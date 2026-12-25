#!/usr/bin/env python3
"""
Head-to-Head Backtest: Trend Target Ribbon [BOSWaves] vs UT Bot V3 (Hollow & Preset 3)
Instruments: MGC1! ($10/pt) & MNQ1! ($2/pt), 5m, Oct-Dec 2026
2 Contracts, Hard SL $200, $5/RT fee, Asian (08:00-14:30 SGT) & 24h
Also measures average entry lag/lead (bars) on matched trend swings!
"""
import json
import math
import datetime
from pathlib import Path
from backtest_v3_body_clearance import load_bars, compute_indicators, generate_signals, rma
from backtest_v3_hollow_vs_p3_tsl50_25_15 import sim_2c

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def compute_boswaves(bars, alma_len=34, alma_offset=0.85, alma_sigma=6.0, dev_len=34, dev_mult=0.65, slope_len=3, slope_min=0.08, atr_len=14):
    n = len(bars)
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]

    # Exact Pine ta.alma weights
    m = math.floor(alma_offset * (alma_len - 1))
    s = alma_len / alma_sigma
    weights = [math.exp(-((k - m) ** 2) / (2.0 * s * s)) for k in range(alma_len)]
    w_sum = sum(weights)

    alma = [math.nan] * n
    for i in range(alma_len - 1, n):
        acc = 0.0
        base = i - alma_len + 1
        for k in range(alma_len):
            acc += C[base + k] * weights[k]
        alma[i] = acc / w_sum

    # Population stdev matching Pine ta.stdev
    dev = [math.nan] * n
    for i in range(dev_len - 1, n):
        win = C[i - dev_len + 1:i + 1]
        mean = sum(win) / dev_len
        var = sum((x - mean) ** 2 for x in win) / dev_len
        dev[i] = math.sqrt(var)

    # Wilder ATR(14)
    tr = [0.0] * n
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = rma(tr, atr_len)

    trend = 0
    bull_flip = [False] * n
    bear_flip = [False] * n
    for i in range(max(alma_len, dev_len, atr_len) + slope_len, n):
        if math.isnan(alma[i]) or math.isnan(alma[i - slope_len]) or math.isnan(dev[i]) or math.isnan(atr[i]) or atr[i] <= 0:
            continue
        slope_score = (alma[i] - alma[i - slope_len]) / atr[i]
        upper_c = alma[i] + dev[i] * dev_mult
        lower_c = alma[i] - dev[i] * dev_mult
        bull_setup = slope_score > slope_min and C[i] > upper_c
        bear_setup = slope_score < -slope_min and C[i] < lower_c
        if trend != 1 and bull_setup:
            trend = 1
            bull_flip[i] = True
        elif trend != -1 and bear_setup:
            trend = -1
            bear_flip[i] = True

    return {
        "hollow_buy": bull_flip,
        "hollow_sell": bear_flip,
        "any_buy": bull_flip,
        "any_sell": bear_flip,
        "exit_long": bear_flip,
        "exit_short": bull_flip,
    }


def measure_lead_lag(bos_buy, bos_sell, ref_buy, ref_sell, max_window=15):
    """Negative = BOSWaves fired EARLIER than ref; Positive = BOSWaves fired LATER than ref."""
    diffs = []
    n = len(bos_buy)
    for i in range(n):
        if ref_buy[i]:
            for d in range(-max_window, max_window + 1):
                j = i + d
                if 0 <= j < n and bos_buy[j]:
                    diffs.append(d)
                    break
        elif ref_sell[i]:
            for d in range(-max_window, max_window + 1):
                j = i + d
                if 0 <= j < n and bos_sell[j]:
                    diffs.append(d)
                    break
    if not diffs:
        return None
    earlier = sum(1 for x in diffs if x < 0)
    same = sum(1 for x in diffs if x == 0)
    later = sum(1 for x in diffs if x > 0)
    return {
        "matched": len(diffs),
        "avg_bars_diff": round(sum(diffs) / len(diffs), 2),
        "bos_earlier_pct": round(100.0 * earlier / len(diffs), 1),
        "same_bar_pct": round(100.0 * same / len(diffs), 1),
        "bos_later_pct": round(100.0 * later / len(diffs), 1),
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

    out = {}
    for sym, cfg in datasets.items():
        bars = cfg["bars"]
        pv = cfg["pv"]
        t0 = datetime.datetime.fromtimestamp(bars[0][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        t1 = datetime.datetime.fromtimestamp(bars[-1][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")

        bos = compute_boswaves(bars)
        ind = compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0)
        utv3 = generate_signals(bars, ind, clearance_ratio=0.75, ichi_mode="both", di_filter=True, di_max_gap=3.0, confirm_win=5, preset="P3")

        lead_vs_hollow = measure_lead_lag(bos["any_buy"], bos["any_sell"], utv3["hollow_buy"], utv3["hollow_sell"])
        lead_vs_p3 = measure_lead_lag(bos["any_buy"], bos["any_sell"], utv3["any_buy"], utv3["any_sell"])

        sym_out = {
            "range": f"{t0} to {t1}",
            "bars": len(bars),
            "bos_total_flips": sum(bos["any_buy"]) + sum(bos["any_sell"]),
            "utv3_hollow_total": sum(utv3["hollow_buy"]) + sum(utv3["hollow_sell"]),
            "utv3_p3_total": sum(utv3["any_buy"]) + sum(utv3["any_sell"]),
            "timing_bos_vs_utv3_hollow": lead_vs_hollow,
            "timing_bos_vs_utv3_p3": lead_vs_p3,
            "results": {},
        }
        for sess in ["asian", "24h"]:
            sym_out["results"][sess] = {
                "BOSWaves_NoTSL_SL200":      sim_2c(bars, bos,  pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=None, session=sess),
                "UTv3_Hollow_NoTSL_SL200":   sim_2c(bars, utv3, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=None, session=sess),
                "BOSWaves_TSL_50_25_15":     sim_2c(bars, bos,  pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
                "UTv3_Hollow_TSL_50_25_15":  sim_2c(bars, utv3, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
            }
        out[sym] = sym_out

    p = REPORTS / "boswaves_vs_utbot_v3_results.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"Saved -> {p}\n")

    for sym, d in out.items():
        print(f"=== {sym} 5m | {d['range']} ({d['bars']} bars) | 2c | SL $200 | $5/RT ===")
        print(f"  Signals (24h): BOSWaves={d['bos_total_flips']} | UTv3 Hollow={d['utv3_hollow_total']} | UTv3 P3={d['utv3_p3_total']}")
        print(f"  Timing BOSWaves vs UTv3 Hollow: {d['timing_bos_vs_utv3_hollow']}")
        print(f"  Timing BOSWaves vs UTv3 P3    : {d['timing_bos_vs_utv3_p3']}")
        for sess in ["asian", "24h"]:
            print(f"\n  [{sess.upper()}]")
            for name, r in d["results"][sess].items():
                print(f"    {name:26s} | Trades: {r['trades']:3d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+9.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:7.2f} | ROI($50k): {r['roi_50k_pct']:+6.2f}%")
        print()


if __name__ == "__main__":
    main()
