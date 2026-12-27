#!/usr/bin/env python3
"""
Backtest: PMax Trend [V1] (ZLEMA 10, ATR 10, Mult 1.5, hl2, 3/4 Body Clearance)
Instrument: MGC1! 5m (Oct - Dec 2026)
Comparison: Sell Labels (Short) vs Buy Labels (Long) vs Combined
Execution: 2 Contracts, Hard SL $200, TSL 50/25/15, $5.00 RT fee ($2.50 x 2)
"""
import datetime
import json
import math
from collections import defaultdict
from pathlib import Path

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


def simulate_detailed(
    bars,
    asian_flags,
    sig,
    pv=10.0,
    qty=2,
    sl_usd=200.0,
    tsl=(50.0, 25.0, 15.0),
    session="24h",
    fee_per_c_rt=2.50,
    side_filter="both",  # "buy", "sell", "both"
):
    n = len(bars)
    pos = 0
    entry = 0.0
    entry_ts = 0
    sl_px = 0.0
    init_sl_px = 0.0
    tsl_armed = False
    peak_usd = 0.0

    trades = []
    daily_pnl = defaultdict(float)
    monthly_pnl = defaultdict(float)
    monthly_cnt = defaultdict(int)
    reason_counts = defaultdict(int)
    reason_pnl = defaultdict(float)

    mult = pv * qty
    fee_rt = fee_per_c_rt * qty
    sl_pts = (sl_usd / mult) if sl_usd > 0 else None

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
            reason = ""
            if pos == 1 and sl_px > 0.0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
                reason = "TSL_LOCK" if tsl_armed else "HARD_SL"
            elif pos == -1 and sl_px > 0.0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True
                reason = "TSL_LOCK" if tsl_armed else "HARD_SL"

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
                        if new_sl > sl_px:
                            sl_px = new_sl
                            tsl_armed = True
                    else:
                        if sl_px == 0.0 or new_sl < sl_px:
                            sl_px = new_sl
                            tsl_armed = True

            if not exited:
                sig_ex = (pos == 1 and ex_long_arr[i]) or (pos == -1 and ex_short_arr[i])
                if sig_ex:
                    ex_px = c
                    exited = True
                    reason = "OPPOSITE_SIGNAL"
                elif not in_sess:
                    ex_px = c
                    exited = True
                    reason = "SESSION_END"

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                dt_sgt = datetime.datetime.fromtimestamp(ts, tz=SGT)
                day_sgt = dt_sgt.strftime("%Y-%m-%d")
                mon_sgt = dt_sgt.strftime("%Y-%m")
                trades.append(
                    {
                        "side": "BUY" if pos == 1 else "SELL",
                        "entry_ts": entry_ts,
                        "exit_ts": ts,
                        "entry": entry,
                        "exit": ex_px,
                        "pnl": round(pnl, 2),
                        "reason": reason,
                        "day_sgt": day_sgt,
                    }
                )
                daily_pnl[day_sgt] += pnl
                monthly_pnl[mon_sgt] += pnl
                monthly_cnt[mon_sgt] += 1
                reason_counts[reason] += 1
                reason_pnl[reason] += pnl

                pos = 0
                entry = 0.0
                sl_px = 0.0
                init_sl_px = 0.0
                tsl_armed = False
                peak_usd = 0.0

        if in_sess and pos == 0:
            if buy_arr[i] and side_filter in ("buy", "both"):
                pos = 1
                entry = c
                entry_ts = ts
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                init_sl_px = sl_px
                tsl_armed = False
                peak_usd = 0.0
            elif sell_arr[i] and side_filter in ("sell", "both"):
                pos = -1
                entry = c
                entry_ts = ts
                sl_px = (entry + sl_pts) if sl_pts else 0.0
                init_sl_px = sl_px
                tsl_armed = False
                peak_usd = 0.0

    pnls = [t["pnl"] for t in trades]
    total = sum(pnls)
    wins = [x for x in pnls if x > 0.0]
    losses = [x for x in pnls if x <= 0.0]
    gw = sum(wins)
    gl = abs(sum(x for x in pnls if x < 0.0))
    pf = round(gw / gl, 2) if gl > 0.0 else (99.0 if gw > 0.0 else 0.0)

    eq = 0.0
    pk = 0.0
    dd = 0.0
    for x in pnls:
        eq += x
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq

    worst_day = min(daily_pnl.values()) if daily_pnl else 0.0
    best_day = max(daily_pnl.values()) if daily_pnl else 0.0

    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "net_pnl": round(total, 2),
        "roi_50k_pct": round(100.0 * total / 50000.0, 2),
        "pf": pf,
        "avg_trade": round(total / len(trades), 2) if trades else 0.0,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "best_trade": round(max(pnls), 2) if pnls else 0.0,
        "worst_trade": round(min(pnls), 2) if pnls else 0.0,
        "max_dd": round(dd, 2),
        "worst_day_pnl": round(worst_day, 2),
        "best_day_pnl": round(best_day, 2),
        "ret_to_dd": round(total / dd, 2) if dd > 0.0 else (99.0 if total > 0.0 else 0.0),
        "prop_safe": (dd <= 2000.0) and (worst_day >= -1000.0),
        "exit_reasons": {
            k: {"count": reason_counts[k], "pnl": round(reason_pnl[k], 2)}
            for k in sorted(reason_counts.keys())
        },
        "monthly": {
            m: {"trades": monthly_cnt[m], "pnl": round(monthly_pnl[m], 2)}
            for m in sorted(monthly_pnl.keys())
        },
    }


def main():
    bars = load_bars(["bars_mgc_5m_oct_dec26.json", "mgc1_5m_oct_dec19_2026.json"])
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

    start_sgt = datetime.datetime.fromtimestamp(bars[0][0], tz=SGT).strftime("%Y-%m-%d %H:%M SGT")
    end_sgt = datetime.datetime.fromtimestamp(bars[-1][0], tz=SGT).strftime("%Y-%m-%d %H:%M SGT")

    results = {
        "meta": {
            "instrument": "MGC1!",
            "timeframe": "5m",
            "bars": len(bars),
            "start_sgt": start_sgt,
            "end_sgt": end_sgt,
            "settings": "ZLEMA(10), ATR(10), Mult=1.5, hl2, 3/4 Body Clearance",
            "contracts": 2,
            "hard_sl_usd": 200.0,
            "tsl": "50/25/15",
            "fee_rt_usd": 5.0,
            "total_buy_signals": sum(sig["buy"]),
            "total_sell_signals": sum(sig["sell"]),
        },
        "sessions": {},
    }

    for sess in ("24h", "asian"):
        results["sessions"][sess] = {}
        for side in ("buy", "sell", "both"):
            results["sessions"][sess][side] = simulate_detailed(
                bars,
                asian_flags,
                sig,
                pv=10.0,
                qty=2,
                sl_usd=200.0,
                tsl=(50.0, 25.0, 15.0),
                session=sess,
                fee_per_c_rt=2.50,
                side_filter=side,
            )

    out_path = REPORTS / "pmax_zlema15_mgc_buy_vs_sell.json"
    out_path.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
