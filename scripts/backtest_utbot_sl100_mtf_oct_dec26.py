import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
START_TS = int(datetime(2026, 10, 10, 0, 0, 0, tzinfo=SGT).timestamp())  # 2026-10-09 16:00:00 UTC
HARD_SL_USD = 100.0
COMM_RT = 5.0

INSTRUMENTS = [
    {"name": "MGC1!", "file": "reports/bars_mgc_5m_oct_dec26.json", "pt_val": 10.0},
    {"name": "MNQ1!", "file": "reports/bars_mnq_5m_oct_dec26.json", "pt_val": 2.0},
]

TIMEFRAMES = [
    {"label": "5m",  "sec": 300},
    {"label": "15m", "sec": 900},
    {"label": "30m", "sec": 1800},
]

PRESETS = [
    {"name": "Preset 1 (a=1.7, c=14)", "a": 1.7, "c": 14},
    {"name": "Preset 2 (a=2.0, c=14)", "a": 2.0, "c": 14},
]


def load_5m_bars(path):
    raw = json.load(open(path))
    bars = []
    for b in raw:
        if isinstance(b, list):
            bars.append((int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])))
        else:
            bars.append((int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])))
    bars.sort(key=lambda x: x[0])
    # Drop final bar if it is the live forming candle (2026-12-15 14:00 UTC = 22:00 SGT)
    if bars and bars[-1][0] >= int(datetime(2026, 12, 15, 22, 0, 0, tzinfo=SGT).timestamp()):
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


def compute_wilder_atr(bars, length):
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        _, o, h, l, c = bars[i]
        tr[i] = (h - l) if i == 0 else max(h - l, abs(h - bars[i - 1][4]), abs(l - bars[i - 1][4]))
    atr = [None] * n
    if n >= length:
        s = sum(tr[:length]) / length
        atr[length - 1] = s
        for i in range(length, n):
            s = (s * (length - 1) + tr[i]) / length
            atr[i] = s
    return atr


def session_bucket(ts):
    h = datetime.fromtimestamp(ts, tz=SGT).hour
    if 9 <= h < 15:
        return "Asia (09-15 SGT)"
    elif 15 <= h < 22:
        return "London (15-22 SGT)"
    else:
        return "US/Other (22-09 SGT)"


def run_backtest(bars, pt_val, a, c, hard_sl_usd=100.0, comm_rt=5.0):
    n = len(bars)
    atr = compute_wilder_atr(bars, c)
    stop = [None] * n

    for i in range(n):
        if atr[i] is None:
            continue
        nl = a * atr[i]
        src = bars[i][4]
        if i == 0 or stop[i - 1] is None:
            stop[i] = src - nl
        else:
            ps, pc = stop[i - 1], bars[i - 1][4]
            if src > ps and pc > ps:
                stop[i] = max(ps, src - nl)
            elif src < ps and pc < ps:
                stop[i] = min(ps, src + nl)
            elif src > ps:
                stop[i] = src - nl
            else:
                stop[i] = src + nl

    sl_pts = hard_sl_usd / pt_val
    pos = 0
    entry_px = 0.0
    entry_bar = -1
    entry_ts = 0
    trades = []

    for i in range(1, n):
        ts, o, h, l, cl = bars[i]
        if ts < START_TS:
            continue
        if stop[i] is None or stop[i - 1] is None:
            continue

        pc = bars[i - 1][4]
        x_up = cl > stop[i] and pc <= stop[i - 1]
        x_dn = cl < stop[i] and pc >= stop[i - 1]

        # 1. Check exits strictly after entry bar
        if pos == 1 and i > entry_bar:
            hit_sl = l <= (entry_px - sl_pts)
            if hit_sl or x_dn:
                ex = (entry_px - sl_pts) if hit_sl else cl
                g = (ex - entry_px) * pt_val
                trades.append({
                    "dir": "LONG", "entry_ts": entry_ts, "exit_ts": ts,
                    "gross": g, "net": g - comm_rt, "sl": hit_sl,
                    "session": session_bucket(entry_ts),
                })
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = h >= (entry_px + sl_pts)
            if hit_sl or x_up:
                ex = (entry_px + sl_pts) if hit_sl else cl
                g = (entry_px - ex) * pt_val
                trades.append({
                    "dir": "SHORT", "entry_ts": entry_ts, "exit_ts": ts,
                    "gross": g, "net": g - comm_rt, "sl": hit_sl,
                    "session": session_bucket(entry_ts),
                })
                pos = 0

        # 2. Enter / Reverse on any Buy or Sell label
        if x_up and pos != 1:
            pos, entry_px, entry_bar, entry_ts = 1, cl, i, ts
        elif x_dn and pos != -1:
            pos, entry_px, entry_bar, entry_ts = -1, cl, i, ts

    total_gross = sum(t["gross"] for t in trades)
    total_net = sum(t["net"] for t in trades)
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    gw = sum(t["net"] for t in wins)
    gl = abs(sum(t["net"] for t in losses))
    pf_net = (gw / gl) if gl > 0 else float("inf")

    eq, pk, dd = 0.0, 0.0, 0.0
    for t in trades:
        eq += t["net"]
        pk = max(pk, eq)
        dd = max(dd, pk - eq)

    sl_hits = sum(1 for t in trades if t["sl"])

    sess = {}
    for s_name in ["Asia (09-15 SGT)", "London (15-22 SGT)", "US/Other (22-09 SGT)"]:
        st = [t for t in trades if t["session"] == s_name]
        sess[s_name] = {
            "trades": len(st),
            "net": round(sum(t["net"] for t in st), 2),
        }

    return {
        "bars_in_window": sum(1 for b in bars if b[0] >= START_TS),
        "trades": len(trades),
        "wins_net": len(wins),
        "wr_net": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "gross_pnl": round(total_gross, 2),
        "net_pnl": round(total_net, 2),
        "pf_net": round(pf_net, 2),
        "max_dd_net": round(dd, 2),
        "sl_hits": sl_hits,
        "sl_pct": round(100.0 * sl_hits / len(trades), 1) if trades else 0.0,
        "avg_win_net": round(gw / len(wins), 2) if wins else 0.0,
        "avg_loss_net": round(-gl / len(losses), 2) if losses else 0.0,
        "sessions": sess,
    }


def main():
    out = {"window": "2026-10-10 00:00 SGT -> 2026-12-15 21:55 SGT", "hard_sl_usd": HARD_SL_USD, "comm_rt": COMM_RT, "results": {}}
    for inst in INSTRUMENTS:
        bars_5m = load_5m_bars(inst["file"])
        last_sgt = datetime.fromtimestamp(bars_5m[-1][0], tz=SGT).strftime("%Y-%m-%d %H:%M SGT")
        print(f"\n=== {inst['name']} (${inst['pt_val']}/pt | $100 SL = {HARD_SL_USD/inst['pt_val']:.1f} pts | Last closed 5m: {last_sgt}) ===")
        out["results"][inst["name"]] = {}
        for tf in TIMEFRAMES:
            bars_tf = resample_bars(bars_5m, tf["sec"])
            out["results"][inst["name"]][tf["label"]] = {}
            for p in PRESETS:
                r = run_backtest(bars_tf, inst["pt_val"], p["a"], p["c"], HARD_SL_USD, COMM_RT)
                out["results"][inst["name"]][tf["label"]][p["name"]] = r
                print(f"  {tf['label']:3s} | {p['name']:22s} | {r['trades']:4d} trd | Gross=${r['gross_pnl']:+10,.2f} | Net=${r['net_pnl']:+10,.2f} | WR={r['wr_net']:5.1f}% | PF={r['pf_net']:5.2f} | DD=${r['max_dd_net']:8,.2f} | SL={r['sl_hits']:3d} ({r['sl_pct']:4.1f}%)")

    with open("reports/utbot_sl100_mtf_oct_dec26.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/utbot_sl100_mtf_oct_dec26.json")


if __name__ == "__main__":
    main()
