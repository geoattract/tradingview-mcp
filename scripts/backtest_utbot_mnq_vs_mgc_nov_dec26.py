import json
import math
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
START_TS = int(datetime(2026, 11, 1, 0, 0, 0, tzinfo=SGT).timestamp())  # 2026-10-31 16:00:00 UTC

INSTRUMENTS = [
    {"name": "MNQ1!", "file": "reports/bars_mnq_5m_oct_dec26.json", "pt_val": 2.0},
    {"name": "MGC1!", "file": "reports/bars_mgc_5m_oct_dec26.json", "pt_val": 10.0},
]

PRESETS = [
    {"name": "Preset 1 (a=1.7, c=14)", "a": 1.7, "c": 14},
    {"name": "Preset 2 (a=2.0, c=14)", "a": 2.0, "c": 14},
]

HARD_SL_USD = 200.0
COMM_RT = 5.0


def load_bars(path):
    raw = json.load(open(path))
    bars = []
    for b in raw:
        if isinstance(b, list):
            bars.append((int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])))
        else:
            bars.append((int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])))
    bars.sort(key=lambda x: x[0])
    return bars


def compute_wilder_atr(bars, length):
    n = len(bars)
    tr = [0.0] * n
    for i in range(n):
        _, o, h, l, c = bars[i]
        if i == 0:
            tr[i] = h - l
        else:
            pc = bars[i - 1][4]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    atr = [None] * n
    if n >= length:
        s = sum(tr[:length]) / length
        atr[length - 1] = s
        for i in range(length, n):
            s = (s * (length - 1) + tr[i]) / length
            atr[i] = s
    return atr


def compute_adx(bars, di_len=14, adx_len=14):
    n = len(bars)
    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        h, l = bars[i][2], bars[i][3]
        ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
        up = h - ph
        dn = pl - l
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    tr[0] = bars[0][2] - bars[0][3]

    def rma(arr, length):
        out = [None] * len(arr)
        if len(arr) < length:
            return out
        s = sum(arr[:length]) / length
        out[length - 1] = s
        for i in range(length, len(arr)):
            s = (s * (length - 1) + arr[i]) / length
            out[i] = s
        return out

    tr_r = rma(tr, di_len)
    pdm_r = rma(plus_dm, di_len)
    mdm_r = rma(minus_dm, di_len)

    dx = [None] * n
    for i in range(n):
        if tr_r[i] is not None and tr_r[i] > 0:
            pdi = 100.0 * pdm_r[i] / tr_r[i]
            mdi = 100.0 * mdm_r[i] / tr_r[i]
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0
        elif tr_r[i] == 0:
            dx[i] = 0.0

    adx = [None] * n
    valid_dx = [(i, v) for i, v in enumerate(dx) if v is not None]
    if len(valid_dx) >= adx_len:
        s = sum(v for _, v in valid_dx[:adx_len]) / adx_len
        start_i = valid_dx[adx_len - 1][0]
        adx[start_i] = s
        for i in range(start_i + 1, n):
            if dx[i] is not None:
                s = (s * (adx_len - 1) + dx[i]) / adx_len
                adx[i] = s
    return adx


def session_bucket(ts):
    dt = datetime.fromtimestamp(ts, tz=SGT)
    h = dt.hour
    if 9 <= h < 15:
        return "Asia (09-15 SGT)"
    elif 15 <= h < 22:
        return "London (15-22 SGT)"
    else:
        return "US/Other (22-09 SGT)"


def run_backtest(bars, pt_val, a, c, hard_sl_usd=200.0, comm_rt=5.0, adx_filter=0.0):
    n = len(bars)
    atr = compute_wilder_atr(bars, c)
    adx = compute_adx(bars, 14, 14)

    entry_stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        nloss = a * atr[i]
        src = bars[i][4]
        if i == 0 or entry_stop[i - 1] is None:
            entry_stop[i] = src - nloss
        else:
            prev_s = entry_stop[i - 1]
            prev_src = bars[i - 1][4]
            if src > prev_s and prev_src > prev_s:
                entry_stop[i] = max(prev_s, src - nloss)
            elif src < prev_s and prev_src < prev_s:
                entry_stop[i] = min(prev_s, src + nloss)
            elif src > prev_s:
                entry_stop[i] = src - nloss
            else:
                entry_stop[i] = src + nloss

    sl_pts = hard_sl_usd / pt_val if hard_sl_usd > 0 else None

    pos = 0  # 1 long, -1 short, 0 flat
    entry_px = 0.0
    entry_bar = -1
    entry_ts = 0
    entry_is_color = True
    trades = []

    for i in range(1, n):
        ts, o, h, l, cl = bars[i]
        if ts < START_TS:
            continue
        if entry_stop[i] is None or entry_stop[i - 1] is None:
            continue

        prev_cl = bars[i - 1][4]
        x_up = cl > entry_stop[i] and prev_cl <= entry_stop[i - 1]
        x_dn = cl < entry_stop[i] and prev_cl >= entry_stop[i - 1]

        adx_ok = (adx_filter <= 0.0) or (adx[i] is not None and adx[i] >= adx_filter)
        is_color = adx[i] is not None and adx[i] >= 20.0

        # 1. Check exits on bars strictly after entry
        if pos == 1 and i > entry_bar:
            hit_sl = sl_pts is not None and l <= (entry_px - sl_pts)
            if hit_sl or x_dn:
                ex_px = (entry_px - sl_pts) if hit_sl else cl
                pnl_pts = ex_px - entry_px
                gross = pnl_pts * pt_val
                net = gross - comm_rt
                trades.append({
                    "dir": "LONG",
                    "entry_ts": entry_ts,
                    "exit_ts": ts,
                    "entry_px": entry_px,
                    "exit_px": ex_px,
                    "gross": gross,
                    "net": net,
                    "sl_hit": hit_sl,
                    "is_color": entry_is_color,
                    "session": session_bucket(entry_ts),
                })
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = sl_pts is not None and h >= (entry_px + sl_pts)
            if hit_sl or x_up:
                ex_px = (entry_px + sl_pts) if hit_sl else cl
                pnl_pts = entry_px - ex_px
                gross = pnl_pts * pt_val
                net = gross - comm_rt
                trades.append({
                    "dir": "SHORT",
                    "entry_ts": entry_ts,
                    "exit_ts": ts,
                    "entry_px": entry_px,
                    "exit_px": ex_px,
                    "gross": gross,
                    "net": net,
                    "sl_hit": hit_sl,
                    "is_color": entry_is_color,
                    "session": session_bucket(entry_ts),
                })
                pos = 0

        # 2. Open new position on signal
        if x_up and adx_ok and pos != 1:
            pos = 1
            entry_px = cl
            entry_bar = i
            entry_ts = ts
            entry_is_color = is_color
        elif x_dn and adx_ok and pos != -1:
            pos = -1
            entry_px = cl
            entry_bar = i
            entry_ts = ts
            entry_is_color = is_color

    # Mark-to-market open trade at final bar
    open_mtm = None
    if pos != 0:
        last_ts, _, _, _, last_cl = bars[-1]
        pnl_pts = (last_cl - entry_px) if pos == 1 else (entry_px - last_cl)
        open_mtm = {
            "dir": "LONG" if pos == 1 else "SHORT",
            "entry_px": entry_px,
            "last_px": last_cl,
            "gross": pnl_pts * pt_val,
            "net": pnl_pts * pt_val - comm_rt,
        }

    # Metrics
    total_gross = sum(t["gross"] for t in trades)
    total_net = sum(t["net"] for t in trades)
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    gw_net = sum(t["net"] for t in wins)
    gl_net = abs(sum(t["net"] for t in losses))
    pf_net = (gw_net / gl_net) if gl_net > 0 else float("inf")

    gw_gross = sum(t["gross"] for t in trades if t["gross"] > 0)
    gl_gross = abs(sum(t["gross"] for t in trades if t["gross"] <= 0))
    pf_gross = (gw_gross / gl_gross) if gl_gross > 0 else float("inf")

    # Max DD (Net & Gross)
    eq, peak, max_dd_net = 0.0, 0.0, 0.0
    for t in trades:
        eq += t["net"]
        peak = max(peak, eq)
        max_dd_net = max(max_dd_net, peak - eq)

    eqg, peakg, max_dd_gross = 0.0, 0.0, 0.0
    for t in trades:
        eqg += t["gross"]
        peakg = max(peakg, eqg)
        max_dd_gross = max(max_dd_gross, peakg - eqg)

    sl_hits = sum(1 for t in trades if t["sl_hit"])
    color_cnt = sum(1 for t in trades if t["is_color"])
    grey_cnt = len(trades) - color_cnt

    # Session breakdown
    sess = {}
    for s_name in ["Asia (09-15 SGT)", "London (15-22 SGT)", "US/Other (22-09 SGT)"]:
        st = [t for t in trades if t["session"] == s_name]
        sess[s_name] = {
            "trades": len(st),
            "gross": round(sum(t["gross"] for t in st), 2),
            "net": round(sum(t["net"] for t in st), 2),
            "wr": round(100.0 * sum(1 for t in st if t["net"] > 0) / len(st), 1) if st else 0.0,
        }

    # Weekly breakdown
    weeks = {}
    for t in trades:
        dt = datetime.fromtimestamp(t["entry_ts"], tz=SGT)
        # Monday of week
        wk = (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
        weeks.setdefault(wk, []).append(t)
    wk_summary = {
        k: {
            "trades": len(v),
            "gross": round(sum(x["gross"] for x in v), 2),
            "net": round(sum(x["net"] for x in v), 2),
        }
        for k, v in sorted(weeks.items())
    }

    return {
        "trades": len(trades),
        "color_entries": color_cnt,
        "grey_entries": grey_cnt,
        "wins_net": len(wins),
        "wr_net": round(100.0 * len(wins) / len(trades), 2) if trades else 0.0,
        "gross_pnl": round(total_gross, 2),
        "net_pnl": round(total_net, 2),
        "pf_gross": round(pf_gross, 2),
        "pf_net": round(pf_net, 2),
        "max_dd_gross": round(max_dd_gross, 2),
        "max_dd_net": round(max_dd_net, 2),
        "sl_hits": sl_hits,
        "avg_win_net": round(gw_net / len(wins), 2) if wins else 0.0,
        "avg_loss_net": round(-gl_net / len(losses), 2) if losses else 0.0,
        "open_mtm": open_mtm,
        "sessions": sess,
        "weeks": wk_summary,
    }


def main():
    out = {"window": "2026-11-01 00:00 SGT -> Present (2026-12-12)", "hard_sl_usd": HARD_SL_USD, "comm_rt": COMM_RT, "option_b_all_labels": {}, "option_a_color_entry_ref": {}}

    for inst in INSTRUMENTS:
        bars = load_bars(inst["file"])
        nov_bars = [b for b in bars if b[0] >= START_TS]
        print(f"=== {inst['name']} (${inst['pt_val']}/pt) | Total bars={len(bars)} | Nov1+ bars={len(nov_bars)} | Last={datetime.fromtimestamp(bars[-1][0], tz=SGT).strftime('%Y-%m-%d %H:%M SGT')} ===")
        out["option_b_all_labels"][inst["name"]] = {}
        out["option_a_color_entry_ref"][inst["name"]] = {}

        for p in PRESETS:
            res_b = run_backtest(bars, inst["pt_val"], p["a"], p["c"], HARD_SL_USD, COMM_RT, adx_filter=0.0)
            res_a = run_backtest(bars, inst["pt_val"], p["a"], p["c"], HARD_SL_USD, COMM_RT, adx_filter=20.0)
            out["option_b_all_labels"][inst["name"]][p["name"]] = res_b
            out["option_a_color_entry_ref"][inst["name"]][p["name"]] = res_a
            print(f"  [Option B - ALL LABELS] {p['name']}: {res_b['trades']} trd ({res_b['color_entries']} col + {res_b['grey_entries']} grey) | Gross=${res_b['gross_pnl']:+,.2f} | Net=${res_b['net_pnl']:+,.2f} | WR={res_b['wr_net']:.1f}% | PF={res_b['pf_net']:.2f} | DD=${res_b['max_dd_net']:,.2f} | SL={res_b['sl_hits']}")
            print(f"  [Ref Option A - ADX>20] {p['name']}: {res_a['trades']} trd | Gross=${res_a['gross_pnl']:+,.2f} | Net=${res_a['net_pnl']:+,.2f} | WR={res_a['wr_net']:.1f}% | PF={res_a['pf_net']:.2f} | DD=${res_a['max_dd_net']:,.2f} | SL={res_a['sl_hits']}")

    with open("reports/utbot_mnq_vs_mgc_nov_dec26_py.json", "w") as f:
        json.dump(out, f, indent=2)
    print("\nSaved reports/utbot_mnq_vs_mgc_nov_dec26_py.json")


if __name__ == "__main__":
    main()
