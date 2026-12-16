#!/usr/bin/env python3
"""Full historical 30m timeframe backtest (2026-10-01 00:00 +08:00 to present,
with pre-Oct 1 warmup) and Stop Loss optimization for MNQ1! and MGC1!
using exact Pine v6 UT Bot Universal [V1] signal logic.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))
OCT1_SGT_TS = 1790784000  # 2026-10-01 00:00:00 +08:00


def fmt_sgt(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d %H:%M:%S %z")


def compute_ut_bot_signals(
    bars: list[dict[str, Any]], a: float, atr_len: int = 14
) -> list[dict[str, Any]]:
    """Compute exact Pine v6 UT Bot Universal [V1] ATR, entryStop, and rawBuy/rawSell
    across all bars from index 0.
    """
    n = len(bars)
    tr = [0.0] * n
    atr: list[float | None] = [None] * n
    entry_stop: list[float | None] = [None] * n
    raw_buy = [False] * n
    raw_sell = [False] * n

    for i in range(n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        if i == 0:
            tr[i] = h - l
        else:
            pc = float(bars[i - 1]["close"])
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))

        if i == atr_len - 1:
            atr[i] = sum(tr[:atr_len]) / atr_len
        elif i >= atr_len:
            prev_atr = atr[i - 1]
            assert prev_atr is not None
            atr[i] = (prev_atr * (atr_len - 1) + tr[i]) / atr_len

        cur_atr = atr[i]
        if cur_atr is not None:
            n_loss = a * cur_atr
            c = float(bars[i]["close"])
            prev_s = entry_stop[i - 1] if i > 0 else None
            if prev_s is None:
                entry_stop[i] = c - n_loss
            else:
                pc = float(bars[i - 1]["close"])
                if c > prev_s and pc > prev_s:
                    entry_stop[i] = max(prev_s, c - n_loss)
                elif c < prev_s and pc < prev_s:
                    entry_stop[i] = min(prev_s, c + n_loss)
                elif c > prev_s:
                    entry_stop[i] = c - n_loss
                else:
                    entry_stop[i] = c + n_loss

            if prev_s is not None:
                pc = float(bars[i - 1]["close"])
                cur_s = entry_stop[i]
                assert cur_s is not None
                raw_buy[i] = pc <= prev_s and c > cur_s
                raw_sell[i] = pc >= prev_s and c < cur_s

    enriched: list[dict[str, Any]] = []
    for i, b in enumerate(bars):
        enriched.append(
            {
                "idx": i,
                "time": int(b["time"]),
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(bars[i]["low"]),
                "close": float(b["close"]),
                "atr": atr[i],
                "entryStop": entry_stop[i],
                "rawBuy": raw_buy[i],
                "rawSell": raw_sell[i],
            }
        )
    return enriched


def simulate_backtest(
    bars: list[dict[str, Any]],
    mult: float,
    fee: float,
    sl_usd: float,
) -> dict[str, Any]:
    """Simulate 1-contract trades with fill at close and intrabar hard SL."""
    pos_dir: str | None = None  # "LONG" or "SHORT"
    entry_price = 0.0
    entry_bar = -1
    entry_time = 0

    closed_trades: list[dict[str, Any]] = []

    for i, b in enumerate(bars):
        h = b["high"]
        l = b["low"]
        c = b["close"]
        t = b["time"]
        buy_sig = b["rawBuy"]
        sell_sig = b["rawSell"]

        if pos_dir is not None:
            sl_hit = False
            if sl_usd > 0 and i > entry_bar:
                sl_dist = sl_usd / mult
                if pos_dir == "LONG":
                    sl_price = entry_price - sl_dist
                    if l <= sl_price:
                        gross_pnl = (sl_price - entry_price) * mult
                        net_pnl = gross_pnl - fee
                        closed_trades.append(
                            {
                                "direction": pos_dir,
                                "entry_bar": entry_bar,
                                "entry_time": entry_time,
                                "entry_price": entry_price,
                                "exit_bar": i,
                                "exit_time": t,
                                "exit_price": sl_price,
                                "exit_reason": "SL",
                                "gross_pnl": round(gross_pnl, 4),
                                "fee": fee,
                                "net_pnl": round(net_pnl, 4),
                            }
                        )
                        closed_dir = pos_dir
                        pos_dir = None
                        sl_hit = True
                        if closed_dir == "LONG" and sell_sig:
                            pos_dir = "SHORT"
                            entry_price = c
                            entry_bar = i
                            entry_time = t
                else:  # SHORT
                    sl_price = entry_price + sl_dist
                    if h >= sl_price:
                        gross_pnl = (entry_price - sl_price) * mult
                        net_pnl = gross_pnl - fee
                        closed_trades.append(
                            {
                                "direction": pos_dir,
                                "entry_bar": entry_bar,
                                "entry_time": entry_time,
                                "entry_price": entry_price,
                                "exit_bar": i,
                                "exit_time": t,
                                "exit_price": sl_price,
                                "exit_reason": "SL",
                                "gross_pnl": round(gross_pnl, 4),
                                "fee": fee,
                                "net_pnl": round(net_pnl, 4),
                            }
                        )
                        closed_dir = pos_dir
                        pos_dir = None
                        sl_hit = True
                        if closed_dir == "SHORT" and buy_sig:
                            pos_dir = "LONG"
                            entry_price = c
                            entry_bar = i
                            entry_time = t

            if not sl_hit and pos_dir is not None:
                if pos_dir == "LONG" and sell_sig:
                    gross_pnl = (c - entry_price) * mult
                    net_pnl = gross_pnl - fee
                    closed_trades.append(
                        {
                            "direction": pos_dir,
                            "entry_bar": entry_bar,
                            "entry_time": entry_time,
                            "entry_price": entry_price,
                            "exit_bar": i,
                            "exit_time": t,
                            "exit_price": c,
                            "exit_reason": "Signal",
                            "gross_pnl": round(gross_pnl, 4),
                            "fee": fee,
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    pos_dir = "SHORT"
                    entry_price = c
                    entry_bar = i
                    entry_time = t
                elif pos_dir == "SHORT" and buy_sig:
                    gross_pnl = (entry_price - c) * mult
                    net_pnl = gross_pnl - fee
                    closed_trades.append(
                        {
                            "direction": pos_dir,
                            "entry_bar": entry_bar,
                            "entry_time": entry_time,
                            "entry_price": entry_price,
                            "exit_bar": i,
                            "exit_time": t,
                            "exit_price": c,
                            "exit_reason": "Signal",
                            "gross_pnl": round(gross_pnl, 4),
                            "fee": fee,
                            "net_pnl": round(net_pnl, 4),
                        }
                    )
                    pos_dir = "LONG"
                    entry_price = c
                    entry_bar = i
                    entry_time = t
        else:
            if buy_sig:
                pos_dir = "LONG"
                entry_price = c
                entry_bar = i
                entry_time = t
            elif sell_sig:
                pos_dir = "SHORT"
                entry_price = c
                entry_bar = i
                entry_time = t

    n_trades = len(closed_trades)
    net_pnl = sum(tr["net_pnl"] for tr in closed_trades)
    gross_profit = sum(tr["net_pnl"] for tr in closed_trades if tr["net_pnl"] > 0)
    gross_loss = abs(sum(tr["net_pnl"] for tr in closed_trades if tr["net_pnl"] < 0))
    wins = sum(1 for tr in closed_trades if tr["net_pnl"] > 0)
    losses = n_trades - wins
    win_rate = (wins / n_trades * 100.0) if n_trades > 0 else 0.0
    if gross_loss > 0:
        profit_factor: float | None = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for tr in closed_trades:
        equity += tr["net_pnl"]
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    open_position = None
    open_unr = 0.0
    if pos_dir is not None and bars:
        last_close = bars[-1]["close"]
        if pos_dir == "LONG":
            unr = (last_close - entry_price) * mult - fee
        else:
            unr = (entry_price - last_close) * mult - fee
        open_unr = round(unr, 2)
        open_position = {
            "direction": pos_dir,
            "entry_bar": entry_bar,
            "entry_time": entry_time,
            "entry_time_sgt": fmt_sgt(entry_time),
            "entry_price": entry_price,
            "last_close": last_close,
            "unrealized_net_pnl": open_unr,
        }

    return {
        "sl_usd": sl_usd,
        "net_pnl": round(net_pnl, 2),
        "open_unrealized_pnl": open_unr,
        "total_equity_pnl": round(net_pnl + open_unr, 2),
        "trades": n_trades,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 2),
        "profit_factor": round(profit_factor, 4) if profit_factor not in (None, float("inf")) else None,
        "max_drawdown": round(max_dd, 2),
        "sl_exits": sum(1 for tr in closed_trades if tr["exit_reason"] == "SL"),
        "signal_exits": sum(1 for tr in closed_trades if tr["exit_reason"] == "Signal"),
        "open_position": open_position,
    }


def run_symbol(
    name: str,
    data_path: Path,
    mult: float,
    fee: float,
    a: float,
    atr_len: int,
    sl_levels: list[int],
    start_ts: int = OCT1_SGT_TS,
) -> dict[str, Any]:
    raw = json.loads(data_path.read_text(encoding="utf-8"))
    bars_raw = raw["bars"]
    dataset_oct1_ts = int(raw.get("oct1_sgt_ts", start_ts))
    if dataset_oct1_ts != start_ts:
        raise ValueError(f"{name}: oct1_sgt_ts mismatch {dataset_oct1_ts} != {start_ts}")

    enriched_all = compute_ut_bot_signals(bars_raw, a=a, atr_len=atr_len)
    trade_bars = [b for b in enriched_all if b["time"] >= start_ts]

    sweep_results = [simulate_backtest(trade_bars, mult=mult, fee=fee, sl_usd=sl) for sl in sl_levels]
    no_sl = sweep_results[0]

    sl_only = [r for r in sweep_results if r["sl_usd"] > 0]
    sorted_sl = sorted(sl_only, key=lambda r: (r["net_pnl"], -r["max_drawdown"]), reverse=True)
    best_sl = sorted_sl[0]
    top5_sl = sorted_sl[:5]

    first_all = enriched_all[0]
    first_trade = trade_bars[0]
    last_bar = trade_bars[-1]

    return {
        "symbol": name,
        "dataset": str(data_path.relative_to(ROOT)),
        "total_bars_with_warmup": len(enriched_all),
        "warmup_bars": len(enriched_all) - len(trade_bars),
        "trade_bars": len(trade_bars),
        "first_warmup_bar_time": first_all["time"],
        "first_warmup_bar_sgt": fmt_sgt(first_all["time"]),
        "first_trade_bar_time": first_trade["time"],
        "first_trade_bar_sgt": fmt_sgt(first_trade["time"]),
        "last_bar_time": last_bar["time"],
        "last_bar_sgt": fmt_sgt(last_bar["time"]),
        "last_bar_close": last_bar["close"],
        "last_bar_atr": round(last_bar["atr"], 4) if last_bar["atr"] is not None else None,
        "last_bar_entry_stop": round(last_bar["entryStop"], 4) if last_bar["entryStop"] is not None else None,
        "trade_window_buy_signals": sum(1 for b in trade_bars if b["rawBuy"]),
        "trade_window_sell_signals": sum(1 for b in trade_bars if b["rawSell"]),
        "params": {"effEntryA": a, "effAtrLen": atr_len, "mult": mult, "fee_rt": fee, "oct1_sgt_ts": start_ts},
        "no_sl": no_sl,
        "best_sl": best_sl,
        "top5_sl": top5_sl,
        "sweep": sweep_results,
    }


def main() -> None:
    sl_levels = [0] + list(range(20, 1501, 10))
    mnq = run_symbol(
        name="MNQ1!",
        data_path=ROOT / "reports" / "tv_full_MNQ1_30m.json",
        mult=2.0,
        fee=1.33,
        a=2.0,
        atr_len=14,
        sl_levels=sl_levels,
    )
    mgc = run_symbol(
        name="MGC1!",
        data_path=ROOT / "reports" / "tv_full_MGC1_30m.json",
        mult=10.0,
        fee=2.09,
        a=1.7,
        atr_len=14,
        sl_levels=sl_levels,
    )

    out = {
        "timeframe": "30m",
        "start_ts": OCT1_SGT_TS,
        "start_sgt": fmt_sgt(OCT1_SGT_TS),
        "sl_sweep": sl_levels,
        "results": {
            "MNQ1!": mnq,
            "MGC1!": mgc,
        },
    }

    out_path = ROOT / "reports" / "backtest_30m_full.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")

    for sym_key in ("MNQ1!", "MGC1!"):
        r = out["results"][sym_key]
        print(f"=== {sym_key} (Total={r['total_bars_with_warmup']}, Warmup={r['warmup_bars']}, Trade={r['trade_bars']}) ===")
        print(f"  Warmup start (SGT): {r['first_warmup_bar_sgt']}")
        print(f"  Trade start  (SGT): {r['first_trade_bar_sgt']}")
        print(f"  Last bar     (SGT): {r['last_bar_sgt']} | close={r['last_bar_close']}, entryStop={r['last_bar_entry_stop']}, atr={r['last_bar_atr']}")
        print(f"  Signals (>= Oct 1): Buy={r['trade_window_buy_signals']}, Sell={r['trade_window_sell_signals']}")
        n0 = r["no_sl"]
        print(
            f"  No-SL: ClosedNet=${n0['net_pnl']:.2f}, OpenUnr=${n0['open_unrealized_pnl']:.2f}, "
            f"Trades={n0['trades']}, WR={n0['win_rate']:.2f}%, PF={n0['profit_factor']}, "
            f"MaxDD=${n0['max_drawdown']:.2f}, SL_hits={n0['sl_exits']}"
        )
        bs = r["best_sl"]
        print(
            f"  Best-SL (${bs['sl_usd']}): ClosedNet=${bs['net_pnl']:.2f}, OpenUnr=${bs['open_unrealized_pnl']:.2f}, "
            f"Trades={bs['trades']}, WR={bs['win_rate']:.2f}%, PF={bs['profit_factor']}, "
            f"MaxDD=${bs['max_drawdown']:.2f}, SL_hits={bs['sl_exits']}"
        )
        print("  Top 5 SL:")
        for t in r["top5_sl"]:
            print(
                f"    SL=${t['sl_usd']}: ClosedNet=${t['net_pnl']:.2f}, OpenUnr=${t['open_unrealized_pnl']:.2f}, "
                f"Trades={t['trades']}, WR={t['win_rate']:.2f}%, PF={t['profit_factor']}, "
                f"MaxDD=${t['max_drawdown']:.2f}, SL_hits={t['sl_exits']}"
            )


if __name__ == "__main__":
    main()
