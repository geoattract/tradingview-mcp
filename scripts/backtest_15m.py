#!/usr/bin/env python3
"""
15m Timeframe Backtest & Stop Loss Optimization for MNQ1! and MGC1!
using exact Pine v6 UT Bot Universal [V1] signal logic.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


CONFIGS = [
    {
        "symbol": "MNQ1!",
        "data_path": "reports/tv_MNQ1_15m.json",
        "mult": 2.0,
        "fee": 1.33,
        "eff_entry_a": 2.0,
        "eff_atr_len": 14,
        "preset": "Preset 2",
    },
    {
        "symbol": "MGC1!",
        "data_path": "reports/tv_MGC1_15m.json",
        "mult": 10.0,
        "fee": 2.09,
        "eff_entry_a": 1.7,
        "eff_atr_len": 14,
        "preset": "Preset 1",
    },
]

SL_SWEEP = [0] + list(range(20, 1001, 10))


def compute_ut_bot_signals(
    bars: List[Dict[str, Any]], eff_entry_a: float, eff_atr_len: int
) -> List[Dict[str, Any]]:
    """
    Compute exact Pine v6 UT Bot Universal [V1] Wilder's RMA ATR,
    entryStop ratchet, and rawBuy / rawSell signals.
    """
    n = len(bars)
    tr = [0.0] * n
    atr: List[Optional[float]] = [None] * n
    entry_stop: List[Optional[float]] = [None] * n
    raw_buy = [False] * n
    raw_sell = [False] * n

    for i in range(n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        c = float(bars[i]["close"])

        if i == 0:
            tr[i] = h - l
        else:
            prev_c = float(bars[i - 1]["close"])
            tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

        if i == eff_atr_len - 1:
            atr[i] = sum(tr[:eff_atr_len]) / eff_atr_len
        elif i >= eff_atr_len:
            prev_atr = atr[i - 1]
            assert prev_atr is not None
            atr[i] = (prev_atr * (eff_atr_len - 1) + tr[i]) / eff_atr_len

        if atr[i] is not None:
            n_loss = eff_entry_a * atr[i]
            if i == 0 or entry_stop[i - 1] is None:
                entry_stop[i] = c - n_loss
            else:
                prev_s = entry_stop[i - 1]
                prev_c = float(bars[i - 1]["close"])
                assert prev_s is not None
                if c > prev_s and prev_c > prev_s:
                    entry_stop[i] = max(prev_s, c - n_loss)
                elif c < prev_s and prev_c < prev_s:
                    entry_stop[i] = min(prev_s, c + n_loss)
                elif c > prev_s:
                    entry_stop[i] = c - n_loss
                else:
                    entry_stop[i] = c + n_loss

                if c > entry_stop[i] and prev_c <= prev_s:
                    raw_buy[i] = True
                if c < entry_stop[i] and prev_c >= prev_s:
                    raw_sell[i] = True

    signals = []
    for i in range(n):
        signals.append(
            {
                "bar_idx": i,
                "time": bars[i]["time"],
                "atr": atr[i],
                "entry_stop": entry_stop[i],
                "raw_buy": raw_buy[i],
                "raw_sell": raw_sell[i],
            }
        )
    return signals


def simulate_trades(
    bars: List[Dict[str, Any]],
    signals: List[Dict[str, Any]],
    mult: float,
    fee: float,
    sl_usd: float,
) -> Dict[str, Any]:
    """
    Simulate 1-contract trades with fill at close of signal bar,
    intrabar hard SL strictly after entry bar, and round-trip fee.
    """
    pos: Optional[str] = None
    entry_price: float = 0.0
    entry_bar: int = -1
    entry_time: int = 0
    trades: List[Dict[str, Any]] = []

    for i, bar in enumerate(bars):
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        t = int(bar["time"])
        sig = signals[i]
        buy_sig = sig["raw_buy"]
        sell_sig = sig["raw_sell"]

        sl_hit_dir: Optional[str] = None

        # 1. Check intrabar Hard Stop Loss strictly after entry bar
        if pos is not None and sl_usd > 0 and i > entry_bar:
            sl_pts = sl_usd / mult
            if pos == "long":
                sl_price = entry_price - sl_pts
                if l <= sl_price:
                    gross_pnl = (sl_price - entry_price) * mult
                    net_pnl = gross_pnl - fee
                    trades.append(
                        {
                            "dir": "long",
                            "entry_bar": entry_bar,
                            "exit_bar": i,
                            "entry_time": entry_time,
                            "exit_time": t,
                            "entry_price": entry_price,
                            "exit_price": sl_price,
                            "exit_reason": "SL",
                            "gross_pnl": round(gross_pnl, 4),
                            "fee": fee,
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    sl_hit_dir = "long"
                    pos = None
            elif pos == "short":
                sl_price = entry_price + sl_pts
                if h >= sl_price:
                    gross_pnl = (entry_price - sl_price) * mult
                    net_pnl = gross_pnl - fee
                    trades.append(
                        {
                            "dir": "short",
                            "entry_bar": entry_bar,
                            "exit_bar": i,
                            "entry_time": entry_time,
                            "exit_time": t,
                            "entry_price": entry_price,
                            "exit_price": sl_price,
                            "exit_reason": "SL",
                            "gross_pnl": round(gross_pnl, 4),
                            "fee": fee,
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    sl_hit_dir = "short"
                    pos = None

        # 2. Check signals at close of bar
        if pos == "long" and sell_sig:
            gross_pnl = (c - entry_price) * mult
            net_pnl = gross_pnl - fee
            trades.append(
                {
                    "dir": "long",
                    "entry_bar": entry_bar,
                    "exit_bar": i,
                    "entry_time": entry_time,
                    "exit_time": t,
                    "entry_price": entry_price,
                    "exit_price": c,
                    "exit_reason": "signal",
                    "gross_pnl": round(gross_pnl, 4),
                    "fee": fee,
                    "net_pnl": round(net_pnl, 4),
                }
            )
            pos = "short"
            entry_price = c
            entry_bar = i
            entry_time = t
        elif pos == "short" and buy_sig:
            gross_pnl = (entry_price - c) * mult
            net_pnl = gross_pnl - fee
            trades.append(
                {
                    "dir": "short",
                    "entry_bar": entry_bar,
                    "exit_bar": i,
                    "entry_time": entry_time,
                    "exit_time": t,
                    "entry_price": entry_price,
                    "exit_price": c,
                    "exit_reason": "signal",
                    "gross_pnl": round(gross_pnl, 4),
                    "fee": fee,
                    "net_pnl": round(net_pnl, 4),
                }
            )
            pos = "long"
            entry_price = c
            entry_bar = i
            entry_time = t
        elif pos is None:
            if buy_sig and sl_hit_dir != "long":
                pos = "long"
                entry_price = c
                entry_bar = i
                entry_time = t
            elif sell_sig and sl_hit_dir != "short":
                pos = "short"
                entry_price = c
                entry_bar = i
                entry_time = t

    # Compute closed-trade metrics
    net_pnls = [tr["net_pnl"] for tr in trades]
    total_net_pnl = round(sum(net_pnls), 2)
    num_trades = len(trades)
    wins = [p for p in net_pnls if p > 0]
    losses = [p for p in net_pnls if p < 0]
    win_rate = round((len(wins) / num_trades * 100.0), 2) if num_trades > 0 else 0.0
    gross_wins = sum(wins)
    gross_losses = abs(sum(losses))
    if gross_losses > 0:
        profit_factor: Optional[float] = round(gross_wins / gross_losses, 3)
    elif gross_wins > 0:
        profit_factor = None
    else:
        profit_factor = 0.0

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in net_pnls:
        equity += p
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd
    max_dd = round(max_dd, 2)

    sl_hits = sum(1 for tr in trades if tr["exit_reason"] == "SL")

    open_position = None
    if pos is not None:
        last_close = float(bars[-1]["close"])
        unrealized_gross = (
            (last_close - entry_price) * mult
            if pos == "long"
            else (entry_price - last_close) * mult
        )
        open_position = {
            "dir": pos,
            "entry_bar": entry_bar,
            "entry_time": entry_time,
            "entry_price": entry_price,
            "last_close": last_close,
            "unrealized_gross_pnl": round(unrealized_gross, 2),
            "unrealized_net_est": round(unrealized_gross - fee, 2),
        }

    return {
        "sl_usd": sl_usd,
        "net_pnl": total_net_pnl,
        "trades": num_trades,
        "wins": len(wins),
        "losses": len(losses),
        "sl_hits": sl_hits,
        "win_rate_pct": win_rate,
        "profit_factor": profit_factor,
        "max_drawdown": max_dd,
        "open_position": open_position,
        "trade_list": trades,
    }


def run_symbol(cfg: Dict[str, Any]) -> Dict[str, Any]:
    with open(cfg["data_path"], "r", encoding="utf-8") as f:
        dataset = json.load(f)

    bars = dataset["bars"]
    signals = compute_ut_bot_signals(bars, cfg["eff_entry_a"], cfg["eff_atr_len"])
    total_buy_signals = sum(1 for s in signals if s["raw_buy"])
    total_sell_signals = sum(1 for s in signals if s["raw_sell"])

    sweep_results = []
    no_sl_result = None

    for sl in SL_SWEEP:
        res = simulate_trades(
            bars=bars,
            signals=signals,
            mult=cfg["mult"],
            fee=cfg["fee"],
            sl_usd=float(sl),
        )
        summary_row = {k: v for k, v in res.items() if k != "trade_list"}
        sweep_results.append(summary_row)
        if sl == 0:
            no_sl_result = res

    # Rank SL > 0 (or all SL levels, let's check both best overall and best SL > 0)
    ranked_all = sorted(
        sweep_results,
        key=lambda r: (r["net_pnl"], -r["max_drawdown"], -r["sl_usd"]),
        reverse=True,
    )
    ranked_sl_only = sorted(
        [r for r in sweep_results if r["sl_usd"] > 0],
        key=lambda r: (r["net_pnl"], -r["max_drawdown"], -r["sl_usd"]),
        reverse=True,
    )

    first_dt = datetime.fromtimestamp(bars[0]["time"], tz=timezone.utc).isoformat()
    last_dt = datetime.fromtimestamp(bars[-1]["time"], tz=timezone.utc).isoformat()

    return {
        "symbol": cfg["symbol"],
        "timeframe": "15m",
        "preset": cfg["preset"],
        "eff_entry_a": cfg["eff_entry_a"],
        "eff_atr_len": cfg["eff_atr_len"],
        "mult": cfg["mult"],
        "fee_round_trip": cfg["fee"],
        "bar_count": len(bars),
        "start_time_utc": first_dt,
        "end_time_utc": last_dt,
        "signal_counts": {
            "raw_buy": total_buy_signals,
            "raw_sell": total_sell_signals,
            "total": total_buy_signals + total_sell_signals,
        },
        "no_sl": {k: v for k, v in no_sl_result.items() if k != "trade_list"}
        if no_sl_result
        else None,
        "best_sl": ranked_sl_only[0],
        "best_overall": ranked_all[0],
        "top_3_sl": ranked_sl_only[:3],
        "sweep": sweep_results,
    }


def main() -> None:
    results = {}
    for cfg in CONFIGS:
        res = run_symbol(cfg)
        results[cfg["symbol"]] = res

    out_path = Path("reports/backtest_15m.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    for sym, res in results.items():
        print(f"=== {sym} ({res['preset']}, a={res['eff_entry_a']}, atr={res['eff_atr_len']}) ===")
        print(f"Bars: {res['bar_count']} ({res['start_time_utc']} -> {res['end_time_utc']})")
        print(f"Signals: Buy={res['signal_counts']['raw_buy']}, Sell={res['signal_counts']['raw_sell']}")
        no_sl = res["no_sl"]
        print(
            f"No-SL: Net=${no_sl['net_pnl']}, Trades={no_sl['trades']}, "
            f"WR={no_sl['win_rate_pct']}%, PF={no_sl['profit_factor']}, "
            f"MaxDD=${no_sl['max_drawdown']}, Open={no_sl['open_position']}"
        )
        best = res["best_sl"]
        print(
            f"Best-SL (${int(best['sl_usd'])}): Net=${best['net_pnl']}, Trades={best['trades']}, "
            f"WR={best['win_rate_pct']}%, PF={best['profit_factor']}, "
            f"MaxDD=${best['max_drawdown']}, Open={best['open_position']}"
        )
        print("Top 3 SL levels:")
        for idx, row in enumerate(res["top_3_sl"], 1):
            print(
                f"  #{idx}: SL=${int(row['sl_usd'])} | Net=${row['net_pnl']} | "
                f"Trades={row['trades']} | WR={row['win_rate_pct']}% | "
                f"PF={row['profit_factor']} | MaxDD=${row['max_drawdown']}"
            )
        print()


if __name__ == "__main__":
    main()
