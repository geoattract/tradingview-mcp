"""Full historical 5m timeframe backtest and Stop Loss optimization for MNQ1! and MGC1!
using exact Pine v6 UT Bot Universal [V1] signal logic.
"""

import datetime
import json
from pathlib import Path

OCT1_SGT_TS = 1790784000  # 2026-10-01 00:00:00 +08:00
SGT_TZ = datetime.timezone(datetime.timedelta(hours=8))


def format_sgt(ts: int) -> str:
    """Format a Unix timestamp in UTC+8 (SGT)."""
    return datetime.datetime.fromtimestamp(ts, tz=SGT_TZ).strftime("%Y-%m-%d %H:%M:%S +08:00")


def compute_ut_bot_signals(bars: list[dict], a: float, atr_len: int = 14) -> list[dict]:
    """Compute exact Pine v6 UT Bot Universal [V1] ATR, entryStop, and rawBuy/rawSell signals."""
    n = len(bars)
    trs: list[float] = []
    atrs: list[float | None] = [None] * n
    entry_stops: list[float | None] = [None] * n
    signals: list[dict] = []

    for i, bar in enumerate(bars):
        high = float(bar["high"])
        low = float(bar["low"])
        close = float(bar["close"])

        if i == 0:
            tr = high - low
        else:
            prev_close = float(bars[i - 1]["close"])
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

        # Wilder's RMA ATR
        if i == atr_len - 1:
            atrs[i] = sum(trs[:atr_len]) / atr_len
        elif i >= atr_len:
            prev_rma = atrs[i - 1]
            assert prev_rma is not None
            atrs[i] = (prev_rma * (atr_len - 1) + tr) / atr_len

        atr_val = atrs[i]
        raw_buy = False
        raw_sell = False

        if atr_val is not None:
            n_loss = a * atr_val
            prev_s = entry_stops[i - 1] if i > 0 else None

            if prev_s is None:
                entry_stops[i] = close - n_loss
            else:
                prev_close = float(bars[i - 1]["close"])
                if close > prev_s and prev_close > prev_s:
                    entry_stops[i] = max(prev_s, close - n_loss)
                elif close < prev_s and prev_close < prev_s:
                    entry_stops[i] = min(prev_s, close + n_loss)
                elif close > prev_s:
                    entry_stops[i] = close - n_loss
                else:
                    entry_stops[i] = close + n_loss

                curr_s = entry_stops[i]
                assert curr_s is not None
                raw_buy = prev_close <= prev_s and close > curr_s
                raw_sell = prev_close >= prev_s and close < curr_s

        signals.append(
            {
                "bar_idx": i,
                "time": int(bar["time"]),
                "open": float(bar["open"]),
                "high": high,
                "low": low,
                "close": close,
                "atr": atr_val,
                "entry_stop": entry_stops[i],
                "raw_buy": raw_buy,
                "raw_sell": raw_sell,
            }
        )

    return signals


def simulate_backtest(
    signals: list[dict],
    mult: float,
    fee: float,
    sl_usd: float,
    min_trade_ts: int = OCT1_SGT_TS,
) -> dict:
    """Simulate 1-contract execution with intrabar SL and opposite-signal reversals."""
    pos_dir: str | None = None
    entry_price: float = 0.0
    entry_bar: int = -1
    entry_time: int = 0

    closed_trades: list[dict] = []

    for row in signals:
        if row["time"] < min_trade_ts:
            continue

        i = row["bar_idx"]
        high = row["high"]
        low = row["low"]
        close = row["close"]
        raw_buy = row["raw_buy"]
        raw_sell = row["raw_sell"]

        sl_hit_this_bar = False
        closed_dir_this_bar: str | None = None

        # 1. Intrabar Hard Stop Loss check strictly after entry bar
        if pos_dir is not None and i > entry_bar and sl_usd > 0:
            sl_pts = sl_usd / mult
            if pos_dir == "LONG":
                stop_price = entry_price - sl_pts
                if low <= stop_price:
                    gross_pnl = (stop_price - entry_price) * mult
                    net_pnl = gross_pnl - fee
                    closed_trades.append(
                        {
                            "dir": "LONG",
                            "entry_bar": entry_bar,
                            "exit_bar": i,
                            "entry_time": entry_time,
                            "exit_time": row["time"],
                            "entry_price": entry_price,
                            "exit_price": stop_price,
                            "exit_reason": "SL",
                            "gross_pnl": round(gross_pnl, 4),
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    pos_dir = None
                    sl_hit_this_bar = True
                    closed_dir_this_bar = "LONG"
            elif pos_dir == "SHORT":
                stop_price = entry_price + sl_pts
                if high >= stop_price:
                    gross_pnl = (entry_price - stop_price) * mult
                    net_pnl = gross_pnl - fee
                    closed_trades.append(
                        {
                            "dir": "SHORT",
                            "entry_bar": entry_bar,
                            "exit_bar": i,
                            "entry_time": entry_time,
                            "exit_time": row["time"],
                            "entry_price": entry_price,
                            "exit_price": stop_price,
                            "exit_reason": "SL",
                            "gross_pnl": round(gross_pnl, 4),
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    pos_dir = None
                    sl_hit_this_bar = True
                    closed_dir_this_bar = "SHORT"

        # 2. Signal handling at bar close
        if pos_dir is None:
            if raw_buy and not (sl_hit_this_bar and closed_dir_this_bar == "LONG"):
                pos_dir = "LONG"
                entry_price = close
                entry_bar = i
                entry_time = row["time"]
            elif raw_sell and not (sl_hit_this_bar and closed_dir_this_bar == "SHORT"):
                pos_dir = "SHORT"
                entry_price = close
                entry_bar = i
                entry_time = row["time"]
        else:
            if pos_dir == "LONG" and raw_sell:
                gross_pnl = (close - entry_price) * mult
                net_pnl = gross_pnl - fee
                closed_trades.append(
                    {
                        "dir": "LONG",
                        "entry_bar": entry_bar,
                        "exit_bar": i,
                        "entry_time": entry_time,
                        "exit_time": row["time"],
                        "entry_price": entry_price,
                        "exit_price": close,
                        "exit_reason": "SIGNAL",
                        "gross_pnl": round(gross_pnl, 4),
                        "net_pnl": round(net_pnl, 4),
                    }
                )
                pos_dir = "SHORT"
                entry_price = close
                entry_bar = i
                entry_time = row["time"]
            elif pos_dir == "SHORT" and raw_buy:
                gross_pnl = (entry_price - close) * mult
                net_pnl = gross_pnl - fee
                closed_trades.append(
                    {
                        "dir": "SHORT",
                        "entry_bar": entry_bar,
                        "exit_bar": i,
                        "entry_time": entry_time,
                        "exit_time": row["time"],
                        "entry_price": entry_price,
                        "exit_price": close,
                        "exit_reason": "SIGNAL",
                        "gross_pnl": round(gross_pnl, 4),
                        "net_pnl": round(net_pnl, 4),
                    }
                )
                pos_dir = "LONG"
                entry_price = close
                entry_bar = i
                entry_time = row["time"]

    # Closed-trade metrics
    num_trades = len(closed_trades)
    net_pnls = [t["net_pnl"] for t in closed_trades]
    total_net_pnl = sum(net_pnls)
    wins = [p for p in net_pnls if p > 0]
    losses = [p for p in net_pnls if p <= 0]
    win_rate = (len(wins) / num_trades * 100.0) if num_trades > 0 else 0.0

    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > 0:
        profit_factor: float | None = round(gross_win / gross_loss, 4)
    elif gross_win > 0:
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

    sl_hits = sum(1 for t in closed_trades if t["exit_reason"] == "SL")
    signal_exits = sum(1 for t in closed_trades if t["exit_reason"] == "SIGNAL")

    # Open position at final bar
    open_position = None
    mtm_total_pnl = total_net_pnl
    if pos_dir is not None:
        last_close = signals[-1]["close"]
        if pos_dir == "LONG":
            open_gross = (last_close - entry_price) * mult
        else:
            open_gross = (entry_price - last_close) * mult
        open_net = open_gross - fee
        mtm_total_pnl = total_net_pnl + open_net
        open_position = {
            "dir": pos_dir,
            "entry_bar": entry_bar,
            "entry_time": entry_time,
            "entry_time_sgt": format_sgt(entry_time),
            "entry_price": entry_price,
            "last_close": last_close,
            "unrealized_gross_pnl": round(open_gross, 2),
            "unrealized_net_pnl_after_fee": round(open_net, 2),
        }

    return {
        "sl_usd": sl_usd,
        "net_pnl": round(total_net_pnl, 2),
        "mtm_total_pnl": round(mtm_total_pnl, 2),
        "trades": num_trades,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(win_rate, 2),
        "profit_factor": profit_factor,
        "max_drawdown": round(max_dd, 2),
        "sl_hits": sl_hits,
        "signal_exits": signal_exits,
        "open_position": open_position,
    }


def run_instrument(config: dict) -> dict:
    """Load data, compute signals, and sweep SL levels for one instrument."""
    with open(config["path"], "r", encoding="utf-8") as fp:
        data = json.load(fp)

    bars = data["bars"]
    oct1_ts = int(data.get("oct1_sgt_ts", OCT1_SGT_TS))
    signals = compute_ut_bot_signals(bars, a=config["a"], atr_len=config["atr_len"])

    tradeable_signals = [s for s in signals if s["time"] >= oct1_ts]
    buy_count = sum(1 for s in tradeable_signals if s["raw_buy"])
    sell_count = sum(1 for s in tradeable_signals if s["raw_sell"])

    sl_levels = [0] + list(range(20, 1501, 10))
    sweep_results = [
        simulate_backtest(
            signals,
            mult=config["mult"],
            fee=config["fee"],
            sl_usd=float(sl),
            min_trade_ts=oct1_ts,
        )
        for sl in sl_levels
    ]

    no_sl_result = sweep_results[0]
    sorted_by_pnl = sorted(
        sweep_results,
        key=lambda r: (r["net_pnl"], -r["max_drawdown"], r["sl_usd"]),
        reverse=True,
    )
    best_result = sorted_by_pnl[0]
    top_5 = sorted_by_pnl[:5]

    return {
        "symbol": config["symbol"],
        "timeframe": data.get("timeframe", "5"),
        "bar_count": len(bars),
        "bars_from_oct1": len(tradeable_signals),
        "oct1_sgt_ts": oct1_ts,
        "first_bar_time": bars[0]["time"],
        "first_bar_time_sgt": format_sgt(bars[0]["time"]),
        "last_bar_time": bars[-1]["time"],
        "last_bar_time_sgt": format_sgt(bars[-1]["time"]),
        "params": {
            "effEntryA": config["a"],
            "effAtrLen": config["atr_len"],
            "multiplier": config["mult"],
            "round_trip_fee": config["fee"],
        },
        "signal_counts": {
            "raw_buy": buy_count,
            "raw_sell": sell_count,
            "total": buy_count + sell_count,
        },
        "no_sl": no_sl_result,
        "best_sl": best_result,
        "top_5_sl": top_5,
        "sweep": sweep_results,
    }


def main() -> None:
    configs = [
        {
            "symbol": "MNQ1!",
            "path": "reports/tv_full_MNQ1_5m.json",
            "mult": 2.0,
            "fee": 1.33,
            "a": 2.0,
            "atr_len": 14,
        },
        {
            "symbol": "MGC1!",
            "path": "reports/tv_full_MGC1_5m.json",
            "mult": 10.0,
            "fee": 2.09,
            "a": 1.7,
            "atr_len": 14,
        },
    ]

    results = {}
    for cfg in configs:
        res = run_instrument(cfg)
        results[cfg["symbol"]] = res

        print(
            f"=== {cfg['symbol']} (5m FULL, a={cfg['a']}, atr={cfg['atr_len']}, "
            f"mult=${cfg['mult']}, fee=${cfg['fee']}) ==="
        )
        print(
            f"Bars: {res['bar_count']} (from Oct 1: {res['bars_from_oct1']}) | "
            f"Range (UTC+8): {res['first_bar_time_sgt']} -> {res['last_bar_time_sgt']}"
        )
        print(f"Signals: {res['signal_counts']}")
        no_sl = res["no_sl"]
        print(
            f"No SL ($0): Closed Net P&L=${no_sl['net_pnl']:.2f}, "
            f"Open Unrealized=${no_sl['open_position']['unrealized_gross_pnl'] if no_sl['open_position'] else 0.0:.2f} "
            f"(after fee: ${no_sl['open_position']['unrealized_net_pnl_after_fee'] if no_sl['open_position'] else 0.0:.2f}, MTM=${no_sl['mtm_total_pnl']:.2f}), "
            f"Trades={no_sl['trades']}, WR={no_sl['win_rate']:.2f}%, PF={no_sl['profit_factor']}, "
            f"MaxDD=${no_sl['max_drawdown']:.2f}, SL_hits={no_sl['sl_hits']}"
        )
        best = res["best_sl"]
        print(
            f"Best SL (${best['sl_usd']:.0f}): Closed Net P&L=${best['net_pnl']:.2f}, "
            f"Open Unrealized=${best['open_position']['unrealized_gross_pnl'] if best['open_position'] else 0.0:.2f} "
            f"(after fee: ${best['open_position']['unrealized_net_pnl_after_fee'] if best['open_position'] else 0.0:.2f}, MTM=${best['mtm_total_pnl']:.2f}), "
            f"Trades={best['trades']}, WR={best['win_rate']:.2f}%, PF={best['profit_factor']}, "
            f"MaxDD=${best['max_drawdown']:.2f}, SL_hits={best['sl_hits']}"
        )
        print("Top 5 SL levels:")
        for rank, item in enumerate(res["top_5_sl"], 1):
            print(
                f"  #{rank}: SL=${item['sl_usd']:.0f} -> Net P&L=${item['net_pnl']:.2f}, "
                f"Trades={item['trades']}, WR={item['win_rate']:.2f}%, PF={item['profit_factor']}, "
                f"MaxDD=${item['max_drawdown']:.2f}, SL_hits={item['sl_hits']}"
            )
        print()

    out_path = Path("reports/backtest_5m_full.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fp:
        json.dump(results, fp, indent=2)
    print(f"Saved full results to {out_path}")


if __name__ == "__main__":
    main()
