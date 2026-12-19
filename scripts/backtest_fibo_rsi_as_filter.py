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
            v = norm(b); by[v[0]] = v
    return [by[t] for t in sorted(by)]


def rsi_series(src, length):
    n = len(src)
    g = [None] * n; l = [None] * n
    for i in range(1, n):
        ch = src[i] - src[i - 1]
        g[i] = max(ch, 0.0); l[i] = max(-ch, 0.0)
    ag = bt.calc_rma(g, length); al = bt.calc_rma(l, length)
    return [None if (ag[i] is None or al[i] is None) else (100.0 if al[i] == 0 else 100.0 - 100.0 / (1.0 + ag[i] / al[i])) for i in range(n)]


def fib_levels(bars, rsi, flen):
    """Returns 5 sorted level series s0..s4 (s2 ~ 0.5 level) mirroring 'Auto Fibo on Indicators'."""
    n = len(bars)
    H = [b[2] for b in bars]; L = [b[3] for b in bars]
    ratios = (0.236, 0.382, 0.5, 0.618, 0.786)
    S = [[None] * n for _ in range(5)]
    for i in range(flen - 1, n):
        win = rsi[i - flen + 1:i + 1]
        if any(v is None for v in win):
            continue
        h1, l1 = max(win), min(win); fark = h1 - l1
        wh = H[i - flen + 1:i + 1]; wl = L[i - flen + 1:i + 1]
        mh, ml = max(wh), min(wl)
        hb = (flen - 1) - max(j for j, v in enumerate(wh) if v == mh)
        lb = (flen - 1) - max(j for j, v in enumerate(wl) if v == ml)
        lv = [l1 + fark * r for r in ratios] if hb > lb else [h1 - fark * r for r in ratios]
        lv.sort()
        for k in range(5):
            S[k][i] = lv[k]
    return S


def ichimoku_tk(bars):
    n = len(bars)
    H = [b[2] for b in bars]; L = [b[3] for b in bars]
    def dm(i, k):
        return (max(H[i - k + 1:i + 1]) + min(L[i - k + 1:i + 1])) / 2.0 if i >= k - 1 else None
    up = [False] * n; dn = [False] * n
    for i in range(n):
        t, k = dm(i, 9), dm(i, 26)
        if t is None or k is None:
            continue
        up[i] = t > k; dn[i] = t < k
    return up, dn


def make_filter(kind, rsi, S, i):
    r = rsi[i]
    if r is None or S[0][i] is None:
        return False, False
    B1, B2, MID, T2, T1 = S[0][i], S[1][i], S[2][i], S[3][i], S[4][i]
    if kind == "F50":
        return r > 50, r < 50
    if kind == "F_mid":      # trend-aligned: buy above mid fib, sell below
        return r > MID, r < MID
    if kind == "F_strong":   # buy only above 2nd-highest layer, sell below 2nd-lowest
        return r > T2, r < B2
    if kind == "F_rev":      # pullback: buy while RSI below mid, sell while above
        return r < MID, r > MID
    if kind == "F_rev_deep": # buy only when RSI below 2nd-lowest layer, sell above 2nd-highest
        return r < B2, r > T2
    return True, True


def run(bars, s2, cfg):
    tr = [t for t in bt.simulate(bars, s2, "modeA", cfg, decoupled=True) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    if st.get("n", 0) == 0:
        return st
    m = defaultdict(float); day = defaultdict(float)
    for t in tr:
        d = datetime.fromtimestamp(t["exit_ts"], tz=SGT)
        m[d.strftime("%m")] += t["pnl"]; day[d.strftime("%Y-%m-%d")] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    st["worst_day"] = round(min(day.values()), 1) if day else 0
    return st


cfgs = {"flip": dict(sl_usd=150), "TSL": dict(sl_usd=150, tsl=dict(trigger_usd=125, dist_usd=50, step_usd=25))}
datasets = [
    ("MGC1 5m", ["reports/mgc1_5m_oct_dec19_2026.json"], dict(PT_VAL=10.0, TICK=0.1, COMM=2.09)),
    ("MNQ1 5m", ["reports/bars_mnq_5m_oct_dec26.json", "reports/tv_max_MNQ1_5m.json"], dict(PT_VAL=2.0, TICK=0.25, COMM=1.33)),
]
results = {}
for dname, files, spec in datasets:
    bt.PT_VAL, bt.TICK, bt.COMM_PER_SIDE = spec["PT_VAL"], spec["TICK"], spec["COMM"]
    bars = load(files); n = len(bars)
    sig = bt.build_signals(bars, 2.5, 3.0, 10, 0.0)  # Preset 3 labels
    tku, tkd = ichimoku_tk(bars)
    print(f"\n########## {dname} | Preset 3 labels | 1x, SL $150 | exit: raw opposite label ##########")
    print(f"{'Filter':<22} {'FibLen':>6} {'RSI':>3} {'N':>4} | {'flip Net':>8} {'PF':>5} {'MDD':>6} {'WD':>6} | {'TSL Net':>7} {'MDD':>6} | Oct Nov Dec (flip)")

    def evaluate(label, flen, rlen, ok_b, ok_s):
        s2 = dict(sig)
        s2["any_buy"] = [sig["any_buy"][i] and ok_b[i] for i in range(n)]
        s2["any_sell"] = [sig["any_sell"][i] and ok_s[i] for i in range(n)]
        s2["exit_long"] = list(sig["any_sell"]); s2["exit_short"] = list(sig["any_buy"])
        r = {k: run(bars, s2, c) for k, c in cfgs.items()}
        f, t = r["flip"], r["TSL"]; m = f.get("months", {})
        results[f"{dname}|{label}|fib{flen}|rsi{rlen}"] = r
        if f.get("n", 0) == 0:
            print(f"{label:<22} {flen:>6} {rlen:>3}    0 | no trades")
            return
        print(f"{label:<22} {flen:>6} {rlen:>3} {f['n']:>4} | {f['net']:>8.0f} {f['pf']:>5.2f} {f['mdd']:>6.0f} {f['worst_day']:>6.0f} | {t['net']:>7.0f} {t['mdd']:>6.0f} | {m.get('10',0):>5} {m.get('11',0):>5} {m.get('12',0):>5}")

    allT = [True] * n
    evaluate("BASE (no filter)", "-", "-", allT, allT)
    evaluate("TK only", "-", "-", tku, tkd)
    for rlen in (14, 7):
        rsi = rsi_series([b[4] for b in bars], rlen)
        for flen in (72, 144, 288):
            S = fib_levels(bars, rsi, flen)
            for kind in ("F50", "F_mid", "F_strong", "F_rev", "F_rev_deep"):
                ob = [False] * n; os_ = [False] * n
                for i in range(n):
                    b, s = make_filter(kind, rsi, S, i)
                    ob[i], os_[i] = b, s
                evaluate(kind, flen if kind != "F50" else "-", rlen, ob, os_)
                if kind in ("F_mid", "F_strong"):
                    evaluate(kind + " + TK", flen, rlen, [ob[i] and tku[i] for i in range(n)], [os_[i] and tkd[i] for i in range(n)])

json.dump(results, open("reports/mgc_mnq_5m_fibo_rsi_filter_results.json", "w"), indent=1)
print("saved")
