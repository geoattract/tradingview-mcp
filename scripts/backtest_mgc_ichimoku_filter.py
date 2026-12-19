import json, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 1  # 1x MGC (FTMO drawdown constraint)

bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]
n = len(bars)
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())
H = [b[2] for b in bars]
L = [b[3] for b in bars]
C = [b[4] for b in bars]

def donch_mid(length):
    out = [None] * n
    for i in range(length - 1, n):
        out[i] = (max(H[i - length + 1:i + 1]) + min(L[i - length + 1:i + 1])) / 2.0
    return out

tenkan = donch_mid(9)
kijun = donch_mid(26)
spanB_raw = donch_mid(52)
spanA_raw = [None if (tenkan[i] is None or kijun[i] is None) else (tenkan[i] + kijun[i]) / 2.0 for i in range(n)]
DISP = 25  # TradingView plots leading spans with offset displacement-1 = 25
cloudA = [None] * n
cloudB = [None] * n
for i in range(DISP, n):
    cloudA[i] = spanA_raw[i - DISP]
    cloudB[i] = spanB_raw[i - DISP]

# --- Validation vs TradingView last bar (rounded to integer values in TV data window)
i = n - 1
print("Last bar:", datetime.fromtimestamp(bars[i][0], tz=SGT).strftime("%Y-%m-%d %H:%M SGT"), "close", C[i])
print(f"My calc: Tenkan={tenkan[i]:.2f} Kijun={kijun[i]:.2f} SpanA(cloud now)={cloudA[i]:.2f} SpanB(cloud now)={cloudB[i]:.2f}")
print("TV (rounded): Tenkan=3672 Kijun=3671 SpanA=3672 SpanB=3673")

def trend_flags(kind):
    up = [False] * n
    dn = [False] * n
    for i in range(n):
        if None in (tenkan[i], kijun[i], cloudA[i], cloudB[i]):
            continue
        top = max(cloudA[i], cloudB[i])
        bot = min(cloudA[i], cloudB[i])
        green = cloudA[i] > cloudB[i]
        red = cloudA[i] < cloudB[i]
        tk_up = tenkan[i] > kijun[i]
        tk_dn = tenkan[i] < kijun[i]
        if kind == "none":
            up[i] = dn[i] = True
        elif kind == "price_vs_cloud":
            up[i] = C[i] > top; dn[i] = C[i] < bot
        elif kind == "cloud_color":
            up[i] = green; dn[i] = red
        elif kind == "price_cloud_color":
            up[i] = C[i] > top and green; dn[i] = C[i] < bot and red
        elif kind == "tenkan_kijun":
            up[i] = tk_up; dn[i] = tk_dn
        elif kind == "price_vs_kijun":
            up[i] = C[i] > kijun[i]; dn[i] = C[i] < kijun[i]
        elif kind == "cloud_and_tk":
            up[i] = C[i] > top and tk_up; dn[i] = C[i] < bot and tk_dn
        elif kind == "full_bull":
            up[i] = C[i] > top and tk_up and green; dn[i] = C[i] < bot and tk_dn and red
    return up, dn

def asia_ok(ts):
    d = datetime.fromtimestamp(ts, tz=SGT)
    hm = d.hour * 60 + d.minute
    return 8 * 60 <= hm < 14 * 60 + 30

asia = [asia_ok(b[0]) for b in bars]

def build(sigs, kind, asia_only):
    up, dn = trend_flags(kind)
    s2 = dict(sigs)
    s2["any_buy"] = [sigs["any_buy"][i] and up[i] and (asia[i] or not asia_only) for i in range(n)]
    s2["any_sell"] = [sigs["any_sell"][i] and dn[i] and (asia[i] or not asia_only) for i in range(n)]
    s2["exit_long"] = list(sigs["any_sell"])   # raw opposite label always exits
    s2["exit_short"] = list(sigs["any_buy"])
    return s2

def run(s2, cfg):
    tr = [t for t in bt.simulate(bars, s2, "modeA", cfg, decoupled=True) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    m = defaultdict(float)
    day = defaultdict(float)
    for t in tr:
        m[datetime.fromtimestamp(t["exit_ts"], tz=SGT).strftime("%m")] += t["pnl"]
        day[datetime.fromtimestamp(t["exit_ts"], tz=SGT).strftime("%Y-%m-%d")] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    st["worst_day"] = round(min(day.values()), 1) if day else 0
    st["worst_day_date"] = min(day, key=day.get) if day else ""
    st["days_lt_neg500"] = sum(1 for v in day.values() if v <= -500)
    return st

presets = [
    ("P3_Asia", dict(entry_a=2.5, exit_a=3.0, atr_len=10, min_adx=0.0)),
    ("P1_Fast", dict(entry_a=1.7, exit_a=1.7, atr_len=14, min_adx=20.0)),
]
kinds = ["none", "price_vs_cloud", "cloud_color", "price_cloud_color", "tenkan_kijun", "price_vs_kijun", "cloud_and_tk", "full_bull"]
cfgs = [
    ("SL150 flip", dict(sl_usd=150)),
    ("TSL 125/50/25", dict(sl_usd=150, tsl=dict(trigger_usd=125, dist_usd=50, step_usd=25))),
    ("TP/SL 150/150", dict(sl_usd=150, tp_usd=150)),
]

results = {}
for pname, pc in presets:
    sigs = bt.build_signals(bars, pc["entry_a"], pc["exit_a"], pc["atr_len"], pc["min_adx"])
    for cname, cfg in cfgs:
        print(f"\n===== {pname} | exit/risk: {cname} | 1x MGC | labels-only entries, raw opposite label always exits =====")
        print(f"{'Ichimoku filter':<26} {'Asia':>4} {'N':>4} {'WR%':>5} {'Net$':>8} {'PF':>5} {'AvgW':>6} {'AvgL':>6} {'MDD$':>7} {'WorstDay':>9} {'d<-500':>6} | Oct  Nov  Dec")
        for kind in kinds:
            for asia_only in (False, True):
                if asia_only and kind not in ("none", "price_vs_cloud", "cloud_and_tk", "tenkan_kijun"):
                    continue
                st = run(build(sigs, kind, asia_only), cfg)
                results[f"{pname}|{cname}|{kind}|asia={asia_only}"] = st
                m = st["months"]
                print(f"{kind:<26} {'Y' if asia_only else '-':>4} {st['n']:>4} {st['wr']:>5.1f} {st['net']:>8.1f} {st['pf']:>5.2f} {st['aw']:>6.1f} {st['al']:>6.1f} {st['mdd']:>7.1f} {st['worst_day']:>9.1f} {st['days_lt_neg500']:>6} | {m.get('10',0):>5} {m.get('11',0):>5} {m.get('12',0):>5}")

json.dump(results, open("reports/mgc1_5m_ichimoku_filter_results.json", "w"), indent=1)
print("saved")
