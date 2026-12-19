import json, sys, itertools
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 2  # 2x MGC ($20/pt)

bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())
sigs = bt.build_signals(bars, 2.5, 3.0, 10, 0.0)  # Preset 3

mk = lambda ts: datetime.fromtimestamp(ts, tz=SGT).strftime("%m")

def metrics(cfg):
    tr = [t for t in bt.simulate(bars, sigs, "modeA", cfg, decoupled=True) if t["entry_ts"] >= start_ts]
    st = bt.summarize(tr)
    m = defaultdict(float)
    for t in tr:
        m[mk(t["exit_ts"])] += t["pnl"]
    st["months"] = {k: round(v) for k, v in sorted(m.items())}
    return st

triggers = [100, 150, 200, 250, 300, 400, 500, 600]
dists = [60, 80, 100, 150, 200, 250, 300, 400]
steps = [20, 30, 50, 80, 120]

all_out = {}
for sl in [150, 200, 300]:
    base = metrics(dict(sl_usd=sl))
    print(f"\n######## 2x MGC, Hard SL ${sl} ({sl/20:.1f} pts) ########")
    print(f"Baseline no TSL: net={base['net']} PF={base['pf']} WR={base['wr']} MDD={base['mdd']} months={base['months']}")
    grid = {}
    for trg, d, s in itertools.product(triggers, dists, steps):
        if d > trg:
            continue
        grid[(trg, d, s)] = metrics(dict(sl_usd=sl, tsl=dict(trigger_usd=trg, dist_usd=d, step_usd=s)))

    def nb(k):
        ti, di, si = triggers.index(k[0]), dists.index(k[1]), steps.index(k[2])
        v = []
        for a, b, c in itertools.product([-1, 0, 1], repeat=3):
            x, y, z = ti + a, di + b, si + c
            if min(x, y, z) < 0 or x >= len(triggers) or y >= len(dists) or z >= len(steps):
                continue
            k2 = (triggers[x], dists[y], steps[z])
            if k2 in grid:
                v.append(grid[k2]["net"])
        return sum(v) / len(v)

    def row(k, st):
        mon = " ".join(f"{m}:{v:+d}" for m, v in st["months"].items())
        return f"T{k[0]:>3}/D{k[1]:>3}/S{k[2]:>3} n={st['n']} WR={st['wr']:>4.1f}% Net={st['net']:>8.1f} PF={st['pf']:.2f} MDD={st['mdd']:>7.1f} nbr={nb(k):>7.1f} | {mon}"

    print(f"-- {len(grid)} combos. Top 8 by net:")
    for k, st in sorted(grid.items(), key=lambda x: -x[1]["net"])[:8]:
        print(row(k, st))
    print("-- Top 8 by neighbourhood avg:")
    for k, st in sorted(grid.items(), key=lambda x: -nb(x[0]))[:8]:
        print(row(k, st))
    print("-- Top 5 by Net/MDD:")
    for k, st in sorted(grid.items(), key=lambda x: -(x[1]["net"] / max(x[1]["mdd"], 1)))[:5]:
        print(row(k, st) + f" N/MDD={st['net']/max(st['mdd'],1):.2f}")
    all_out[sl] = {"baseline": base, "grid": {f"{k[0]}/{k[1]}/{k[2]}": v for k, v in grid.items()}}

json.dump(all_out, open("reports/mgc1_5m_p3_tsl_grid_2x_oct_dec19.json", "w"), indent=1)
print("saved")
