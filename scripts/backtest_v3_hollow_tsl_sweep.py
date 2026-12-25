#!/usr/bin/env python3
"""
Sweep TSL settings (50/25/15, 75/25/15, 100/50/25, 150/75/25, No TSL)
on V3 Hollow Entry (exact live TV settings: Preset 3, Both Tenkan+Kijun,
3/4 Body, DI Gap=3, Win=5, 2 Contracts, Hard SL $200, $5/RT fee).
"""
import json
import datetime
from pathlib import Path
from backtest_v3_body_clearance import load_bars, compute_indicators, generate_signals
from backtest_v3_hollow_vs_p3_tsl50_25_15 import sim_2c

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"

TSL_GRID = [
    ("TSL_50_25_15",  (50.0, 25.0, 15.0)),
    ("TSL_75_25_15",  (75.0, 25.0, 15.0)),
    ("TSL_100_50_25", (100.0, 50.0, 25.0)),
    ("TSL_150_75_25", (150.0, 75.0, 25.0)),
    ("No_TSL_SL200",  None),
]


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
        ind = compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0)
        sigs = generate_signals(
            bars, ind,
            clearance_ratio=0.75,
            ichi_mode="both",
            di_filter=True,
            di_max_gap=3.0,
            confirm_win=5,
            preset="P3",
        )
        sym_out = {"range": f"{t0} to {t1}", "bars": len(bars), "results": {}}
        for sess in ["asian", "24h"]:
            sym_out["results"][sess] = {}
            for label, tsl in TSL_GRID:
                sym_out["results"][sess][label] = sim_2c(
                    bars, sigs, pv, qty=2, entry_mode="hollow",
                    sl_usd=200.0, tsl=tsl, session=sess, fee_per_c_rt=2.50,
                )
        out[sym] = sym_out

    p = REPORTS / "v3_hollow_tsl_sweep_results.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"Saved -> {p}\n")

    for sym, d in out.items():
        print(f"=== {sym} 5m V3 Hollow Entry | {d['range']} ({d['bars']} bars) | 2c | SL $200 | $5/RT ===")
        for sess in ["asian", "24h"]:
            print(f"\n  [{sess.upper()}]")
            for label, r in d["results"][sess].items():
                print(f"    {label:16s} | Trades: {r['trades']:3d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+9.2f} | Avg: ${r['avg_trade']:+6.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:7.2f} | ROI($50k): {r['roi_50k_pct']:+6.2f}%")
        print()


if __name__ == "__main__":
    main()
