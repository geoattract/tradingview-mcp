#!/usr/bin/env python3
"""
Prop-Firm Grid Backtest: PMax Buy/Sell Trend V1 (All 48 MA Type x ATR Multiplier Combos)
- 8 MA Types: SMA, EMA, WMA, TMA, VAR, WWMA, ZLEMA, TSF (exact Pine v6 formulas)
- 6 ATR Multipliers: 0.5, 1.0, 1.5, 2.0, 2.5, 3.0
- Fixed V1 Parameters: hl2 source, MA Length 10, ATR Length 10 (Wilder RMA),
  PMax one-way ratchet + Blue Line 3/4 Body Clearance (75%) gate.
- Instruments: MGC1! ($10/pt) & MNQ1! ($2/pt), 5m, Oct-Dec 2026
- Execution: 2 Contracts, Hard SL $200, $5.00 RT fee ($2.50 x 2)
- Sessions: asian (08:00-14:30 SGT = 00:00-06:30 UTC) & 24h
- Modes: NoTSL_SL200 & TSL_50_25_15
"""
import datetime
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"

MA_TYPES = ["SMA", "EMA", "WMA", "TMA", "VAR", "WWMA", "ZLEMA", "TSF"]
ATR_MULTS = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
MA_LEN = 10
ATR_LEN = 10
SGT = datetime.timezone(datetime.timedelta(hours=8))


def load_bars(paths):
    by_ts = {}
    for p in paths:
        d = json.loads((REPORTS / p).read_text())
        raw = d if isinstance(d, list) else d.get("bars", d.get("data", []))
        for b in raw:
            if isinstance(b, list):
                ts, o, h, l, c = b[0], b[1], b[2], b[3], b[4]
            else:
                ts = b.get("time") or b.get("t")
                o, h, l, c = b["open"], b["high"], b["low"], b["close"]
            if ts > 1e12:
                ts = ts / 1000.0
            by_ts[int(ts)] = (int(ts), float(o), float(h), float(l), float(c))
    return [by_ts[k] for k in sorted(by_ts.keys())]


def is_asian_sgt(ts):
    # SGT = UTC + 8; Asian session = 08:00 to 14:30 SGT = 00:00 to 06:30 UTC
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    mins = dt.hour * 60 + dt.minute
    return 0 <= mins < 390


def rma(values, length):
    """Exact Pine ta.rma (Wilder's RMA seeded with first length-bar SMA)."""
    n = len(values)
    out = [math.nan] * n
    if n < length:
        return out
    acc = sum(values[:length]) / length
    out[length - 1] = acc
    alpha = 1.0 / length
    for i in range(length, n):
        acc = alpha * values[i] + (1.0 - alpha) * acc
        out[i] = acc
    return out


def sma(values, length):
    """Exact Pine ta.sma (NaN-aware rolling mean)."""
    n = len(values)
    out = [math.nan] * n
    if n < length:
        return out
    for i in range(length - 1, n):
        window = values[i - length + 1 : i + 1]
        if any(math.isnan(v) for v in window):
            continue
        out[i] = sum(window) / length
    return out


def ema(values, length):
    """Exact Pine ta.ema (seeded with first length-bar SMA, alpha = 2/(length+1))."""
    n = len(values)
    out = [math.nan] * n
    if n < length:
        return out
    alpha = 2.0 / (length + 1.0)
    acc = sum(values[:length]) / length
    out[length - 1] = acc
    for i in range(length, n):
        acc = alpha * values[i] + (1.0 - alpha) * acc
        out[i] = acc
    return out


def wma(values, length):
    """Exact Pine ta.wma (weights 1..length, oldest=1, newest=length)."""
    n = len(values)
    out = [math.nan] * n
    if n < length:
        return out
    denom = length * (length + 1) / 2.0
    for i in range(length - 1, n):
        total = 0.0
        for k in range(length):
            total += (k + 1) * values[i - length + 1 + k]
        out[i] = total / denom
    return out


def tma(values, length):
    """Exact Pine TMA: ta.sma(ta.sma(src, ceil(len/2)), floor(len/2) + 1)."""
    tma1 = int(math.ceil(length / 2.0))
    tma2 = int(math.floor(length / 2.0)) + 1
    return sma(sma(values, tma1), tma2)


def var_ma(src, length):
    """Exact Pine v6 VAR (Variable Index Dynamic Average)."""
    n = len(src)
    valpha = 2.0 / (length + 1.0)
    vud1 = [0.0] * n
    vdd1 = [0.0] * n
    for i in range(1, n):
        if src[i] > src[i - 1]:
            vud1[i] = src[i] - src[i - 1]
        elif src[i] < src[i - 1]:
            vdd1[i] = src[i - 1] - src[i]

    out = [math.nan] * n
    if n == 0:
        return out
    out[0] = src[0]
    for i in range(1, n):
        if i >= 8:
            vUD = sum(vud1[i - 8 : i + 1])
            vDD = sum(vdd1[i - 8 : i + 1])
            vcmo = (vUD - vDD) / (vUD + vDD) if (vUD + vDD) > 0.0 else 0.0
        else:
            # math.sum(x, 9) is na for bar_index < 8 -> (vUD + vDD) > 0.0 is false -> 0.0
            vcmo = 0.0
        w = valpha * abs(vcmo)
        out[i] = w * src[i] + (1.0 - w) * out[i - 1]
    return out


def wwma(src, length):
    """Exact Pine v6 WWMA (Welles Wilder Moving Average): alpha = 1/len, seeded at bar 0 with src[0]."""
    n = len(src)
    out = [math.nan] * n
    if n == 0:
        return out
    alpha = 1.0 / length
    out[0] = src[0]
    for i in range(1, n):
        out[i] = alpha * src[i] + (1.0 - alpha) * out[i - 1]
    return out


def zlema(src, length):
    """Exact Pine v6 ZLEMA: zxLag = len//2 if even else (len-1)//2; ema(src + (src - nz(src[lag], src)), len)."""
    n = len(src)
    zx_lag = (length // 2) if (length % 2 == 0) else ((length - 1) // 2)
    zx_data = [0.0] * n
    for i in range(n):
        lag_val = src[i - zx_lag] if i >= zx_lag else src[i]
        zx_data[i] = src[i] + (src[i] - lag_val)
    return ema(zx_data, length)


def tsf(src, length):
    """Exact Pine v6 TSF: lrc0 = ta.linreg(src, len, 0); lrc1 = ta.linreg(src, len, 1); lrc0 + (lrc0 - lrc1)."""
    n = len(src)
    out = [math.nan] * n
    if n < length:
        return out
    mean_x = (length - 1) / 2.0
    denom = length * (length * length - 1) / 12.0
    for i in range(length - 1, n):
        window = src[i - length + 1 : i + 1]
        mean_y = sum(window) / length
        num = 0.0
        for x, y in enumerate(window):
            num += (x - mean_x) * (y - mean_y)
        slope = num / denom
        intercept = mean_y - slope * mean_x
        lrc0 = intercept + slope * (length - 1)
        lrc1 = intercept + slope * (length - 2)
        out[i] = lrc0 + (lrc0 - lrc1)
    return out


def compute_all_mas(src, length=MA_LEN):
    return {
        "SMA": sma(src, length),
        "EMA": ema(src, length),
        "WMA": wma(src, length),
        "TMA": tma(src, length),
        "VAR": var_ma(src, length),
        "WWMA": wwma(src, length),
        "ZLEMA": zlema(src, length),
        "TSF": tsf(src, length),
    }


def body_3q_above(o, c, ref):
    if math.isnan(ref):
        return False
    bt, bb = (o, c) if o >= c else (c, o)
    bl = bt - bb
    if bl == 0.0:
        return c > ref
    if bb >= ref:
        return True
    if bt <= ref:
        return False
    return ((bt - ref) / bl) >= 0.75


def body_3q_below(o, c, ref):
    if math.isnan(ref):
        return False
    bt, bb = (o, c) if o >= c else (c, o)
    bl = bt - bb
    if bl == 0.0:
        return c < ref
    if bt <= ref:
        return True
    if bb >= ref:
        return False
    return ((ref - bb) / bl) >= 0.75


def compute_pmax_v1_signals(O, C, mavg, atr, mult):
    """Exact Pine v6 PMax V1 one-way ratchet + 3/4 Body Clearance (75%) gate."""
    n = len(O)
    long_stop = [math.nan] * n
    short_stop = [math.nan] * n
    pmax_dir = [1] * n
    pmax = [math.nan] * n

    for i in range(n):
        if math.isnan(mavg[i]) or math.isnan(atr[i]):
            continue
        raw_ls = mavg[i] - mult * atr[i]
        prev_ls = long_stop[i - 1] if (i > 0 and not math.isnan(long_stop[i - 1])) else raw_ls
        long_stop[i] = max(raw_ls, prev_ls) if mavg[i] > prev_ls else raw_ls

        raw_ss = mavg[i] + mult * atr[i]
        prev_ss = short_stop[i - 1] if (i > 0 and not math.isnan(short_stop[i - 1])) else raw_ss
        short_stop[i] = min(raw_ss, prev_ss) if mavg[i] < prev_ss else raw_ss

        prev_d = pmax_dir[i - 1] if i > 0 else 1
        if prev_d == -1 and mavg[i] > prev_ss:
            d = 1
        elif prev_d == 1 and mavg[i] < prev_ls:
            d = -1
        else:
            d = prev_d
        pmax_dir[i] = d
        pmax[i] = long_stop[i] if d == 1 else short_stop[i]

    buy_sig = [False] * n
    sell_sig = [False] * n
    sig_state = 0

    for i in range(n):
        if math.isnan(mavg[i]) or math.isnan(pmax[i]):
            continue
        if pmax_dir[i] == 1 and body_3q_above(O[i], C[i], mavg[i]) and sig_state != 1:
            buy_sig[i] = True
            sig_state = 1
        elif pmax_dir[i] == -1 and body_3q_below(O[i], C[i], mavg[i]) and sig_state != -1:
            sell_sig[i] = True
            sig_state = -1

    return {
        "buy": buy_sig,
        "sell": sell_sig,
        "exit_long": sell_sig,
        "exit_short": buy_sig,
    }


def simulate(bars, asian_flags, sig, pv, qty=2, sl_usd=200.0, tsl=None, session="asian", fee_per_c_rt=2.50):
    n = len(bars)
    pos = 0
    entry = 0.0
    sl_px = 0.0
    peak_usd = 0.0
    trades = []
    daily_pnl = defaultdict(float)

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
            if pos == 1 and sl_px > 0.0 and l <= sl_px:
                ex_px = min(o, sl_px)
                exited = True
            elif pos == -1 and sl_px > 0.0 and h >= sl_px:
                ex_px = max(o, sl_px)
                exited = True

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
                        sl_px = max(sl_px, new_sl)
                    else:
                        sl_px = min(sl_px, new_sl) if sl_px > 0.0 else new_sl

            if not exited:
                sig_ex = (pos == 1 and ex_long_arr[i]) or (pos == -1 and ex_short_arr[i])
                if sig_ex or not in_sess:
                    ex_px = c
                    exited = True

            if exited:
                pnl = ((ex_px - entry) * mult if pos == 1 else (entry - ex_px) * mult) - fee_rt
                trades.append(pnl)
                day_sgt = datetime.datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m-%d")
                daily_pnl[day_sgt] += pnl
                pos = 0
                entry = 0.0
                sl_px = 0.0
                peak_usd = 0.0

        if in_sess and pos == 0:
            if buy_arr[i]:
                pos = 1
                entry = c
                sl_px = (entry - sl_pts) if sl_pts else 0.0
                peak_usd = 0.0
            elif sell_arr[i]:
                pos = -1
                entry = c
                sl_px = (entry + sl_pts) if sl_pts else 0.0
                peak_usd = 0.0

    total = sum(trades)
    wins = sum(1 for x in trades if x > 0.0)
    gw = sum(x for x in trades if x > 0.0)
    gl = abs(sum(x for x in trades if x < 0.0))
    pf = round(gw / gl, 2) if gl > 0.0 else (99.0 if gw > 0.0 else 0.0)

    eq = 0.0
    pk = 0.0
    dd = 0.0
    for x in trades:
        eq += x
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq

    worst_day = min(daily_pnl.values()) if daily_pnl else 0.0
    roi_50k = round(100.0 * total / 50000.0, 2)
    ret_to_dd = round(total / dd, 2) if dd > 0.0 else (99.0 if total > 0.0 else 0.0)
    prop_safe = (dd <= 2000.0) and (worst_day >= -1000.0)

    return {
        "trades": len(trades),
        "win_rate": round(100.0 * wins / len(trades), 1) if trades else 0.0,
        "net_pnl": round(total, 2),
        "roi_50k_pct": roi_50k,
        "pf": pf,
        "max_dd": round(dd, 2),
        "worst_day_pnl": round(worst_day, 2),
        "ret_to_dd": ret_to_dd,
        "prop_safe": prop_safe,
    }


def main():
    datasets = {
        "MGC1!": {
            "pv": 10.0,
            "files": ["bars_mgc_5m_oct_dec26.json", "mgc1_5m_oct_dec19_2026.json"],
        },
        "MNQ1!": {
            "pv": 2.0,
            "files": ["bars_mnq_5m_oct_dec26.json", "tv_max_MNQ1_5m.json"],
        },
    }

    out = {
        "meta": {
            "indicator": "PMax Buy/Sell Trend V1 (3/4 Body Clearance 75%)",
            "source": "hl2",
            "ma_len": MA_LEN,
            "atr_len": ATR_LEN,
            "atr_mode": "Wilder RMA (ta.atr)",
            "ma_types": MA_TYPES,
            "atr_mults": ATR_MULTS,
            "total_combos_per_instrument": len(MA_TYPES) * len(ATR_MULTS),
            "contracts": 2,
            "hard_sl_usd": 200.0,
            "fee_rt_usd": 5.0,
            "sessions": ["asian", "24h"],
            "modes": ["NoTSL_SL200", "TSL_50_25_15"],
            "prop_safe_rule": "max_dd <= 2000 and worst_day_pnl >= -1000",
        },
        "instruments": {},
    }

    for sym, cfg in datasets.items():
        bars = load_bars(cfg["files"])
        pv = cfg["pv"]
        n = len(bars)
        t0 = datetime.datetime.fromtimestamp(bars[0][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        t1 = datetime.datetime.fromtimestamp(bars[-1][0], tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        asian_flags = [is_asian_sgt(b[0]) for b in bars]

        O = [b[1] for b in bars]
        H = [b[2] for b in bars]
        L = [b[3] for b in bars]
        C = [b[4] for b in bars]
        src = [0.5 * (H[i] + L[i]) for i in range(n)]

        tr = [0.0] * n
        tr[0] = H[0] - L[0]
        for i in range(1, n):
            tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
        atr = rma(tr, ATR_LEN)
        mas = compute_all_mas(src, MA_LEN)

        combos_out = []
        for ma_type in MA_TYPES:
            mavg = mas[ma_type]
            for mult in ATR_MULTS:
                sig = compute_pmax_v1_signals(O, C, mavg, atr, mult)
                entry = {
                    "combo": f"{ma_type}_{mult:.1f}",
                    "ma_type": ma_type,
                    "atr_mult": mult,
                    "signal_counts": {
                        "buy": sum(sig["buy"]),
                        "sell": sum(sig["sell"]),
                    },
                    "results": {},
                }
                for sess in ["asian", "24h"]:
                    entry["results"][sess] = {
                        "NoTSL_SL200": simulate(bars, asian_flags, sig, pv, qty=2, sl_usd=200.0, tsl=None, session=sess),
                        "TSL_50_25_15": simulate(bars, asian_flags, sig, pv, qty=2, sl_usd=200.0, tsl=(50.0, 25.0, 15.0), session=sess),
                    }
                combos_out.append(entry)

        out["instruments"][sym] = {
            "point_value": pv,
            "source_files": cfg["files"],
            "range_utc": f"{t0} to {t1}",
            "bars": n,
            "asian_bars": sum(asian_flags),
            "combos": combos_out,
        }

    out_path = REPORTS / "pmax_propfirm_grid_results.json"
    json_text = json.dumps(out, indent=2)
    out_path.write_text(json_text)
    sha256 = hashlib.sha256(json_text.encode("utf-8")).hexdigest()
    print(f"Saved -> {out_path}")
    print(f"JSON SHA256: {sha256}\n")

    for sym in ["MGC1!", "MNQ1!"]:
        d = out["instruments"][sym]
        print(f"================================================================================")
        print(f"{sym} 5m | {d['range_utc']} | {d['bars']} bars (Asian: {d['asian_bars']}) | 48 Combos")
        print(f"================================================================================")
        for sess in ["asian", "24h"]:
            for mode in ["NoTSL_SL200", "TSL_50_25_15"]:
                rows = []
                for c in d["combos"]:
                    r = c["results"][sess][mode]
                    rows.append((c["combo"], c["ma_type"], c["atr_mult"], r))
                prop_safe_count = sum(1 for _, _, _, r in rows if r["prop_safe"])
                profitable_count = sum(1 for _, _, _, r in rows if r["net_pnl"] > 0)
                rows.sort(key=lambda x: (x[3]["net_pnl"], x[3]["pf"]), reverse=True)
                print(f"\n  [{sess.upper()} | {mode}] (Profitable: {profitable_count}/48 | Prop-Safe: {prop_safe_count}/48)")
                print(f"  {'Rank':<4} {'Combo':<10} {'Trades':>6} {'WR%':>6} {'NetPnL':>10} {'ROI50k':>7} {'PF':>5} {'MaxDD':>8} {'WorstDay':>9} {'Ret/DD':>6} {'Safe':>5}")
                for idx, (combo, _, _, r) in enumerate(rows[:5], 1):
                    safe_str = "YES" if r["prop_safe"] else "NO"
                    print(
                        f"  {idx:<4} {combo:<10} {r['trades']:>6d} {r['win_rate']:>5.1f}% "
                        f"${r['net_pnl']:>+9.2f} {r['roi_50k_pct']:>+6.2f}% {r['pf']:>5.2f} "
                        f"${r['max_dd']:>7.2f} ${r['worst_day_pnl']:>+8.2f} {r['ret_to_dd']:>6.2f} {safe_str:>5}"
                    )
        # Also print EMA_3.0 cross-check
        ema3 = next(c for c in d["combos"] if c["combo"] == "EMA_3.0")
        print(f"\n  [CROSS-CHECK EMA_3.0 vs backtest_pmax_vs_utbot_v2.py]")
        for sess in ["asian", "24h"]:
            for mode in ["NoTSL_SL200", "TSL_50_25_15"]:
                r = ema3["results"][sess][mode]
                print(f"    {sess:5s} {mode:12s} | Trades={r['trades']} WR={r['win_rate']}% Net=${r['net_pnl']:+.2f} PF={r['pf']} MaxDD=${r['max_dd']:.2f} WorstDay=${r['worst_day_pnl']:+.2f}")
        print()


if __name__ == "__main__":
    main()
