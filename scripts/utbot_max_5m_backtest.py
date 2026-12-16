#!/usr/bin/env python3
"""Backtest UT Bot v1 (Preset 1: a=1.7, c=14; Preset 2: a=2.0, c=14) on 5m MNQ1! and MGC1!
with dollar Stop Loss sweep and optimization.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "reports"

DATASETS = {
    "MNQ1": {
        "file": REPORTS_DIR / "tv_max_MNQ1_5m.json",
        "mult": 2.0,
    },
    "MGC1": {
        "file": REPORTS_DIR / "tv_max_MGC1_5m.json",
        "mult": 10.0,
    },
}

PRESETS = {
    "Preset1_a1.7_c14": {"a": 1.7, "c": 14},
    "Preset2_a2.0_c14": {"a": 2.0, "c": 14},
}

ENTRY_FEE_USD = 2.0


@dataclass
class Trade:
    side: str  # "LONG" or "SHORT"
    entry_bar: int
    exit_bar: int
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    gross_pnl: float
    net_pnl: float
    exit_reason: str  # "SIGNAL" or "SL"


def compute_utbot_signals(bars: list[dict[str, Any]], a: float, c: int = 14) -> tuple[list[bool], list[bool]]:
    """Compute exact Pine v6 UT Bot Universal [V1] ('All Buy / Sell (Color + Grey)') signals."""
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        if i == 0:
            tr[i] = h - l
        else:
            pc = float(bars[i - 1]["close"])
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    atr: list[float | None] = [None] * n
    if n >= c:
        atr[c - 1] = sum(tr[:c]) / c
        for i in range(c, n):
            atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c  # type: ignore[operator]

    s: list[float | None] = [None] * n
    raw_buy = [False] * n
    raw_sell = [False] * n

    for i in range(c - 1, n):
        cur_atr = atr[i]
        assert cur_atr is not None
        n_loss = a * cur_atr
        close_i = float(bars[i]["close"])
        prev_s = s[i - 1] if i > 0 else None

        if prev_s is None:
            s[i] = close_i - n_loss
        else:
            prev_close = float(bars[i - 1]["close"])
            if close_i > prev_s and prev_close > prev_s:
                s[i] = max(prev_s, close_i - n_loss)
            elif close_i < prev_s and prev_close < prev_s:
                s[i] = min(prev_s, close_i + n_loss)
            elif close_i > prev_s:
                s[i] = close_i - n_loss
            else:
                s[i] = close_i + n_loss

            cur_s = s[i]
            assert cur_s is not None
            raw_buy[i] = (prev_close <= prev_s) and (close_i > cur_s)
            raw_sell[i] = (prev_close >= prev_s) and (close_i < cur_s)

    return raw_buy, raw_sell


def run_backtest(
    bars: list[dict[str, Any]],
    raw_buy: list[bool],
    raw_sell: list[bool],
    mult: float,
    sl_usd: float,
    start_bar: int = 14,
) -> dict[str, Any]:
    """Run 1-contract backtest with $2.00 flat entry fee and intrabar dollar Stop Loss."""
    n = len(bars)
    pos = 0  # 0 flat, 1 long, -1 short
    entry_price = 0.0
    entry_bar = -1
    entry_time = 0
    trades: list[Trade] = []

    for i in range(start_bar, n):
        bar = bars[i]
        close_i = float(bar["close"])
        high_i = float(bar["high"])
        low_i = float(bar["low"])
        time_i = int(bar["time"])

        # 1. Intrabar Stop Loss check strictly after entry bar
        if sl_usd > 0 and pos != 0 and i > entry_bar:
            if pos == 1:
                stop_price = entry_price - (sl_usd / mult)
                if low_i <= stop_price:
                    gross = (stop_price - entry_price) * mult
                    net = gross - ENTRY_FEE_USD
                    trades.append(
                        Trade(
                            side="LONG",
                            entry_bar=entry_bar,
                            exit_bar=i,
                            entry_time=entry_time,
                            exit_time=time_i,
                            entry_price=entry_price,
                            exit_price=stop_price,
                            gross_pnl=gross,
                            net_pnl=net,
                            exit_reason="SL",
                        )
                    )
                    pos = 0
                    # Stay flat on the stop-out bar; wait for next Buy/Sell label
                    continue
            else:
                stop_price = entry_price + (sl_usd / mult)
                if high_i >= stop_price:
                    gross = (entry_price - stop_price) * mult
                    net = gross - ENTRY_FEE_USD
                    trades.append(
                        Trade(
                            side="SHORT",
                            entry_bar=entry_bar,
                            exit_bar=i,
                            entry_time=entry_time,
                            exit_time=time_i,
                            entry_price=entry_price,
                            exit_price=stop_price,
                            gross_pnl=gross,
                            net_pnl=net,
                            exit_reason="SL",
                        )
                    )
                    pos = 0
                    # Stay flat on the stop-out bar; wait for next Buy/Sell label
                    continue

        # 2. Signal handling on close of bar
        buy_sig = raw_buy[i]
        sell_sig = raw_sell[i]

        if pos == 0:
            if buy_sig:
                pos = 1
                entry_price = close_i
                entry_bar = i
                entry_time = time_i
            elif sell_sig:
                pos = -1
                entry_price = close_i
                entry_bar = i
                entry_time = time_i
        elif pos == 1 and sell_sig:
            gross = (close_i - entry_price) * mult
            net = gross - ENTRY_FEE_USD
            trades.append(
                Trade(
                    side="LONG",
                    entry_bar=entry_bar,
                    exit_bar=i,
                    entry_time=entry_time,
                    exit_time=time_i,
                    entry_price=entry_price,
                    exit_price=close_i,
                    gross_pnl=gross,
                    net_pnl=net,
                    exit_reason="SIGNAL",
                )
            )
            pos = -1
            entry_price = close_i
            entry_bar = i
            entry_time = time_i
        elif pos == -1 and buy_sig:
            gross = (entry_price - close_i) * mult
            net = gross - ENTRY_FEE_USD
            trades.append(
                Trade(
                    side="SHORT",
                    entry_bar=entry_bar,
                    exit_bar=i,
                    entry_time=entry_time,
                    exit_time=time_i,
                    entry_price=entry_price,
                    exit_price=close_i,
                    gross_pnl=gross,
                    net_pnl=net,
                    exit_reason="SIGNAL",
                )
            )
            pos = 1
            entry_price = close_i
            entry_bar = i
            entry_time = time_i

    closed_net_pnl = sum(t.net_pnl for t in trades)
    open_unrealized_pnl = 0.0
    if pos != 0:
        last_close = float(bars[-1]["close"])
        if pos == 1:
            open_unrealized_pnl = (last_close - entry_price) * mult - ENTRY_FEE_USD
        else:
            open_unrealized_pnl = (entry_price - last_close) * mult - ENTRY_FEE_USD

    mtm_pnl = closed_net_pnl + open_unrealized_pnl
    total_trades = len(trades)
    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl < 0]
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (999.99 if gross_win > 0 else 0.0)

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in trades:
        equity += t.net_pnl
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    sl_hits = sum(1 for t in trades if t.exit_reason == "SL")
    signal_exits = sum(1 for t in trades if t.exit_reason == "SIGNAL")

    return {
        "sl_usd": sl_usd,
        "closed_net_pnl": round(closed_net_pnl, 2),
        "open_unrealized_pnl": round(open_unrealized_pnl, 2),
        "mtm_pnl": round(mtm_pnl, 2),
        "total_trades": total_trades,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 3),
        "max_drawdown_usd": round(max_dd, 2),
        "sl_hits": sl_hits,
        "signal_exits": signal_exits,
        "open_position": "LONG" if pos == 1 else ("SHORT" if pos == -1 else "FLAT"),
    }


def main() -> None:
    results: dict[str, Any] = {
        "timeframe": "5m",
        "entry_fee_usd": ENTRY_FEE_USD,
        "combinations": {},
        "cross_timeframe_sl": {},
    }

    coarse_sls = [0] + list(range(10, 2001, 10))
    combo_coarse_maps: dict[str, dict[int, dict[str, Any]]] = {}

    for sym, cfg in DATASETS.items():
        with open(cfg["file"], "r", encoding="utf-8") as f:
            raw_data = json.load(f)
        bars = raw_data["bars"]
        mult = cfg["mult"]

        for preset_name, p_cfg in PRESETS.items():
            combo_key = f"{sym}_{preset_name}"
            raw_buy, raw_sell = compute_utbot_signals(bars, a=p_cfg["a"], c=p_cfg["c"])
            buy_count = sum(raw_buy[14:])
            sell_count = sum(raw_sell[14:])

            coarse_results: list[dict[str, Any]] = []
            sl_map: dict[int, dict[str, Any]] = {}
            for sl in coarse_sls:
                res = run_backtest(bars, raw_buy, raw_sell, mult=mult, sl_usd=float(sl), start_bar=14)
                coarse_results.append(res)
                sl_map[sl] = res

            combo_coarse_maps[combo_key] = sl_map

            baseline_no_sl = sl_map[0]
            best_coarse = max(coarse_results, key=lambda r: r["closed_net_pnl"])
            best_coarse_sl = int(best_coarse["sl_usd"])

            # Fine-grain $5 sweep around the best coarse SL
            fine_sls: list[int] = []
            if best_coarse_sl > 0:
                low_bound = max(5, best_coarse_sl - 25)
                high_bound = best_coarse_sl + 25
                fine_sls = [s for s in range(low_bound, high_bound + 1, 5) if s not in sl_map]

            fine_results: list[dict[str, Any]] = []
            for sl in fine_sls:
                res = run_backtest(bars, raw_buy, raw_sell, mult=mult, sl_usd=float(sl), start_bar=14)
                fine_results.append(res)
                sl_map[sl] = res

            all_results = coarse_results + fine_results
            optimal = max(all_results, key=lambda r: r["closed_net_pnl"])

            top_10 = sorted(all_results, key=lambda r: r["closed_net_pnl"], reverse=True)[:10]

            results["combinations"][combo_key] = {
                "symbol": sym,
                "tv_symbol": raw_data["tv_symbol"],
                "preset": preset_name,
                "a": p_cfg["a"],
                "c": p_cfg["c"],
                "mult": mult,
                "date_range_utc": f"{raw_data['first_bar_utc']} -> {raw_data['last_bar_utc']}",
                "bar_count": len(bars),
                "trading_start_bar": 14,
                "signal_counts": {
                    "buy": buy_count,
                    "sell": sell_count,
                    "total": buy_count + sell_count,
                },
                "baseline_no_sl": baseline_no_sl,
                "optimal_sl_result": optimal,
                "top_10_sl": top_10,
            }

    # Find best single SL across all 4 combinations on 5m (coarse grid 0, 10..2000)
    combined_by_sl: list[dict[str, Any]] = []
    for sl in coarse_sls:
        total_closed = sum(combo_coarse_maps[k][sl]["closed_net_pnl"] for k in combo_coarse_maps)
        total_mtm = sum(combo_coarse_maps[k][sl]["mtm_pnl"] for k in combo_coarse_maps)
        combined_by_sl.append(
            {
                "sl_usd": sl,
                "combined_closed_net_pnl": round(total_closed, 2),
                "combined_mtm_pnl": round(total_mtm, 2),
                "per_combo_closed_net_pnl": {
                    k: combo_coarse_maps[k][sl]["closed_net_pnl"] for k in combo_coarse_maps
                },
            }
        )

    best_single_5m = max(combined_by_sl, key=lambda x: x["combined_closed_net_pnl"])

    # Also best single SL per symbol across its 2 presets
    per_symbol_best: dict[str, Any] = {}
    for sym in DATASETS:
        sym_keys = [k for k in combo_coarse_maps if k.startswith(f"{sym}_")]
        sym_combined = []
        for sl in coarse_sls:
            tot = sum(combo_coarse_maps[k][sl]["closed_net_pnl"] for k in sym_keys)
            sym_combined.append(
                {
                    "sl_usd": sl,
                    "combined_closed_net_pnl": round(tot, 2),
                    "per_preset_closed_net_pnl": {
                        k: combo_coarse_maps[k][sl]["closed_net_pnl"] for k in sym_keys
                    },
                }
            )
        per_symbol_best[sym] = max(sym_combined, key=lambda x: x["combined_closed_net_pnl"])

    results["cross_timeframe_sl"] = {
        "best_single_sl_all_4_combos": best_single_5m,
        "best_single_sl_per_symbol": per_symbol_best,
        "top_5_single_sl_all_4": sorted(
            combined_by_sl, key=lambda x: x["combined_closed_net_pnl"], reverse=True
        )[:5],
    }

    out_path = REPORTS_DIR / "utbot_max_5m_results.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"Saved results to {out_path}")
    for k, v in results["combinations"].items():
        b = v["baseline_no_sl"]
        o = v["optimal_sl_result"]
        print(
            f"{k}: bars={v['bar_count']}, sigs={v['signal_counts']['total']} "
            f"(B:{v['signal_counts']['buy']}/S:{v['signal_counts']['sell']}) | "
            f"No-SL=${b['closed_net_pnl']} | Opt SL=${o['sl_usd']} -> "
            f"Net=${o['closed_net_pnl']} (MTM=${o['mtm_pnl']}), "
            f"Trades={o['total_trades']}, WR={o['win_rate_pct']}%, "
            f"PF={o['profit_factor']}, MaxDD=${o['max_drawdown_usd']}, "
            f"SL/Sig={o['sl_hits']}/{o['signal_exits']}"
        )
    print("Best single SL across all 4:", best_single_5m)
    print("Best single SL per symbol:", per_symbol_best)


if __name__ == "__main__":
    main()
