#!/usr/bin/env python3
"""
Backtest Grid: PMax Trend [V1] (ZLEMA 10, ATR 10, Mult 1.5, hl2, 3/4 Body Clearance)
Testing Auto TSL + Hard Take Profit combinations on MGC1! and MNQ1! (5m, Oct-Dec 2026)
Execution: 2 Contracts, Hard SL $150 & $200, $5.00 RT fee ($2.50 x 2)
Conservative OHLC order: SL/TSL checked before Hard TP on same bar.
"""
import datetime
import json
import math
from collections import defaultdict

from backtest_pmax_propfirm_grid import (
    ATR_LEN,
    MA_LEN,
    REPORTS,
    SGT,
    compute_pmax_v1_signals,
    is_asian_sgt,
    load_bars,
    rma,
    zlema,
)

TSL_PROFILES = [
    ("No TSL", None),
    ("50/25/15", (50.0, 25.0, 15.0)),
    ("75/25/15", (75.0, 25.0, 15.0)),
    ("100/50/25", (100.0, 50.0, 25.0)),
    ("150/75/25", (150.0, 75.0, 25.0)),
]

TP_LEVELS = [0.0, 120.0, 150.0, 200.0, 250.0, 300.0, 400.0]
SL_LEVELS = [150.0, 200.0]


def simulate_tsl_tp(
    bars,
    asian_flags,
    sig,
    pv,
    qty=2,
    sl_usd=200.0,
    tp_usd=0.0,
    tsl=None,
    session="asian",
    side_filter="both",
    fee_per_c_rt=2.50,
):
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_px = 0.0
    tp_px = 0.0
    peak_usd = 0.0

    trades = []
    daily_pnl = defaultdict(float)
    tp_hits = 0
    tsl_hits = 0
    sl_hits = 0
    tsl_armed = False

    mult = pv * qty
    fee_rt = fee_per_c_rt * qty
    sl_pts = (sl_usd / mult) if sl_usd > 0 else None
    tp_pts = (tp_usd / mult) if tp_usd > 0 else None

    buy_arr = sig["buy"]
    sell_arr = sig["sell"]
    ex_long_arr = sig["exit_long"]
    ex_short_arr = sig["exit_short"]
    use_asian = session == "asian"

    for i in range(1, n):
        ts, o, h, l, c = bars[i]
        in_sess = asian_flags[i] if use_asian else True

        if pos != 0:
            exited = False
            ex_px = c

            # 1. Conservative: check current SL / TSL first
            if pos == 1 and sl_px > 0.0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
                if tsl_armed:
                    tsl_hits += 1
                else:
                    sl_hits += 1
            elif pos == -1 and sl_px > 0.0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True
                if tsl_armed:
                    tsl_hits += 1
                else:
                    sl_hits += 1

            # 2. Check Hard TP (limit order fills at tp_px)
            if not exited and tp_px > 0.0:
                if pos == 1 and h >= tp_px:
                    ex_px = max(o, tp_px) if o > tp_px else tp_px
                    exited = True
                    tp_hits += 1
                elif pos == -1 and l <= tp_px:
                    ex_px = min(o, tp_px) if o < tp_px else tp_px
                    exited = True
                    tp_hits += 1

            # 3. Update TSL watermark for next bar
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
                    if pos == 1 and new_sl > sl_px:
                        sl_px = new_sl
                        tsl_armed = True
                    elif pos == -1 and (sl_px == 0.0 or new_sl < sl_px):
                        sl_px = new_sl
                        tsl_armed = True

            # 4. Opposite signal or session end
            if not exited:
                sig_ex = (pos == 1 and ex_long_arr[i]) or (pos == -1 and ex_short_arr[i])
                if sig_ex or not in_sess:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                trades.append(pnl)
                day_sgt = datetime.datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d")
                daily_pnl[day_sgt] += pnl
                pos = 0
                entry = 0.0
                sl_px = 0.0
                tp_px = 0.0
                peak_usd = 0.0
                tsl_armed = False

        if in_sess and pos == 0:
            if buy_arr[i] and side_filter in ("buy", "both"):
                pos = 1
                entry = c
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                tp_px = (entry + tp_pts) if tp_pts else 0.0
                peak_usd = 0.0
                tsl_armed = False
            elif sell_arr[i] and side_filter in ("sell", "both"):
                pos = -1
                entry = c
                sl_px = (entry + sl_pts) if sl_pts else 0.0
                tp_px = (entry - tp_pts) if tp_pts else 0.0
                peak_usd = 0.0
                tsl_armed = False

    total = sum(trades)
    wins = sum(1 for x in trades if x > 0.0)
    gw = sum(x for x in trades if x > 0.0)
    gl = abs(sum(x for x in trades if x < 0.0))
    pf = round(gw / gl, 2) if gl > 0.0 else (99.0 if gw > 0.0 else 0.0)

    eq = 0.0
    pk = 0.0
    dd = 0.0
    for x in trades:
        eq += x
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq

    worst_day = min(daily_pnl.values()) if daily_pnl else 0.0
    prop_safe = (dd <= 2000.0) and (worst_day >= -1000.0)
    ret_dd = round(total / dd, 2) if dd > 0.0 else (99.0 if total > 0.0 else 0.0)

    return {
        "trades": len(trades),
        "win_rate": round(100.0 * wins / len(trades), 1) if trades else 0.0,
        "net_pnl": round(total, 2),
        "roi_50k_pct": round(100.0 * total / 50000.0, 2),
        "pf": pf,
        "max_dd": round(dd, 2),
        "worst_day": round(worst_day, 2),
        "ret_to_dd": ret_dd,
        "prop_safe": prop_safe,
        "tp_hits": tp_hits,
        "tsl_hits": tsl_hits,
        "sl_hits": sl_hits,
    }


def main():
    datasets = {
        "MGC1!": {
            "pv": 10.0,
            "files": ["bars_mgc_5m_oct_dec26.json", "mgc1_5m_oct_dec19_2026.json"],
            "sides": ["both", "sell"],
        },
        "MNQ1!": {
            "pv": 2.0,
            "files": ["bars_mnq_5m_oct_dec26.json", "tv_max_MNQ1_5m.json"],
            "sides": ["both"],
        },
    }

    out = {"meta": {"settings": "PMax V1 ZLEMA(10), ATR(10), Mult=1.5, hl2, 3/4 Body, 2c, $5 RT"}, "results": {}}

    for sym, cfg in datasets.items():
        bars = load_bars(cfg["files"])
        asian_flags = [is_asian_sgt(b[0]) for b in bars]
        O = [b[1] for b in bars]
        H = [b[2] for b in bars]
        L = [b[3] for b in bars]
        C = [b[4] for b in bars]
        hl2 = [(H[i] + L[i]) * 0.5 for i in range(len(bars))]
        tr = [H[0] - L[0]]
        for i in range(1, len(bars)):
            tr.append(max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1])))
        atr = rma(tr, ATR_LEN)
        mavg = zlema(hl2, MA_LEN)
        sig = compute_pmax_v1_signals(O, C, mavg, atr, 1.5)

        out["results"][sym] = {}
        for side in cfg["sides"]:
            out["results"][sym][side] = {}
            for sess in ("asian", "24h"):
                rows = []
                for sl_usd in SL_LEVELS:
                    for tsl_name, tsl_tuple in TSL_PROFILES:
                        for tp_usd in TP_LEVELS:
                            # Skip redundant/invalid combos where Hard TP > 0 and <= TSL Trigger
                            if tsl_tuple is not None and tp_usd > 0 and tp_usd <= tsl_tuple[0]:
                                continue
                            r = simulate_tsl_tp(
                                bars,
                                asian_flags,
                                sig,
                                pv=cfg["pv"],
                                qty=2,
                                sl_usd=sl_usd,
                                tp_usd=tp_usd,
                                tsl=tsl_tuple,
                                session=sess,
                                side_filter=side,
                            )
                            r["sl_usd"] = int(sl_usd)
                            r["tsl"] = tsl_name
                            r["tp_usd"] = int(tp_usd) if tp_usd > 0 else "OFF"
                            rows.append(r)
                rows.sort(key=lambda x: x["net_pnl"], reverse=True)
                out["results"][sym][side][sess] = rows

    out_path = REPORTS / "pmax_tsl_hardtp_grid_results.json"
    out_path.write_text(json.dumps(out, indent=2))

    # Print crisp summary tables
    for sym in out["results"]:
        for side in out["results"][sym]:
            for sess in ("asian", "24h"):
                rows = out["results"][sym][side][sess]
                safe = [r for r in rows if r["prop_safe"]]
                print(f"\n=== {sym} | side={side.upper()} | session={sess.upper()} (Top 6 Prop-Safe / Overall) ===")
                top = (safe[:6] if safe else rows[:6])
                for r in top:
                    print(
                        f"  SL=${r['sl_usd']:<3} | TSL={r['tsl']:<9} | TP={str(r['tp_usd']):<4} | "
                        f"Net=${r['net_pnl']:>8.0f} | WR={r['win_rate']:>5.1f}% | PF={r['pf']:>4.2f} | "
                        f"DD=${r['max_dd']:>6.0f} | WDay=${r['worst_day']:>6.0f} | Ret/DD={r['ret_to_dd']:>5.2f} | "
                        f"Safe={r['prop_safe']} | TP#={r['tp_hits']} TSL#={r['tsl_hits']} SL#={r['sl_hits']}"
                    )
                # Also print best TSL+TP combo specifically (both active)
                both_on = [r for r in rows if r["tsl"] != "No TSL" and r["tp_usd"] != "OFF"]
                if both_on:
                    b = both_on[0]
                    print(
                        f"  [Best TSL+TP Combined] SL=${b['sl_usd']} | TSL={b['tsl']} | TP=${b['tp_usd']} | "
                        f"Net=${b['net_pnl']:.0f} | WR={b['win_rate']}% | PF={b['pf']} | DD=${b['max_dd']:.0f} | Safe={b['prop_safe']}"
                    )


if __name__ == "__main__":
    main()
