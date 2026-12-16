import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
PT_VAL = 10.0          # MGC1! = $10/pt
HARD_SL_USD = 200.0
SL_PTS = HARD_SL_USD / PT_VAL  # 20.0 pts
COMM_RT = 5.0

# Exact Fibo drawing Dapms1 on user's current MGC1! 5m chart
P1_HIGH = 3742.499720475139  # 100% anchor (2026-12-11 20:35 UTC = Dec 12 04:35 SGT)
P2_LOW  = 3721.130792334074  #   0% anchor (2026-12-11 21:05 UTC = Dec 12 05:05 SGT)
FIBO_START_TS = 1797023100   # 2026-12-11 21:05 UTC (anchor 2 completion; Fibo extends right from here)
COEFFS = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618, 3.618]
FIBO_LEVELS = [(c, P2_LOW + c * (P1_HIGH - P2_LOW)) for c in COEFFS]


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%m-%d %H:%M")


def load_bars():
    raw = json.load(open("reports/bars_mgc_5m_oct_dec26.json"))
    bars = [(int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])) for b in raw]
    bars.sort(key=lambda x: x[0])
    return bars


def compute_wilder_atr(bars, length=14):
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


def compute_adx(bars, di_len=14, adx_len=14):
    n = len(bars)
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    tr[0] = bars[0][2] - bars[0][3]
    for i in range(1, n):
        h, l = bars[i][2], bars[i][3]
        ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
        up, dn = h - ph, pl - l
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))

    def rma(arr, length):
        out = [None] * len(arr)
        s = sum(arr[:length]) / length
        out[length - 1] = s
        for i in range(length, len(arr)):
            s = (s * (length - 1) + arr[i]) / length
            out[i] = s
        return out

    tr_r = rma(tr, di_len)
    pdm_r = rma(pdm, di_len)
    mdm_r = rma(mdm, di_len)
    dx = [None] * n
    for i in range(n):
        if tr_r[i] is not None and tr_r[i] > 0:
            pdi = 100.0 * pdm_r[i] / tr_r[i]
            mdi = 100.0 * mdm_r[i] / tr_r[i]
            dx[i] = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        elif tr_r[i] == 0:
            dx[i] = 0.0
    adx = [None] * n
    valid = [(i, v) for i, v in enumerate(dx) if v is not None]
    s = sum(v for _, v in valid[:adx_len]) / adx_len
    start_i = valid[adx_len - 1][0]
    adx[start_i] = s
    for i in range(start_i + 1, n):
        if dx[i] is not None:
            s = (s * (adx_len - 1) + dx[i]) / adx_len
            adx[i] = s
    return adx


def run_utbot(bars, a=2.0, c=14, adx_min=0.0):
    n = len(bars)
    atr = compute_wilder_atr(bars, c)
    adx = compute_adx(bars, 14, 14)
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

    pos = 0
    entry_px = 0.0
    entry_bar = -1
    entry_ts = 0
    entry_tag = ""
    trades = []

    for i in range(1, n):
        ts, o, h, l, cl = bars[i]
        if ts < FIBO_START_TS:
            continue
        if stop[i] is None or stop[i - 1] is None:
            continue

        pc = bars[i - 1][4]
        x_up = cl > stop[i] and pc <= stop[i - 1]
        x_dn = cl < stop[i] and pc >= stop[i - 1]
        adx_ok = (adx_min <= 0.0) or (adx[i] is not None and adx[i] >= adx_min)
        col_lbl = "Color" if (adx[i] is not None and adx[i] >= 20.0) else "Grey"

        if pos == 1 and i > entry_bar:
            hit_sl = l <= (entry_px - SL_PTS)
            if hit_sl or x_dn:
                ex = (entry_px - SL_PTS) if hit_sl else cl
                g = (ex - entry_px) * PT_VAL
                trades.append({
                    "dir": "LONG", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                    "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                    "reason": "SL" if hit_sl else "FLIP", "tag": entry_tag,
                    "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                })
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = h >= (entry_px + SL_PTS)
            if hit_sl or x_up:
                ex = (entry_px + SL_PTS) if hit_sl else cl
                g = (entry_px - ex) * PT_VAL
                trades.append({
                    "dir": "SHORT", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                    "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                    "reason": "SL" if hit_sl else "FLIP", "tag": entry_tag,
                    "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                })
                pos = 0

        if x_up and adx_ok and pos != 1:
            pos, entry_px, entry_bar, entry_ts, entry_tag = 1, cl, i, ts, col_lbl
        elif x_dn and adx_ok and pos != -1:
            pos, entry_px, entry_bar, entry_ts, entry_tag = -1, cl, i, ts, col_lbl

    open_mtm = None
    if pos != 0:
        last_cl = bars[-1][4]
        g = ((last_cl - entry_px) if pos == 1 else (entry_px - last_cl)) * PT_VAL
        open_mtm = {"dir": "LONG" if pos == 1 else "SHORT", "entry_t": fmt_ts(entry_ts), "entry_px": round(entry_px, 2), "last_px": round(last_cl, 2), "gross": round(g, 2), "net": round(g - COMM_RT, 2)}

    return summarize(trades, open_mtm)


def run_fibo(bars, mode="close_cross"):
    """
    mode = 'close_cross':
      - Long when bar closes above Fibo level k (prev_close <= L[k] < close), TP = L[k+1], SL = $200
      - Short when bar closes below Fibo level k (prev_close >= L[k] > close), TP = L[k-1], SL = $200
    mode = 'full_candle':
      - Long when entire candle body forms above L[k] (open >= L[k] and close > L[k], after previous bar wasn't fully above L[k]), TP = L[k+1], SL = $200
      - Short when entire candle body forms below L[k] (open <= L[k] and close < L[k], after previous bar wasn't fully below L[k]), TP = L[k-1], SL = $200
    """
    levels = [lvl for _, lvl in FIBO_LEVELS]
    coeffs = [c for c, _ in FIBO_LEVELS]
    pos = 0
    entry_px = 0.0
    tp_px = 0.0
    entry_bar = -1
    entry_ts = 0
    entry_tag = ""
    trades = []

    for i in range(1, len(bars)):
        ts, o, h, l, cl = bars[i]
        if ts < FIBO_START_TS:
            continue
        po, ph, pl, pc = bars[i - 1][1], bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]

        # 1. Check exits on open position (SL checked first conservatively if both hit on same bar)
        if pos == 1 and i > entry_bar:
            hit_sl = l <= (entry_px - SL_PTS)
            hit_tp = h >= tp_px
            if hit_sl or hit_tp:
                ex = (entry_px - SL_PTS) if hit_sl else tp_px
                g = (ex - entry_px) * PT_VAL
                trades.append({
                    "dir": "LONG", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                    "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                    "reason": "SL" if hit_sl else "TP", "tag": entry_tag,
                    "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                })
                pos = 0
        elif pos == -1 and i > entry_bar:
            hit_sl = h >= (entry_px + SL_PTS)
            hit_tp = l <= tp_px
            if hit_sl or hit_tp:
                ex = (entry_px + SL_PTS) if hit_sl else tp_px
                g = (entry_px - ex) * PT_VAL
                trades.append({
                    "dir": "SHORT", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                    "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                    "reason": "SL" if hit_sl else "TP", "tag": entry_tag,
                    "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                })
                pos = 0

        # 2. If flat, check Fibo entry signal
        if pos == 0:
            if mode == "close_cross":
                # Check highest level crossed up
                bull_k = None
                for k in range(len(levels) - 1):
                    if pc <= levels[k] < cl and cl < levels[k + 1]:
                        bull_k = k
                # Check lowest level crossed down
                bear_k = None
                for k in range(len(levels) - 1, 0, -1):
                    if pc >= levels[k] > cl and cl > levels[k - 1]:
                        bear_k = k

                if bull_k is not None:
                    pos = 1
                    entry_px = cl
                    tp_px = levels[bull_k + 1]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = f"{coeffs[bull_k]*100:.1f}%->{coeffs[bull_k+1]*100:.1f}%"
                elif bear_k is not None:
                    pos = -1
                    entry_px = cl
                    tp_px = levels[bear_k - 1]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = f"{coeffs[bear_k]*100:.1f}%->{coeffs[bear_k-1]*100:.1f}%"
            else:
                # full_candle: open & close both above level k (and prev bar was not both above level k)
                bull_k = None
                for k in range(len(levels) - 1):
                    if (o >= levels[k] and cl > levels[k] and cl < levels[k + 1]) and not (po >= levels[k] and pc > levels[k]):
                        bull_k = k
                bear_k = None
                for k in range(len(levels) - 1, 0, -1):
                    if (o <= levels[k] and cl < levels[k] and cl > levels[k - 1]) and not (po <= levels[k] and pc < levels[k]):
                        bear_k = k

                if bull_k is not None:
                    pos = 1
                    entry_px = cl
                    tp_px = levels[bull_k + 1]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = f"{coeffs[bull_k]*100:.1f}%->{coeffs[bull_k+1]*100:.1f}%"
                elif bear_k is not None:
                    pos = -1
                    entry_px = cl
                    tp_px = levels[bear_k - 1]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = f"{coeffs[bear_k]*100:.1f}%->{coeffs[bear_k-1]*100:.1f}%"

    open_mtm = None
    if pos != 0:
        last_cl = bars[-1][4]
        g = ((last_cl - entry_px) if pos == 1 else (entry_px - last_cl)) * PT_VAL
        open_mtm = {"dir": "LONG" if pos == 1 else "SHORT", "entry_t": fmt_ts(entry_ts), "entry_px": round(entry_px, 2), "tp_px": round(tp_px, 2), "last_px": round(last_cl, 2), "gross": round(g, 2), "net": round(g - COMM_RT, 2)}

    return summarize(trades, open_mtm)


def summarize(trades, open_mtm):
    gross = round(sum(t["gross"] for t in trades), 2)
    net = round(sum(t["net"] for t in trades), 2)
    wins = sum(1 for t in trades if t["net"] > 0)
    wr = round(100.0 * wins / len(trades), 1) if trades else 0.0
    gw = sum(t["net"] for t in trades if t["net"] > 0)
    gl = abs(sum(t["net"] for t in trades if t["net"] <= 0))
    pf = round(gw / gl, 2) if gl > 0 else (999.0 if gw > 0 else 0.0)
    sl_hits = sum(1 for t in trades if t["reason"] == "SL")
    eq, pk, dd = 0.0, 0.0, 0.0
    for t in trades:
        eq += t["net"]
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    return {
        "trades_count": len(trades),
        "wins": wins,
        "wr": wr,
        "gross_pnl": gross,
        "net_pnl": net,
        "pf_net": pf,
        "max_dd_net": round(dd, 2),
        "sl_hits": sl_hits,
        "open_mtm": open_mtm,
        "trades": trades,
    }


def main():
    bars = load_bars()
    win_bars = [b for b in bars if b[0] >= FIBO_START_TS]
    print(f"Window: {fmt_ts(win_bars[0][0])} SGT -> {fmt_ts(win_bars[-1][0])} SGT ({len(win_bars)} bars, price range {min(b[3] for b in win_bars):.1f} - {max(b[2] for b in win_bars):.1f})")
    print("Fibo Levels (Dapms1):")
    for c, lvl in FIBO_LEVELS:
        print(f"  {c*100:5.1f}% : {lvl:.2f}")

    results = {
        "utbot_p2_all_labels": run_utbot(bars, a=2.0, c=14, adx_min=0.0),
        "utbot_p2_color_only": run_utbot(bars, a=2.0, c=14, adx_min=20.0),
        "utbot_p1_all_labels": run_utbot(bars, a=1.7, c=14, adx_min=0.0),
        "fibo_close_cross": run_fibo(bars, mode="close_cross"),
        "fibo_full_candle": run_fibo(bars, mode="full_candle"),
    }

    print("\n=== SUMMARY ===")
    for k, r in results.items():
        mtm_str = f" | Open MTM: {r['open_mtm']['dir']} {r['open_mtm']['net']:+.2f}" if r["open_mtm"] else ""
        print(f"{k:22s}: {r['trades_count']:2d} trd | Gross=${r['gross_pnl']:+8.2f} | Net=${r['net_pnl']:+8.2f} | WR={r['wr']:5.1f}% | PF={r['pf_net']:5.2f} | DD=${r['max_dd_net']:6.2f} | SL={r['sl_hits']}{mtm_str}")
        for t in r["trades"]:
            print(f"    {t['dir']:5s} [{t['tag']:13s}] {t['entry_t']} @ {t['entry_px']:.2f} -> {t['exit_t']} @ {t['exit_px']:.2f} ({t['reason']:4s}) | Gross=${t['gross']:+7.2f} | Net=${t['net']:+7.2f}")

    with open("reports/mgc_utbot_vs_fibo_141226.json", "w") as f:
        json.dump(results, f, indent=2)


if __name__ == "__main__":
    main()
