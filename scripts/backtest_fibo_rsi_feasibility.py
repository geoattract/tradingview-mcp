import json, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 1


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


def rsi_series(src, length):
    n = len(src)
    gain = [None] * n
    loss = [None] * n
    for i in range(1, n):
        ch = src[i] - src[i - 1]
        gain[i] = max(ch, 0.0)
        loss[i] = max(-ch, 0.0)
    ag = bt.calc_rma(gain, length)
    al = bt.calc_rma(loss, length)
    out = [None] * n
    for i in range(n):
        if ag[i] is None or al[i] is None:
            continue
        out[i] = 100.0 if al[i] == 0 else 100.0 - 100.0 / (1.0 + ag[i] / al[i])
    return out


def build_variant_sigs(bars, rsi, flen, variant, k=12):
    n = len(bars)
    H = [b[2] for b in bars]
    L = [b[3] for b in bars]
    ratios = (0.236, 0.382, 0.5, 0.618, 0.786)
    B1 = [None] * n; B2 = [None] * n; T1 = [None] * n; T2 = [None] * n
    for i in range(n):
        if i < flen - 1:
            continue
        win = rsi[i - flen + 1:i + 1]
        if any(v is None for v in win):
            continue
        h1 = max(win); l1 = min(win); fark = h1 - l1
        wh = H[i - flen + 1:i + 1]; wl = L[i - flen + 1:i + 1]
        mh = max(wh); ml = min(wl)
        hidx = max(j for j, v in enumerate(wh) if v == mh)
        lidx = max(j for j, v in enumerate(wl) if v == ml)
        hbars = (flen - 1) - hidx
        lbars = (flen - 1) - lidx
        if hbars > lbars:
            lv = [l1 + fark * r for r in ratios]
        else:
            lv = [h1 - fark * r for r in ratios]
        lv.sort()
        B1[i], B2[i], T2[i], T1[i] = lv[0], lv[1], lv[3], lv[4]
    buy = [False] * n
    sell = [False] * n
    for i in range(k + 1, n):
        if rsi[i] is None or rsi[i - 1] is None or B1[i] is None or B1[i - 1] is None:
            continue
        r, rp = rsi[i], rsi[i - 1]
        xu = lambda lvl: r > lvl[i] and rp <= lvl[i - 1]
        xd = lambda lvl: r < lvl[i] and rp >= lvl[i - 1]
        recent = [v for v in rsi[i - k:i + 1] if v is not None]
        if variant == "V1_1layer":
            buy[i] = xu(B1); sell[i] = xd(T1)
        elif variant == "V2_2layers":
            buy[i] = xu(B2) and min(recent) < B1[i]
            sell[i] = xd(T2) and max(recent) > T1[i]
        elif variant == "V3_momentum":
            buy[i] = xu(T1); sell[i] = xd(B1)
        elif variant == "RSI50":
            buy[i] = r > 50 and rp <= 50
            sell[i] = r < 50 and rp >= 50
    return {"any_buy": buy, "any_sell": sell, "adx": [None] * n,
            "exit_long": [False] * n, "exit_short": [False] * n}


def run(bars, sigs, cfg, start_ts):
    tr = [t for t in bt.simulate(bars, sigs, "modeA", cfg, decoupled=False) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    m = defaultdict(float); day = defaultdict(float)
    for t in tr:
        d = datetime.fromtimestamp(t["exit_ts"], tz=SGT)
        m[d.strftime("%m")] += t["pnl"]; day[d.strftime("%Y-%m-%d")] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    st["worst_day"] = round(min(day.values()), 1) if day else 0
    return st


cfgs = {
    "flip": dict(sl_usd=150),
    "TSL": dict(sl_usd=150, tsl=dict(trigger_usd=125, dist_usd=50, step_usd=25)),
    "TP150": dict(sl_usd=150, tp_usd=150),
}

datasets = [
    ("MGC1 5m", ["reports/mgc1_5m_oct_dec19_2026.json"], dict(PT_VAL=10.0, TICK=0.1, COMM=2.09)),
    ("MNQ1 5m", ["reports/bars_mnq_5m_oct_dec26.json", "reports/tv_max_MNQ1_5m.json"], dict(PT_VAL=2.0, TICK=0.25, COMM=1.33)),
]
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())
results = {}
for dname, files, spec in datasets:
    bt.PT_VAL = spec["PT_VAL"]; bt.TICK = spec["TICK"]; bt.COMM_PER_SIDE = spec["COMM"]
    bars = load(files)
    fmt = lambda t: datetime.fromtimestamp(t, tz=SGT).strftime("%Y-%m-%d %H:%M")
    print(f"\n########## {dname}: {len(bars)} bars {fmt(bars[0][0])} -> {fmt(bars[-1][0])} SGT | 1x, SL $150 ##########")
    for rlen in (7, 14):
        rsi = rsi_series([b[4] for b in bars], rlen)
        if rlen == 14 and dname.startswith("MGC"):
            hl2 = rsi_series([(b[2] + b[3]) / 2 for b in bars], 14)
            c = rsi[-1]
            print(f"RSI(14) validation last bar: close-RSI={c:.2f} | hl2-RSI={hl2[-1]:.2f} (TV RSI Diamonds on hl2 shows 63.76)")
        print(f"\n--- RSI length {rlen} ---")
        print(f"{'Variant':<13} {'Len':>4} {'N':>4} | {'flip Net':>8} {'PF':>5} {'MDD':>6} {'WD':>7} | {'TSL Net':>8} {'MDD':>6} | {'TP150 Net':>9} {'MDD':>6} | Oct Nov Dec (flip)")
        for variant in ("V1_1layer", "V2_2layers", "V3_momentum", "RSI50"):
            for flen in ((144,) if variant == "RSI50" else (72, 144, 288)):
                sigs = build_variant_sigs(bars, rsi, flen, variant)
                r = {k: run(bars, sigs, cfg, start_ts) for k, cfg in cfgs.items()}
                f, t, p = r["flip"], r["TSL"], r["TP150"]
                m = f["months"]
                results[f"{dname}|rsi{rlen}|{variant}|len{flen}"] = r
                print(f"{variant:<13} {flen:>4} {f['n']:>4} | {f['net']:>8.0f} {f['pf']:>5.2f} {f['mdd']:>6.0f} {f['worst_day']:>7.0f} | {t['net']:>8.0f} {t['mdd']:>6.0f} | {p['net']:>9.0f} {p['mdd']:>6.0f} | {m.get('10',0):>5} {m.get('11',0):>5} {m.get('12',0):>5}")

json.dump(results, open("reports/mgc_mnq_5m_fibo_rsi_feasibility.json", "w"), indent=1)
print("saved")
