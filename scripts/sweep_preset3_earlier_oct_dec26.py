import json
import statistics
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
START_TS = int(datetime(2026, 10, 10, 0, 0, 0, tzinfo=SGT).timestamp())  # 2026-10-09 16:00:00 UTC
H2_START_TS = int(datetime(2026, 11, 13, 0, 0, 0, tzinfo=SGT).timestamp())
LIVE_CUTOFF_TS = int(datetime(2026, 12, 15, 22, 0, 0, tzinfo=SGT).timestamp())

HARD_SL_USD = 200.0
COMM_RT = 5.0

INSTRUMENTS = [
    {"name": "MGC1!", "file": "reports/bars_mgc_5m_oct_dec26.json", "pt_val": 10.0},
    {"name": "MNQ1!", "file": "reports/bars_mnq_5m_oct_dec26.json", "pt_val": 2.0},
]

TIMEFRAMES = [
    {"label": "5m", "sec": 300},
    {"label": "15m", "sec": 900},
]


def load_5m_bars(path):
    with open(path, "r") as f:
        raw = json.load(f)
    bars = []
    for b in raw:
        if isinstance(b, list):
            bars.append((int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])))
        else:
            bars.append((int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])))
    bars.sort(key=lambda x: x[0])
    # Drop final bar if it is the live forming candle (2026-12-15 14:00 UTC = 22:00 SGT)
    if bars and bars[-1][0] >= LIVE_CUTOFF_TS:
        bars = bars[:-1]
    return bars


def resample_bars(bars_5m, tf_sec):
    if tf_sec == 300:
        return bars_5m
    buckets = {}
    order = []
    for ts, o, h, l, c in bars_5m:
        b_ts = (ts // tf_sec) * tf_sec
        if b_ts not in buckets:
            buckets[b_ts] = [b_ts, o, h, l, c]
            order.append(b_ts)
        else:
            rec = buckets[b_ts]
            if h > rec[2]:
                rec[2] = h
            if l < rec[3]:
                rec[3] = l
            rec[4] = c
    return [tuple(buckets[k]) for k in order]


def compute_rma(values, length):
    n = len(values)
    out = [None] * n
    buf = []
    rma_val = None
    for i in range(n):
        v = values[i]
        if v is None:
            continue
        if rma_val is None:
            buf.append(v)
            if len(buf) == length:
                rma_val = sum(buf) / length
                out[i] = rma_val
        else:
            rma_val = (rma_val * (length - 1) + v) / length
            out[i] = rma_val
    return out


def compute_wilder_atr(bars, length):
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        _, o, h, l, c = bars[i]
        tr[i] = (h - l) if i == 0 else max(h - l, abs(h - bars[i - 1][4]), abs(l - bars[i - 1][4]))
    return compute_rma(tr, length)


def compute_dmi_adx(bars, di_len=14, adx_smooth=14):
    """Exact Pine v6 ta.dmi(14, 14) implementation."""
    n = len(bars)
    tr = [None] * n
    plus_dm = [None] * n
    minus_dm = [None] * n
    for i in range(n):
        _, o, h, l, c = bars[i]
        if i == 0:
            tr[i] = h - l
            plus_dm[i] = None
            minus_dm[i] = None
        else:
            pc = bars[i - 1][4]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))
            up = h - bars[i - 1][2]
            down = bars[i - 1][3] - l
            plus_dm[i] = up if (up > down and up > 0.0) else 0.0
            minus_dm[i] = down if (down > up and down > 0.0) else 0.0

    tr_rma = compute_rma(tr, di_len)
    plus_rma = compute_rma(plus_dm, di_len)
    minus_rma = compute_rma(minus_dm, di_len)

    dx = [None] * n
    for i in range(n):
        if tr_rma[i] is None or plus_rma[i] is None or minus_rma[i] is None:
            continue
        if tr_rma[i] == 0.0:
            p_di = 0.0
            m_di = 0.0
        else:
            p_di = 100.0 * plus_rma[i] / tr_rma[i]
            m_di = 100.0 * minus_rma[i] / tr_rma[i]
        s = p_di + m_di
        dx[i] = 100.0 * abs(p_di - m_di) / (1.0 if s == 0.0 else s)

    return compute_rma(dx, adx_smooth)


def compute_ut_stop(srcs, atr, a):
    """Exact Pine v6 UT Bot trailing stop ratchet (na-safe, lines 95-108)."""
    n = len(srcs)
    stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        nl = a * atr[i]
        src = srcs[i]
        if i == 0 or stop[i - 1] is None:
            stop[i] = src - nl
        else:
            ps = stop[i - 1]
            psrc = srcs[i - 1]
            if src > ps and psrc > ps:
                stop[i] = max(ps, src - nl)
            elif src < ps and psrc < ps:
                stop[i] = min(ps, src + nl)
            elif src > ps:
                stop[i] = src - nl
            else:
                stop[i] = src + nl
    return stop


def session_bucket(ts):
    dt = datetime.fromtimestamp(ts, tz=SGT)
    mins = dt.hour * 60 + dt.minute
    if 8 * 60 <= mins < 15 * 60:
        return "Asia"
    elif 15 * 60 <= mins < 21 * 60 + 30:
        return "London"
    elif mins >= 21 * 60 + 30 or mins < 5 * 60:
        return "US"
    else:
        return "Other"


def summarize_trades(trades):
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "net_pnl": 0.0,
            "win_rate": 0.0,
            "pf": 0.0,
            "max_dd": 0.0,
            "ret_dd": 0.0,
            "sl_hits": 0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
        }
    total_net = sum(t["net"] for t in trades)
    wins = [t["net"] for t in trades if t["net"] > 0]
    losses = [t["net"] for t in trades if t["net"] <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = (gw / gl) if gl > 0 else 999.99

    eq = 0.0
    pk = 0.0
    dd = 0.0
    for t in trades:
        eq += t["net"]
        if eq > pk:
            pk = eq
        cur_dd = pk - eq
        if cur_dd > dd:
            dd = cur_dd

    sl_hits = sum(1 for t in trades if t["sl"])
    ret_dd = (total_net / dd) if dd > 0 else (999.99 if total_net > 0 else 0.0)
    return {
        "trades": n,
        "net_pnl": round(total_net, 2),
        "win_rate": round(100.0 * len(wins) / n, 1),
        "pf": round(pf, 2),
        "max_dd": round(dd, 2),
        "ret_dd": round(ret_dd, 2),
        "sl_hits": sl_hits,
        "avg_win": round(gw / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
    }


def compute_signals_and_backtest(bars, pt_val, atr, adx, entry_a, exit_a, min_adx=0.0, use_ha=False):
    n = len(bars)
    if use_ha:
        srcs = [(b[1] + b[2] + b[3] + b[4]) / 4.0 for b in bars]
    else:
        srcs = [b[4] for b in bars]

    entry_stop = compute_ut_stop(srcs, atr, entry_a)
    exit_stop = entry_stop if exit_a == entry_a else compute_ut_stop(srcs, atr, exit_a)

    # Precompute signals on all bars (for lookback lead-time and backtest)
    sigs = [0] * n  # +1 buySig, -1 sellSig
    exit_long_arr = [False] * n
    exit_short_arr = [False] * n

    for i in range(1, n):
        if entry_stop[i] is not None and entry_stop[i - 1] is not None:
            s0, s1 = srcs[i], srcs[i - 1]
            es0, es1 = entry_stop[i], entry_stop[i - 1]
            raw_buy = s0 > es0 and s1 <= es1
            raw_sell = s0 < es0 and s1 >= es1
            adx_ok = (min_adx <= 0.0) or (adx[i] is not None and adx[i] >= min_adx)
            if raw_buy and adx_ok:
                sigs[i] = 1
            elif raw_sell and adx_ok:
                sigs[i] = -1

        if exit_stop[i] is not None and exit_stop[i - 1] is not None:
            s0, s1 = srcs[i], srcs[i - 1]
            xs0, xs1 = exit_stop[i], exit_stop[i - 1]
            exit_long_arr[i] = s0 < xs0 and s1 >= xs1
            exit_short_arr[i] = s0 > xs0 and s1 <= xs1

    sl_pts = HARD_SL_USD / pt_val
    pos = 0
    entry_px = 0.0
    entry_bar = -1
    entry_ts = 0
    trades = []

    for i in range(1, n):
        ts, o, h, l, cl = bars[i]
        if ts < START_TS:
            continue

        # 1. Check exits strictly after entry bar (ALWAYS real high/low for SL, real close for signal exit)
        if pos == 1 and i > entry_bar:
            hit_sl = l <= (entry_px - sl_pts)
            sig_exit = exit_long_arr[i]
            if hit_sl or sig_exit:
                ex = (entry_px - sl_pts) if hit_sl else cl
                g = (ex - entry_px) * pt_val
                trades.append({
                    "dir": "LONG",
                    "entry_ts": entry_ts,
                    "exit_ts": ts,
                    "gross": g,
                    "net": g - COMM_RT,
                    "sl": hit_sl,
                    "session": session_bucket(entry_ts),
                    "half": "H1" if entry_ts < H2_START_TS else "H2",
                })
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = h >= (entry_px + sl_pts)
            sig_exit = exit_short_arr[i]
            if hit_sl or sig_exit:
                ex = (entry_px + sl_pts) if hit_sl else cl
                g = (entry_px - ex) * pt_val
                trades.append({
                    "dir": "SHORT",
                    "entry_ts": entry_ts,
                    "exit_ts": ts,
                    "gross": g,
                    "net": g - COMM_RT,
                    "sl": hit_sl,
                    "session": session_bucket(entry_ts),
                    "half": "H1" if entry_ts < H2_START_TS else "H2",
                })
                pos = 0

        # 2. Enter on confirmed Buy/Sell signal when flat (always fill at real close)
        if pos == 0:
            if sigs[i] == 1:
                pos, entry_px, entry_bar, entry_ts = 1, cl, i, ts
            elif sigs[i] == -1:
                pos, entry_px, entry_bar, entry_ts = -1, cl, i, ts

    metrics = {
        "all": summarize_trades(trades),
        "Asia": summarize_trades([t for t in trades if t["session"] == "Asia"]),
        "London": summarize_trades([t for t in trades if t["session"] == "London"]),
        "US": summarize_trades([t for t in trades if t["session"] == "US"]),
        "H1": summarize_trades([t for t in trades if t["half"] == "H1"]),
        "H2": summarize_trades([t for t in trades if t["half"] == "H2"]),
    }
    return sigs, metrics


def compute_lead_time(bars, base_sigs, cand_sigs, max_lookback=10):
    base_events = [(i, base_sigs[i]) for i in range(len(bars)) if bars[i][0] >= START_TS and base_sigs[i] != 0]
    cand_count = sum(1 for i in range(len(bars)) if bars[i][0] >= START_TS and cand_sigs[i] != 0)
    total_base = len(base_events)
    if total_base == 0:
        return {
            "base_signals": 0,
            "cand_signals": cand_count,
            "signal_ratio": 0.0,
            "matched_pct": 0.0,
            "pct_earlier_1plus": 0.0,
            "pct_earlier_2plus": 0.0,
            "avg_bars_earlier": 0.0,
            "median_bars_earlier": 0.0,
        }

    leads = []
    for idx, d in base_events:
        lo = max(0, idx - max_lookback)
        for j in range(idx, lo - 1, -1):
            cs = cand_sigs[j]
            if cs == d:
                leads.append(idx - j)
                break
            elif cs == -d:
                # Intervening opposite signal -> no clean match
                break

    earlier_1plus = sum(1 for x in leads if x >= 1)
    earlier_2plus = sum(1 for x in leads if x >= 2)
    return {
        "base_signals": total_base,
        "cand_signals": cand_count,
        "signal_ratio": round(cand_count / total_base, 2),
        "matched_pct": round(100.0 * len(leads) / total_base, 1),
        "pct_earlier_1plus": round(100.0 * earlier_1plus / total_base, 1),
        "pct_earlier_2plus": round(100.0 * earlier_2plus / total_base, 1),
        "avg_bars_earlier": round(sum(leads) / len(leads), 2) if leads else 0.0,
        "median_bars_earlier": round(float(statistics.median(leads)), 2) if leads else 0.0,
    }


def build_configs():
    configs = []
    # 1. Preset 3 Decoupled baseline (a=2.5, exit_a=3.0, c=10, ADX=0, close)
    configs.append({
        "id": "P3_decoupled_a2.5_ex3.0_c10_adx0_close",
        "label": "Preset 3 Decoupled (a=2.5, ex=3.0, c=10, ADX=0)",
        "entry_a": 2.5, "exit_a": 3.0, "c": 10, "min_adx": 0.0, "use_ha": False,
        "group": "baseline_decoupled",
    })
    # 2. Main sweep: Entry a x ATR c (ADX=0, close, standard opposite-flip exit)
    for c in [5, 7, 10, 14]:
        for a in [0.8, 1.0, 1.2, 1.4, 1.5, 1.6, 1.7, 1.8, 2.0, 2.2, 2.5]:
            grp = "baseline_std" if (a == 2.5 and c == 10) else "grid_close_adx0"
            lbl = f"Preset 3 Std (a=2.5, c=10, ADX=0)" if grp == "baseline_std" else f"a={a}, c={c}, ADX=0, close"
            configs.append({
                "id": f"a{a}_c{c}_adx0_close",
                "label": lbl,
                "entry_a": a, "exit_a": a, "c": c, "min_adx": 0.0, "use_ha": False,
                "group": grp,
            })
    # 3. Heikin Ashi toggle (src = ohlc4) for a in [1.5, 1.7, 2.0, 2.5], c=10, ADX=0
    for a in [1.5, 1.7, 2.0, 2.5]:
        configs.append({
            "id": f"a{a}_c10_adx0_ohlc4",
            "label": f"a={a}, c=10, ADX=0, ohlc4(HA)",
            "entry_a": a, "exit_a": a, "c": 10, "min_adx": 0.0, "use_ha": True,
            "group": "ohlc4",
        })
    # 4. ADX >= 20 on top a values [1.2, 1.5, 1.7, 2.0] across c in [5, 7, 10, 14] + reference a=2.5, c=10
    for c in [5, 7, 10, 14]:
        for a in [1.2, 1.5, 1.7, 2.0]:
            configs.append({
                "id": f"a{a}_c{c}_adx20_close",
                "label": f"a={a}, c={c}, ADX>=20, close",
                "entry_a": a, "exit_a": a, "c": c, "min_adx": 20.0, "use_ha": False,
                "group": "adx20",
            })
    configs.append({
        "id": "a2.5_c10_adx20_close",
        "label": "a=2.5, c=10, ADX>=20, close",
        "entry_a": 2.5, "exit_a": 2.5, "c": 10, "min_adx": 20.0, "use_ha": False,
        "group": "adx20",
    })
    return configs


def main():
    configs = build_configs()
    output = {
        "meta": {
            "window": "2026-10-10 00:00 SGT -> 2026-12-15 21:55 SGT",
            "hard_sl_usd": HARD_SL_USD,
            "comm_rt": COMM_RT,
            "sessions_sgt": {
                "Asia": "08:00-15:00 SGT",
                "London": "15:00-21:30 SGT",
                "US": "21:30-05:00 SGT",
            },
            "halves_sgt": {
                "H1": "2026-10-10 to 2026-11-12",
                "H2": "2026-11-13 to 2026-12-15",
            },
            "baseline_ref": "Preset 3 (a=2.5, c=10, ADX=0, src=close)",
            "total_configs": len(configs),
        },
        "results": {},
    }

    for inst in INSTRUMENTS:
        sym = inst["name"]
        pt_val = inst["pt_val"]
        bars_5m = load_5m_bars(inst["file"])
        output["results"][sym] = {}

        for tf in TIMEFRAMES:
            tf_label = tf["label"]
            bars = resample_bars(bars_5m, tf["sec"])
            atr_cache = {c: compute_wilder_atr(bars, c) for c in [5, 7, 10, 14]}
            adx = compute_dmi_adx(bars, 14, 14)

            # Compute Preset 3 baseline signals (a=2.5, c=10, ADX=0, close)
            base_sigs, _ = compute_signals_and_backtest(
                bars, pt_val, atr_cache[10], adx, 2.5, 2.5, min_adx=0.0, use_ha=False
            )

            rows = []
            for cfg in configs:
                sigs, metrics = compute_signals_and_backtest(
                    bars,
                    pt_val,
                    atr_cache[cfg["c"]],
                    adx,
                    cfg["entry_a"],
                    cfg["exit_a"],
                    min_adx=cfg["min_adx"],
                    use_ha=cfg["use_ha"],
                )
                lead = compute_lead_time(bars, base_sigs, sigs, max_lookback=10)
                rows.append({
                    **cfg,
                    "lead": lead,
                    "metrics": metrics,
                })

            output["results"][sym][tf_label] = {
                "bars_total": len(bars),
                "bars_in_window": sum(1 for b in bars if b[0] >= START_TS),
                "configs": rows,
            }

            # Print concise console summary
            print(f"\n================ {sym} {tf_label} (bars in window: {output['results'][sym][tf_label]['bars_in_window']}) ================")
            for b_id in ["a2.5_c10_adx0_close", "P3_decoupled_a2.5_ex3.0_c10_adx0_close"]:
                r = next(x for x in rows if x["id"] == b_id)
                m = r["metrics"]["all"]
                ma = r["metrics"]["Asia"]
                print(
                    f"  BASE {r['label']:48s} | All: {m['trades']:4d}t Net=${m['net_pnl']:+9,.2f} WR={m['win_rate']:4.1f}% PF={m['pf']:4.2f} DD=${m['max_dd']:7,.2f} R/DD={m['ret_dd']:5.2f} SL={m['sl_hits']:3d}"
                    f" | Asia: {ma['trades']:3d}t Net=${ma['net_pnl']:+8,.2f} WR={ma['win_rate']:4.1f}% PF={ma['pf']:4.2f} DD=${ma['max_dd']:6,.2f}"
                )

            elig = [r for r in rows if r["lead"]["pct_earlier_1plus"] >= 50.0]
            elig_pnl = sorted(elig, key=lambda x: x["metrics"]["all"]["net_pnl"], reverse=True)[:5]
            elig_rdd = sorted(elig, key=lambda x: x["metrics"]["all"]["ret_dd"], reverse=True)[:5]
            print(f"  -- Top 5 (>=50% >=1 bar earlier, {len(elig)} eligible) by ALL-SESSION Net P&L --")
            for r in elig_pnl:
                m = r["metrics"]["all"]
                ma = r["metrics"]["Asia"]
                ld = r["lead"]
                print(
                    f"    {r['label']:32s} | >=1b:{ld['pct_earlier_1plus']:5.1f}% >=2b:{ld['pct_earlier_2plus']:5.1f}% avg:{ld['avg_bars_earlier']:4.2f} med:{ld['median_bars_earlier']:3.1f} ratio:{ld['signal_ratio']:4.2f}"
                    f" | All: {m['trades']:4d}t Net=${m['net_pnl']:+9,.2f} PF={m['pf']:4.2f} DD=${m['max_dd']:7,.2f} R/DD={m['ret_dd']:5.2f} H1=${r['metrics']['H1']['net_pnl']:+8,.0f} H2=${r['metrics']['H2']['net_pnl']:+8,.0f}"
                    f" | Asia: ${ma['net_pnl']:+7,.0f}"
                )
            print(f"  -- Top 5 (>=50% >=1 bar earlier) by ALL-SESSION Ret/DD --")
            for r in elig_rdd:
                m = r["metrics"]["all"]
                ma = r["metrics"]["Asia"]
                ld = r["lead"]
                print(
                    f"    {r['label']:32s} | >=1b:{ld['pct_earlier_1plus']:5.1f}% >=2b:{ld['pct_earlier_2plus']:5.1f}% avg:{ld['avg_bars_earlier']:4.2f} med:{ld['median_bars_earlier']:3.1f} ratio:{ld['signal_ratio']:4.2f}"
                    f" | All: {m['trades']:4d}t Net=${m['net_pnl']:+9,.2f} PF={m['pf']:4.2f} DD=${m['max_dd']:7,.2f} R/DD={m['ret_dd']:5.2f} H1=${r['metrics']['H1']['net_pnl']:+8,.0f} H2=${r['metrics']['H2']['net_pnl']:+8,.0f}"
                    f" | Asia: ${ma['net_pnl']:+7,.0f}"
                )

    out_path = "reports/preset3_earlier_sweep_oct_dec26.json"
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)
    print(f"\nSaved {out_path}")


if __name__ == "__main__":
    main()
