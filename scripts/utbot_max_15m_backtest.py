#!/usr/bin/env python3
"""
Backtest and Dollar Stop Loss Optimization for UT Bot v1 (15m timeframe)
on MNQ1! and MGC1! using TradingView max-history datasets.

Exact Pine v6 UT Bot Universal [V1] ("All Buy / Sell (Color + Grey)") logic:
- Preset 1: a = 1.7, c = 14
- Preset 2: a = 2.0, c = 14
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


FEE_PER_ENTRY = 2.0
SL_SWEEP = [0] + list(range(10, 2501, 10))

DATASETS = [
    {
        "symbol": "MNQ1!",
        "key": "MNQ1",
        "path": "reports/tv_max_MNQ1_15m.json",
        "mult": 2.0,
    },
    {
        "symbol": "MGC1!",
        "key": "MGC1",
        "path": "reports/tv_max_MGC1_15m.json",
        "mult": 10.0,
    },
]

PRESETS = [
    {"name": "Preset 1", "key": "preset_1", "a": 1.7, "c": 14},
    {"name": "Preset 2", "key": "preset_2", "a": 2.0, "c": 14},
]


def compute_utbot_signals(
    bars: List[Dict[str, Any]], a: float, c: int
) -> List[Optional[str]]:
    """
    Compute exact UT Bot v1 signals ('BUY', 'SELL', or None) for each bar.
    ATR(c) uses Wilder's RMA initialized at bar index c-1 as SMA of first c TRs.
    Trading signals begin at bar index c (bar 14 for c=14).
    """
    n = len(bars)
    signals: List[Optional[str]] = [None] * n
    trs: List[float] = []
    atr: Optional[float] = None
    prev_s: Optional[float] = None

    for i in range(n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        cl = float(bars[i]["close"])

        if i == 0:
            tr = h - l
        else:
            prev_cl = float(bars[i - 1]["close"])
            tr = max(h - l, abs(h - prev_cl), abs(l - prev_cl))
        trs.append(tr)

        if i < c - 1:
            continue
        elif i == c - 1:
            atr = sum(trs) / c
        else:
            assert atr is not None
            atr = (atr * (c - 1) + tr) / c

        n_loss = a * atr

        if prev_s is None:
            s = cl - n_loss
        else:
            prev_cl = float(bars[i - 1]["close"])
            if cl > prev_s and prev_cl > prev_s:
                s = max(prev_s, cl - n_loss)
            elif cl < prev_s and prev_cl < prev_s:
                s = min(prev_s, cl + n_loss)
            elif cl > prev_s:
                s = cl - n_loss
            else:
                s = cl + n_loss

            raw_buy = (prev_cl <= prev_s) and (cl > s)
            raw_sell = (prev_cl >= prev_s) and (cl < s)
            if raw_buy:
                signals[i] = "BUY"
            elif raw_sell:
                signals[i] = "SELL"

        prev_s = s

    return signals


def run_backtest(
    bars: List[Dict[str, Any]],
    signals: List[Optional[str]],
    mult: float,
    sl_usd: float,
    start_bar: int = 14,
) -> Dict[str, Any]:
    """
    Simulate 1-contract UT Bot execution with optional intrabar dollar stop loss.
    """
    pos = 0  # 1 for LONG, -1 for SHORT, 0 for FLAT
    entry_price = 0.0
    entry_bar = -1
    stop_price = 0.0

    closed_pnls: List[float] = []
    sl_hits = 0
    signal_exits = 0

    equity = 0.0
    peak_equity = 0.0
    max_dd = 0.0

    n = len(bars)
    for i in range(start_bar, n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        cl = float(bars[i]["close"])
        sig = signals[i]

        # 1. Check intrabar Stop Loss strictly after entry bar
        if pos != 0 and sl_usd > 0 and i > entry_bar:
            stopped = False
            if pos == 1 and l <= stop_price:
                exit_price = stop_price
                stopped = True
            elif pos == -1 and h >= stop_price:
                exit_price = stop_price
                stopped = True

            if stopped:
                pnl = (exit_price - entry_price) * pos * mult - FEE_PER_ENTRY
                closed_pnls.append(pnl)
                sl_hits += 1
                equity += pnl
                if equity > peak_equity:
                    peak_equity = equity
                dd = peak_equity - equity
                if dd > max_dd:
                    max_dd = dd
                pos = 0
                # Stay flat on stop-out bar; wait for next Buy/Sell label
                continue

        # 2. Check signal for entry or flip
        if sig is not None:
            sig_dir = 1 if sig == "BUY" else -1
            if pos == 0:
                pos = sig_dir
                entry_price = cl
                entry_bar = i
                if sl_usd > 0:
                    stop_price = (
                        entry_price - (sl_usd / mult)
                        if pos == 1
                        else entry_price + (sl_usd / mult)
                    )
            elif pos != sig_dir:
                # Close current position at signal bar close
                pnl = (cl - entry_price) * pos * mult - FEE_PER_ENTRY
                closed_pnls.append(pnl)
                signal_exits += 1
                equity += pnl
                if equity > peak_equity:
                    peak_equity = equity
                dd = peak_equity - equity
                if dd > max_dd:
                    max_dd = dd

                # Immediately re-enter opposite direction
                pos = sig_dir
                entry_price = cl
                entry_bar = i
                if sl_usd > 0:
                    stop_price = (
                        entry_price - (sl_usd / mult)
                        if pos == 1
                        else entry_price + (sl_usd / mult)
                    )

    closed_net_pnl = sum(closed_pnls)
    open_pnl = 0.0
    if pos != 0:
        last_close = float(bars[-1]["close"])
        open_pnl = (last_close - entry_price) * pos * mult - FEE_PER_ENTRY
    mtm_pnl = closed_net_pnl + open_pnl

    total_trades = len(closed_pnls)
    wins = [p for p in closed_pnls if p > 0]
    losses = [p for p in closed_pnls if p < 0]
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0

    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > 0:
        profit_factor: Optional[float] = round(gross_win / gross_loss, 4)
    elif gross_win > 0:
        profit_factor = None
    else:
        profit_factor = 0.0

    return {
        "sl_usd": sl_usd,
        "closed_net_pnl": round(closed_net_pnl, 2),
        "mtm_pnl": round(mtm_pnl, 2),
        "open_position": pos,
        "open_unrealized_pnl": round(open_pnl, 2),
        "total_trades": total_trades,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": profit_factor,
        "max_drawdown_usd": round(max_dd, 2),
        "sl_hits": sl_hits,
        "signal_exits": signal_exits,
    }


def main() -> None:
    results: Dict[str, Any] = {
        "fee_per_entry_usd": FEE_PER_ENTRY,
        "sl_sweep_range": "0, 10..2500 step 10",
        "combinations": [],
    }

    for ds in DATASETS:
        with open(ds["path"], "r", encoding="utf-8") as f:
            raw = json.load(f)

        bars = raw["bars"]
        date_range = f"{raw['first_bar_utc']} to {raw['last_bar_utc']}"
        bar_count = len(bars)

        for preset in PRESETS:
            signals = compute_utbot_signals(bars, a=preset["a"], c=preset["c"])
            buy_count = sum(1 for s in signals[preset["c"] :] if s == "BUY")
            sell_count = sum(1 for s in signals[preset["c"] :] if s == "SELL")
            signal_count = buy_count + sell_count

            sweep_results: List[Dict[str, Any]] = []
            for sl in SL_SWEEP:
                res = run_backtest(
                    bars=bars,
                    signals=signals,
                    mult=ds["mult"],
                    sl_usd=float(sl),
                    start_bar=preset["c"],
                )
                sweep_results.append(res)

            no_sl_res = sweep_results[0]
            optimal_res = max(sweep_results, key=lambda r: r["closed_net_pnl"])

            combo_entry = {
                "label": f"{ds['key']} {preset['name']}",
                "symbol": ds["symbol"],
                "mult": ds["mult"],
                "preset": preset["name"],
                "a": preset["a"],
                "c": preset["c"],
                "date_range": date_range,
                "bar_count": bar_count,
                "signal_count": signal_count,
                "buy_signals": buy_count,
                "sell_signals": sell_count,
                "no_sl": no_sl_res,
                "optimal": optimal_res,
                "sweep": sweep_results,
            }
            results["combinations"].append(combo_entry)

            print(
                f"{combo_entry['label']} | bars={bar_count} | sigs={signal_count} "
                f"| no-SL=${no_sl_res['closed_net_pnl']:.2f} "
                f"| opt SL=${optimal_res['sl_usd']:.0f} "
                f"| opt Net=${optimal_res['closed_net_pnl']:.2f} "
                f"| MTM=${optimal_res['mtm_pnl']:.2f} "
                f"| trades={optimal_res['total_trades']} "
                f"| WR={optimal_res['win_rate_pct']:.2f}% "
                f"| PF={optimal_res['profit_factor']} "
                f"| MaxDD=${optimal_res['max_drawdown_usd']:.2f} "
                f"| SL/Sig={optimal_res['sl_hits']}/{optimal_res['signal_exits']}"
            )

    out_path = Path("reports/utbot_max_15m_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"Saved full results to {out_path}")


if __name__ == "__main__":
    main()
