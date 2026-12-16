import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
START_TS = int(datetime(2026, 10, 10, 0, 0, 0, tzinfo=SGT).timestamp())
MID_TS   = int(datetime(2026, 11, 13, 0, 0, 0, tzinfo=SGT).timestamp())  # ~midpoint split H1 vs H2
CUTOFF_TS = int(datetime(2026, 12, 15, 22, 0, 0, tzinfo=SGT).timestamp())
COMM_RT = 5.0

CHAMPIONS = [
    {"label": "MGC1! 15m Preset 1 (a=1.7, c=14)", "file": "reports/bars_mgc_5m_oct_dec26.json", "pt_val": 10.0, "tf_sec": 900,  "a": 1.7, "c": 14},
    {"label": "MNQ1! 30m Preset 2 (a=2.0, c=14)", "file": "reports/bars_mnq_5m_oct_dec26.json", "pt_val": 2.0,  "tf_sec": 1800, "a": 2.0, "c": 14},
]

SL_LIST = [50, 75, 100, 125, 150, 175, 200, 250, 300, 350, 400, 500, 600, 0]


def load_and_resample(path, tf_sec):
    raw = json.load(open(path))
    bars = [(int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])) for b in raw]
    bars.sort(key=lambda x: x[0])
    if bars and bars[-1][0] >= CUTOFF_TS:
        bars = bars[:-1]
    if tf_sec == 300:
        return bars
    buckets = {}
    order = []
    for ts, o, h, l, c in bars:
        k = (ts // tf_sec) * tf_sec
        if k not in buckets:
            buckets[k] = [k, o, h, l, c]
            order.append(k)
        else:
            r = buckets[k]
            if h > r[2]: r[2] = h
            if l < r[3]: r[3] = l
            r[4] = c
    return [tuple(buckets[k]) for k in order]


def compute_wilder_atr(bars, length):
    n = len(bars)
    tr = [(bars[i][2] - bars[i][3]) if i == 0 else max(bars[i][2] - bars[i][3], abs(bars[i][2] - bars[i - 1][4]), abs(bars[i][3] - bars[i - 1][4])) for i in range(n)]
    atr = [None] * n
    s = sum(tr[:length]) / length
    atr[length - 1] = s
    for i in range(length, n):
        s = (s * (length - 1) + tr[i]) / length
        atr[i] = s
    return atr


def run_sl(bars, pt_val, a, c, sl_usd):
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
            if src > ps and pc > ps: stop[i] = max(ps, src - nl)
            elif src < ps and pc < ps: stop[i] = min(ps, src + nl)
            elif src > ps: stop[i] = src - nl
            else: stop[i] = src + nl

    sl_pts = (sl_usd / pt_val) if sl_usd > 0 else None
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

        if pos == 1 and i > entry_bar:
            hit_sl = sl_pts is not None and l <= (entry_px - sl_pts)
            if hit_sl or x_dn:
                ex = (entry_px - sl_pts) if hit_sl else cl
                g = (ex - entry_px) * pt_val
                trades.append({"ts": entry_ts, "gross": g, "net": g - COMM_RT, "sl": hit_sl})
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = sl_pts is not None and h >= (entry_px + sl_pts)
            if hit_sl or x_up:
                ex = (entry_px + sl_pts) if hit_sl else cl
                g = (entry_px - ex) * pt_val
                trades.append({"ts": entry_ts, "gross": g, "net": g - COMM_RT, "sl": hit_sl})
                pos = 0

        if x_up and pos != 1:
            pos, entry_px, entry_bar, entry_ts = 1, cl, i, ts
        elif x_dn and pos != -1:
            pos, entry_px, entry_bar, entry_ts = -1, cl, i, ts

    net = sum(t["net"] for t in trades)
    gross = sum(t["gross"] for t in trades)
    h1 = sum(t["net"] for t in trades if t["ts"] < MID_TS)
    h2 = sum(t["net"] for t in trades if t["ts"] >= MID_TS)
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    gw = sum(t["net"] for t in wins)
    gl = abs(sum(t["net"] for t in losses))
    pf = (gw / gl) if gl > 0 else float("inf")
    eq, pk, dd = 0.0, 0.0, 0.0
    for t in trades:
        eq += t["net"]
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    calmar = (net / dd) if dd > 0 else float("inf")
    sl_hits = sum(1 for t in trades if t["sl"])

    return {
        "sl_usd": sl_usd,
        "sl_pts": round(sl_usd / pt_val, 1) if sl_usd > 0 else None,
        "trades": len(trades),
        "wr": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "gross": round(gross, 2),
        "net": round(net, 2),
        "pf": round(pf, 2),
        "dd": round(dd, 2),
        "ret_dd": round(calmar, 2),
        "sl_hits": sl_hits,
        "h1_net": round(h1, 2),
        "h2_net": round(h2, 2),
    }


def main():
    out = {}
    for ch in CHAMPIONS:
        bars = load_and_resample(ch["file"], ch["tf_sec"])
        print(f"\n=== {ch['label']} (${ch['pt_val']}/pt) ===")
        print(f"{'SL ($)':>7s} | {'SL pts':>6s} | {'Trd':>4s} | {'WR%':>5s} | {'Net P&L':>10s} | {'PF':>5s} | {'Max DD':>9s} | {'Ret/DD':>6s} | {'SL#':>4s} | {'H1 Net':>9s} | {'H2 Net':>9s}")
        rows = []
        for sl in SL_LIST:
            r = run_sl(bars, ch["pt_val"], ch["a"], ch["c"], sl)
            rows.append(r)
            sl_lbl = f"${sl}" if sl > 0 else "No SL"
            pts_lbl = f"{r['sl_pts']:.1f}" if r["sl_pts"] is not None else "-"
            print(f"{sl_lbl:>7s} | {pts_lbl:>6s} | {r['trades']:4d} | {r['wr']:5.1f} | ${r['net']:+9,.2f} | {r['pf']:5.2f} | ${r['dd']:8,.2f} | {r['ret_dd']:6.2f} | {r['sl_hits']:4d} | ${r['h1_net']:+8,.2f} | ${r['h2_net']:+8,.2f}")
        out[ch["label"]] = rows

    with open("reports/utbot_champions_sl_sweep_oct_dec26.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/utbot_champions_sl_sweep_oct_dec26.json")


if __name__ == "__main__":
    main()
