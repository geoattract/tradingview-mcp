import json
import datetime
import numpy as np


def compute_rsi_hl2(high, low, length=14):
    src = (high + low) * 0.5
    n = len(src)
    rsi = np.full(n, np.nan)
    chg = np.diff(src, prepend=src[0])
    gain = np.maximum(chg, 0.0)
    loss = -np.minimum(chg, 0.0)
    alpha = 1.0 / length
    up = np.zeros(n)
    dn = np.zeros(n)
    up[0] = gain[0]
    dn[0] = loss[0]
    for i in range(1, n):
        up[i] = alpha * gain[i] + (1.0 - alpha) * up[i - 1]
        dn[i] = alpha * loss[i] + (1.0 - alpha) * dn[i - 1]
    for i in range(length, n):
        if dn[i] == 0:
            rsi[i] = 100.0
        elif up[i] == 0:
            rsi[i] = 0.0
        else:
            rsi[i] = 100.0 - (100.0 / (1.0 + up[i] / dn[i]))
    return rsi


def compute_sma(arr, length):
    n = len(arr)
    out = np.full(n, np.nan)
    cs = np.cumsum(np.where(np.isnan(arr), 0.0, arr))
    nan_cs = np.cumsum(np.isnan(arr).astype(int))
    for i in range(length - 1, n):
        cnt_nan = nan_cs[i] - (nan_cs[i - length] if i >= length else 0)
        if cnt_nan == 0:
            s = cs[i] - (cs[i - length] if i >= length else 0.0)
            out[i] = s / length
    return out


def backtest_3stage(bars, ma_len, n1, n2, min_gap1, min_gap2, major_only=True, entry_stage="star2", exit_mode="cross", sl_pts=0.0):
    t = np.array([b[0] for b in bars], dtype=np.int64)
    h = np.array([b[2] for b in bars], dtype=float)
    l = np.array([b[3] for b in bars], dtype=float)
    c = np.array([b[4] for b in bars], dtype=float)
    n = len(bars)

    rsi = compute_rsi_hl2(h, l, 14)
    ma = compute_sma(rsi, ma_len)
    diff = rsi - ma

    oct1_ts = int(datetime.datetime(2026, 10, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
    pre_lb = 12
    bull_max_org = 38.0 if major_only else 45.0
    bear_min_org = 62.0 if major_only else 55.0

    # State machine: 0=IDLE, 1=BULL_HOLD, -1=BEAR_HOLD
    state = 0
    hold_bars = 0
    star1_bar = -1
    star1_fired = False
    star2_fired = False

    pos = 0
    entry_px = 0.0
    entry_idx = -1
    trades = []
    counts = {"arrows": 0, "star1": 0, "star2": 0, "filtered_u_turn": 0}

    for i in range(max(pre_lb + 15, ma_len + 2), n):
        if np.isnan(diff[i]) or np.isnan(diff[i - 1]):
            continue

        sp0 = diff[i]
        sp1 = diff[i - 1]
        bull_cross = sp0 > 0.0 and sp1 <= 0.0
        bear_cross = sp0 < 0.0 and sp1 >= 0.0

        lo_pre = float(np.min(rsi[i - pre_lb : i]))
        hi_pre = float(np.max(rsi[i - pre_lb : i]))

        arrow_bull = False
        arrow_bear = False
        s1_bull = False
        s1_bear = False
        s2_bull = False
        s2_bear = False

        if bull_cross:
            if state == -1 and star1_fired and not star2_fired and t[i] >= oct1_ts:
                counts["filtered_u_turn"] += 1
            arrow_bull = True
            if lo_pre < bull_max_org:
                state = 1
                hold_bars = 0
                star1_fired = False
                star2_fired = False
                star1_bar = -1
            else:
                state = 0
        elif bear_cross:
            if state == 1 and star1_fired and not star2_fired and t[i] >= oct1_ts:
                counts["filtered_u_turn"] += 1
            arrow_bear = True
            if hi_pre > bear_min_org:
                state = -1
                hold_bars = 0
                star1_fired = False
                star2_fired = False
                star1_bar = -1
            else:
                state = 0
        else:
            if state == 1:
                if sp0 > 0.0:
                    hold_bars += 1
                else:
                    if star1_fired and not star2_fired and t[i] >= oct1_ts:
                        counts["filtered_u_turn"] += 1
                    state = 0
            elif state == -1:
                if sp0 < 0.0:
                    hold_bars += 1
                else:
                    if star1_fired and not star2_fired and t[i] >= oct1_ts:
                        counts["filtered_u_turn"] += 1
                    state = 0

        # Stage 2: Star 1 (N1 candles after cross + min_gap1)
        if state == 1 and not star1_fired and hold_bars >= n1 and sp0 >= min_gap1:
            s1_bull = True
            star1_fired = True
            star1_bar = i
        elif state == -1 and not star1_fired and hold_bars >= n1 and (-sp0) >= min_gap1:
            s1_bear = True
            star1_fired = True
            star1_bar = i

        # Stage 3: Star 2 (N2 candles after Star 1 + min_gap2 + still holding beyond Yellow)
        if state == 1 and star1_fired and not star2_fired and (i - star1_bar) >= n2 and sp0 >= min_gap2:
            s2_bull = True
            star2_fired = True
        elif state == -1 and star1_fired and not star2_fired and (i - star1_bar) >= n2 and (-sp0) >= min_gap2:
            s2_bear = True
            star2_fired = True

        if t[i] < oct1_ts:
            continue

        if arrow_bull or arrow_bear:
            counts["arrows"] += 1
        if s1_bull or s1_bear:
            counts["star1"] += 1
        if s2_bull or s2_bear:
            counts["star2"] += 1

        # Manage open position
        if pos == 1:
            # Check intrabar SL if set
            if sl_pts > 0 and l[i] <= entry_px - sl_pts:
                trades.append((-sl_pts, -sl_pts / entry_px * 100.0, (i - entry_idx) <= 3))
                pos = 0
            elif (exit_mode == "cross" and (bear_cross or sp0 < 0)) or (exit_mode == "star1" and s1_bear):
                pts = c[i] - entry_px
                trades.append((pts, pts / entry_px * 100.0, (i - entry_idx) <= 3 and pts < 0))
                pos = 0
        elif pos == -1:
            if sl_pts > 0 and h[i] >= entry_px + sl_pts:
                trades.append((-sl_pts, -sl_pts / entry_px * 100.0, (i - entry_idx) <= 3))
                pos = 0
            elif (exit_mode == "cross" and (bull_cross or sp0 > 0)) or (exit_mode == "star1" and s1_bull):
                pts = entry_px - c[i]
                trades.append((pts, pts / entry_px * 100.0, (i - entry_idx) <= 3 and pts < 0))
                pos = 0

        if pos == 0:
            if entry_stage == "star1":
                if s1_bull:
                    pos, entry_px, entry_idx = 1, c[i], i
                elif s1_bear:
                    pos, entry_px, entry_idx = -1, c[i], i
            elif entry_stage == "star2":
                if s2_bull:
                    pos, entry_px, entry_idx = 1, c[i], i
                elif s2_bear:
                    pos, entry_px, entry_idx = -1, c[i], i

    days = max(1.0, (t[-1] - max(t[0], oct1_ts)) / 86400.0)
    nt = len(trades)
    if nt == 0:
        return {"trades": 0, "star1_day": 0, "star2_day": 0, "filtered": counts["filtered_u_turn"], "wr": 0, "pf": 0, "pts": 0, "ret_pct": 0, "whip": 0}
    wins = [x for x in trades if x[0] > 0]
    losses = [x for x in trades if x[0] <= 0]
    gw = sum(x[0] for x in wins)
    gl = abs(sum(x[0] for x in losses))
    pf = round(gw / gl, 2) if gl > 0 else 99.0
    return {
        "trades": nt,
        "arrows_day": round(counts["arrows"] / days, 2),
        "star1_day": round(counts["star1"] / days, 2),
        "star2_day": round(counts["star2"] / days, 2),
        "filtered_uturns": counts["filtered_u_turn"],
        "wr": round(len(wins) / nt * 100.0, 1),
        "pf": pf,
        "pts": round(sum(x[0] for x in trades), 2),
        "ret_pct": round(sum(x[1] for x in trades), 2),
        "whip": round(sum(1 for x in trades if x[2]) / nt * 100.0, 1),
    }


def main():
    data = json.load(open("reports/bars_multi_5m_oct_nov26.json"))
    out = {}
    for sym in ["mnq", "mgc"]:
        bars = data[sym]
        sl_opts = [0.0, 25.0] if sym == "mnq" else [0.0, 5.0]
        rows = []
        for ma_len in [80, 100, 105, 120]:
            for n1, n2 in [(1, 1), (1, 2), (2, 2), (1, 3)]:
                for g1, g2 in [(1.0, 2.0), (1.0, 2.5), (1.5, 3.0)]:
                    for maj in [True, False]:
                        for stage in ["star1", "star2"]:
                            for sl in sl_opts:
                                r = backtest_3stage(bars, ma_len, n1, n2, g1, g2, major_only=maj, entry_stage=stage, sl_pts=sl)
                                r.update({"ma": ma_len, "n1": n1, "n2": n2, "g1": g1, "g2": g2, "maj": maj, "stage": stage, "sl": sl})
                                rows.append(r)

        s1_base = [r for r in rows if r["ma"] == 105 and r["n1"] == 1 and r["n2"] == 2 and r["g1"] == 1.0 and r["g2"] == 2.5 and r["maj"] and r["sl"] == 0.0 and r["stage"] == "star1"][0]
        s2_base = [r for r in rows if r["ma"] == 105 and r["n1"] == 1 and r["n2"] == 2 and r["g1"] == 1.0 and r["g2"] == 2.5 and r["maj"] and r["sl"] == 0.0 and r["stage"] == "star2"][0]

        top_s2 = sorted([r for r in rows if r["stage"] == "star2" and r["trades"] >= 30], key=lambda x: (x["pf"], x["pts"]), reverse=True)[:8]
        out[sym] = {"s1_vs_s2_sample": {"star1": s1_base, "star2": s2_base}, "top_star2": top_s2}

        print(f"\n=== {sym.upper()} 5m (01 Oct - 27 Nov 2026) | Star1 vs Star2 ===", flush=True)
        print(f"  [Sample SMA105 N1=1 N2=2 Gap1=1.0/Gap2=2.5] Star1: T={s1_base['trades']} ({s1_base['star1_day']}/d) WR={s1_base['wr']}% PF={s1_base['pf']} Pts={s1_base['pts']} Whip={s1_base['whip']}%")
        print(f"  [Sample SMA105 N1=1 N2=2 Gap1=1.0/Gap2=2.5] Star2: T={s2_base['trades']} ({s2_base['star2_day']}/d) WR={s2_base['wr']}% PF={s2_base['pf']} Pts={s2_base['pts']} Whip={s2_base['whip']}% | Filtered U-Turns={s2_base['filtered_uturns']}")
        print("  TOP 8 STAR 2 CONFIGS:")
        for r in top_s2:
            print(f"    SMA({r['ma']}) N1={r['n1']},N2={r['n2']} G={r['g1']}/{r['g2']} Maj={r['maj']} SL={r['sl']} | T={r['trades']} ({r['star2_day']}★★/d) | WR={r['wr']}% | PF={r['pf']} | Pts={r['pts']} | Whip={r['whip']}% | Filtered={r['filtered_uturns']}")

    json.dump(out, open("reports/backtest_star1_star2_results.json", "w"), indent=2)


if __name__ == "__main__":
    main()
