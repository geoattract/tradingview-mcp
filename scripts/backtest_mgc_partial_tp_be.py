#!/usr/bin/env python3
"""
Military-precise backtest of Partial TP + Move SL to Breakeven (Entry +/- 1 Tick)
on COMEX_MINI:MGC1! 5m dataset (reports/mgc1_5m_oct_dec19_2026.json, 15,123 bars).

Exact UT Bot V2.1 Pine Script parity:
  - Entry a=2.5, Exit a=3.0, ATR c=10 (Wilder RMA)
  - Ichimoku Tenkan=9, Kijun=26
  - Hollow Arrow Fibo TP: 78.6% (+1.43) / 23.6% (-1.32), In-Profit ON, On Bar Close
  - MGC1! specs: $10.00/pt per contract, tick size 0.1 pt ($1.00/tick), IBKR RT $4.18/ct
"""
import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
PV = 10.0
TICK = 0.1
FEE_PER_CT = 4.18
FIB_LONG = 1.43
FIB_SHORT = -1.32


def load_bars_mgc():
    with open("reports/mgc1_5m_oct_dec19_2026.json") as f:
        d = json.load(f)
    return [(b[0], b[1], b[2], b[3], b[4]) for b in d["bars"]]


def is_asian_sgt(ts):
    dt = datetime.fromtimestamp(ts, tz=SGT)
    hm = dt.hour * 60 + dt.minute
    return 8 * 60 <= hm < 14 * 60 + 30


def day_sgt(ts):
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d")


def compute_ind(bars, use_tk=True, a_entry=2.5, a_exit=3.0, atr_len=10, tk_len=9, kj_len=26):
    n = len(bars)
    ts = [b[0] for b in bars]
    op = [b[1] for b in bars]
    hi = [b[2] for b in bars]
    lo = [b[3] for b in bars]
    cl = [b[4] for b in bars]
    days = [day_sgt(t) for t in ts]
    asian_mask = [is_asian_sgt(t) for t in ts]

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

    return {
        "n": n,
        "ts": ts,
        "days": days,
        "asian_mask": asian_mask,
        "op": op,
        "hi": hi,
        "lo": lo,
        "cl": cl,
        "dist": dist,
        "raw_buy": raw_buy,
        "raw_sell": raw_sell,
        "exit_long": exit_long,
        "exit_short": exit_short,
        "buy_sig": buy_sig,
        "sell_sig": sell_sig,
    }


def run_sim(ind, qty, sl_usd, partial_qty, trigger_usd, use_fibo=True, asian_only=False):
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
    rem_qty = 0
    triggered = False
    partial_pnl = 0.0
    same_bar_be_count = 0
    both_sl_trig_count = 0

    trades = []
    # Chronological realized cashflow events for exact MDD and Daily P&L
    cashflows = []  # list of (day, pnl)

    for i in range(1, n):
        if pos != 0:
            exited = False
            ex_px = cl[i]
            reason = ""
            sl_px = entry_px - sl_pts if pos == 1 else entry_px + sl_pts
            be_px = entry_px + TICK * pos

            if not triggered:
                hit_sl = (lo[i] <= sl_px) if pos == 1 else (hi[i] >= sl_px)
                hit_trig = False
                if trig_pts is not None:
                    trig_px = entry_px + trig_pts if pos == 1 else entry_px - trig_pts
                    hit_trig = (hi[i] >= trig_px) if pos == 1 else (lo[i] <= trig_px)

                if hit_sl and hit_trig:
                    # Worst-case conservative ordering: Hard SL hits first
                    both_sl_trig_count += 1
                    exited, ex_px, reason = True, sl_px, "SL"
                elif hit_sl:
                    exited, ex_px, reason = True, sl_px, "SL"
                elif hit_trig:
                    triggered = True
                    # Fill partial at trig_px, or open[i] if gapped past trig_px
                    fill_px = max(op[i], trig_px) if pos == 1 else min(op[i], trig_px)
                    if partial_qty > 0:
                        p_pnl = (fill_px - entry_px) * pos * PV * partial_qty - FEE_PER_CT * partial_qty
                        partial_pnl = p_pnl
                        rem_qty = qty - partial_qty
                        cashflows.append((days[i], p_pnl))

                    # Conservative same-bar BE stop-out check:
                    # If close[i] is back across be_px, OR bar is red (Long)/green (Short) and crosses be_px
                    if pos == 1:
                        same_bar_be = (cl[i] <= be_px) or (cl[i] < op[i] and lo[i] <= be_px)
                    else:
                        same_bar_be = (cl[i] >= be_px) or (cl[i] > op[i] and hi[i] >= be_px)

                    if same_bar_be:
                        same_bar_be_count += 1
                        exited, ex_px, reason = True, be_px, "BE"
            else:
                # Already triggered on a prior bar -> stop is now at be_px
                hit_be = (lo[i] <= be_px) if pos == 1 else (hi[i] >= be_px)
                if hit_be:
                    exited, ex_px, reason = True, be_px, "BE"

            # Bar-close UT Bot flip / 3.0x exit trail
            if not exited:
                if pos == 1 and (raw_sell[i] or exit_long[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"
                elif pos == -1 and (raw_buy[i] or exit_short[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"

            # Bar-close Hollow Arrow Fibo TP (78.6/23.6, In-Profit ON)
            if not exited and use_fibo and dist[i] is not None and dist[i - 1] is not None:
                if pos == 1 and dist[i - 1] > FIB_LONG and dist[i] <= FIB_LONG and cl[i] > entry_px:
                    exited, ex_px, reason = True, cl[i], "FIBO_PT"
                elif pos == -1 and dist[i - 1] < FIB_SHORT and dist[i] >= FIB_SHORT and cl[i] < entry_px:
                    exited, ex_px, reason = True, cl[i], "FIBO_PT"

            if exited:
                rem_pnl = (ex_px - entry_px) * pos * PV * rem_qty - FEE_PER_CT * rem_qty
                cashflows.append((days[i], rem_pnl))
                total_pnl = partial_pnl + rem_pnl
                trades.append({
                    "pnl": total_pnl,
                    "triggered": triggered,
                    "reason": reason,
                })
                pos = 0
                rem_qty = 0
                triggered = False
                partial_pnl = 0.0

        # New entry on bar close (only when flat)
        if pos == 0:
            if asian_only and not asian_mask[i]:
                continue
            if buy_sig[i]:
                pos = 1
                entry_px = cl[i]
                rem_qty = qty
                triggered = False
                partial_pnl = 0.0
            elif sell_sig[i]:
                pos = -1
                entry_px = cl[i]
                rem_qty = qty
                triggered = False
                partial_pnl = 0.0

    return summarize(trades, cashflows, same_bar_be_count, both_sl_trig_count)


def summarize(trades, cashflows, same_bar_be_count, both_sl_trig_count):
    n = len(trades)
    if n == 0:
        return {
            "n": 0, "net": 0.0, "pf": 0.0, "wr": 0.0,
            "mdd": 0.0, "wday": 0.0, "ftmo_pass": True,
            "trig_pct": 0.0, "be_whipsaw_pct": 0.0,
            "same_bar_be": 0, "both_sl_trig": 0,
        }
    net = sum(t["pnl"] for t in trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.0
    wr = len(wins) / n * 100.0

    eq = 0.0
    peak = 0.0
    mdd = 0.0
    daily = {}
    for d, pnl in cashflows:
        eq += pnl
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
        daily[d] = daily.get(d, 0.0) + pnl
    wday = min(daily.values()) if daily else 0.0

    trig_n = sum(1 for t in trades if t["triggered"])
    be_n = sum(1 for t in trades if t["triggered"] and t["reason"] == "BE")
    trig_pct = trig_n / n * 100.0
    be_whipsaw_pct = (be_n / trig_n * 100.0) if trig_n > 0 else 0.0
    ftmo_pass = (mdd < 3000.0) and (wday > -1000.0)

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
        "same_bar_be": same_bar_be_count,
        "both_sl_trig": both_sl_trig_count,
    }


def main():
    bars = load_bars_mgc()
    print(f"Loaded {len(bars)} MGC1! 5m bars.")

    ind_p4 = compute_ind(bars, use_tk=True)
    ind_p3 = compute_ind(bars, use_tk=False)

    # Sanity checks
    sc_no_fibo = run_sim(ind_p4, qty=1, sl_usd=150.0, partial_qty=0, trigger_usd=None, use_fibo=False, asian_only=False)
    sc_with_fibo = run_sim(ind_p4, qty=1, sl_usd=150.0, partial_qty=0, trigger_usd=None, use_fibo=True, asian_only=False)
    print(f"SANITY CHECK 1x P4 24h No Hollow TP:   Net=${sc_no_fibo['net']:+.1f} (expected +4860) | N={sc_no_fibo['n']} | PF={sc_no_fibo['pf']} | WR={sc_no_fibo['wr']}% | MDD=${sc_no_fibo['mdd']} | WDay=${sc_no_fibo['wday']}")
    print(f"SANITY CHECK 1x P4 24h With Hollow TP: Net=${sc_with_fibo['net']:+.1f} (expected +4312) | N={sc_with_fibo['n']} | PF={sc_with_fibo['pf']} | WR={sc_with_fibo['wr']}% | MDD=${sc_with_fibo['mdd']} | WDay=${sc_with_fibo['wday']}")

    presets = [
        ("P4_HollowTP", "Preset 4 (Asia Core + TK) WITH Hollow Arrow TP", ind_p4, True),
        ("P4_NoHollowTP", "Preset 4 (Asia Core + TK) WITHOUT Hollow Arrow TP", ind_p4, False),
        ("P3_HollowTP", "Preset 3 (Asia Core, No TK) WITH Hollow Arrow TP", ind_p3, True),
    ]

    sessions = [
        ("24h", False),
        ("Asian_0800_1430_SGT", True),
    ]

    sizing_configs = [
        ("1x_SL150_P0_BEonly", 1, 150.0, 0),
        ("2x_SL150_P1",        2, 150.0, 1),
        ("2x_SL300_P1",        2, 300.0, 1),
        ("3x_SL150_P1",        3, 150.0, 1),
        ("3x_SL300_P1",        3, 300.0, 1),
        ("3x_SL450_P1",        3, 450.0, 1),
        ("3x_SL450_P2",        3, 450.0, 2),
    ]

    triggers = [None, 50, 75, 100, 150, 200, 250, 300]

    results = {
        "meta": {
            "dataset": "reports/mgc1_5m_oct_dec19_2026.json",
            "bars": len(bars),
            "pv": PV,
            "tick": TICK,
            "fee_per_ct": FEE_PER_CT,
            "ftmo_rule": "MDD < $3,000 AND Worst Day > -$1,000",
        },
        "sanity_checks": {
            "p4_24h_1x_sl150_no_fibo": sc_no_fibo,
            "p4_24h_1x_sl150_with_fibo": sc_with_fibo,
        },
        "matrix": [],
    }

    for sess_key, asian_only in sessions:
        for p_key, p_label, ind, use_fibo in presets:
            for sz_key, qty, sl_usd, p_qty in sizing_configs:
                for trig in triggers:
                    r = run_sim(
                        ind,
                        qty=qty,
                        sl_usd=sl_usd,
                        partial_qty=p_qty,
                        trigger_usd=trig,
                        use_fibo=use_fibo,
                        asian_only=asian_only,
                    )
                    row = {
                        "session": sess_key,
                        "preset_key": p_key,
                        "preset": p_label,
                        "sizing_key": sz_key,
                        "qty": qty,
                        "sl_usd": sl_usd,
                        "partial_qty": p_qty,
                        "trigger_usd": "Baseline" if trig is None else trig,
                        **r,
                    }
                    results["matrix"].append(row)

    out_path = "reports/mgc1_5m_partial_tp_be_results.json"
    with open(out_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nSaved {len(results['matrix'])} rows to {out_path}")

    # Print concise summary tables
    for sess_key, _ in sessions:
        print(f"\n==================== SESSION: {sess_key} ====================")
        for p_key, p_label, _, _ in presets:
            print(f"\n--- {p_label} [{sess_key}] ---")
            print(f"{'Sizing':<19} | {'Trig':>8} | {'N':>3} | {'Net $':>9} | {'PF':>5} | {'WR%':>5} | {'MDD $':>7} | {'WDay $':>8} | {'FTMO':>4} | {'Trig%':>5} | {'BE-W%':>5} | {'sbBE':>4}")
            print("-" * 116)
            sub = [x for x in results["matrix"] if x["session"] == sess_key and x["preset_key"] == p_key]
            for x in sub:
                tr_str = "Baseline" if x["trigger_usd"] == "Baseline" else f"${x['trigger_usd']}"
                ft_str = "PASS" if x["ftmo_pass"] else "FAIL"
                print(
                    f"{x['sizing_key']:<19} | {tr_str:>8} | {x['n']:>3} | {x['net']:>9.1f} | {x['pf']:>5.2f} | "
                    f"{x['wr']:>5.1f} | {x['mdd']:>7.1f} | {x['wday']:>8.1f} | {ft_str:>4} | "
                    f"{x['trig_pct']:>5.1f} | {x['be_whipsaw_pct']:>5.1f} | {x['same_bar_be']:>4}"
                )


if __name__ == "__main__":
    main()
