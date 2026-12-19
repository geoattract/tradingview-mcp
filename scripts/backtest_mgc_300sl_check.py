import json, sys
sys.path.insert(0, "scripts")
import backtest_mgc_tsl_vs_tp as bt

bars = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))["bars"]

runs = [
    ("P3_AsiaCore_modeA", 2.5, 3.0, 10, 0.0, True),
    ("P1_Fast_modeA", 1.7, 1.7, 14, 20.0, False),
]

out = {}
for label, ea, xa, cl, adx, dec in runs:
    sigs = bt.build_signals(bars, ea, xa, cl, adx)
    out[label] = {}
    print(f"\n=== {label} WITH $300 SL (2x MGC = 15 pts = 3.0x ATR) ===")
    print(f"{'Strategy':<40} {'N':>4} {'WR%':>6} {'Net$':>9} {'PF':>5} {'R:R':>5} {'MDD$':>8} | {'Asia$':>8} {'Lon$':>8} {'NY$':>8}")
    for name, cfg in [
        ("Baseline ($300 SL, Flip)", dict(sl_usd=300)),
        ("Stress: $100 TP / $300 SL (0.33R)", dict(sl_usd=300, tp_usd=100)),
        ("A1: TSL $200/$150/$40", dict(sl_usd=300, tsl=dict(trigger_usd=200, dist_usd=150, step_usd=40))),
        ("A2: TSL $300/$200/$50", dict(sl_usd=300, tsl=dict(trigger_usd=300, dist_usd=200, step_usd=50))),
        ("A3: TSL $400/$240/$60", dict(sl_usd=300, tsl=dict(trigger_usd=400, dist_usd=240, step_usd=60))),
        ("B1: Hard TP $150 / $150 SL", dict(sl_usd=150, tp_usd=150)),
        ("B2: Hard TP $300 / $300 SL", dict(sl_usd=300, tp_usd=300)),
        ("B3: Hard TP $400 / $300 SL", dict(sl_usd=300, tp_usd=400)),
        ("AB1: TSL $300/$200 + $400 TP cap", dict(sl_usd=300, tp_usd=400, tsl=dict(trigger_usd=300, dist_usd=200, step_usd=50))),
        ("AB2: ADX<20:$200TP | >=20:TSL300/200", dict(sl_usd=300, tp_usd=200, regime_adx=20.0, tsl=dict(trigger_usd=300, dist_usd=200, step_usd=50))),
        ("C1: 1x$100 TP + 1x BE + TSL $150/$100", dict(sl_usd=300, scale_out=dict(tp1_usd_1c=100, be_on_tp1=True, be_offset_usd=0, tsl_1c=dict(trigger_usd=150, dist_usd=100, step_usd=25)))),
        ("C2: 1x$150 TP + 1x BE + TSL $200/$120", dict(sl_usd=300, scale_out=dict(tp1_usd_1c=150, be_on_tp1=True, be_offset_usd=0, tsl_1c=dict(trigger_usd=200, dist_usd=120, step_usd=30)))),
        ("C3: 1x$150 TP + 1x BE (no TSL, Flip)", dict(sl_usd=300, scale_out=dict(tp1_usd_1c=150, be_on_tp1=True, be_offset_usd=0, tsl_1c=None))),
        ("C4: 1x$200 TP + 1x BE (no TSL, Flip)", dict(sl_usd=300, scale_out=dict(tp1_usd_1c=200, be_on_tp1=True, be_offset_usd=0, tsl_1c=None))),
    ]:
        tr = bt.simulate(bars, sigs, "modeA", cfg, decoupled=dec)
        st = bt.summarize(tr)
        out[label][name] = st
        sa = st["sessions"]["Asia"]["net"]
        sl_ = st["sessions"]["London"]["net"]
        sn = st["sessions"]["NY/ETH"]["net"]
        print(f"{name:<40} {st['n']:>4} {st['wr']:>5.1f}% {st['net']:>9.2f} {st['pf']:>5.2f} {st['rr']:>5.2f} {st['mdd']:>8.1f} | {sa:>8.1f} {sl_:>8.1f} {sn:>8.1f}")

json.dump(out, open("reports/mgc1_5m_tsl_vs_tp_300sl_results.json", "w"), indent=2)
print("\nSaved -> reports/mgc1_5m_tsl_vs_tp_300sl_results.json")
