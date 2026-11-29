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


def compute_ma(arr, length, ma_type):
    n = len(arr)
    out = np.full(n, np.nan)
    if ma_type == "SMA":
        cs = np.cumsum(np.where(np.isnan(arr), 0.0, arr))
        nan_cs = np.cumsum(np.isnan(arr).astype(int))
        for i in range(length - 1, n):
            cnt_nan = nan_cs[i] - (nan_cs[i - length] if i >= length else 0)
            if cnt_nan == 0:
                s = cs[i] - (cs[i - length] if i >= length else 0.0)
                out[i] = s / length
    elif ma_type == "EMA":
        alpha = 2.0 / (length + 1.0)
        start = np.where(~np.isnan(arr))[0]
        if len(start) > 0:
            s = start[0]
            out[s] = arr[s]
            for i in range(s + 1, n):
                out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    elif ma_type == "WMA":
        weights = np.arange(1, length + 1, dtype=float)
        wsum = weights.sum()
        for i in range(length - 1, n):
            win = arr[i - length + 1 : i + 1]
            if not np.isnan(win).any():
                out[i] = np.dot(win, weights) / wsum
    elif ma_type == "RMA":
        alpha = 1.0 / length
        start = np.where(~np.isnan(arr))[0]
        if len(start) > 0:
            s = start[0]
            out[s] = arr[s]
            for i in range(s + 1, n):
                out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def prepare_symbol(bars):
    t = np.array([b[0] for b in bars], dtype=np.int64)
    o = np.array([b[1] for b in bars], dtype=float)
    h = np.array([b[2] for b in bars], dtype=float)
    l = np.array([b[3] for b in bars], dtype=float)
    c = np.array([b[4] for b in bars], dtype=float)
    v = np.array([b[5] for b in bars], dtype=float)
    n = len(bars)

    rsi = compute_rsi_hl2(h, l, 14)
    avg_vol = compute_ma(v, 20, "SMA")

    rng = np.maximum(h - l, 1e-6)
    bdy = np.abs(c - o)
    uw = h - np.maximum(o, c)
    lw = np.minimum(o, c) - l
    pbdy = np.roll(bdy, 1)
    pc = np.roll(c, 1)
    po = np.roll(o, 1)

    vol_ok = np.where(np.isnan(avg_vol) | (avg_vol <= 0), True, v >= avg_vol * 1.2)
    bear_rej = (
        ((pc > po) & (c < o) & (o >= pc) & (c <= po) & (bdy >= pbdy))
        | ((uw >= rng * 0.40) & ((c < o) | (uw >= bdy * 1.8)))
        | ((c < o) & (bdy >= rng * 0.65))
    )
    bull_rej = (
        ((pc < po) & (c > o) & (o <= pc) & (c >= po) & (bdy >= pbdy))
        | ((lw >= rng * 0.40) & ((c > o) | (lw >= bdy * 1.8)))
        | ((c > o) & (bdy >= rng * 0.65))
    )

    pre_lb = 12
    lo_pre = np.full(n, np.nan)
    hi_pre = np.full(n, np.nan)
    for i in range(pre_lb + 14, n):
        lo_pre[i] = float(np.min(rsi[i - pre_lb : i]))
        hi_pre[i] = float(np.max(rsi[i - pre_lb : i]))

    return {
        "t": t, "c": c, "rsi": rsi, "vol_ok": vol_ok,
        "bear_rej": bear_rej, "bull_rej": bull_rej,
        "lo_pre": lo_pre, "hi_pre": hi_pre, "n": n
    }


def simulate_fast(prep, ma, confirm_bars, ob_zone, os_zone, min_star_spread=0.8, major_only=False):
    t = prep["t"]
    c = prep["c"]
    rsi = prep["rsi"]
    vol_ok = prep["vol_ok"]
    bear_rej = prep["bear_rej"]
    bull_rej = prep["bull_rej"]
    lo_pre = prep["lo_pre"]
    hi_pre = prep["hi_pre"]
    n = prep["n"]

    oct1_ts = int(datetime.datetime(2026, 10, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
    pre_lb = 12

    # Precompute rolling max spread over 12 bars
    diff = rsi - ma
    b_sp_pre = np.full(n, 0.0)
    s_sp_pre = np.full(n, 0.0)
    for i in range(pre_lb + 14, n):
        w = diff[i - pre_lb : i]
        if not np.isnan(w).any():
            b_sp_pre[i] = float(np.max(-w))
            s_sp_pre[i] = float(np.max(w))

    bull_max_org = 38.0 if major_only else 45.0
    bear_min_org = 62.0 if major_only else 55.0
    cooldown = 8 if major_only else 4
    hook_win = 12
    max_wait = 3

    last_bear_bar = -999
    last_bull_bar = -999
    last_bull_arr = -999
    last_bear_arr = -999
    bull_pending = False
    bull_hold = 0
    bear_pending = False
    bear_hold = 0

    pos = 0
    entry_px = 0.0
    entry_idx = -1
    trades = []
    arrow_count = 0
    star_count = 0

    for i in range(25, n):
        if np.isnan(ma[i]) or np.isnan(ma[i - 1]) or np.isnan(lo_pre[i]):
            continue

        sp1 = diff[i - 1]
        sp0 = diff[i]
        pre_bear = sp1 >= 1.5
        pre_bull = sp1 <= -1.5

        ext_bear = pre_bear and rsi[i - 1] >= ob_zone and rsi[i - 1] >= rsi[i - 2] and (rsi[i - 1] - rsi[i]) >= 1.0
        ext_bull = pre_bull and rsi[i - 1] <= os_zone and rsi[i - 1] <= rsi[i - 2] and (rsi[i] - rsi[i - 1]) >= 1.0
        comp_bear = (not ext_bear) and pre_bear and rsi[i - 1] >= 58.0 and sp1 >= 3.0 and (sp1 - sp0) >= 1.2 and rsi[i - 1] >= rsi[i - 2] and bear_rej[i] and vol_ok[i]
        comp_bull = (not ext_bull) and pre_bull and rsi[i - 1] <= 42.0 and sp1 <= -3.0 and (sp0 - sp1) >= 1.2 and rsi[i - 1] <= rsi[i - 2] and bull_rej[i] and vol_ok[i]

        raw_bear_arr = (ext_bear or comp_bear) and (i - last_bear_bar >= cooldown)
        raw_bull_arr = (ext_bull or comp_bull) and (i - last_bull_bar >= cooldown)
        if raw_bear_arr:
            last_bear_bar = i
            last_bear_arr = i
            last_bull_arr = -999
        if raw_bull_arr:
            last_bull_bar = i
            last_bull_arr = i
            last_bear_arr = -999

        bull_cross = sp0 > 0.0 and sp1 <= 0.0
        bear_cross = sp0 < 0.0 and sp1 >= 0.0

        bull_star = False
        bear_star = False

        if bull_cross:
            bear_pending = False
            bear_hold = 0
            has_arr = (i - last_bull_arr) <= hook_win
            has_org = lo_pre[i] < bull_max_org
            has_ext = (lo_pre[i] <= 38.0) or (b_sp_pre[i] >= 3.5)
            if (has_arr or (has_org and has_ext)) and has_org:
                bull_pending = True
                bull_hold = 0
            else:
                bull_pending = False
                bull_hold = 0
        elif bull_pending:
            if sp0 > 0.0:
                bull_hold += 1
            else:
                bull_pending = False
                bull_hold = 0

        if bull_pending:
            if bull_hold >= confirm_bars and sp0 >= min_star_spread:
                bull_star = True
                bull_pending = False
                bull_hold = 0
                last_bull_arr = -999
            elif bull_hold >= confirm_bars + max_wait:
                bull_pending = False
                bull_hold = 0

        if bear_cross:
            bull_pending = False
            bull_hold = 0
            has_arr = (i - last_bear_arr) <= hook_win
            has_org = hi_pre[i] > bear_min_org
            has_ext = (hi_pre[i] >= 62.0) or (s_sp_pre[i] >= 3.5)
            if (has_arr or (has_org and has_ext)) and has_org:
                bear_pending = True
                bear_hold = 0
            else:
                bear_pending = False
                bear_hold = 0
        elif bear_pending:
            if sp0 < 0.0:
                bear_hold += 1
            else:
                bear_pending = False
                bear_hold = 0

        if bear_pending:
            if bear_hold >= confirm_bars and (-sp0) >= min_star_spread:
                bear_star = True
                bear_pending = False
                bear_hold = 0
                last_bear_arr = -999
            elif bear_hold >= confirm_bars + max_wait:
                bear_pending = False
                bear_hold = 0

        if t[i] < oct1_ts:
            continue

        if raw_bear_arr or raw_bull_arr:
            arrow_count += 1
        if bull_star or bear_star:
            star_count += 1

        # Hold Star until opposite Cross or Star (full trend swing capture!)
        if pos == 1 and (bear_cross or bear_star):
            pnl_pct = (c[i] - entry_px) / entry_px * 100.0
            pnl_pts = c[i] - entry_px
            trades.append((pnl_pts, pnl_pct, (i - entry_idx <= 3) and pnl_pts < 0))
            pos = 0
        elif pos == -1 and (bull_cross or bull_star):
            pnl_pct = (entry_px - c[i]) / entry_px * 100.0
            pnl_pts = entry_px - c[i]
            trades.append((pnl_pts, pnl_pct, (i - entry_idx <= 3) and pnl_pts < 0))
            pos = 0

        if pos == 0:
            if bull_star:
                pos = 1
                entry_px = c[i]
                entry_idx = i
            elif bear_star:
                pos = -1
                entry_px = c[i]
                entry_idx = i

    days = max(1.0, (t[-1] - max(t[0], oct1_ts)) / 86400.0)
    nt = len(trades)
    if nt == 0:
        return {"trades": 0, "stars_day": 0.0, "arrows_day": 0.0, "win_rate": 0.0, "pf": 0.0, "ret_pct": 0.0, "pts": 0.0, "whipsaw": 0.0}
    wins = [tr for tr in trades if tr[1] > 0]
    losses = [tr for tr in trades if tr[1] <= 0]
    gw = sum(tr[1] for tr in wins)
    gl = abs(sum(tr[1] for tr in losses))
    pf = gw / gl if gl > 0 else 99.0
    return {
        "trades": nt,
        "stars_day": round(star_count / days, 2),
        "arrows_day": round(arrow_count / days, 2),
        "win_rate": round(len(wins) / nt * 100.0, 1),
        "pf": round(pf, 2),
        "ret_pct": round(sum(tr[1] for tr in trades), 2),
        "pts": round(sum(tr[0] for tr in trades), 2),
        "whipsaw": round(sum(1 for tr in trades if tr[2]) / nt * 100.0, 1),
    }


def main():
    data = json.load(open("reports/bars_multi_5m_oct_nov26.json"))
    ma_types = ["SMA", "EMA", "WMA", "RMA"]
    ma_lens = [14, 20, 30, 50, 60, 80, 100, 120]
    confirm_opts = [0, 1, 2]
    zone_opts = [("65/35", 65.0, 35.0), ("70/30", 70.0, 30.0)]
    major_opts = [("Standard(45/55)", False), ("MajorOnly(38/62)", True)]

    all_res = {}
    summary = {}
    for sym, bars in data.items():
        prep = prepare_symbol(bars)
        all_res[sym] = {}
        rows = []
        for mt in ma_types:
            for ml in ma_lens:
                ma = compute_ma(prep["rsi"], ml, mt)
                for cb in confirm_opts:
                    for zname, ob, os_ in zone_opts:
                        for mname, maj in major_opts:
                            sp = 1.5 if maj else 0.8
                            r = simulate_fast(prep, ma, cb, ob, os_, min_star_spread=sp, major_only=maj)
                            r.update({"ma_type": mt, "ma_len": ml, "confirm": cb, "zone": zname, "filter": mname})
                            rows.append(r)
                            all_res[sym][(mt, ml, cb, zname, mname)] = r

        valid = [r for r in rows if r["trades"] >= 10]
        valid.sort(key=lambda x: (x["pf"], x["ret_pct"]), reverse=True)
        base = all_res[sym][("SMA", 80, 2, "65/35", "Standard(45/55)")]
        summary[sym] = {"top5": valid[:5], "baseline_sma80": base}
        print(f"\n=== {sym.upper()} ({len(bars)} bars) TOP 5 ===", flush=True)
        for r in valid[:5]:
            print(f"  {r['ma_type']}({r['ma_len']}) N={r['confirm']} {r['zone']} {r['filter']} | T={r['trades']} ({r['stars_day']}★/d, {r['arrows_day']}arr/d) | WR={r['win_rate']}% | PF={r['pf']} | Ret={r['ret_pct']}% ({r['pts']} pts) | Whip={r['whipsaw']}%", flush=True)
        print(f"  [Baseline SMA(80) N=2 65/35]: T={base['trades']} ({base['stars_day']}★/d) | WR={base['win_rate']}% | PF={base['pf']} | Ret={base['ret_pct']}% ({base['pts']} pts)", flush=True)

    consensus = []
    for mt in ma_types:
        for ml in ma_lens:
            for cb in confirm_opts:
                for zname, ob, os_ in zone_opts:
                    for mname, maj in major_opts:
                        pfs, wrs, rets, sdays, adays, whips = [], [], [], [], [], []
                        ok = True
                        for sym in all_res:
                            r = all_res[sym][(mt, ml, cb, zname, mname)]
                            if r["trades"] < 8:
                                ok = False
                                break
                            pfs.append(min(r["pf"], 5.0))
                            wrs.append(r["win_rate"])
                            rets.append(r["ret_pct"])
                            sdays.append(r["stars_day"])
                            adays.append(r["arrows_day"])
                            whips.append(r["whipsaw"])
                        if ok:
                            consensus.append({
                                "ma_type": mt, "ma_len": ml, "confirm": cb, "zone": zname, "filter": mname,
                                "avg_pf": round(float(np.mean(pfs)), 2),
                                "avg_wr": round(float(np.mean(wrs)), 1),
                                "sum_ret_pct": round(float(np.sum(rets)), 2),
                                "avg_stars_day": round(float(np.mean(sdays)), 2),
                                "avg_arrows_day": round(float(np.mean(adays)), 2),
                                "avg_whipsaw": round(float(np.mean(whips)), 1),
                            })
    consensus.sort(key=lambda x: (x["avg_pf"], x["sum_ret_pct"]), reverse=True)
    print("\n=== CROSS-ASSET CONSENSUS TOP 10 (MNQ + MGC + RKLB + GOOG + NVDA) ===", flush=True)
    for r in consensus[:10]:
        print(f"  {r['ma_type']}({r['ma_len']}) N={r['confirm']} {r['zone']} {r['filter']} | AvgPF={r['avg_pf']} | AvgWR={r['avg_wr']}% | SumRet={r['sum_ret_pct']}% | {r['avg_stars_day']}★/d | {r['avg_arrows_day']}arr/d | Whip={r['avg_whipsaw']}%", flush=True)

    json.dump({"per_symbol": summary, "cross_asset_top15": consensus[:15]}, open("reports/rsi_v9_smoothing_backtest_20261128.json", "w"), indent=2)


if __name__ == "__main__":
    main()
