#!/usr/bin/env python3
"""
Independent QA Audit for 5m UT Bot Universal [V1] Backtest.
Audits:
  1. OHLCV data integrity (tv_full_MNQ1_5m.json, tv_full_MGC1_5m.json)
  2. Independent Pine v6 UT Bot signal reproduction
  3. Cent-for-cent ($0.01) No-SL and Best-SL P&L, drawdown, PF, win rate, SL hits
  4. Edge cases: same-bar SL + opposite signal, forming last bar sensitivity
"""

import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))

CONFIGS = {
    "MNQ1!": {
        "data_file": ROOT / "reports" / "tv_full_MNQ1_5m.json",
        "a": 2.0,
        "c": 14,
        "mult": 2.0,
        "fee": 1.33,
        "best_sl": 120.0,
    },
    "MGC1!": {
        "data_file": ROOT / "reports" / "tv_full_MGC1_5m.json",
        "a": 1.7,
        "c": 14,
        "mult": 10.0,
        "fee": 2.09,
        "best_sl": 250.0,
    },
}


def fmt_sgt(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d %H:%M:%S +08:00")


def audit_ohlcv(symbol: str, data: dict, expected: dict) -> dict:
    bars = data["bars"]
    n = len(bars)
    non_monotonic = 0
    duplicates = 0
    invalid_ohlc = 0
    nan_nulls = 0
    seen_ts = set()

    for i, b in enumerate(bars):
        for k in ("time", "open", "high", "low", "close", "volume"):
            v = b.get(k)
            if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
                nan_nulls += 1

        ts = b["time"]
        if ts in seen_ts:
            duplicates += 1
        seen_ts.add(ts)
        if i > 0 and ts <= bars[i - 1]["time"]:
            non_monotonic += 1

        o, h, l, c = b["open"], b["high"], b["low"], b["close"]
        if not (l <= o <= h and l <= c <= h and l <= h):
            invalid_ohlc += 1

    first_ts = bars[0]["time"]
    last_ts = bars[-1]["time"]
    first_sgt = fmt_sgt(first_ts)
    last_sgt = fmt_sgt(last_ts)
    oct1_ts = data.get("oct1_sgt_ts")
    oct1_sgt = fmt_sgt(oct1_ts) if oct1_ts is not None else None

    passed = (
        n == expected["bar_count"]
        and non_monotonic == 0
        and duplicates == 0
        and invalid_ohlc == 0
        and nan_nulls == 0
        and first_ts == expected["first_bar_time"]
        and last_ts == expected["last_bar_time"]
        and first_sgt == expected["first_bar_time_sgt"]
        and last_sgt == expected["last_bar_time_sgt"]
        and oct1_ts == expected["oct1_sgt_ts"]
    )

    return {
        "passed": passed,
        "bar_count": n,
        "expected_bar_count": expected["bar_count"],
        "non_monotonic": non_monotonic,
        "duplicates": duplicates,
        "invalid_ohlc": invalid_ohlc,
        "nan_nulls": nan_nulls,
        "oct1_sgt_ts": oct1_ts,
        "oct1_sgt_str": oct1_sgt,
        "first_bar_time": first_ts,
        "first_bar_sgt": first_sgt,
        "last_bar_time": last_ts,
        "last_bar_sgt": last_sgt,
    }


def compute_utbot_signals(bars: list[dict], a: float, c: int) -> tuple[list[int], list[int]]:
    """
    Independent Pine v6 UT Bot Universal [V1] reproduction:
      - True Range: tr[0] = high[0] - low[0]; tr[i] = max(h-l, |h-c_prev|, |l-c_prev|)
      - ta.atr(c): Wilder's RMA initialized with SMA of first c TR values at index c-1
      - nLoss = a * xATR
      - xATRTrailingStop updated recursively using src = close (ema(close, 1) == close)
      - buy: close > stop and crossover(close, stop)
      - sell: close < stop and crossunder(close, stop)
    """
    n = len(bars)
    tr = [0.0] * n
    atr = [None] * n

    for i in range(n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        if i == 0:
            tr[i] = h - l
        else:
            pc = float(bars[i - 1]["close"])
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    # Wilder's RMA for length c
    if n >= c:
        atr[c - 1] = sum(tr[:c]) / c
        for i in range(c, n):
            atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c

    stop = [None] * n
    buy_indices = []
    sell_indices = []

    for i in range(n):
        if atr[i] is None:
            continue
        src = float(bars[i]["close"])
        src_prev = float(bars[i - 1]["close"]) if i > 0 else src
        n_loss = a * atr[i]
        prev_stop = stop[i - 1] if (i > 0 and stop[i - 1] is not None) else 0.0

        if src > prev_stop and src_prev > prev_stop:
            cur_stop = max(prev_stop, src - n_loss)
        elif src < prev_stop and src_prev < prev_stop:
            cur_stop = min(prev_stop, src + n_loss)
        elif src > prev_stop:
            cur_stop = src - n_loss
        else:
            cur_stop = src + n_loss

        stop[i] = cur_stop

        if i > 0 and stop[i - 1] is not None:
            ps = stop[i - 1]
            above = src > cur_stop and src_prev <= ps
            below = src < cur_stop and src_prev >= ps
            if src > cur_stop and above:
                buy_indices.append(i)
            if src < cur_stop and below:
                sell_indices.append(i)

    return buy_indices, sell_indices


def simulate(
    bars: list[dict],
    buy_set: set[int],
    sell_set: set[int],
    mult: float,
    fee: float,
    sl_usd: float,
) -> dict:
    pos_dir = None  # "LONG" or "SHORT"
    entry_bar = None
    entry_time = None
    entry_price = None

    closed_pnls = []
    sl_hits = 0
    signal_exits = 0
    same_bar_sl_and_opp_sig = []

    eq = 0.0
    peak = 0.0
    max_dd = 0.0

    for i, b in enumerate(bars):
        h = float(b["high"])
        l = float(b["low"])
        c = float(b["close"])
        t = int(b["time"])

        is_buy = i in buy_set
        is_sell = i in sell_set

        sl_triggered_this_bar = False
        if pos_dir is not None and i > entry_bar and sl_usd > 0.0:
            sl_dist = sl_usd / mult
            if pos_dir == "LONG":
                sl_px = entry_price - sl_dist
                if l <= sl_px:
                    sl_triggered_this_bar = True
                    pnl = (sl_px - entry_price) * mult - fee
            else:
                sl_px = entry_price + sl_dist
                if h >= sl_px:
                    sl_triggered_this_bar = True
                    pnl = (entry_price - sl_px) * mult - fee

            if sl_triggered_this_bar:
                opp_sig = (pos_dir == "LONG" and is_sell) or (pos_dir == "SHORT" and is_buy)
                if opp_sig:
                    same_bar_sl_and_opp_sig.append(i)

                closed_pnls.append(pnl)
                sl_hits += 1
                eq += pnl
                if eq > peak:
                    peak = eq
                dd = peak - eq
                if dd > max_dd:
                    max_dd = dd

                pos_dir = None
                entry_bar = None
                entry_time = None
                entry_price = None

        # Signal handling
        if is_buy or is_sell:
            sig_dir = "LONG" if is_buy else "SHORT"
            if pos_dir is None:
                pos_dir = sig_dir
                entry_bar = i
                entry_time = t
                entry_price = c
            elif pos_dir != sig_dir:
                if pos_dir == "LONG":
                    pnl = (c - entry_price) * mult - fee
                else:
                    pnl = (entry_price - c) * mult - fee
                closed_pnls.append(pnl)
                signal_exits += 1
                eq += pnl
                if eq > peak:
                    peak = eq
                dd = peak - eq
                if dd > max_dd:
                    max_dd = dd

                pos_dir = sig_dir
                entry_bar = i
                entry_time = t
                entry_price = c

    trades = len(closed_pnls)
    wins = sum(1 for p in closed_pnls if p > 0)
    losses = trades - wins
    net_pnl = round(sum(closed_pnls), 2)
    win_rate = round(wins / trades * 100.0, 2) if trades > 0 else 0.0
    gross_win = sum(p for p in closed_pnls if p > 0)
    gross_loss = abs(sum(p for p in closed_pnls if p < 0))
    pf = round(gross_win / gross_loss, 4) if gross_loss > 0 else 0.0
    max_dd_r = round(max_dd, 2)

    open_pos = None
    unr_net = 0.0
    if pos_dir is not None:
        last_c = float(bars[-1]["close"])
        if pos_dir == "LONG":
            unr_gross = round((last_c - entry_price) * mult, 2)
        else:
            unr_gross = round((entry_price - last_c) * mult, 2)
        unr_net = round(unr_gross - fee, 2)
        open_pos = {
            "dir": pos_dir,
            "entry_bar": entry_bar,
            "entry_time": entry_time,
            "entry_time_sgt": fmt_sgt(entry_time),
            "entry_price": entry_price,
            "last_close": last_c,
            "unrealized_gross_pnl": unr_gross,
            "unrealized_net_pnl_after_fee": unr_net,
        }

    mtm = round(net_pnl + unr_net, 2)

    return {
        "sl_usd": sl_usd,
        "net_pnl": net_pnl,
        "mtm_total_pnl": mtm,
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "profit_factor": pf,
        "max_drawdown": max_dd_r,
        "sl_hits": sl_hits,
        "signal_exits": signal_exits,
        "open_position": open_pos,
        "same_bar_sl_and_opp_sig": same_bar_sl_and_opp_sig,
    }


def compare_sim(label: str, ours: dict, exp: dict) -> tuple[bool, list[str]]:
    fields = [
        "sl_usd",
        "net_pnl",
        "mtm_total_pnl",
        "trades",
        "wins",
        "losses",
        "win_rate",
        "profit_factor",
        "max_drawdown",
        "sl_hits",
        "signal_exits",
    ]
    diffs = []
    for f in fields:
        if ours[f] != exp[f]:
            diffs.append(f"{label}.{f}: audit={ours[f]} vs report={exp[f]}")

    op_ours = ours["open_position"]
    op_exp = exp["open_position"]
    for f in (
        "dir",
        "entry_bar",
        "entry_time",
        "entry_time_sgt",
        "entry_price",
        "last_close",
        "unrealized_gross_pnl",
        "unrealized_net_pnl_after_fee",
    ):
        if op_ours[f] != op_exp[f]:
            diffs.append(f"{label}.open_position.{f}: audit={op_ours[f]} vs report={op_exp[f]}")

    return len(diffs) == 0, diffs


def main():
    with open(ROOT / "reports" / "backtest_5m_full.json") as f:
        report = json.load(f)

    overall_pass = True

    for sym, cfg in CONFIGS.items():
        print("=" * 72)
        print(f"AUDIT: {sym} (5m)")
        print("=" * 72)

        with open(cfg["data_file"]) as f:
            data = json.load(f)

        exp = report[sym]

        # 1. OHLCV Integrity
        ohlcv_res = audit_ohlcv(sym, data, exp)
        print("[1] OHLCV Data Integrity:", "PASS" if ohlcv_res["passed"] else "FAIL")
        print(
            f"    bars={ohlcv_res['bar_count']} (exp={ohlcv_res['expected_bar_count']}), "
            f"non_mono={ohlcv_res['non_monotonic']}, dup={ohlcv_res['duplicates']}, "
            f"bad_ohlc={ohlcv_res['invalid_ohlc']}, nan_null={ohlcv_res['nan_nulls']}"
        )
        print(f"    oct1_sgt_ts={ohlcv_res['oct1_sgt_ts']} ({ohlcv_res['oct1_sgt_str']})")
        print(f"    first={ohlcv_res['first_bar_time']} ({ohlcv_res['first_bar_sgt']})")
        print(f"    last ={ohlcv_res['last_bar_time']} ({ohlcv_res['last_bar_sgt']})")
        if not ohlcv_res["passed"]:
            overall_pass = False

        # 2. Signal Reproduction
        bars = data["bars"]
        buys, sells = compute_utbot_signals(bars, cfg["a"], cfg["c"])
        exp_sig = exp["signal_counts"]
        sig_pass = (
            len(buys) == exp_sig["raw_buy"]
            and len(sells) == exp_sig["raw_sell"]
            and (len(buys) + len(sells)) == exp_sig["total"]
        )
        print("[2] Pine v6 UT Bot Signal Reproduction:", "PASS" if sig_pass else "FAIL")
        print(
            f"    raw_buy={len(buys)} (exp={exp_sig['raw_buy']}), "
            f"raw_sell={len(sells)} (exp={exp_sig['raw_sell']}), "
            f"total={len(buys)+len(sells)} (exp={exp_sig['total']})"
        )
        print(f"    last 5 buy bars:  {buys[-5:]}")
        print(f"    last 5 sell bars: {sells[-5:]}")
        if not sig_pass:
            overall_pass = False

        buy_set = set(buys)
        sell_set = set(sells)

        # 3. Cent-for-Cent P&L & SL Math Audit
        no_sl_res = simulate(bars, buy_set, sell_set, cfg["mult"], cfg["fee"], 0.0)
        best_sl_res = simulate(bars, buy_set, sell_set, cfg["mult"], cfg["fee"], cfg["best_sl"])

        ok_no, diffs_no = compare_sim("no_sl", no_sl_res, exp["no_sl"])
        ok_best, diffs_best = compare_sim("best_sl", best_sl_res, exp["best_sl"])

        print("[3a] No-SL ($0) Audit:", "PASS" if ok_no else "FAIL")
        print(
            f"    net_pnl=${no_sl_res['net_pnl']:.2f}, mtm=${no_sl_res['mtm_total_pnl']:.2f}, "
            f"trades={no_sl_res['trades']}, WR={no_sl_res['win_rate']}%, "
            f"PF={no_sl_res['profit_factor']}, MaxDD=${no_sl_res['max_drawdown']:.2f}, "
            f"SL_hits={no_sl_res['sl_hits']}"
        )
        if diffs_no:
            overall_pass = False
            for d in diffs_no:
                print("    DIFF:", d)

        print(f"[3b] Best-SL (${cfg['best_sl']:.0f}) Audit:", "PASS" if ok_best else "FAIL")
        print(
            f"    net_pnl=${best_sl_res['net_pnl']:.2f}, mtm=${best_sl_res['mtm_total_pnl']:.2f}, "
            f"trades={best_sl_res['trades']}, WR={best_sl_res['win_rate']}%, "
            f"PF={best_sl_res['profit_factor']}, MaxDD=${best_sl_res['max_drawdown']:.2f}, "
            f"SL_hits={best_sl_res['sl_hits']}, sig_exits={best_sl_res['signal_exits']}"
        )
        if diffs_best:
            overall_pass = False
            for d in diffs_best:
                print("    DIFF:", d)

        # 4. Edge Cases
        print("[4] Edge Cases:")
        print(
            f"    Same-bar SL + opposite signal (Best-SL ${cfg['best_sl']:.0f}): "
            f"{len(best_sl_res['same_bar_sl_and_opp_sig'])} bars -> {best_sl_res['same_bar_sl_and_opp_sig']}"
        )

        # Excluding last bar
        buys_ex, sells_ex = compute_utbot_signals(bars[:-1], cfg["a"], cfg["c"])
        no_sl_ex = simulate(bars[:-1], set(buys_ex), set(sells_ex), cfg["mult"], cfg["fee"], 0.0)
        best_sl_ex = simulate(bars[:-1], set(buys_ex), set(sells_ex), cfg["mult"], cfg["fee"], cfg["best_sl"])
        last_idx = len(bars) - 1
        last_bar_sig = "BUY" if last_idx in buy_set else ("SELL" if last_idx in sell_set else "NONE")
        print(f"    Last bar (idx={last_idx}, {fmt_sgt(bars[-1]['time'])}) signal={last_bar_sig}")
        print(
            f"    Excluding last bar -> signals={len(buys_ex)+len(sells_ex)} "
            f"(delta={len(buys_ex)+len(sells_ex)-(len(buys)+len(sells))}), "
            f"No-SL net=${no_sl_ex['net_pnl']:.2f} (mtm=${no_sl_ex['mtm_total_pnl']:.2f}), "
            f"Best-SL net=${best_sl_ex['net_pnl']:.2f} (mtm=${best_sl_ex['mtm_total_pnl']:.2f}, "
            f"SL_hits={best_sl_ex['sl_hits']})"
        )

    print("=" * 72)
    print("OVERALL 5M AUDIT RESULT:", "PASS" if overall_pass else "FAIL")
    print("=" * 72)


if __name__ == "__main__":
    main()
