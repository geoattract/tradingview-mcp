"""
Backtest: UT Bot V2 (Preset 3 Asia Core) + ADX/DI (DI+/DI-) Early Signal Combination
- Option 1: Replace UT Bot earlyStop with DI+/DI- cross as Early Warning (one-shot per UT leg)
- Option 2: Keep UT Bot V2 earlyStop + require DI+ > DI- (for Early Buy) / DI- > DI+ (for Early Sell)
- Compared against:
    * UT Bot P3 Mode A Baseline (no filter)
    * UT Bot P3 Mode A + Tenkan/Kijun (current MGC leader: +$4,860, MDD $1,336)
    * UT Bot P3 Mode C (original V2 Early Warning)
- Tested on MGC1! 5m (15,123 bars, Oct 5 -> Dec 19) & MNQ1! 5m (14,364 bars, Oct 5 -> Dec 16)
- Both All-Hours (24h) and Asian Hours (08:00-14:30 SGT entries; exits anytime)
- 1x contract, $150 Hard SL, real IBKR commissions ($4.18 RT MGC, $2.66 RT MNQ).
"""

import json, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 1
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())


def norm(b):
    if isinstance(b, dict):
        return [int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume", 0))]
    return [int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5] if len(b) > 5 else 0)]


def load(files):
    by = {}
    for fn in files:
        d = json.load(open(fn))
        arr = d if isinstance(d, list) else (d.get("bars") or d.get("data") or [])
        for b in arr:
            v = norm(b)
            by[v[0]] = v
    return [by[t] for t in sorted(by)]


def calc_dmi_full(bars, di_len=14):
    n = len(bars)
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(n):
        h, l, c = bars[i][2], bars[i][3], bars[i][4]
        if i == 0:
            tr[i] = h - l
        else:
            ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))
            up = h - ph
            dn = pl - l
            pdm[i] = up if (up > dn and up > 0) else 0.0
            mdm[i] = dn if (dn > up and dn > 0) else 0.0
    sm_tr = bt.calc_rma(tr, di_len)
    sm_p = bt.calc_rma(pdm, di_len)
    sm_m = bt.calc_rma(mdm, di_len)
    dip = [None] * n
    dim = [None] * n
    dx = [None] * n
    for i in range(n):
        if sm_tr[i] is not None and sm_tr[i] > 0:
            p = 100.0 * sm_p[i] / sm_tr[i]
            m = 100.0 * sm_m[i] / sm_tr[i]
            dip[i] = p
            dim[i] = m
            dx[i] = 100.0 * abs(p - m) / (p + m) if (p + m) > 0 else 0.0
    adx = bt.calc_rma(dx, di_len)
    return dip, dim, adx


def calc_ichimoku(bars):
    n = len(bars)
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    C = [b[4] for b in bars]

    def dm(i, k):
        return (max(H[i - k + 1:i + 1]) + min(L[i - k + 1:i + 1])) / 2.0 if i >= k - 1 else None

    tk_up = [False] * n
    tk_dn = [False] * n
    not_in_cloud = [False] * n
    above_cloud = [False] * n
    below_cloud = [False] * n
    span_a = [None] * n
    span_b = [None] * n
    for i in range(n):
        t = dm(i, 9)
        k = dm(i, 26)
        b = dm(i, 52)
        if t is not None and k is not None:
            tk_up[i] = t > k
            tk_dn[i] = t < k
            span_a[i] = (t + k) / 2.0
        span_b[i] = b
        if i >= 25 and span_a[i - 25] is not None and span_b[i - 25] is not None:
            ct = max(span_a[i - 25], span_b[i - 25])
            cb = min(span_a[i - 25], span_b[i - 25])
            in_c = cb <= C[i] <= ct
            not_in_cloud[i] = not in_c
            above_cloud[i] = C[i] > ct
            below_cloud[i] = C[i] < cb
    return tk_up, tk_dn, not_in_cloud, above_cloud, below_cloud


def is_asia(ts):
    d = datetime.fromtimestamp(ts, tz=SGT)
    hm = d.hour * 60 + d.minute
    return 8 * 60 <= hm < 14 * 60 + 30


def build_combo_signals(bars, base_sigs, dip, dim, adx, tk_up, tk_dn, not_in_cloud, above_cloud, below_cloud, variant, asia_only):
    n = len(bars)
    src = [b[4] for b in bars]
    atr, _ = bt.calc_atr_adx(bars, 10, 14)
    entry_stop = bt.calc_ut_stop(src, atr, 2.5)

    # DI+/DI- crossovers
    di_xup = [False] * n
    di_xdn = [False] * n
    for i in range(1, n):
        if dip[i] is not None and dip[i - 1] is not None and dim[i] is not None and dim[i - 1] is not None:
            di_xup[i] = dip[i] > dim[i] and dip[i - 1] <= dim[i - 1]
            di_xdn[i] = dip[i] < dim[i] and dip[i - 1] >= dim[i - 1]

    # Option 1: DI+/DI- cross while UT Bot is on opposite side (one-shot per UT leg)
    opt1_eb = [False] * n
    opt1_es = [False] * n
    fired = 0
    for i in range(1, n):
        if entry_stop[i] is None:
            continue
        if base_sigs["any_buy"][i] or base_sigs["any_sell"][i]:
            fired = 0
        main_bull = src[i] >= entry_stop[i]
        if di_xup[i] and not main_bull and not base_sigs["any_buy"][i] and fired != 1:
            opt1_eb[i] = True
            fired = 1
        elif di_xdn[i] and main_bull and not base_sigs["any_sell"][i] and fired != -1:
            opt1_es[i] = True
            fired = -1

    # Option 2: Keep V2 earlyStop (default offset=1.0, prox=1.0 OR chart 0.2/0.2) + DI+ > DI- gate
    # Use base_sigs (offset=0.2, prox=0.2) AND also build default V2 (offset=1.0, prox=1.0)
    v2_def = bt.build_signals(bars, 2.5, 3.0, 10, 0.0, early_offset=1.0, early_prox=1.0, early_one_shot=True)

    ent_b = [False] * n
    ent_s = [False] * n
    ex_l = [False] * n
    ex_s = [False] * n

    for i in range(1, n):
        a_ok = (not asia_only) or is_asia(bars[i][0])
        ab = base_sigs["any_buy"][i]
        as_ = base_sigs["any_sell"][i]
        eb_02 = base_sigs["early_buy"][i]
        es_02 = base_sigs["early_sell"][i]
        eb_10 = v2_def["early_buy"][i]
        es_10 = v2_def["early_sell"][i]
        di_bull = dip[i] is not None and dim[i] is not None and dip[i] > dim[i]
        di_bear = dip[i] is not None and dim[i] is not None and dim[i] > dip[i]
        adx20 = adx[i] is not None and adx[i] >= 20.0

        # Default exit: opposite signal (plus decoupled 3.0x exit handled by simulate)
        if variant == "Ref_P3_ModeA":
            eb, es = ab, as_
            xl, xs = as_, ab
        elif variant == "Ref_P3_ModeA_TK":
            eb, es = (ab and tk_up[i]), (as_ and tk_dn[i])
            xl, xs = as_, ab
        elif variant == "Ref_P3_ModeC_V2def":
            eb, es = (eb_10 or ab), (es_10 or as_)
            xl, xs = (es_10 or as_), (eb_10 or ab)
        elif variant == "Opt1_DIx_Early+Any":
            eb, es = (opt1_eb[i] or ab), (opt1_es[i] or as_)
            xl, xs = (opt1_es[i] or as_), (opt1_eb[i] or ab)
        elif variant == "Opt1_DIx_NoCloud":
            eb, es = ((opt1_eb[i] or ab) and not_in_cloud[i]), ((opt1_es[i] or as_) and not_in_cloud[i])
            xl, xs = (opt1_es[i] or as_), (opt1_eb[i] or ab)
        elif variant == "Opt1_DIx_StrictCloud":
            eb, es = ((opt1_eb[i] or ab) and above_cloud[i]), ((opt1_es[i] or as_) and below_cloud[i])
            xl, xs = (opt1_es[i] or as_), (opt1_eb[i] or ab)
        elif variant == "Opt1_DIx_TK":
            eb, es = ((opt1_eb[i] or ab) and tk_up[i]), ((opt1_es[i] or as_) and tk_dn[i])
            xl, xs = (opt1_es[i] or as_), (opt1_eb[i] or ab)
        elif variant == "Opt1_DIx_TK_ADX20":
            eb, es = ((opt1_eb[i] or ab) and tk_up[i] and adx20), ((opt1_es[i] or as_) and tk_dn[i] and adx20)
            xl, xs = (opt1_es[i] or as_), (opt1_eb[i] or ab)
        elif variant == "Opt1_DIx_Entry_AnyExit":
            # Enter on DIx early (or Any), exit ONLY on full UT Bot flip (not opposite DIx)
            eb, es = (opt1_eb[i] or ab), (opt1_es[i] or as_)
            xl, xs = as_, ab
        elif variant == "Opt1_DIx_TK_AnyExit":
            eb, es = ((opt1_eb[i] or ab) and tk_up[i]), ((opt1_es[i] or as_) and tk_dn[i])
            xl, xs = as_, ab
        elif variant == "Opt2_V2def_DIgate":
            eb, es = ((eb_10 and di_bull) or ab), ((es_10 and di_bear) or as_)
            xl, xs = ((es_10 and di_bear) or as_), ((eb_10 and di_bull) or ab)
        elif variant == "Opt2_V2def_DIgate_TK":
            eb, es = (((eb_10 and di_bull) or ab) and tk_up[i]), (((es_10 and di_bear) or as_) and tk_dn[i])
            xl, xs = as_, ab
        elif variant == "Opt2_V2chart02_DIgate_TK":
            eb, es = (((eb_02 and di_bull) or ab) and tk_up[i]), (((es_02 and di_bear) or as_) and tk_dn[i])
            xl, xs = as_, ab
        else:
            raise ValueError(variant)

        ent_b[i] = eb and a_ok
        ent_s[i] = es and a_ok
        ex_l[i] = xl or base_sigs["exit_long"][i]
        ex_s[i] = xs or base_sigs["exit_short"][i]

    return {
        "any_buy": ent_b,
        "any_sell": ent_s,
        "exit_long": ex_l,
        "exit_short": ex_s,
        "adx": adx,
    }


def run_one(bars, sigs, cfg):
    tr = [t for t in bt.simulate(bars, sigs, "modeA", cfg, decoupled=True) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    if st.get("n", 0) == 0:
        return st
    m = defaultdict(float)
    day = defaultdict(float)
    for t in tr:
        d = datetime.fromtimestamp(t["exit_ts"], tz=SGT)
        m[d.strftime("%m")] += t["pnl"]
        day[d.strftime("%Y-%m-%d")] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    st["worst_day"] = round(min(day.values()), 1) if day else 0
    return st


def main():
    datasets = [
        ("MGC1_5m", ["reports/mgc1_5m_oct_dec19_2026.json"], dict(PT_VAL=10.0, TICK=0.1, COMM=2.09)),
        ("MNQ1_5m", ["reports/bars_mnq_5m_oct_dec26.json", "reports/tv_max_MNQ1_5m.json"], dict(PT_VAL=2.0, TICK=0.25, COMM=1.33)),
    ]
    variants = [
        "Ref_P3_ModeA",
        "Ref_P3_ModeA_TK",
        "Ref_P3_ModeC_V2def",
        "Opt1_DIx_Early+Any",
        "Opt1_DIx_NoCloud",
        "Opt1_DIx_StrictCloud",
        "Opt1_DIx_TK",
        "Opt1_DIx_TK_ADX20",
        "Opt1_DIx_Entry_AnyExit",
        "Opt1_DIx_TK_AnyExit",
        "Opt2_V2def_DIgate",
        "Opt2_V2def_DIgate_TK",
        "Opt2_V2chart02_DIgate_TK",
    ]
    cfg = dict(sl_usd=150)
    all_out = {}

    for dname, files, spec in datasets:
        bt.PT_VAL, bt.TICK, bt.COMM_PER_SIDE = spec["PT_VAL"], spec["TICK"], spec["COMM"]
        bars = load(files)
        base_sigs = bt.build_signals(bars, 2.5, 3.0, 10, 0.0, early_offset=0.2, early_prox=0.2, early_one_shot=True)
        dip, dim, adx = calc_dmi_full(bars, 14)
        tk_up, tk_dn, nic, ac, bc = calc_ichimoku(bars)

        for sess_name, asia_only in [("Asian_0800_1430", True), ("AllHours_24h", False)]:
            key = f"{dname}_{sess_name}"
            all_out[key] = {}
            print(f"\n========== {key} (1x, $150 SL) ==========")
            print(f"{'Variant':<26} {'N':>4} {'WR%':>5} {'Net$':>8} {'PF':>5} {'AvgW':>6} {'AvgL':>6} {'MDD$':>7} {'WDay$':>7} | Oct   Nov   Dec")
            for v in variants:
                cs = build_combo_signals(bars, base_sigs, dip, dim, adx, tk_up, tk_dn, nic, ac, bc, v, asia_only)
                st = run_one(bars, cs, cfg)
                all_out[key][v] = st
                m = st.get("months", {})
                print(f"{v:<26} {st['n']:>4} {st['wr']:>5.1f} {st['net']:>8.0f} {st['pf']:>5.2f} {st['aw']:>6.1f} {st['al']:>6.1f} {st['mdd']:>7.0f} {st['worst_day']:>7.0f} | {m.get('10',0):>5} {m.get('11',0):>5} {m.get('12',0):>5}")

    json.dump(all_out, open("reports/utbot_v2_plus_dmi_early_results.json", "w"), indent=2)
    print("\nSaved -> reports/utbot_v2_plus_dmi_early_results.json")


if __name__ == "__main__":
    main()
