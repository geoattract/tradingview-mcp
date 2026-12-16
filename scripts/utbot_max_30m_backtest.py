#!/usr/bin/env python3
"""
30m Timeframe Backtest & Dollar Stop Loss Optimization for UT Bot v1
Presets:
  - Preset 1: a = 1.7, c = 14
  - Preset 2: a = 2.0, c = 14
Symbols:
  - MNQ1! (mult = $2.00/pt)
  - MGC1! (mult = $10.00/pt)
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DATASETS = [
    {
        "symbol": "MNQ1!",
        "file": "reports/tv_max_MNQ1_30m.json",
        "mult": 2.0,
    },
    {
        "symbol": "MGC1!",
        "file": "reports/tv_max_MGC1_30m.json",
        "mult": 10.0,
    },
]

PRESETS = [
    {"name": "Preset 1", "a": 1.7, "c": 14},
    {"name": "Preset 2", "a": 2.0, "c": 14},
]

FEE_PER_ENTRY = 2.0
SL_GRID = [0] + list(range(10, 3001, 10))


def compute_utbot_signals(
    bars: List[Dict[str, Any]], a: float, c: int = 14
) -> Tuple[List[Optional[str]], int]:
    """
    Exact Pine v6 UT Bot Universal [V1] ("All Buy / Sell (Color + Grey)") signal logic.
    Returns (signals_per_bar, total_signal_count) where signal is 'BUY', 'SELL', or None.
    """
    n = len(bars)
    tr_list: List[float] = []
    atr_list: List[Optional[float]] = [None] * n
    s_list: List[Optional[float]] = [None] * n
    signals: List[Optional[str]] = [None] * n
    signal_count = 0

    for i, bar in enumerate(bars):
        h = float(bar["high"])
        l = float(bar["low"])
        cl = float(bar["close"])

        if i == 0:
            tr = h - l
        else:
            prev_cl = float(bars[i - 1]["close"])
            tr = max(h - l, abs(h - prev_cl), abs(l - prev_cl))
        tr_list.append(tr)

        if i == c - 1:
            atr_list[i] = sum(tr_list) / c
        elif i >= c:
            prev_atr = atr_list[i - 1]
            assert prev_atr is not None
            atr_list[i] = (prev_atr * (c - 1) + tr) / c

        atr = atr_list[i]
        if atr is None:
            continue

        n_loss = a * atr
        prev_s = s_list[i - 1]

        if prev_s is None:
            s_list[i] = cl - n_loss
            continue

        prev_cl = float(bars[i - 1]["close"])
        if cl > prev_s and prev_cl > prev_s:
            s = max(prev_s, cl - n_loss)
        elif cl < prev_s and prev_cl < prev_s:
            s = min(prev_s, cl + n_loss)
        elif cl > prev_s:
            s = cl - n_loss
        else:
            s = cl + n_loss

        s_list[i] = s

        raw_buy = (prev_cl <= prev_s) and (cl > s)
        raw_sell = (prev_cl >= prev_s) and (cl < s)

        if raw_buy:
            signals[i] = "BUY"
            signal_count += 1
        elif raw_sell:
            signals[i] = "SELL"
            signal_count += 1

    return signals, signal_count


def run_backtest(
    bars: List[Dict[str, Any]],
    signals: List[Optional[str]],
    mult: float,
    sl_usd: float,
    start_bar: int = 14,
) -> Dict[str, Any]:
    """
    Simulate 1-contract UT Bot v1 execution with optional intrabar dollar Stop Loss.
    """
    pos_dir = 0  # 1 = LONG, -1 = SHORT, 0 = FLAT
    entry_price = 0.0
    entry_bar = -1

    closed_pnls: List[float] = []
    sl_hits = 0
    signal_exits = 0

    for i in range(start_bar, len(bars)):
        bar = bars[i]
        h = float(bar["high"])
        l = float(bar["low"])
        cl = float(bar["close"])
        sig = signals[i]

        stopped_this_bar = False

        # 1. Check intrabar Stop Loss strictly after entry bar
        if pos_dir != 0 and sl_usd > 0 and i > entry_bar:
            if pos_dir == 1:
                stop_price = entry_price - (sl_usd / mult)
                if l <= stop_price:
                    pnl = (stop_price - entry_price) * mult - FEE_PER_ENTRY
                    closed_pnls.append(pnl)
                    sl_hits += 1
                    pos_dir = 0
                    stopped_this_bar = True
            else:
                stop_price = entry_price + (sl_usd / mult)
                if h >= stop_price:
                    pnl = (entry_price - stop_price) * mult - FEE_PER_ENTRY
                    closed_pnls.append(pnl)
                    sl_hits += 1
                    pos_dir = 0
                    stopped_this_bar = True

        # If stopped out on this bar, stay flat and wait for next Buy/Sell label
        if stopped_this_bar:
            continue

        # 2. Check signal at bar close
        if sig is not None:
            sig_dir = 1 if sig == "BUY" else -1
            if pos_dir == 0:
                pos_dir = sig_dir
                entry_price = cl
                entry_bar = i
            elif pos_dir != sig_dir:
                # Exit current position at close and immediately re-enter opposite
                pnl = (cl - entry_price) * mult * pos_dir - FEE_PER_ENTRY
                closed_pnls.append(pnl)
                signal_exits += 1

                pos_dir = sig_dir
                entry_price = cl
                entry_bar = i

    # Metrics on closed trades
    total_trades = len(closed_pnls)
    closed_net_pnl = sum(closed_pnls)

    # Open position MTM
    open_pnl = 0.0
    if pos_dir != 0:
        last_close = float(bars[-1]["close"])
        open_pnl = (last_close - entry_price) * mult * pos_dir - FEE_PER_ENTRY
    mtm_pnl = closed_net_pnl + open_pnl

    wins = [p for p in closed_pnls if p > 0]
    losses = [p for p in closed_pnls if p < 0]
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)

    # Max drawdown on closed-trade equity curve
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in closed_pnls:
        equity += p
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    return {
        "sl_usd": sl_usd,
        "closed_net_pnl": round(closed_net_pnl, 2),
        "mtm_pnl": round(mtm_pnl, 2),
        "open_position": "LONG" if pos_dir == 1 else ("SHORT" if pos_dir == -1 else "FLAT"),
        "total_trades": total_trades,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 4) if profit_factor != float("inf") else None,
        "max_drawdown_usd": round(max_dd, 2),
        "sl_hits": sl_hits,
        "signal_exits": signal_exits,
    }


def main() -> None:
    results: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "fee_per_entry_usd": FEE_PER_ENTRY,
        "sl_sweep_grid": {"min": 0, "max": 3000, "step": 10},
        "combinations": [],
    }

    for ds in DATASETS:
        path = Path(ds["file"])
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        bars = data["bars"]
        first_utc = data.get("first_bar_utc") or datetime.fromtimestamp(
            bars[0]["time"], tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S UTC")
        last_utc = data.get("last_bar_utc") or datetime.fromtimestamp(
            bars[-1]["time"], tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S UTC")

        for preset in PRESETS:
            signals, signal_count = compute_utbot_signals(bars, a=preset["a"], c=preset["c"])
            sweep_results: List[Dict[str, Any]] = []

            for sl_usd in SL_GRID:
                res = run_backtest(
                    bars=bars,
                    signals=signals,
                    mult=ds["mult"],
                    sl_usd=float(sl_usd),
                    start_bar=preset["c"],
                )
                sweep_results.append(res)

            no_sl_res = sweep_results[0]
            optimal_res = max(sweep_results, key=lambda r: r["closed_net_pnl"])

            combo = {
                "symbol": ds["symbol"],
                "mult": ds["mult"],
                "preset": preset["name"],
                "a": preset["a"],
                "c": preset["c"],
                "date_range": f"{first_utc} -> {last_utc}",
                "bar_count": len(bars),
                "signal_count": signal_count,
                "no_sl": no_sl_res,
                "optimal": optimal_res,
                "sweep": sweep_results,
            }
            results["combinations"].append(combo)

    out_path = Path("reports/utbot_max_30m_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"Saved results to {out_path}")
    for c in results["combinations"]:
        opt = c["optimal"]
        nosl = c["no_sl"]
        print(
            f"{c['symbol']} | {c['preset']} (a={c['a']}, c={c['c']}) | "
            f"bars={c['bar_count']} sigs={c['signal_count']} | "
            f"No-SL=${nosl['closed_net_pnl']} | "
            f"Opt SL=${opt['sl_usd']:.0f} -> Net=${opt['closed_net_pnl']} "
            f"(MTM=${opt['mtm_pnl']}), Trades={opt['total_trades']}, "
            f"WR={opt['win_rate_pct']}%, PF={opt['profit_factor']}, "
            f"MaxDD=${opt['max_drawdown_usd']}, SL/Sig={opt['sl_hits']}/{opt['signal_exits']}"
        )


if __name__ == "__main__":
    main()
