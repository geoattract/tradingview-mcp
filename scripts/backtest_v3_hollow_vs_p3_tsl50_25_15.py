#!/usr/bin/env python3
"""
Head-to-Head ROI Backtest (Oct-Dec 2026, 5m MGC1! & MNQ1!):
  1) Hollow Entry (exact live TV V3 settings: Preset 3, Both Tenkan+Kijun, 3/4 Body, DI Gap=3, Win=5)
  2) Preset 3 Color/Grey Entry (All Buy/Sell)
  Both with 2 Contracts, Hard SL $200, Auto TSL 50/25/15 (plus No-TSL baseline for comparison).
"""
import json
import math
import datetime
from pathlib import Path
from backtest_v3_body_clearance import load_bars, compute_indicators, generate_signals, is_asian_sgt

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def sim_2c(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session="asian", fee_per_c_rt=2.50):
    """
    entry_mode:
      'hollow' -> enter/reverse on hollow_buy (△) / hollow_sell (▽)
      'p3_all' -> enter/reverse on any_buy / any_sell (and exit on exit_long / exit_short)
    """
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

        # 1) Manage open position
        if pos != 0:
            exited = False
            ex_px = c
            # Intrabar SL / TSL check
            if pos == 1 and sl_px > 0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
            elif pos == -1 and sl_px > 0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True

            # Update stepped monotonic TSL on favorable excursion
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
                    if pos == 1:
                        sl_px = max(sl_px, new_sl)
                    else:
                        sl_px = min(sl_px, new_sl) if sl_px > 0 else new_sl

            # Signal exit or session close
            if not exited:
                if entry_mode == "hollow":
                    sig_exit = (pos == 1 and sigs["hollow_sell"][i]) or (pos == -1 and sigs["hollow_buy"][i])
                else:
                    sig_exit = (pos == 1 and (sigs["any_sell"][i] or sigs["exit_long"][i])) or \
                               (pos == -1 and (sigs["any_buy"][i] or sigs["exit_short"][i]))
                if sig_exit or not in_sess:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                trades.append(pnl)
                pos = 0
                entry = 0.0
                sl_px = 0.0
                peak_usd = 0.0

        # 2) New entries
        if in_sess and pos == 0:
            if entry_mode == "hollow":
                eb = sigs["hollow_buy"][i]
                es = sigs["hollow_sell"][i]
            else:
                eb = sigs["any_buy"][i]
                es = sigs["any_sell"][i]

            if eb:
                pos = 1
                entry = c
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
            elif es:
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
    avg = total / len(trades) if trades else 0.0
    # ROI on $50,000 prop/margin base (and Return/MaxDD ratio)
    roi_50k = round(100.0 * total / 50000.0, 2)
    ret_dd = round(total / dd, 2) if dd > 0 else 0.0
    return {
        "trades": len(trades),
        "win_rate": round(100.0 * wins / len(trades), 1) if trades else 0.0,
        "net_pnl": round(total, 2),
        "avg_trade": round(avg, 2),
        "pf": pf,
        "max_dd": round(dd, 2),
        "roi_50k_pct": roi_50k,
        "ret_to_dd": ret_dd,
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
        ind = compute_indicators(bars, atr_len=10, entry_a=2.5, exit_a=3.0)
        # Exact live TV settings from rAXDzp:
        # Preset 3, Both Tenkan+Kijun, 3/4 Body (0.75), DI Filter ON, Max DI Gap=3.0, Confirm Win=5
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
            sym_out["results"][sess] = {
                "Hollow_TSL_50_25_15": sim_2c(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
                "Preset3_TSL_50_25_15": sim_2c(bars, sigs, pv, qty=2, entry_mode="p3_all", sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
                "Hollow_NoTSL_SL200": sim_2c(bars, sigs, pv, qty=2, entry_mode="hollow", sl_usd=200.0, tsl=None, session=sess),
                "Preset3_NoTSL_SL200": sim_2c(bars, sigs, pv, qty=2, entry_mode="p3_all", sl_usd=200.0, tsl=None, session=sess),
            }
        out[sym] = sym_out

    p = REPORTS / "v3_hollow_vs_p3_tsl50_25_15_results.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"Saved -> {p}\n")

    for sym, d in out.items():
        print(f"=== {sym} 5m | {d['range']} ({d['bars']} bars) | 2 Contracts | Hard SL $200 | $5/RT fee ===")
        for sess in ["asian", "24h"]:
            print(f"\n  [{sess.upper()}]")
            for name, r in d["results"][sess].items():
                print(f"    {name:24s} | Trades: {r['trades']:3d} | WR: {r['win_rate']:5.1f}% | Net: ${r['net_pnl']:+9.2f} | Avg: ${r['avg_trade']:+6.2f} | PF: {r['pf']:4.2f} | MaxDD: ${r['max_dd']:7.2f} | ROI($50k): {r['roi_50k_pct']:+6.2f}%")
        print()


if __name__ == "__main__":
    main()
