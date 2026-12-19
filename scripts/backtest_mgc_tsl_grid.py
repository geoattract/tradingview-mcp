import json, sys, itertools
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 1  # 1x MGC

bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]
start_ts = int(datetime(2026, 10, 5, 0, 0, tzinfo=SGT).timestamp())
sigs = bt.build_signals(bars, 2.5, 3.0, 10, 0.0)  # Preset 3 Asia Core

def month_key(ts):
    return datetime.fromtimestamp(ts, tz=SGT).strftime("%Y-%m")

def run(cfg):
    tr = [t for t in bt.simulate(bars, sigs, "modeA", cfg, decoupled=True) if t["entry_ts"] >= start_ts]
    return tr

def metrics(tr):
    st = bt.summarize(tr)
    m = defaultdict(float)
    for t in tr:
        m[month_key(t["exit_ts"])] += t["pnl"]
    st["months"] = {k: round(v, 1) for k, v in sorted(m.items())}
    # split in/out: first half vs second half of trades by time
    half = len(tr) // 2
    st["h1"] = round(sum(t["pnl"] for t in tr[:half]), 1)
    st["h2"] = round(sum(t["pnl"] for t in tr[half:]), 1)
    return st

res = {}
base = metrics(run(dict(sl_usd=150)))
print(f"BASELINE ($150 SL, flip, no TSL): n={base['n']} net={base['net']} PF={base['pf']} MDD={base['mdd']} months={base['months']}")
res["baseline"] = base

triggers = [50, 75, 100, 125, 150, 200, 250, 300]
dists = [40, 50, 75, 100, 125, 150, 200]
steps = [10, 15, 25, 40, 60]
grid = {}
for trg, d, s in itertools.product(triggers, dists, steps):
    if d > trg:
        continue
    cfg = dict(sl_usd=150, tsl=dict(trigger_usd=trg, dist_usd=d, step_usd=s))
    st = metrics(run(cfg))
    grid[(trg, d, s)] = st

print(f"Tested {len(grid)} combos")

def neigh_avg(key):
    trg, d, s = key
    vals = []
    ti, di, si = triggers.index(trg), dists.index(d), steps.index(s)
    for dt, dd, ds in itertools.product([-1, 0, 1], repeat=3):
        k2 = None
        try:
            nt, nd, ns = ti + dt, di + dd, si + ds
            if min(nt, nd, ns) < 0:
                continue
            k2 = (triggers[nt], dists[nd], steps[ns])
        except IndexError:
            continue
        if k2 in grid:
            vals.append(grid[k2]["net"])
    return sum(vals) / len(vals), len(vals)

rows = []
for k, st in grid.items():
    na, nn = neigh_avg(k)
    rows.append((k, st, na, nn))

def fmt_row(k, st, na, nn):
    mon = " ".join(f"{m[5:]}:{v:+.0f}" for m, v in st["months"].items())
    return (f"T{k[0]:>3}/D{k[1]:>3}/S{k[2]:>2} | n={st['n']:>3} WR={st['wr']:>4.1f}% Net={st['net']:>8.1f} PF={st['pf']:>4.2f} "
            f"AvgW={st['aw']:>6.1f} AvgL={st['al']:>6.1f} MDD={st['mdd']:>7.1f} | H1={st['h1']:>7.1f} H2={st['h2']:>7.1f} | nbrAvg={na:>8.1f}({nn}) | {mon}")

print("\n=== TOP 15 by NET ===")
for r in sorted(rows, key=lambda r: -r[1]["net"])[:15]:
    print(fmt_row(*r))

print("\n=== TOP 15 by NEIGHBOURHOOD AVG NET (robust plateau) ===")
for r in sorted(rows, key=lambda r: -r[2])[:15]:
    print(fmt_row(*r))

print("\n=== TOP 10 by Net/MDD (return per drawdown) ===")
for r in sorted(rows, key=lambda r: -(r[1]["net"] / max(r[1]["mdd"], 1)))[:10]:
    print(fmt_row(*r) + f" | Net/MDD={r[1]['net']/max(r[1]['mdd'],1):.2f}")

print("\n=== Profitable in ALL months AND both halves, ranked by net ===")
cnt = 0
for r in sorted(rows, key=lambda r: -r[1]["net"]):
    st = r[1]
    if all(v > 0 for v in st["months"].values()) and st["h1"] > 0 and st["h2"] > 0:
        print(fmt_row(*r)); cnt += 1
        if cnt >= 10: break
print("count all-positive:", sum(1 for r in rows if all(v > 0 for v in r[1]["months"].values()) and r[1]["h1"] > 0 and r[1]["h2"] > 0), "of", len(rows))

# Specific candidates
print("\n=== Specific candidates ===")
for k in [(150, 100, 25), (100, 75, 25), (200, 100, 25), (150, 75, 25)]:
    if k in grid:
        print(fmt_row(k, grid[k], *neigh_avg(k)))

# Heatmap trigger x dist at step 25 (net $)
print("\n=== Net $ heatmap, Step=25 (rows=trigger, cols=trail) ===")
print("trig\\dist " + " ".join(f"{d:>7}" for d in dists))
for trg in triggers:
    line = f"{trg:>8}  "
    for d in dists:
        k = (trg, d, 25)
        line += f"{grid[k]['net']:>8.0f}" if k in grid else "       -"
    print(line)

out = {f"{k[0]}/{k[1]}/{k[2]}": v for k, v in grid.items()}
json.dump({"baseline": base, "grid": out}, open("reports/mgc1_5m_p3_tsl_grid_oct_dec19.json", "w"), indent=1)
print("saved")
