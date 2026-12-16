import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))
PT_VAL = 10.0
HARD_SL_USD = 200.0
SL_PTS = HARD_SL_USD / PT_VAL  # 20.0 pts
COMM_RT = 5.0

P1_HIGH = 3742.499720475139
P2_LOW  = 3721.130792334074
FIBO_START_TS = 1797023100
COEFFS = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618, 3.618]
FIBO_LEVELS = [(c, P2_LOW + c * (P1_HIGH - P2_LOW)) for c in COEFFS]


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%m-%d %H:%M")


def load_bars():
    raw = json.load(open("reports/bars_mgc_5m_oct_dec26.json"))
    bars = [(int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])) for b in raw]
    bars.sort(key=lambda x: x[0])
    return bars


def run_fibo_pullback(bars, trail_multi_level=False):
    """
    Pullback limit entry to Fibo level L[k]:
    - When bar closes above L[k] (pc <= L[k] < cl < L[k+1]), arm Buy Limit @ L[k], TP = L[k+1], SL = L[k] - 20.
    - When bar closes below L[k] (pc >= L[k] > cl > L[k-1]), arm Sell Limit @ L[k], TP = L[k-1], SL = L[k] + 20.
    - If target L[k+/-1] is reached BEFORE pullback touches L[k], pending limit expires unfilled.
    - If trail_multi_level=True: once price closes beyond L[k+1], trail SL up to L[k] (breakeven), then L[k+1], etc.
    """
    levels = [lvl for _, lvl in FIBO_LEVELS]
    coeffs = [c for c, _ in FIBO_LEVELS]

    pos = 0
    entry_px = 0.0
    tp_px = 0.0
    sl_px = 0.0
    entry_bar = -1
    entry_ts = 0
    entry_tag = ""
    cur_k = -1

    # Pending limit order
    pend = None  # dict(dir, level_k, limit_px, tp_px, arm_ts, tag)
    expired_cnt = 0
    trades = []

    for i in range(1, len(bars)):
        ts, o, h, l, cl = bars[i]
        if ts < FIBO_START_TS:
            continue
        pc = bars[i - 1][4]

        # 1. Manage open position (strictly after fill bar)
        if pos == 1 and i > entry_bar:
            hit_sl = l <= sl_px
            if not trail_multi_level:
                hit_tp = h >= tp_px
                if hit_sl or hit_tp:
                    ex = sl_px if hit_sl else tp_px
                    g = (ex - entry_px) * PT_VAL
                    trades.append({
                        "dir": "LONG", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                        "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                        "reason": "SL" if hit_sl else "TP", "tag": entry_tag,
                        "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                    })
                    pos = 0
            else:
                if hit_sl:
                    ex = sl_px
                    g = (ex - entry_px) * PT_VAL
                    trades.append({
                        "dir": "LONG", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                        "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                        "reason": "TRAIL" if sl_px >= entry_px else "SL", "tag": entry_tag,
                        "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                    })
                    pos = 0
                else:
                    # Step trailing SL up as candle closes past higher Fibo levels
                    while cur_k + 1 < len(levels) and cl > levels[cur_k + 1]:
                        sl_px = max(sl_px, levels[cur_k])
                        cur_k += 1

        elif pos == -1 and i > entry_bar:
            hit_sl = h >= sl_px
            if not trail_multi_level:
                hit_tp = l <= tp_px
                if hit_sl or hit_tp:
                    ex = sl_px if hit_sl else tp_px
                    g = (entry_px - ex) * PT_VAL
                    trades.append({
                        "dir": "SHORT", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                        "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                        "reason": "SL" if hit_sl else "TP", "tag": entry_tag,
                        "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                    })
                    pos = 0
            else:
                if hit_sl:
                    ex = sl_px
                    g = (entry_px - ex) * PT_VAL
                    trades.append({
                        "dir": "SHORT", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                        "entry_px": round(entry_px, 2), "exit_px": round(ex, 2),
                        "reason": "TRAIL" if sl_px <= entry_px else "SL", "tag": entry_tag,
                        "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                    })
                    pos = 0
                else:
                    while cur_k - 1 >= 0 and cl < levels[cur_k - 1]:
                        sl_px = min(sl_px, levels[cur_k])
                        cur_k -= 1

        # 2. Check pending pullback limit order if flat
        if pos == 0 and pend is not None:
            if pend["dir"] == 1:
                if l <= pend["limit_px"]:
                    # Filled Long on pullback!
                    pos = 1
                    entry_px = pend["limit_px"]
                    tp_px = pend["tp_px"]
                    sl_px = entry_px - SL_PTS
                    cur_k = pend["level_k"]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = pend["tag"]
                    pend = None
                    # Check worst-case same-bar SL
                    if l <= sl_px:
                        g = (sl_px - entry_px) * PT_VAL
                        trades.append({
                            "dir": "LONG", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                            "entry_px": round(entry_px, 2), "exit_px": round(sl_px, 2),
                            "reason": "SL", "tag": entry_tag,
                            "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                        })
                        pos = 0
                elif h >= pend["tp_px"]:
                    # Ran to TP without pulling back -> cancel pending order
                    expired_cnt += 1
                    pend = None
            else:
                if h >= pend["limit_px"]:
                    # Filled Short on pullback!
                    pos = -1
                    entry_px = pend["limit_px"]
                    tp_px = pend["tp_px"]
                    sl_px = entry_px + SL_PTS
                    cur_k = pend["level_k"]
                    entry_bar = i
                    entry_ts = ts
                    entry_tag = pend["tag"]
                    pend = None
                    if h >= sl_px:
                        g = (entry_px - sl_px) * PT_VAL
                        trades.append({
                            "dir": "SHORT", "entry_t": fmt_ts(entry_ts), "exit_t": fmt_ts(ts),
                            "entry_px": round(entry_px, 2), "exit_px": round(sl_px, 2),
                            "reason": "SL", "tag": entry_tag,
                            "gross": round(g, 2), "net": round(g - COMM_RT, 2)
                        })
                        pos = 0
                elif l <= pend["tp_px"]:
                    expired_cnt += 1
                    pend = None

        # 3. If flat, check new Fibo close-cross to arm/replace pending limit order
        if pos == 0:
            bull_k = None
            for k in range(len(levels) - 1):
                if pc <= levels[k] < cl and cl < levels[k + 1]:
                    bull_k = k
            bear_k = None
            for k in range(len(levels) - 1, 0, -1):
                if pc >= levels[k] > cl and cl > levels[k - 1]:
                    bear_k = k

            if bull_k is not None:
                pend = {
                    "dir": 1, "level_k": bull_k, "limit_px": levels[bull_k],
                    "tp_px": levels[bull_k + 1], "arm_ts": ts,
                    "tag": f"{coeffs[bull_k]*100:.1f}%->{coeffs[bull_k+1]*100:.1f}%"
                }
            elif bear_k is not None:
                pend = {
                    "dir": -1, "level_k": bear_k, "limit_px": levels[bear_k],
                    "tp_px": levels[bear_k - 1], "arm_ts": ts,
                    "tag": f"{coeffs[bear_k]*100:.1f}%->{coeffs[bear_k-1]*100:.1f}%"
                }

    open_mtm = None
    if pos != 0:
        last_cl = bars[-1][4]
        g = ((last_cl - entry_px) if pos == 1 else (entry_px - last_cl)) * PT_VAL
        open_mtm = {"dir": "LONG" if pos == 1 else "SHORT", "entry_t": fmt_ts(entry_ts), "entry_px": round(entry_px, 2), "last_px": round(last_cl, 2), "gross": round(g, 2), "net": round(g - COMM_RT, 2)}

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
        "expired_missed": expired_cnt,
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
    pb_1lvl = run_fibo_pullback(bars, trail_multi_level=False)
    pb_trail = run_fibo_pullback(bars, trail_multi_level=True)

    for label, r in [("Fibo Pullback Limit -> Next Fibo TP", pb_1lvl), ("Fibo Pullback Limit -> Multi-Level Fibo Trail", pb_trail)]:
        mtm = f" | Open MTM: {r['open_mtm']['dir']} {r['open_mtm']['net']:+.2f}" if r["open_mtm"] else ""
        print(f"=== {label} ===")
        print(f"  {r['trades_count']} trd (missed/unfilled={r['expired_missed']}) | Gross=${r['gross_pnl']:+.2f} | Net=${r['net_pnl']:+.2f} | WR={r['wr']:.1f}% | PF={r['pf_net']:.2f} | DD=${r['max_dd_net']:.2f} | SL={r['sl_hits']}{mtm}")
        for t in r["trades"]:
            print(f"    {t['dir']:5s} [{t['tag']:13s}] {t['entry_t']} @ {t['entry_px']:.2f} -> {t['exit_t']} @ {t['exit_px']:.2f} ({t['reason']:5s}) | Gross=${t['gross']:+7.2f} | Net=${t['net']:+7.2f}")

    with open("reports/mgc_fibo_pullback_141226.json", "w") as f:
        json.dump({"pullback_1lvl_tp": pb_1lvl, "pullback_multi_trail": pb_trail}, f, indent=2)


if __name__ == "__main__":
    main()
