#!/usr/bin/env python3
"""
Independent QA Audit Script for 30m Backtest
Audits:
  1. OHLCV Data Integrity (tv_full_MNQ1_30m.json, tv_full_MGC1_30m.json)
  2. Independent Pine v6 UT Bot Universal [V1] Signal Reproduction
  3. Cent-for-Cent ($0.01) P&L, SL Math, Drawdown, and Edge Case Audit
"""

import json
import math
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
OCT1_SGT_TS = 1790784000  # 2026-10-01 00:00:00 +0800


def fmt_sgt(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d %H:%M:%S %z")


def audit_ohlcv(symbol: str, filepath: str) -> tuple[list[dict], list[str]]:
    issues = []
    with open(filepath, "r") as f:
        data = json.load(f)

    bars = data["bars"]
    n = len(bars)

    # Check metadata consistency
    if data.get("total_bars") != n:
        issues.append(f"total_bars metadata ({data.get('total_bars')}) != len(bars) ({n})")

    # Check timestamps, NaNs, OHLC bounds
    prev_t = None
    dup_count = 0
    non_mono_count = 0
    invalid_ohlc_count = 0
    nan_count = 0
    warmup_bars = 0
    trade_bars = 0

    for idx, b in enumerate(bars):
        t = b.get("time")
        o, h, l, c, v = b.get("open"), b.get("high"), b.get("low"), b.get("close"), b.get("volume")

        for val in (t, o, h, l, c, v):
            if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
                nan_count += 1

        if prev_t is not None:
            if t == prev_t:
                dup_count += 1
            elif t < prev_t:
                non_mono_count += 1
        prev_t = t

        if not (l <= o <= h and l <= c <= h and l <= h):
            invalid_ohlc_count += 1

        if t < OCT1_SGT_TS:
            warmup_bars += 1
        else:
            trade_bars += 1

    if dup_count > 0:
        issues.append(f"Found {dup_count} duplicate timestamps")
    if non_mono_count > 0:
        issues.append(f"Found {non_mono_count} non-monotonic timestamps")
    if invalid_ohlc_count > 0:
        issues.append(f"Found {invalid_ohlc_count} invalid OHLC bounds")
    if nan_count > 0:
        issues.append(f"Found {nan_count} NaN/null values")
    if data.get("bars_from_oct1") != trade_bars:
        issues.append(f"bars_from_oct1 ({data.get('bars_from_oct1')}) != trade_bars ({trade_bars})")

    first_trade_idx = warmup_bars
    first_trade_ts = bars[first_trade_idx]["time"] if first_trade_idx < n else None

    print(f"[1. OHLCV Integrity] {symbol} ({filepath})")
    print(f"  Total bars: {n} | Warmup: {warmup_bars} | Trade (>= Oct 1 SGT): {trade_bars}")
    print(f"  First warmup bar: {bars[0]['time']} ({fmt_sgt(bars[0]['time'])})")
    print(f"  First trade bar:  {first_trade_ts} ({fmt_sgt(first_trade_ts)})")
    print(f"  Last bar:         {bars[-1]['time']} ({fmt_sgt(bars[-1]['time'])})")
    print(f"  Duplicates: {dup_count} | Non-monotonic: {non_mono_count} | Invalid OHLC: {invalid_ohlc_count} | NaN/Null: {nan_count}")
    print(f"  Status: {'PASS' if not issues else 'FAIL -> ' + '; '.join(issues)}")

    return bars, issues


def compute_pine_ut_bot(bars: list[dict], a: float, c: int) -> dict:
    """
    Independent Pine v6 UT Bot Universal [V1] implementation:
      - True Range: bar 0 = high - low; bar i > 0 = max(high-low, abs(high-prev_close), abs(low-prev_close))
      - ATR(c): Wilder's RMA initialized with SMA of first c true ranges
      - nLoss = a * atr
      - xATRTrailingStop updated bar-by-bar using close & prev_close & prev_stop (nz(..., 0))
      - buy  = close > stop and close > stop and prev_close <= prev_stop (crossover(ema(close,1), stop))
      - sell = close < stop and prev_close >= prev_stop (crossover(stop, ema(close,1)))
    """
    n = len(bars)
    tr = [0.0] * n
    atr = [None] * n
    stop = [0.0] * n
    buy_sig = [False] * n
    sell_sig = [False] * n

    for i in range(n):
        h = bars[i]["high"]
        l = bars[i]["low"]
        if i == 0:
            tr[i] = h - l
        else:
            pc = bars[i - 1]["close"]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    # Wilder's RMA for ATR(c)
    if n >= c:
        atr[c - 1] = sum(tr[:c]) / c
        for i in range(c, n):
            atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c

    for i in range(n):
        src = bars[i]["close"]
        prev_src = bars[i - 1]["close"] if i > 0 else 0.0
        prev_stop = stop[i - 1] if i > 0 else 0.0

        if atr[i] is None:
            # Before ATR is defined (first c-1 bars), nLoss is na -> stop stays 0 or na;
            # In Pine, nz(xATR, na) propagates na to stop until bar c-1.
            stop[i] = 0.0
            continue

        n_loss = a * atr[i]
        if i == c - 1:
            # prev_stop is 0.0 (nz(stop[1], 0))
            iff_1 = src - n_loss if src > 0.0 else src + n_loss
            stop[i] = iff_1
        else:
            if src > prev_stop and prev_src > prev_stop:
                stop[i] = max(prev_stop, src - n_loss)
            elif src < prev_stop and prev_src < prev_stop:
                stop[i] = min(prev_stop, src + n_loss)
            elif src > prev_stop:
                stop[i] = src - n_loss
            else:
                stop[i] = src + n_loss

            # Crossover checks (require valid prev_stop from bar c-1 onwards)
            if i >= c:
                above = (src > stop[i]) and (prev_src <= prev_stop)
                below = (stop[i] > src) and (prev_stop <= prev_src)
                buy_sig[i] = (src > stop[i]) and above
                sell_sig[i] = (src < stop[i]) and below

    return {
        "atr": atr,
        "stop": stop,
        "buy": buy_sig,
        "sell": sell_sig,
    }


def simulate_trades(
    bars: list[dict],
    buy_sig: list[bool],
    sell_sig: list[bool],
    mult: float,
    fee_rt: float,
    sl_usd: float,
    start_ts: int = OCT1_SGT_TS,
    exclude_last_bar: bool = False,
) -> dict:
    """
    Independent trade-by-trade simulator:
      - Only signals on bars with time >= start_ts trigger entries/exits.
      - Entry at signal bar close.
      - Intrabar SL checked on subsequent bars (not entry bar) using low (LONG) / high (SHORT).
      - If SL is hit on bar i, exit at sl_price (net = -sl_usd - fee_rt).
      - If opposite signal occurs on bar i:
          * If position is still open (not stopped out on bar i), exit at close[i] (net = gross - fee_rt).
          * Open new position in signal direction at close[i].
      - Tracks same-bar SL + opposite signal edge cases.
    """
    n = len(bars) - (1 if exclude_last_bar else 0)
    trade_bars = [b for b in bars[:n] if b["time"] >= start_ts]
    offset = len(bars[:n]) - len(trade_bars)

    pos = None  # dict: direction, entry_bar (0-based in trade_bars), entry_time, entry_price, sl_price
    closed_trades = []
    same_bar_sl_and_opp_sig = []

    equity = 0.0
    peak_equity = 0.0
    max_dd = 0.0

    for tb_idx in range(len(trade_bars)):
        g_idx = offset + tb_idx
        b = bars[g_idx]
        is_buy = buy_sig[g_idx]
        is_sell = sell_sig[g_idx]

        # 1. Check intrabar SL if currently in a position (opened on a prior bar)
        sl_hit_this_bar = False
        if pos is not None:
            if pos["direction"] == "LONG" and sl_usd > 0:
                if b["low"] <= pos["sl_price"]:
                    sl_hit_this_bar = True
                    gross = (pos["sl_price"] - pos["entry_price"]) * mult
                    net = gross - fee_rt
                    closed_trades.append({
                        "direction": "LONG",
                        "entry_bar": pos["entry_bar"],
                        "exit_bar": tb_idx,
                        "entry_price": pos["entry_price"],
                        "exit_price": pos["sl_price"],
                        "exit_reason": "SL",
                        "net_pnl": net,
                    })
                    equity += net
                    if equity > peak_equity:
                        peak_equity = equity
                    dd = peak_equity - equity
                    if dd > max_dd:
                        max_dd = dd
                    pos = None
            elif pos["direction"] == "SHORT" and sl_usd > 0:
                if b["high"] >= pos["sl_price"]:
                    sl_hit_this_bar = True
                    gross = (pos["entry_price"] - pos["sl_price"]) * mult
                    net = gross - fee_rt
                    closed_trades.append({
                        "direction": "SHORT",
                        "entry_bar": pos["entry_bar"],
                        "exit_bar": tb_idx,
                        "entry_price": pos["entry_price"],
                        "exit_price": pos["sl_price"],
                        "exit_reason": "SL",
                        "net_pnl": net,
                    })
                    equity += net
                    if equity > peak_equity:
                        peak_equity = equity
                    dd = peak_equity - equity
                    if dd > max_dd:
                        max_dd = dd
                    pos = None

        # Check edge case: SL hit AND opposite signal on same bar
        if sl_hit_this_bar:
            last_dir = closed_trades[-1]["direction"]
            if (last_dir == "LONG" and is_sell) or (last_dir == "SHORT" and is_buy):
                same_bar_sl_and_opp_sig.append({
                    "trade_bar": tb_idx,
                    "time": b["time"],
                    "sgt": fmt_sgt(b["time"]),
                    "stopped_dir": last_dir,
                    "opp_sig": "SELL" if is_sell else "BUY",
                })

        # 2. Process signals at bar close
        if is_buy:
            if pos is not None and pos["direction"] == "SHORT":
                gross = (pos["entry_price"] - b["close"]) * mult
                net = gross - fee_rt
                closed_trades.append({
                    "direction": "SHORT",
                    "entry_bar": pos["entry_bar"],
                    "exit_bar": tb_idx,
                    "entry_price": pos["entry_price"],
                    "exit_price": b["close"],
                    "exit_reason": "SIGNAL",
                    "net_pnl": net,
                })
                equity += net
                if equity > peak_equity:
                    peak_equity = equity
                dd = peak_equity - equity
                if dd > max_dd:
                    max_dd = dd
                pos = None

            if pos is None:
                sl_dist = sl_usd / mult if sl_usd > 0 else 0.0
                pos = {
                    "direction": "LONG",
                    "entry_bar": tb_idx,
                    "entry_time": b["time"],
                    "entry_price": b["close"],
                    "sl_price": b["close"] - sl_dist if sl_usd > 0 else None,
                }

        elif is_sell:
            if pos is not None and pos["direction"] == "LONG":
                gross = (b["close"] - pos["entry_price"]) * mult
                net = gross - fee_rt
                closed_trades.append({
                    "direction": "LONG",
                    "entry_bar": pos["entry_bar"],
                    "exit_bar": tb_idx,
                    "entry_price": pos["entry_price"],
                    "exit_price": b["close"],
                    "exit_reason": "SIGNAL",
                    "net_pnl": net,
                })
                equity += net
                if equity > peak_equity:
                    peak_equity = equity
                dd = peak_equity - equity
                if dd > max_dd:
                    max_dd = dd
                pos = None

            if pos is None:
                sl_dist = sl_usd / mult if sl_usd > 0 else 0.0
                pos = {
                    "direction": "SHORT",
                    "entry_bar": tb_idx,
                    "entry_time": b["time"],
                    "entry_price": b["close"],
                    "sl_price": b["close"] + sl_dist if sl_usd > 0 else None,
                }

    # Open position at end
    open_unrealized = 0.0
    open_pos_info = None
    if pos is not None:
        last_close = trade_bars[-1]["close"]
        if pos["direction"] == "LONG":
            gross = (last_close - pos["entry_price"]) * mult
        else:
            gross = (pos["entry_price"] - last_close) * mult
        open_unrealized = gross - fee_rt
        open_pos_info = {
            "direction": pos["direction"],
            "entry_bar": pos["entry_bar"],
            "entry_time": pos["entry_time"],
            "entry_price": pos["entry_price"],
            "last_close": last_close,
            "unrealized_net_pnl": round(open_unrealized, 2),
        }

    wins = sum(1 for t in closed_trades if t["net_pnl"] > 0)
    losses = sum(1 for t in closed_trades if t["net_pnl"] <= 0)
    gross_win = sum(t["net_pnl"] for t in closed_trades if t["net_pnl"] > 0)
    gross_loss = abs(sum(t["net_pnl"] for t in closed_trades if t["net_pnl"] <= 0))
    pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")
    sl_exits = sum(1 for t in closed_trades if t["exit_reason"] == "SL")
    sig_exits = sum(1 for t in closed_trades if t["exit_reason"] == "SIGNAL")
    net_pnl = sum(t["net_pnl"] for t in closed_trades)
    win_rate = (wins / len(closed_trades) * 100.0) if closed_trades else 0.0

    return {
        "sl_usd": sl_usd,
        "net_pnl": round(net_pnl, 2),
        "open_unrealized_pnl": round(open_unrealized, 2),
        "total_equity_pnl": round(net_pnl + open_unrealized, 2),
        "trades": len(closed_trades),
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 2),
        "profit_factor": round(pf, 4),
        "max_drawdown": round(max_dd, 2),
        "sl_exits": sl_exits,
        "signal_exits": sig_exits,
        "open_position": open_pos_info,
        "same_bar_sl_and_opp_sig": same_bar_sl_and_opp_sig,
    }


def compare_metrics(label: str, audit: dict, report: dict) -> list[str]:
    diffs = []
    fields = [
        ("net_pnl", 0.01),
        ("open_unrealized_pnl", 0.01),
        ("total_equity_pnl", 0.01),
        ("trades", 0),
        ("wins", 0),
        ("losses", 0),
        ("win_rate", 0.01),
        ("profit_factor", 0.0001),
        ("max_drawdown", 0.01),
        ("sl_exits", 0),
        ("signal_exits", 0),
    ]
    for key, tol in fields:
        av = audit[key]
        rv = report[key]
        if abs(av - rv) > tol + 1e-9:
            diffs.append(f"{key}: audit={av} vs report={rv} (diff={av - rv:+.4f})")

    if (audit["open_position"] is None) != (report["open_position"] is None):
        diffs.append(f"open_position presence mismatch: audit={audit['open_position']} vs report={report['open_position']}")
    elif audit["open_position"] is not None:
        for k in ("direction", "entry_bar", "entry_time", "entry_price", "last_close", "unrealized_net_pnl"):
            if audit["open_position"][k] != report["open_position"][k]:
                diffs.append(f"open_position.{k}: audit={audit['open_position'][k]} vs report={report['open_position'][k]}")

    print(f"  [{label}] SL=${audit['sl_usd']}")
    print(f"    Closed Net P&L: ${audit['net_pnl']:.2f} (report: ${report['net_pnl']:.2f})")
    print(f"    Open Unrealized: ${audit['open_unrealized_pnl']:.2f} (report: ${report['open_unrealized_pnl']:.2f})")
    print(f"    Total Equity:    ${audit['total_equity_pnl']:.2f} (report: ${report['total_equity_pnl']:.2f})")
    print(f"    Trades: {audit['trades']} (W:{audit['wins']} / L:{audit['losses']}, WR:{audit['win_rate']}%) | PF:{audit['profit_factor']} | MaxDD:${audit['max_drawdown']:.2f}")
    print(f"    SL Exits: {audit['sl_exits']} | Signal Exits: {audit['signal_exits']}")
    print(f"    Same-bar SL + Opposite Signal count: {len(audit['same_bar_sl_and_opp_sig'])}")
    for ev in audit["same_bar_sl_and_opp_sig"]:
        print(f"      -> trade_bar={ev['trade_bar']} ({ev['sgt']}): stopped {ev['stopped_dir']}, opp signal {ev['opp_sig']}")
    print(f"    Cent-for-cent match: {'PASS' if not diffs else 'FAIL -> ' + '; '.join(diffs)}")
    return diffs


def main():
    with open("reports/backtest_30m_full.json", "r") as f:
        bt_report = json.load(f)

    configs = [
        {
            "symbol": "MNQ1!",
            "dataset": "reports/tv_full_MNQ1_30m.json",
            "a": 2.0,
            "c": 14,
            "mult": 2.0,
            "fee_rt": 1.33,
            "best_sl": 210,
        },
        {
            "symbol": "MGC1!",
            "dataset": "reports/tv_full_MGC1_30m.json",
            "a": 1.7,
            "c": 14,
            "mult": 10.0,
            "fee_rt": 2.09,
            "best_sl": 90,
        },
    ]

    overall_pass = True

    for cfg in configs:
        sym = cfg["symbol"]
        rep = bt_report["results"][sym]
        print("=" * 72)
        print(f"AUDITING {sym}")
        print("=" * 72)

        # 1. OHLCV Integrity
        bars, ohlcv_issues = audit_ohlcv(sym, cfg["dataset"])
        if ohlcv_issues:
            overall_pass = False

        # 2. Independent UT Bot Signals
        ut = compute_pine_ut_bot(bars, cfg["a"], cfg["c"])
        trade_buys = [i for i, b in enumerate(bars) if b["time"] >= OCT1_SGT_TS and ut["buy"][i]]
        trade_sells = [i for i, b in enumerate(bars) if b["time"] >= OCT1_SGT_TS and ut["sell"][i]]
        last_atr = round(ut["atr"][-1], 4)
        last_stop = round(ut["stop"][-1], 4)

        sig_issues = []
        if len(trade_buys) != rep["trade_window_buy_signals"]:
            sig_issues.append(f"buy_signals {len(trade_buys)} != {rep['trade_window_buy_signals']}")
        if len(trade_sells) != rep["trade_window_sell_signals"]:
            sig_issues.append(f"sell_signals {len(trade_sells)} != {rep['trade_window_sell_signals']}")
        if abs(last_atr - rep["last_bar_atr"]) > 0.0002:
            sig_issues.append(f"last_bar_atr {last_atr} != {rep['last_bar_atr']}")
        if abs(last_stop - rep["last_bar_entry_stop"]) > 0.0002:
            sig_issues.append(f"last_bar_entry_stop {last_stop} != {rep['last_bar_entry_stop']}")

        # Check strict alternation of signals
        all_sigs = sorted([(i, "BUY") for i in trade_buys] + [(i, "SELL") for i in trade_sells])
        non_alt = sum(1 for k in range(1, len(all_sigs)) if all_sigs[k][1] == all_sigs[k - 1][1])

        print(f"\n[2. Pine v6 UT Bot Reproduction] {sym} (a={cfg['a']}, c={cfg['c']})")
        print(f"  Buy signals (>= Oct 1):  {len(trade_buys)} (report: {rep['trade_window_buy_signals']})")
        print(f"  Sell signals (>= Oct 1): {len(trade_sells)} (report: {rep['trade_window_sell_signals']})")
        print(f"  Strict alternation check: {non_alt} consecutive same-direction signals")
        print(f"  Last bar ATR:  {last_atr} (report: {rep['last_bar_atr']})")
        print(f"  Last bar Stop: {last_stop} (report: {rep['last_bar_entry_stop']})")
        print(f"  Status: {'PASS' if not sig_issues else 'FAIL -> ' + '; '.join(sig_issues)}")
        if sig_issues:
            overall_pass = False

        # 3. Cent-for-Cent Simulation Audit
        print(f"\n[3. Cent-for-Cent P&L & SL Math Audit] {sym}")
        no_sl_audit = simulate_trades(bars, ut["buy"], ut["sell"], cfg["mult"], cfg["fee_rt"], 0)
        d1 = compare_metrics("No-SL", no_sl_audit, rep["no_sl"])
        if d1:
            overall_pass = False

        best_sl_audit = simulate_trades(bars, ut["buy"], ut["sell"], cfg["mult"], cfg["fee_rt"], cfg["best_sl"])
        d2 = compare_metrics("Best-SL", best_sl_audit, rep["best_sl"])
        if d2:
            overall_pass = False

        # Forming last bar sensitivity check
        print(f"\n[4. Forming Last Bar Sensitivity] {sym}")
        for label, sl_val in [("No-SL", 0), ("Best-SL", cfg["best_sl"])]:
            excl = simulate_trades(
                bars, ut["buy"], ut["sell"], cfg["mult"], cfg["fee_rt"], sl_val, exclude_last_bar=True
            )
            orig = no_sl_audit if sl_val == 0 else best_sl_audit
            print(
                f"  {label} (excl. last bar): Net=${excl['net_pnl']:.2f} (vs ${orig['net_pnl']:.2f}), "
                f"Open=${excl['open_unrealized_pnl']:.2f} (vs ${orig['open_unrealized_pnl']:.2f}), "
                f"Trades={excl['trades']} (vs {orig['trades']}), SL_exits={excl['sl_exits']} (vs {orig['sl_exits']})"
            )

    print("\n" + "=" * 72)
    print(f"OVERALL AUDIT RESULT: {'PASS' if overall_pass else 'FAIL'}")
    print("=" * 72)


if __name__ == "__main__":
    main()
