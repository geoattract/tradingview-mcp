#!/usr/bin/env python3
"""
Independent QA Audit Script for 15m UT Bot Backtest
Audits:
  1. OHLCV Data Integrity (tv_full_MNQ1_15m.json, tv_full_MGC1_15m.json)
  2. Independent Pine v6 UT Bot Universal [V1] Signal Reproduction
  3. Cent-for-Cent ($0.01) P&L, SL, Win Rate, PF, Max DD, and Edge Cases
"""

import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))
OCT1_SGT_TS = 1790784000  # 2026-10-01T00:00:00+08:00


def fmt_sgt(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=SGT).isoformat()


def check_ohlcv_integrity(symbol: str, data_path: Path, expected: dict) -> dict:
    with open(data_path) as f:
        raw = json.load(f)

    bars = raw["bars"]
    n = len(bars)
    errors = []

    # Check null/NaN and OHLC bounds
    nan_count = 0
    ohlc_violations = 0
    neg_vol = 0
    non_monotonic = 0
    duplicates = 0
    seen_ts = set()

    for i, b in enumerate(bars):
        t = b.get("time")
        o, h, l, c, v = b.get("open"), b.get("high"), b.get("low"), b.get("close"), b.get("volume")
        vals = [t, o, h, l, c, v]
        if any(x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) for x in vals):
            nan_count += 1
            continue
        if t in seen_ts:
            duplicates += 1
        seen_ts.add(t)
        if i > 0 and t <= bars[i - 1]["time"]:
            non_monotonic += 1
        if not (l <= o <= h and l <= c <= h and l <= h):
            ohlc_violations += 1
        if v < 0:
            neg_vol += 1

    warmup_bars = [b for b in bars if b["time"] < OCT1_SGT_TS]
    window_bars = [b for b in bars if b["time"] >= OCT1_SGT_TS]

    all_start_sgt = fmt_sgt(bars[0]["time"])
    all_end_sgt = fmt_sgt(bars[-1]["time"])
    win_start_sgt = fmt_sgt(window_bars[0]["time"])
    win_end_sgt = fmt_sgt(window_bars[-1]["time"])

    checks = {
        "total_bars_match": n == expected["total_bars"],
        "warmup_bars_match": len(warmup_bars) == expected["warmup_bars"],
        "window_bars_match": len(window_bars) == expected["window_bars"],
        "strictly_monotonic": non_monotonic == 0,
        "zero_duplicates": duplicates == 0,
        "zero_nan_null": nan_count == 0,
        "valid_ohlc_bounds": ohlc_violations == 0,
        "non_negative_volume": neg_vol == 0,
        "all_start_sgt_match": all_start_sgt == expected["all_start_sgt"],
        "all_end_sgt_match": all_end_sgt == expected["all_end_sgt"],
        "window_start_sgt_match": win_start_sgt == expected["window_start_sgt"],
        "window_end_sgt_match": win_end_sgt == expected["window_end_sgt"],
        "oct1_ts_exact": window_bars[0]["time"] == OCT1_SGT_TS,
    }

    return {
        "symbol": symbol,
        "passed": all(checks.values()),
        "total_bars": n,
        "warmup_bars": len(warmup_bars),
        "window_bars": len(window_bars),
        "all_start_sgt": all_start_sgt,
        "all_end_sgt": all_end_sgt,
        "window_start_sgt": win_start_sgt,
        "window_end_sgt": win_end_sgt,
        "non_monotonic": non_monotonic,
        "duplicates": duplicates,
        "nan_count": nan_count,
        "ohlc_violations": ohlc_violations,
        "neg_vol": neg_vol,
        "checks": checks,
        "bars": bars,
    }


def compute_pine_ut_bot(bars: list, a: float, c: int) -> list:
    """
    Independent Pine v6 UT Bot Universal [V1] implementation:
      xATR = ta.atr(c)  [Wilder's RMA of True Range, SMA seeded on first c bars]
      nLoss = a * xATR
      xATRTrailingStop = ...
      ema = ta.ema(close, 1) == close
      buy = close > xATRTrailingStop and crossover(close, xATRTrailingStop)
      sell = close < xATRTrailingStop and crossover(xATRTrailingStop, close)
    Returns list of signals: None, 'buy', or 'sell' for each bar index.
    """
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        h = bars[i]["high"]
        l = bars[i]["low"]
        if i == 0:
            tr[i] = h - l
        else:
            pc = bars[i - 1]["close"]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    # Pine ta.rma(tr, c)
    atr = [None] * n
    if n >= c:
        atr[c - 1] = sum(tr[:c]) / c
        alpha = 1.0 / c
        for i in range(c, n):
            atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i - 1]

    trailing_stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        n_loss = a * atr[i]
        src = bars[i]["close"]
        prev_src = bars[i - 1]["close"] if i > 0 else src
        prev_ts = trailing_stop[i - 1] if (i > 0 and trailing_stop[i - 1] is not None) else 0.0

        if src > prev_ts and prev_src > prev_ts:
            trailing_stop[i] = max(prev_ts, src - n_loss)
        elif src < prev_ts and prev_src < prev_ts:
            trailing_stop[i] = min(prev_ts, src + n_loss)
        elif src > prev_ts:
            trailing_stop[i] = src - n_loss
        else:
            trailing_stop[i] = src + n_loss

    signals = [None] * n
    for i in range(1, n):
        ts_curr = trailing_stop[i]
        ts_prev = trailing_stop[i - 1]
        if ts_curr is None or ts_prev is None:
            continue
        c_curr = bars[i]["close"]
        c_prev = bars[i - 1]["close"]

        # crossover(close, trailing_stop)
        above = (c_curr > ts_curr) and (c_prev <= ts_prev)
        # crossover(trailing_stop, close)
        below = (ts_curr > c_curr) and (ts_prev <= c_prev)

        if c_curr > ts_curr and above:
            signals[i] = "buy"
        elif c_curr < ts_curr and below:
            signals[i] = "sell"

    return signals


def simulate_backtest(bars: list, signals: list, mult: float, fee: float, sl_usd: float, exclude_last_bar: bool = False) -> dict:
    """
    Simulate trading on window bars (time >= OCT1_SGT_TS).
    """
    end_idx = len(bars) - 1 if exclude_last_bar else len(bars)
    pos = None  # dict: dir ('long'/'short'), entry_bar, entry_time, entry_price
    trades = []
    same_bar_sl_and_opp_sig = 0

    for i in range(end_idx):
        b = bars[i]
        if b["time"] < OCT1_SGT_TS:
            continue

        sig = signals[i]
        sl_hit_this_bar = False

        # 1. Check intrabar SL on open position (only on bars after entry_bar)
        if pos is not None and sl_usd > 0.0 and i > pos["entry_bar"]:
            sl_pts = sl_usd / mult
            if pos["dir"] == "long":
                sl_price = pos["entry_price"] - sl_pts
                if b["low"] <= sl_price:
                    net_pnl = -sl_usd - fee
                    trades.append({
                        "dir": "long",
                        "entry_bar": pos["entry_bar"],
                        "exit_bar": i,
                        "entry_price": pos["entry_price"],
                        "exit_price": sl_price,
                        "gross_pnl": -sl_usd,
                        "net_pnl": net_pnl,
                        "exit_reason": "sl",
                    })
                    pos = None
                    sl_hit_this_bar = True
            else:
                sl_price = pos["entry_price"] + sl_pts
                if b["high"] >= sl_price:
                    net_pnl = -sl_usd - fee
                    trades.append({
                        "dir": "short",
                        "entry_bar": pos["entry_bar"],
                        "exit_bar": i,
                        "entry_price": pos["entry_price"],
                        "exit_price": sl_price,
                        "gross_pnl": -sl_usd,
                        "net_pnl": net_pnl,
                        "exit_reason": "sl",
                    })
                    pos = None
                    sl_hit_this_bar = True

        # Check edge case: SL hit AND opposite signal on same bar
        if sl_hit_this_bar and sig is not None:
            same_bar_sl_and_opp_sig += 1

        # 2. Check signal at bar close
        if sig == "buy":
            if pos is not None and pos["dir"] == "short":
                gross = (pos["entry_price"] - b["close"]) * mult
                net = gross - fee
                trades.append({
                    "dir": "short",
                    "entry_bar": pos["entry_bar"],
                    "exit_bar": i,
                    "entry_price": pos["entry_price"],
                    "exit_price": b["close"],
                    "gross_pnl": gross,
                    "net_pnl": net,
                    "exit_reason": "signal",
                })
                pos = None
            if pos is None:
                pos = {
                    "dir": "long",
                    "entry_bar": i,
                    "entry_time": b["time"],
                    "entry_price": b["close"],
                }
        elif sig == "sell":
            if pos is not None and pos["dir"] == "long":
                gross = (b["close"] - pos["entry_price"]) * mult
                net = gross - fee
                trades.append({
                    "dir": "long",
                    "entry_bar": pos["entry_bar"],
                    "exit_bar": i,
                    "entry_price": pos["entry_price"],
                    "exit_price": b["close"],
                    "gross_pnl": gross,
                    "net_pnl": net,
                    "exit_reason": "signal",
                })
                pos = None
            if pos is None:
                pos = {
                    "dir": "short",
                    "entry_bar": i,
                    "entry_time": b["time"],
                    "entry_price": b["close"],
                }

    # Metrics
    net_pnls = [t["net_pnl"] for t in trades]
    total_net = round(sum(net_pnls), 2)
    n_trades = len(trades)
    wins = sum(1 for p in net_pnls if p > 0)
    losses = sum(1 for p in net_pnls if p <= 0)
    sl_hits = sum(1 for t in trades if t["exit_reason"] == "sl")
    win_rate = round((wins / n_trades * 100.0) if n_trades > 0 else 0.0, 2)

    gross_win = sum(p for p in net_pnls if p > 0)
    gross_loss = abs(sum(p for p in net_pnls if p <= 0))
    pf = round((gross_win / gross_loss) if gross_loss > 0 else float("inf"), 3)

    # Max Drawdown on cumulative closed net P&L
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in net_pnls:
        cum += p
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    max_dd = round(max_dd, 2)

    open_pos_out = None
    if pos is not None:
        last_close = bars[end_idx - 1]["close"]
        if pos["dir"] == "long":
            unr_gross = (last_close - pos["entry_price"]) * mult
        else:
            unr_gross = (pos["entry_price"] - last_close) * mult
        open_pos_out = {
            "dir": pos["dir"],
            "entry_bar": pos["entry_bar"],
            "entry_time": pos["entry_time"],
            "entry_time_sgt": fmt_sgt(pos["entry_time"]),
            "entry_price": pos["entry_price"],
            "last_close": last_close,
            "unrealized_gross_pnl": round(unr_gross, 2),
            "unrealized_net_est": round(unr_gross - fee, 2),
        }

    return {
        "sl_usd": sl_usd,
        "net_pnl": total_net,
        "trades": n_trades,
        "wins": wins,
        "losses": losses,
        "sl_hits": sl_hits,
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "max_drawdown": max_dd,
        "open_position": open_pos_out,
        "same_bar_sl_and_opp_sig": same_bar_sl_and_opp_sig,
    }


def compare_sim(label: str, actual: dict, expected: dict) -> dict:
    fields = ["net_pnl", "trades", "wins", "losses", "sl_hits", "win_rate_pct", "profit_factor", "max_drawdown"]
    diffs = {}
    for f in fields:
        if actual[f] != expected[f]:
            diffs[f] = {"audit": actual[f], "reported": expected[f]}

    # Compare open_position
    act_op = actual["open_position"]
    exp_op = expected["open_position"]
    if (act_op is None) != (exp_op is None):
        diffs["open_position"] = {"audit": act_op, "reported": exp_op}
    elif act_op is not None:
        for k in ["dir", "entry_bar", "entry_time", "entry_price", "last_close", "unrealized_gross_pnl", "unrealized_net_est"]:
            if act_op[k] != exp_op[k]:
                diffs[f"open_position.{k}"] = {"audit": act_op[k], "reported": exp_op[k]}

    return {
        "label": label,
        "passed": len(diffs) == 0,
        "diffs": diffs,
    }


def main():
    with open(ROOT / "reports" / "backtest_15m_full.json") as f:
        bt = json.load(f)

    configs = [
        {
            "key": "MNQ1!",
            "data_file": ROOT / "reports" / "tv_full_MNQ1_15m.json",
            "a": 2.0,
            "c": 14,
            "mult": 2.0,
            "fee": 1.33,
            "best_sl": 230.0,
        },
        {
            "key": "MGC1!",
            "data_file": ROOT / "reports" / "tv_full_MGC1_15m.json",
            "a": 1.7,
            "c": 14,
            "mult": 10.0,
            "fee": 2.09,
            "best_sl": 330.0,
        },
    ]

    overall_pass = True

    for cfg in configs:
        key = cfg["key"]
        exp = bt[key]
        print(f"=== AUDITING {key} (15m) ===")

        # 1. Data Integrity
        ohlcv = check_ohlcv_integrity(key, cfg["data_file"], exp)
        print(f"[1] OHLCV Integrity: {'PASS' if ohlcv['passed'] else 'FAIL'}")
        if not ohlcv["passed"]:
            overall_pass = False
            for ck, cv in ohlcv["checks"].items():
                if not cv:
                    print(f"    FAIL: {ck}")
        print(f"    Total: {ohlcv['total_bars']} | Warmup: {ohlcv['warmup_bars']} | Window: {ohlcv['window_bars']}")
        print(f"    All SGT: {ohlcv['all_start_sgt']} -> {ohlcv['all_end_sgt']}")
        print(f"    Win SGT: {ohlcv['window_start_sgt']} -> {ohlcv['window_end_sgt']}")

        # 2. Signal Reproduction
        bars = ohlcv["bars"]
        signals = compute_pine_ut_bot(bars, cfg["a"], cfg["c"])
        all_buy = sum(1 for s in signals if s == "buy")
        all_sell = sum(1 for s in signals if s == "sell")
        win_buy = sum(1 for i, s in enumerate(signals) if s == "buy" and bars[i]["time"] >= OCT1_SGT_TS)
        win_sell = sum(1 for i, s in enumerate(signals) if s == "sell" and bars[i]["time"] >= OCT1_SGT_TS)

        sig_match = (
            all_buy == exp["signal_counts_all"]["raw_buy"]
            and all_sell == exp["signal_counts_all"]["raw_sell"]
            and win_buy == exp["signal_counts_window"]["raw_buy"]
            and win_sell == exp["signal_counts_window"]["raw_sell"]
        )
        if not sig_match:
            overall_pass = False
        print(f"[2] Signal Reproduction: {'PASS' if sig_match else 'FAIL'}")
        print(f"    All   : buy={all_buy} (exp {exp['signal_counts_all']['raw_buy']}), sell={all_sell} (exp {exp['signal_counts_all']['raw_sell']}), total={all_buy+all_sell}")
        print(f"    Window: buy={win_buy} (exp {exp['signal_counts_window']['raw_buy']}), sell={win_sell} (exp {exp['signal_counts_window']['raw_sell']}), total={win_buy+win_sell}")

        # 3. Cent-for-Cent Simulation
        sim_nosl = simulate_backtest(bars, signals, cfg["mult"], cfg["fee"], 0.0, exclude_last_bar=False)
        cmp_nosl = compare_sim("No-SL ($0)", sim_nosl, exp["no_sl"])
        if not cmp_nosl["passed"]:
            overall_pass = False

        sim_best = simulate_backtest(bars, signals, cfg["mult"], cfg["fee"], cfg["best_sl"], exclude_last_bar=False)
        cmp_best = compare_sim(f"Best-SL (${cfg['best_sl']:.0f})", sim_best, exp["best_sl"])
        if not cmp_best["passed"]:
            overall_pass = False

        print(f"[3a] No-SL ($0) Audit: {'PASS' if cmp_nosl['passed'] else 'FAIL'}")
        print(f"    Net P&L=${sim_nosl['net_pnl']:.2f}, Trades={sim_nosl['trades']}, W/L={sim_nosl['wins']}/{sim_nosl['losses']}, WR={sim_nosl['win_rate_pct']}%, PF={sim_nosl['profit_factor']}, MaxDD=${sim_nosl['max_drawdown']:.2f}, SLHits={sim_nosl['sl_hits']}")
        if sim_nosl["open_position"]:
            op = sim_nosl["open_position"]
            print(f"    OpenPos: {op['dir']} @ {op['entry_price']} (bar {op['entry_bar']}), last={op['last_close']}, unr_gross=${op['unrealized_gross_pnl']:.2f}, unr_net=${op['unrealized_net_est']:.2f}")
        if not cmp_nosl["passed"]:
            print(f"    DIFFS: {cmp_nosl['diffs']}")

        print(f"[3b] Best-SL (${cfg['best_sl']:.0f}) Audit: {'PASS' if cmp_best['passed'] else 'FAIL'}")
        print(f"    Net P&L=${sim_best['net_pnl']:.2f}, Trades={sim_best['trades']}, W/L={sim_best['wins']}/{sim_best['losses']}, WR={sim_best['win_rate_pct']}%, PF={sim_best['profit_factor']}, MaxDD=${sim_best['max_drawdown']:.2f}, SLHits={sim_best['sl_hits']}")
        if sim_best["open_position"]:
            op = sim_best["open_position"]
            print(f"    OpenPos: {op['dir']} @ {op['entry_price']} (bar {op['entry_bar']}), last={op['last_close']}, unr_gross=${op['unrealized_gross_pnl']:.2f}, unr_net=${op['unrealized_net_est']:.2f}")
        if not cmp_best["passed"]:
            print(f"    DIFFS: {cmp_best['diffs']}")

        # 4. Edge Cases
        sim_nosl_ex = simulate_backtest(bars, signals, cfg["mult"], cfg["fee"], 0.0, exclude_last_bar=True)
        sim_best_ex = simulate_backtest(bars, signals, cfg["mult"], cfg["fee"], cfg["best_sl"], exclude_last_bar=True)
        print(f"[4] Edge Cases:")
        print(f"    Same-bar SL + opposite signal (Best-SL): {sim_best['same_bar_sl_and_opp_sig']} bars")
        print(f"    Exclude last bar (No-SL): Net=${sim_nosl_ex['net_pnl']:.2f}, Trades={sim_nosl_ex['trades']}, OpenPosUnrNet=${sim_nosl_ex['open_position']['unrealized_net_est'] if sim_nosl_ex['open_position'] else 0:.2f}")
        print(f"    Exclude last bar (Best-SL): Net=${sim_best_ex['net_pnl']:.2f}, Trades={sim_best_ex['trades']}, SLHits={sim_best_ex['sl_hits']}, OpenPosUnrNet=${sim_best_ex['open_position']['unrealized_net_est'] if sim_best_ex['open_position'] else 0:.2f}")
        print()

    print(f"OVERALL AUDIT RESULT: {'PASS' if overall_pass else 'FAIL'}")


if __name__ == "__main__":
    main()
