import json, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

SGT = timezone(timedelta(hours=8))
bt.TOTAL_QTY = 1  # 1x MGC ($10/pt)

bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]
start_ts = int(datetime(2026, 12, 1, 0, 0, tzinfo=SGT).timestamp())

presets = [
    ("P3_AsiaCore_modeA", 2.5, 3.0, 10, 0.0, True),
    ("P1_Fast_modeA", 1.7, 1.7, 14, 20.0, False),
]
cfgs = {
    "TSL 150/100/25 ($150 SL)": dict(sl_usd=150, tsl=dict(trigger_usd=150, dist_usd=100, step_usd=25)),
    "Baseline ($150 SL, Flip)": dict(sl_usd=150),
}

fmt = lambda t: datetime.fromtimestamp(t, tz=SGT).strftime("%m-%d %H:%M")
out_md = ["# MGC1! 5m — 1x MGC, Hard SL $150, TSL Trigger $150 / Trail $100 / Step $25",
          "", "Period: 2026-12-01 00:00 SGT -> 2026-12-19 05:55 SGT (last bar). Commission $2.09/side ($4.18 RT).",
          "Day = SGT date of trade EXIT. Signals warmed up from Oct 5 data.", ""]
results = {}

for label, ea, xa, cl, adx, dec in presets:
    sigs = bt.build_signals(bars, ea, xa, cl, adx)
    for cname, cfg in cfgs.items():
        tr = [t for t in bt.simulate(bars, sigs, "modeA", cfg, decoupled=dec) if t["entry_ts"] >= start_ts]
        st = bt.summarize(tr)
        days = defaultdict(list)
        for t in tr:
            days[datetime.fromtimestamp(t["exit_ts"], tz=SGT).strftime("%Y-%m-%d (%a)")].append(t)
        out_md.append(f"## {label} — {cname}")
        out_md.append(f"Trades {st['n']} | WR {st['wr']}% | Net ${st['net']} | PF {st['pf']} | AvgW ${st['aw']} | AvgL ${st['al']} | MDD ${st['mdd']} | Reasons {st['reasons']}")
        out_md.append(f"Sessions: {st['sessions']}")
        out_md.append("")
        out_md.append("| Day (SGT) | Trades | W/L | Day P&L $ | Cum $ | Asia $ | London $ | NY/ETH $ |")
        out_md.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        cum = 0.0
        for d in sorted(days):
            ts = days[d]
            p = sum(t["pnl"] for t in ts)
            cum += p
            w = sum(1 for t in ts if t["pnl"] > 0)
            ss = {s: sum(t["pnl"] for t in ts if t["session"] == s) for s in ["Asia", "London", "NY/ETH"]}
            out_md.append(f"| {d} | {len(ts)} | {w}/{len(ts)-w} | {p:,.2f} | {cum:,.2f} | {ss['Asia']:,.2f} | {ss['London']:,.2f} | {ss['NY/ETH']:,.2f} |")
        out_md.append("")
        results[f"{label}|{cname}"] = {"summary": st, "daily": {d: round(sum(t['pnl'] for t in v), 2) for d, v in sorted(days.items())}}
        if label.startswith("P3") and cname.startswith("TSL"):
            out_md.append("### Trade list (P3 TSL)")
            out_md.append("| Entry | Exit | Side | In | Out | P&L $ | Reason | TSL moves | Session |")
            out_md.append("|---|---|---|---:|---:|---:|---|---:|---|")
            for t in tr:
                out_md.append(f"| {fmt(t['entry_ts'])} | {fmt(t['exit_ts'])} | {'L' if t['side']==1 else 'S'} | {t['entry']:.1f} | {t['exit']:.1f} | {t['pnl']:.2f} | {t['reason']} | {t['tsl_moves']} | {t['session']} |")
            out_md.append("")

open("reports/mgc1_5m_1x_tsl150_100_25_dec_daily.md", "w").write("\n".join(out_md))
json.dump(results, open("reports/mgc1_5m_1x_tsl150_100_25_dec_daily.json", "w"), indent=2)
print("\n".join(out_md))
