#!/usr/bin/env python3
"""
MNQ1! 5m Scale-Out (Partial TP) & Breakeven (+1 Tick) Backtest.

Dataset: Merged `reports/bars_mnq_5m_oct_dec26.json` + `reports/tv_max_MNQ1_5m.json`
         (14,364 bars, Oct 5 -> Dec 16 2026).

Exact UT Bot V2.1 Pine Script parity:
  - Entry a=2.5, Exit a=3.0, ATR c=10 (Wilder RMA)
  - Ichimoku Tenkan 9 / Kijun 26 (Preset 4)
  - Hollow Arrow Fibo TP: 78.6% (+1.43) / 23.6% (-1.32), In-Profit ON, On Bar Close

Instrument Specs (MNQ1!):
  - Point value: $2.00 / pt per contract
  - Tick size:   0.25 pt ($0.50 / tick per contract)
  - IBKR RT Fee: $2.66 per contract
"""

import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
PV = 2.0
TICK = 0.25
FEE_PER_CT = 2.66


def load_bars_mnq():
    b1 = json.load(open("reports/bars_mnq_5m_oct_dec26.json"))
    b2 = json.load(open("reports/tv_max_MNQ1_5m.json"))["bars"]
    merged = {b[0]: (b[0], b[1], b[2], b[3], b[4]) for b in b1}
    for b in b2:
        merged[b["time"]] = (b["time"], b["open"], b["high"], b["low"], b["close"])
    return [merged[k] for k in sorted(merged.keys())]


def is_asian_sgt(ts):
    dt = datetime.fromtimestamp(ts, tz=SGT)
    hm = dt.hour * 60 + dt.minute
    return 8 * 60 <= hm < 14 * 60 + 30


def compute_ind(bars, use_tk=True, a_entry=2.5, a_exit=3.0, atr_len=10, tk_len=9, kj_len=26):
    n = len(bars)
    ts = [b[0] for b in bars]
    op = [b[1] for b in bars]
    hi = [b[2] for b in bars]
    lo = [b[3] for b in bars]
    cl = [b[4] for b in bars]

    tr = [hi[0] - lo[0]] + [
        max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
        for i in range(1, n)
    ]
    atr = [None] * n
    atr[atr_len - 1] = sum(tr[:atr_len]) / atr_len
    for i in range(atr_len, n):
        atr[i] = (atr[i - 1] * (atr_len - 1) + tr[i]) / atr_len

    entry_stop = [None] * n
    exit_stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        nle, nlx = a_entry * atr[i], a_exit * atr[i]
        if i == 0 or entry_stop[i - 1] is None:
            entry_stop[i], exit_stop[i] = cl[i] - nle, cl[i] - nlx
        else:
            ps = entry_stop[i - 1]
            if cl[i] > ps and cl[i - 1] > ps:
                entry_stop[i] = max(ps, cl[i] - nle)
            elif cl[i] < ps and cl[i - 1] < ps:
                entry_stop[i] = min(ps, cl[i] + nle)
            elif cl[i] > ps:
                entry_stop[i] = cl[i] - nle
            else:
                entry_stop[i] = cl[i] + nle

            pe = exit_stop[i - 1]
            if cl[i] > pe and cl[i - 1] > pe:
                exit_stop[i] = max(pe, cl[i] - nlx)
            elif cl[i] < pe and cl[i - 1] < pe:
                exit_stop[i] = min(pe, cl[i] + nlx)
            elif cl[i] > pe:
                exit_stop[i] = cl[i] - nlx
            else:
                exit_stop[i] = cl[i] + nlx

    tenkan = [None] * n
    kijun = [None] * n
    for i in range(n):
        if i >= tk_len - 1:
            tenkan[i] = 0.5 * (max(hi[i - tk_len + 1 : i + 1]) + min(lo[i - tk_len + 1 : i + 1]))
        if i >= kj_len - 1:
            kijun[i] = 0.5 * (max(hi[i - kj_len + 1 : i + 1]) + min(lo[i - kj_len + 1 : i + 1]))

    dist = [
        (cl[i] - entry_stop[i]) / atr[i] if (atr[i] and entry_stop[i] is not None) else None
        for i in range(n)
    ]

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

        if not use_tk:
            buy_sig[i] = raw_buy[i]
            sell_sig[i] = raw_sell[i]
        else:
            tk_bull = tenkan[i] is not None and kijun[i] is not None and tenkan[i] > kijun[i]
            tk_bear = tenkan[i] is not None and kijun[i] is not None and tenkan[i] < kijun[i]
            buy_sig[i] = raw_buy[i] and tk_bull
            sell_sig[i] = raw_sell[i] and tk_bear

    days = [datetime.fromtimestamp(t, tz=SGT).strftime("%Y-%m-%d") for t in ts]
    asian_mask = [is_asian_sgt(t) for t in ts]

    return {
        "n": n, "ts": ts, "days": days, "asian_mask": asian_mask,
        "op": op, "hi": hi, "lo": lo, "cl": cl,
        "atr": atr, "entry_stop": entry_stop, "dist": dist,
        "raw_buy": raw_buy, "raw_sell": raw_sell,
        "exit_long": exit_long, "exit_short": exit_short,
        "buy_sig": buy_sig, "sell_sig": sell_sig,
    }


def run_sim(
    ind,
    qty=1,
    sl_usd=150.0,
    partial_qty=0,
    trigger_usd=None,
    asian_only=True,
    hollow_tp=True,
    in_profit=True,
    fib_long=1.43,
    fib_short=-1.32,
):
    n = ind["n"]
    days = ind["days"]
    asian_mask = ind["asian_mask"]
    op, hi, lo, cl = ind["op"], ind["hi"], ind["lo"], ind["cl"]
    dist = ind["dist"]
    buy_sig, sell_sig = ind["buy_sig"], ind["sell_sig"]
    raw_buy, raw_sell = ind["raw_buy"], ind["raw_sell"]
    exit_long, exit_short = ind["exit_long"], ind["exit_short"]

    sl_pts = sl_usd / (PV * qty)
    trig_pts = (trigger_usd / (PV * qty)) if trigger_usd is not None else None

    pos = 0
    entry_px = 0.0
    entry_bar = -1
    triggered = False
    rem_qty = 0
    realized_pnl = 0.0
    partial_day = None
    same_bar_be_flag = False

    trades = []
    cashflows = []  # (day, pnl) in chronological order for accurate equity curve & daily PnL

    for i in range(1, n):
        if pos != 0:
            exited = False
            ex_px = cl[i]
            reason = ""
            same_bar_be_flag = False

            sl_px = (entry_px - sl_pts) if pos == 1 else (entry_px + sl_pts)
            be_px = entry_px + TICK * pos

            if not triggered:
                hit_sl = (lo[i] <= sl_px) if pos == 1 else (hi[i] >= sl_px)
                hit_trig = False
                trig_px = None
                if trig_pts is not None:
                    trig_px = (entry_px + trig_pts) if pos == 1 else (entry_px - trig_pts)
                    hit_trig = (hi[i] >= trig_px) if pos == 1 else (lo[i] <= trig_px)

                # Conservative intrabar ordering: if BOTH Hard SL and Trigger hit on same bar,
                # assume worst-case: Hard SL hits first.
                if hit_sl:
                    exited, ex_px, reason = True, sl_px, "SL"
                elif hit_trig:
                    triggered = True
                    if partial_qty > 0:
                        fill_px = max(op[i], trig_px) if pos == 1 else min(op[i], trig_px)
                        partial_pnl = (fill_px - entry_px) * pos * PV * partial_qty - FEE_PER_CT * partial_qty
                        realized_pnl += partial_pnl
                        rem_qty = qty - partial_qty
                        partial_day = days[i]
                        cashflows.append((partial_day, partial_pnl))

                    # On the exact bar Trigger fires, if bar closes back across be_px,
                    # assume BE stop-out on that bar; otherwise BE stop is active from next bar.
                    if (pos == 1 and cl[i] <= be_px) or (pos == -1 and cl[i] >= be_px):
                        exited, ex_px, reason = True, be_px, "BE"
                        same_bar_be_flag = True
            else:
                # Trigger already armed on a prior bar -> BE stop is active intrabar
                hit_be = (lo[i] <= be_px) if pos == 1 else (hi[i] >= be_px)
                if hit_be:
                    exited, ex_px, reason = True, be_px, "BE"

            # Bar-close flip / 3.0x exit trail
            if not exited:
                if pos == 1 and (raw_sell[i] or exit_long[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"
                elif pos == -1 and (raw_buy[i] or exit_short[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"

            # Bar-close Hollow Arrow Fibo TP (when enabled)
            if not exited and hollow_tp and dist[i] is not None and dist[i - 1] is not None:
                if pos == 1 and dist[i - 1] > fib_long and dist[i] <= fib_long:
                    if (not in_profit) or (cl[i] > entry_px):
                        exited, ex_px, reason = True, cl[i], "FIBO_PT"
                elif pos == -1 and dist[i - 1] < fib_short and dist[i] >= fib_short:
                    if (not in_profit) or (cl[i] < entry_px):
                        exited, ex_px, reason = True, cl[i], "FIBO_PT"

            if exited:
                rem_pnl = (ex_px - entry_px) * pos * PV * rem_qty - FEE_PER_CT * rem_qty
                cashflows.append((days[i], rem_pnl))
                total_pnl = realized_pnl + rem_pnl
                trades.append({
                    "pnl": total_pnl,
                    "day": days[i],
                    "reason": reason,
                    "triggered": triggered,
                    "same_bar_be": same_bar_be_flag,
                    "bars": i - entry_bar,
                })
                pos = 0
                triggered = False
                rem_qty = 0
                realized_pnl = 0.0
                partial_day = None

        # New entry on bar close (only when flat)
        if pos == 0:
            if asian_only and not asian_mask[i]:
                continue
            if buy_sig[i]:
                pos, entry_px, entry_bar = 1, cl[i], i
                triggered, rem_qty, realized_pnl, partial_day = False, qty, 0.0, None
            elif sell_sig[i]:
                pos, entry_px, entry_bar = -1, cl[i], i
                triggered, rem_qty, realized_pnl, partial_day = False, qty, 0.0, None

    return summarize(trades, cashflows)


def summarize(trades, cashflows):
    n = len(trades)
    if n == 0:
        return {
            "n": 0, "net": 0.0, "pf": 0.0, "wr": 0.0, "mdd": 0.0, "wday": 0.0,
            "ftmo_pass": True, "trig_n": 0, "trig_pct": 0.0,
            "be_n": 0, "be_whipsaw_pct": 0.0, "same_bar_be_n": 0,
            "sl_n": 0, "flip_n": 0, "fibo_n": 0,
        }

    net = sum(t["pnl"] for t in trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.0
    wr = len(wins) / n * 100.0

    # Equity curve & MDD across chronological realized cashflows
    eq = peak = mdd = 0.0
    daily = {}
    for day, cf in cashflows:
        eq += cf
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
        daily[day] = daily.get(day, 0.0) + cf
    wday = min(daily.values()) if daily else 0.0

    ftmo_pass = (mdd < 3000.0) and (wday > -1000.0)

    trig_n = sum(1 for t in trades if t["triggered"])
    trig_pct = trig_n / n * 100.0
    be_n = sum(1 for t in trades if t["triggered"] and t["reason"] == "BE")
    be_whipsaw_pct = (be_n / trig_n * 100.0) if trig_n > 0 else 0.0
    same_bar_be_n = sum(1 for t in trades if t["same_bar_be"])
    sl_n = sum(1 for t in trades if t["reason"] == "SL")
    flip_n = sum(1 for t in trades if t["reason"] == "FLIP")
    fibo_n = sum(1 for t in trades if t["reason"] == "FIBO_PT")

    return {
        "n": n,
        "net": round(net, 1),
        "pf": round(pf, 2),
        "wr": round(wr, 1),
        "mdd": round(mdd, 1),
        "wday": round(wday, 1),
        "ftmo_pass": ftmo_pass,
        "trig_n": trig_n,
        "trig_pct": round(trig_pct, 1),
        "be_n": be_n,
        "be_whipsaw_pct": round(be_whipsaw_pct, 1),
        "same_bar_be_n": same_bar_be_n,
        "sl_n": sl_n,
        "flip_n": flip_n,
        "fibo_n": fibo_n,
    }


def main():
    bars = load_bars_mnq()
    print(f"Loaded {len(bars)} MNQ1! 5m bars.")
    first_dt = datetime.fromtimestamp(bars[0][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    last_dt = datetime.fromtimestamp(bars[-1][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"Range: {first_dt} -> {last_dt}")

    ind_p4 = compute_ind(bars, use_tk=True)
    ind_p3 = compute_ind(bars, use_tk=False)

    # Sanity check against known exact baselines
    sc_no_tp = run_sim(ind_p4, qty=1, sl_usd=150.0, partial_qty=0, trigger_usd=None, asian_only=True, hollow_tp=False)
    sc_with_tp = run_sim(ind_p4, qty=1, sl_usd=150.0, partial_qty=0, trigger_usd=None, asian_only=True, hollow_tp=True)
    print(f"\n[SANITY CHECK] Preset 4 1x $150 SL Asian (No Hollow TP):   Net = ${sc_no_tp['net']:+.1f} (expected +$2581.2) | N={sc_no_tp['n']} PF={sc_no_tp['pf']} WR={sc_no_tp['wr']}% MDD=${sc_no_tp['mdd']} WDay=${sc_no_tp['wday']}")
    print(f"[SANITY CHECK] Preset 4 1x $150 SL Asian (With Hollow TP): Net = ${sc_with_tp['net']:+.1f} (expected +$2818.2) | N={sc_with_tp['n']} PF={sc_with_tp['pf']} WR={sc_with_tp['wr']}% MDD=${sc_with_tp['mdd']} WDay=${sc_with_tp['wday']}")
    assert abs(sc_no_tp["net"] - 2581.2) < 0.11, f"Sanity check failed (No TP): {sc_no_tp['net']}"
    assert abs(sc_with_tp["net"] - 2818.2) < 0.11, f"Sanity check failed (With TP): {sc_with_tp['net']}"
    print("[SANITY CHECK PASSED 100.0% EXACT PARITY]\n")

    sessions = [
        ("Asian (08:00-14:30 SGT)", True),
        ("24h (All Sessions)", False),
    ]

    presets = [
        ("P4_HollowTP", "Preset 4 (Asia Core + TK) + Hollow Arrow TP", ind_p4, True),
        ("P4_NoHollowTP", "Preset 4 (Asia Core + TK) Plain Flip", ind_p4, False),
        ("P3_HollowTP", "Preset 3 (Asia Core, No TK) + Hollow Arrow TP", ind_p3, True),
    ]

    sizing_configs = [
        ("1x_SL150_p0", "1x MNQ, $150 SL, partial=0 (BE-only)", 1, 150.0, 0),
        ("2x_SL150_p1", "2x MNQ, $150 SL, partial=1", 2, 150.0, 1),
        ("2x_SL200_p1", "2x MNQ, $200 SL, partial=1", 2, 200.0, 1),
        ("2x_SL300_p1", "2x MNQ, $300 SL, partial=1", 2, 300.0, 1),
        ("3x_SL150_p1", "3x MNQ, $150 SL, partial=1", 3, 150.0, 1),
        ("3x_SL225_p1", "3x MNQ, $225 SL, partial=1", 3, 225.0, 1),
        ("3x_SL300_p1", "3x MNQ, $300 SL, partial=1", 3, 300.0, 1),
        ("3x_SL300_p2", "3x MNQ, $300 SL, partial=2", 3, 300.0, 2),
    ]

    triggers = [None, 50.0, 75.0, 100.0, 150.0, 200.0, 250.0, 300.0]

    results = {
        "meta": {
            "instrument": "MNQ1!",
            "timeframe": "5m",
            "bars": len(bars),
            "range_utc": f"{first_dt} -> {last_dt}",
            "point_value": PV,
            "tick_size": TICK,
            "ibkr_rt_fee_per_contract": FEE_PER_CT,
            "ftmo_rules": {"mdd_lt": 3000.0, "wday_gt": -1000.0},
            "sanity_check": {
                "p4_asian_1x_no_hollow_tp": sc_no_tp,
                "p4_asian_1x_with_hollow_tp": sc_with_tp,
            },
        },
        "rows": [],
    }

    for sess_label, asian_only in sessions:
        for preset_id, preset_label, ind, hollow_tp in presets:
            for cfg_id, cfg_label, qty, sl_usd, partial_qty in sizing_configs:
                base_net = None
                for trig in triggers:
                    r = run_sim(
                        ind,
                        qty=qty,
                        sl_usd=sl_usd,
                        partial_qty=partial_qty,
                        trigger_usd=trig,
                        asian_only=asian_only,
                        hollow_tp=hollow_tp,
                    )
                    if trig is None:
                        base_net = r["net"]
                    row = {
                        "session": sess_label,
                        "asian_only": asian_only,
                        "preset_id": preset_id,
                        "preset": preset_label,
                        "config_id": cfg_id,
                        "config": cfg_label,
                        "qty": qty,
                        "sl_usd": sl_usd,
                        "partial_qty": partial_qty,
                        "trigger_usd": trig,
                        "trigger_label": "Baseline (Off)" if trig is None else f"${int(trig)}",
                        "delta_vs_baseline": round(r["net"] - base_net, 1),
                        **r,
                    }
                    results["rows"].append(row)

    out_path = "reports/mnq1_5m_partial_tp_be_results.json"
    with open(out_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"Saved {len(results['rows'])} simulation rows to {out_path}")

    # Print structured summary tables
    for sess_label, _ in sessions:
        print("\n" + "=" * 128)
        print(f"SESSION: {sess_label}")
        print("=" * 128)
        for preset_id, preset_label, _, _ in presets:
            print(f"\n--- {preset_label} [{sess_label}] ---")
            for cfg_id, cfg_label, _, _, _ in sizing_configs:
                subset = [
                    x for x in results["rows"]
                    if x["session"] == sess_label and x["preset_id"] == preset_id and x["config_id"] == cfg_id
                ]
                print(f"\n  Config: {cfg_label}")
                print(f"  {'Trigger':<14} | {'N':>4} | {'Net $':>9} | {'dBase':>8} | {'PF':>5} | {'WR%':>5} | {'MDD $':>8} | {'WDay $':>8} | {'FTMO':>4} | {'Trig%':>5} | {'BEWh%':>5}")
                print("  " + "-" * 106)
                for x in subset:
                    ftmo_s = "PASS" if x["ftmo_pass"] else "FAIL"
                    print(
                        f"  {x['trigger_label']:<14} | {x['n']:>4} | {x['net']:>+9.1f} | {x['delta_vs_baseline']:>+8.1f} | "
                        f"{x['pf']:>5.2f} | {x['wr']:>5.1f} | {x['mdd']:>8.1f} | {x['wday']:>+8.1f} | {ftmo_s:>4} | "
                        f"{x['trig_pct']:>5.1f} | {x['be_whipsaw_pct']:>5.1f}"
                    )


if __name__ == "__main__":
    main()
