import json, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())
sigs = bt.build_signals(bars, 2.5, 3.0, 10, 0.0)  # Preset 3 labels (any Buy/Sell)

mon = lambda ts: datetime.fromtimestamp(ts, tz=SGT).strftime("%m")

def run(qty, sl, tp):
    bt.TOTAL_QTY = qty
    tr = [t for t in bt.simulate(bars, sigs, "modeA", dict(sl_usd=sl, tp_usd=tp), decoupled=False) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    m = defaultdict(float)
    for t in tr:
        m[mon(t["exit_ts"])] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    return st

tps = [25, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 750]
out = {}
for qty in (1, 2):
    for mode in ("SL fixed $100", "SL = TP (1:1)"):
        print(f"\n===== {qty}x MGC | {mode} | entries on every Preset-3 Buy/Sell label, flat after TP/SL until next label =====")
        print(f"{'TP$':>5} {'SL$':>5} {'N':>4} {'WR%':>6} {'Net$':>9} {'PF':>5} {'AvgW':>7} {'AvgL':>7} {'MDD$':>8} {'TP%':>5} {'SL%':>5} {'Flip%':>5} | Oct Nov Dec | Asia Lon NY")
        for tp in tps:
            sl = 100 if mode.startswith("SL fixed") else tp
            if sl < 25:
                continue
            st = run(qty, sl, tp)
            r = st["reasons"]
            n = st["n"]
            pct = lambda k: r.get(k, 0) / n * 100
            ss = st["sessions"]
            mm = st["months"]
            print(f"{tp:>5} {sl:>5} {n:>4} {st['wr']:>5.1f}% {st['net']:>9.1f} {st['pf']:>5.2f} {st['aw']:>7.1f} {st['al']:>7.1f} {st['mdd']:>8.1f} {pct('HARD_TP'):>4.0f}% {pct('HARD_SL'):>4.0f}% {pct('FLIP'):>4.0f}% | {mm.get('10',0):>5} {mm.get('11',0):>5} {mm.get('12',0):>5} | {ss['Asia']['net']:>7.0f} {ss['London']['net']:>7.0f} {ss['NY/ETH']['net']:>7.0f}")
            out[f"{qty}x|{mode}|TP{tp}|SL{sl}"] = st

# no TP, SL only, reference
for qty in (1, 2):
    bt.TOTAL_QTY = qty
    tr = [t for t in bt.simulate(bars, sigs, "modeA", dict(sl_usd=100), decoupled=False) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    print(f"\nRef {qty}x: SL $100, no TP, pure label-flip: n={st['n']} WR={st['wr']} Net={st['net']} PF={st['pf']} MDD={st['mdd']}")

json.dump(out, open("reports/mgc1_5m_p3_label_fixedtp_sweep.json", "w"), indent=1)
print("saved")
