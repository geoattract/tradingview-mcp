#!/usr/bin/env python3
"""
Backtest: UT Bot V2.1 Fibo Early TP — Intrabar Live Touch vs On Bar Close vs Baseline.
Tests both Preset 4 (Asia Core + Ichimoku TK) and Preset 3 (Asia Core, no TK)
on MGC1! 5m (24h & Asian) and MNQ1! 5m (Asian), Oct 5 -> Dec 16/19 2026,
1x contract, $150 Hard SL, IBKR RT fees ($4.18 MGC / $2.66 MNQ).
"""
import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))


def load_bars_mgc():
    d = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))
    return [(b[0], b[1], b[2], b[3], b[4]) for b in d["bars"]]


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

    return {
        "n": n, "ts": ts, "op": op, "hi": hi, "lo": lo, "cl": cl,
        "atr": atr, "entry_stop": entry_stop, "dist": dist,
        "raw_buy": raw_buy, "raw_sell": raw_sell,
        "exit_long": exit_long, "exit_short": exit_short,
        "buy_sig": buy_sig, "sell_sig": sell_sig,
    }


def run_sim(ind, pv, fee, sl_usd=150.0, asian_only=False, mode="baseline", in_profit=True, fib_long=1.43, fib_short=-1.32):
    """
    mode:
      - 'baseline': no Fibo TP
      - 'close':    on bar close (dist[i-1] > fib_long and dist[i] <= fib_long)
      - 'intrabar': live wick touch (dist[i-1] > fib_long and lo[i] <= entry_stop[i-1] + fib_long * atr[i-1])
    """
    n = ind["n"]
    ts, op, hi, lo, cl = ind["ts"], ind["op"], ind["hi"], ind["lo"], ind["cl"]
    atr, es, dist = ind["atr"], ind["entry_stop"], ind["dist"]
    buy_sig, sell_sig = ind["buy_sig"], ind["sell_sig"]
    raw_buy, raw_sell = ind["raw_buy"], ind["raw_sell"]
    exit_long, exit_short = ind["exit_long"], ind["exit_short"]

    sl_pts = sl_usd / pv
    pos = 0
    entry_px = 0.0
    entry_bar = -1
    trades = []

    for i in range(1, n):
        if pos != 0:
            exited = False
            ex_px = cl[i]
            reason = ""

            # Intrabar events: check Hard SL vs Intrabar Fibo Touch in realistic price order
            sl_px = (entry_px - sl_pts) if pos == 1 else (entry_px + sl_pts)
            hit_sl = (lo[i] <= sl_px) if pos == 1 else (hi[i] >= sl_px)

            hit_intra_fibo = False
            fibo_fill = None
            if mode == "intrabar" and dist[i - 1] is not None and es[i - 1] is not None and atr[i - 1] is not None:
                if pos == 1 and dist[i - 1] > fib_long:
                    trig_px = es[i - 1] + fib_long * atr[i - 1]
                    if lo[i] <= trig_px:
                        cand_px = min(op[i], trig_px)
                        if (not in_profit) or (cand_px > entry_px):
                            hit_intra_fibo = True
                            fibo_fill = cand_px
                elif pos == -1 and dist[i - 1] < fib_short:
                    trig_px = es[i - 1] + fib_short * atr[i - 1]
                    if hi[i] >= trig_px:
                        cand_px = max(op[i], trig_px)
                        if (not in_profit) or (cand_px < entry_px):
                            hit_intra_fibo = True
                            fibo_fill = cand_px

            if hit_intra_fibo and hit_sl:
                # Whichever level price reaches first from open
                if pos == 1:
                    if fibo_fill > sl_px and op[i] > sl_px:
                        exited, ex_px, reason = True, fibo_fill, "FIBO_PT"
                    else:
                        exited, ex_px, reason = True, sl_px, "SL"
                else:
                    if fibo_fill < sl_px and op[i] < sl_px:
                        exited, ex_px, reason = True, fibo_fill, "FIBO_PT"
                    else:
                        exited, ex_px, reason = True, sl_px, "SL"
            elif hit_intra_fibo:
                exited, ex_px, reason = True, fibo_fill, "FIBO_PT"
            elif hit_sl:
                exited, ex_px, reason = True, sl_px, "SL"

            # Bar-close flip / exit trail
            if not exited:
                if pos == 1 and (raw_sell[i] or exit_long[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"
                elif pos == -1 and (raw_buy[i] or exit_short[i]):
                    exited, ex_px, reason = True, cl[i], "FLIP"

            # Bar-close Fibo TP
            if not exited and mode == "close" and dist[i] is not None and dist[i - 1] is not None:
                if pos == 1 and dist[i - 1] > fib_long and dist[i] <= fib_long:
                    if (not in_profit) or (cl[i] > entry_px):
                        exited, ex_px, reason = True, cl[i], "FIBO_PT"
                elif pos == -1 and dist[i - 1] < fib_short and dist[i] >= fib_short:
                    if (not in_profit) or (cl[i] < entry_px):
                        exited, ex_px, reason = True, cl[i], "FIBO_PT"

            if exited:
                pnl = (ex_px - entry_px) * pos * pv - fee
                day = datetime.fromtimestamp(ts[i], tz=SGT).strftime("%Y-%m-%d")
                trades.append({"pnl": pnl, "day": day, "reason": reason, "bars": i - entry_bar})
                pos = 0

        # New entry on bar close (only when flat)
        if pos == 0:
            if asian_only and not is_asian_sgt(ts[i]):
                continue
            if buy_sig[i]:
                pos, entry_px, entry_bar = 1, cl[i], i
            elif sell_sig[i]:
                pos, entry_px, entry_bar = -1, cl[i], i

    return summarize(trades)


def summarize(trades):
    if not trades:
        return {"n": 0, "net": 0.0}
    net = sum(t["pnl"] for t in trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.0
    wr = len(wins) / len(trades) * 100.0
    eq = peak = mdd = 0.0
    daily = {}
    for t in trades:
        eq += t["pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
        daily[t["day"]] = daily.get(t["day"], 0.0) + t["pnl"]
    wday = min(daily.values()) if daily else 0.0
    pt = [t for t in trades if t["reason"] == "FIBO_PT"]
    pt_wr = sum(1 for t in pt if t["pnl"] > 0) / len(pt) * 100.0 if pt else 0.0
    return {
        "n": len(trades), "net": round(net, 1), "pf": round(pf, 2),
        "wr": round(wr, 1), "mdd": round(mdd, 1), "wday": round(wday, 0),
        "pt_n": len(pt), "pt_wr": round(pt_wr, 1),
    }


def main():
    mgc_bars = load_bars_mgc()
    mnq_bars = load_bars_mnq()

    configs = [
        ("Baseline (No Fibo TP)", "baseline", True, 1.43, -1.32),
        ("On Bar Close  78.6/23.6 — In-Profit ON", "close", True, 1.43, -1.32),
        ("Intrabar Wick 78.6/23.6 — In-Profit ON", "intrabar", True, 1.43, -1.32),
        ("On Bar Close  78.6/23.6 — In-Profit OFF", "close", False, 1.43, -1.32),
        ("Intrabar Wick 78.6/23.6 — In-Profit OFF", "intrabar", False, 1.43, -1.32),
        ("On Bar Close  61.8/38.2 — In-Profit ON", "close", True, 0.59, -0.59),
        ("Intrabar Wick 61.8/38.2 — In-Profit ON", "intrabar", True, 0.59, -0.59),
    ]

    out = {}
    for preset_name, use_tk in [("Preset 4 (Asia Core + Ichimoku TK)", True), ("Preset 3 (Asia Core, No TK)", False)]:
        mgc_ind = compute_ind(mgc_bars, use_tk=use_tk)
        mnq_ind = compute_ind(mnq_bars, use_tk=use_tk)
        scenarios = [
            (f"{preset_name} | MGC1! 5m 24h", mgc_ind, 10.0, 4.18, False),
            (f"{preset_name} | MGC1! 5m Asian", mgc_ind, 10.0, 4.18, True),
            (f"{preset_name} | MNQ1! 5m Asian", mnq_ind, 2.0, 2.66, True),
        ]
        for s_name, ind, pv, fee, asian in scenarios:
            print(f"\n=== {s_name} ===")
            print(f"{'Mode':<42} | {'N':>3} | {'Net $':>8} | {'PF':>4} | {'WR%':>5} | {'MDD $':>7} | {'WDay':>6} | {'PT#':>3} | {'PT W%':>5}")
            print("-" * 102)
            out[s_name] = []
            for label, mode, inp, fl, fs in configs:
                r = run_sim(ind, pv, fee, sl_usd=150.0, asian_only=asian, mode=mode, in_profit=inp, fib_long=fl, fib_short=fs)
                out[s_name].append({"mode": label, **r})
                print(f"{label:<42} | {r['n']:>3} | {r['net']:>8.1f} | {r['pf']:>4.2f} | {r['wr']:>5.1f} | {r['mdd']:>7.1f} | {r['wday']:>6.0f} | {r['pt_n']:>3} | {r['pt_wr']:>5.1f}")

    with open("reports/utbot_v21_intrabar_fibo_backtest.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/utbot_v21_intrabar_fibo_backtest.json")


if __name__ == "__main__":
    main()
