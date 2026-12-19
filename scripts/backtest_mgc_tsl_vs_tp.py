"""
Backtest: MGC1! 5m (2026-10-05 -> 2026-12-19, 15,123 bars)
Compares:
  - Baseline: Hard SL only ($150) + UT Bot V2 exit/reversal
  - Stress Test: $50 Hard TP / $150 Hard SL
  - Approach A: Pure Stepped Auto-TSL (no Hard TP)
  - Approach B: Fixed Hard TP + ~1:1 SL (and $150 SL variants)
  - Approach A+B: Stepped TSL + Hard TP cap, plus ADX-regime switch (ADX < 20 -> Hard TP, ADX >= 20 -> TSL)
  - Approach C: Scale-Out (1x Hard TP + 1x Breakeven + TSL runner)

Faithfully mirrors TradView_UTBot_V2_EarlySign_171226.md (Pine v6).
Position size: 2 contracts MGC ($10/pt each = $20/pt total, tick = 0.1).
Commission: $2.09/side/contract = $4.18 RT/contract ($8.36 RT for 2 contracts).
"""

import json
import math
from datetime import datetime, timezone, timedelta
from collections import defaultdict

SGT = timezone(timedelta(hours=8))
TICK = 0.1
PT_VAL = 10.0          # $10 per point per 1 MGC contract
COMM_PER_SIDE = 2.09   # Verified from live IBKR MGC trade history
TOTAL_QTY = 2
DOLLARS_PER_PT_2X = PT_VAL * TOTAL_QTY  # $20/pt


def round_tick(px, mode="nearest"):
    q = px / TICK
    if mode == "floor":
        return math.floor(q + 1e-9) * TICK
    if mode == "ceil":
        return math.ceil(q - 1e-9) * TICK
    return round(q) * TICK


def calc_rma(vals, length):
    n = len(vals)
    out = [None] * n
    alpha = 1.0 / length
    first_valid = None
    buf = []
    for i, v in enumerate(vals):
        if v is None:
            continue
        if first_valid is None:
            buf.append(v)
            if len(buf) == length:
                out[i] = sum(buf) / length
                first_valid = i
        else:
            out[i] = alpha * v + (1.0 - alpha) * out[i - 1]
    return out


def calc_atr_adx(bars, atr_len, adx_len=14):
    n = len(bars)
    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(n):
        h, l, c = bars[i][2], bars[i][3], bars[i][4]
        if i == 0:
            tr[i] = h - l
        else:
            ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
            tr[i] = max(h - l, abs(h - pc), abs(l - pc))
            up = h - ph
            dn = pl - l
            plus_dm[i] = up if (up > dn and up > 0) else 0.0
            minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
    atr = calc_rma(tr, atr_len)
    tr14 = calc_rma(tr, adx_len)
    pdm = calc_rma(plus_dm, adx_len)
    mdm = calc_rma(minus_dm, adx_len)
    dx = [None] * n
    for i in range(n):
        if tr14[i] and tr14[i] > 0 and pdm[i] is not None and mdm[i] is not None:
            pdi = 100.0 * pdm[i] / tr14[i]
            mdi = 100.0 * mdm[i] / tr14[i]
            s = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / s if s > 0 else 0.0
    adx = calc_rma(dx, adx_len)
    return atr, adx


def calc_ut_stop(src, atr, mult):
    n = len(src)
    stop = [None] * n
    for i in range(n):
        if atr[i] is None:
            continue
        nloss = mult * atr[i]
        if i == 0 or stop[i - 1] is None:
            stop[i] = src[i] - nloss
        else:
            ps = stop[i - 1]
            c, pc = src[i], src[i - 1]
            if c > ps and pc > ps:
                stop[i] = max(ps, c - nloss)
            elif c < ps and pc < ps:
                stop[i] = min(ps, c + nloss)
            elif c > ps:
                stop[i] = c - nloss
            else:
                stop[i] = c + nloss
    return stop


def build_signals(bars, entry_a, exit_a, atr_len, min_adx, early_offset=0.2, early_prox=0.2, early_one_shot=True):
    n = len(bars)
    src = [b[4] for b in bars]  # close (confirmOnClose=true, HA=false matching presets)
    atr, adx = calc_atr_adx(bars, atr_len, 14)
    entry_stop = calc_ut_stop(src, atr, entry_a)
    exit_stop = calc_ut_stop(src, atr, exit_a) if exit_a != entry_a else entry_stop
    early_a = max(0.3, entry_a - early_offset)
    early_stop = calc_ut_stop(src, atr, early_a)

    sigs = {
        "any_buy": [False] * n,
        "any_sell": [False] * n,
        "color_buy": [False] * n,
        "color_sell": [False] * n,
        "exit_long": [False] * n,
        "exit_short": [False] * n,
        "early_buy": [False] * n,
        "early_sell": [False] * n,
        "adx": adx,
        "atr": atr,
    }

    early_fired_side = 0
    prev_zone_buy = False
    prev_zone_sell = False
    early_valid = early_a < entry_a

    for i in range(1, n):
        if entry_stop[i] is None or entry_stop[i - 1] is None or atr[i] is None or atr[i] <= 0:
            continue
        x_up_e = src[i] > entry_stop[i] and src[i - 1] <= entry_stop[i - 1]
        x_dn_e = src[i] < entry_stop[i] and src[i - 1] >= entry_stop[i - 1]
        x_up_x = exit_stop[i] is not None and exit_stop[i - 1] is not None and src[i] > exit_stop[i] and src[i - 1] <= exit_stop[i - 1]
        x_dn_x = exit_stop[i] is not None and exit_stop[i - 1] is not None and src[i] < exit_stop[i] and src[i - 1] >= exit_stop[i - 1]

        adx_ok = min_adx <= 0.0 or (adx[i] is not None and adx[i] >= min_adx)
        if x_up_e:
            sigs["any_buy"][i] = True
            if adx_ok:
                sigs["color_buy"][i] = True
        if x_dn_e:
            sigs["any_sell"][i] = True
            if adx_ok:
                sigs["color_sell"][i] = True
        if x_dn_x:
            sigs["exit_long"][i] = True
        if x_up_x:
            sigs["exit_short"][i] = True

        # Early warning module (Section 2D)
        dist_atr = (src[i] - entry_stop[i]) / atr[i]
        main_bull = src[i] >= entry_stop[i]
        e_bull = early_stop[i] is not None and src[i] > early_stop[i]
        e_bear = early_stop[i] is not None and src[i] < early_stop[i]
        near_ok = abs(dist_atr) <= early_prox
        zone_buy = early_valid and e_bull and near_ok and not main_bull and not x_up_e and not x_dn_e
        zone_sell = early_valid and e_bear and near_ok and main_bull and not x_up_e and not x_dn_e

        if x_up_e or x_dn_e:
            early_fired_side = 0

        eb = zone_buy and not prev_zone_buy and (not early_one_shot or early_fired_side != 1)
        es = zone_sell and not prev_zone_sell and (not early_one_shot or early_fired_side != -1)
        if eb:
            sigs["early_buy"][i] = True
            early_fired_side = 1
        elif es:
            sigs["early_sell"][i] = True
            early_fired_side = -1
        prev_zone_buy = zone_buy
        prev_zone_sell = zone_sell

    return sigs


def get_session(ts):
    h = datetime.fromtimestamp(ts, tz=SGT).hour
    m = datetime.fromtimestamp(ts, tz=SGT).minute
    hm = h * 60 + m
    if 8 * 60 <= hm < 14 * 60 + 30:
        return "Asia"
    if 14 * 60 + 30 <= hm < 21 * 60:
        return "London"
    return "NY/ETH"


def simulate(bars, sigs, mode_key, cfg, decoupled=False):
    """
    cfg fields:
      sl_usd: float (total for 2 contracts)
      tp_usd: float|None (fixed Hard TP for all 2 contracts)
      tsl: None or dict(trigger_usd, dist_usd, step_usd) — USD for active qty
      regime_adx: None or float (if set: when entry ADX < regime_adx use tp_usd only; else use tsl only)
      scale_out: None or dict(tp1_usd_1c, tsl_1c=dict(trigger_usd, dist_usd, step_usd), be_on_tp1=bool, be_offset_usd=float)
    """
    n = len(bars)
    trades = []
    pos = 0          # 0, 1, -1
    qty = 0
    entry = 0.0
    entry_i = -1
    entry_ts = 0
    entry_adx = None
    sl_px = None
    tp_px = None
    tp1_px = None
    tp1_filled = False
    leg1_pnl = 0.0
    high_water = 0.0
    tsl_moves = 0
    active_tsl = None   # resolved TSL config for this trade
    active_tp_usd = None

    def calc_sl_from_usd(e, side, usd, q):
        pts = usd / (PT_VAL * q)
        return round_tick(e - side * pts, "floor" if side == 1 else "ceil")

    def calc_tp_from_usd(e, side, usd, q):
        pts = usd / (PT_VAL * q)
        return round_tick(e + side * pts, "ceil" if side == 1 else "floor")

    def record_trade(exit_ts, exit_px, reason, remaining_qty):
        gross_rem = (exit_px - entry) * pos * PT_VAL * remaining_qty
        comm_rem = COMM_PER_SIDE * 2 * remaining_qty
        net = leg1_pnl + gross_rem - comm_rem
        trades.append({
            "entry_ts": entry_ts,
            "exit_ts": exit_ts,
            "session": get_session(entry_ts),
            "side": pos,
            "entry": entry,
            "exit": exit_px,
            "pnl": net,
            "gross": (leg1_pnl + COMM_PER_SIDE * 2 * (TOTAL_QTY - remaining_qty)) + gross_rem,
            "reason": reason,
            "tp1_filled": tp1_filled,
            "tsl_moves": tsl_moves,
            "adx": entry_adx,
        })

    for i in range(50, n):
        ts, o, h, l, c, _ = bars[i]

        # Signals at bar close
        if mode_key == "modeA":
            ent_buy = sigs["any_buy"][i]
            ent_sell = sigs["any_sell"][i]
            ex_long = sigs["any_sell"][i] or (decoupled and sigs["exit_long"][i])
            ex_short = sigs["any_buy"][i] or (decoupled and sigs["exit_short"][i])
        else:  # modeC: Early + Any replay mode
            ent_buy = sigs["early_buy"][i] or sigs["any_buy"][i]
            ent_sell = sigs["early_sell"][i] or sigs["any_sell"][i]
            ex_long = sigs["early_sell"][i] or sigs["any_sell"][i] or (decoupled and sigs["exit_long"][i])
            ex_short = sigs["early_buy"][i] or sigs["any_buy"][i] or (decoupled and sigs["exit_short"][i])

        # 1. Manage existing position strictly AFTER entry bar
        if pos != 0 and i > entry_i:
            closed = False

            # (a) Conservative: check current resting SL BEFORE updating TSL or checking TP
            if sl_px is not None:
                sl_hit = (l <= sl_px) if pos == 1 else (h >= sl_px)
                if sl_hit:
                    rsn = "TRAILING_SL" if tsl_moves > 0 else ("BE_SL" if tp1_filled else "HARD_SL")
                    record_trade(ts, sl_px, rsn, qty)
                    pos = 0
                    closed = True

            # (b) Scale-out Leg 1 TP check (Approach C)
            if not closed and cfg.get("scale_out") and not tp1_filled and tp1_px is not None:
                tp1_hit = (h >= tp1_px) if pos == 1 else (l <= tp1_px)
                if tp1_hit:
                    so = cfg["scale_out"]
                    g1 = (tp1_px - entry) * pos * PT_VAL * 1
                    leg1_pnl = g1 - COMM_PER_SIDE * 2 * 1
                    tp1_filled = True
                    qty = 1
                    if so.get("be_on_tp1", True):
                        be_off_pts = so.get("be_offset_usd", 0.0) / PT_VAL
                        cand_be = round_tick(entry + pos * be_off_pts, "floor" if pos == 1 else "ceil")
                        if (pos == 1 and cand_be > sl_px) or (pos == -1 and cand_be < sl_px):
                            sl_px = cand_be
                    active_tsl = so.get("tsl_1c")

            # (c) Full Hard TP check (Approach B / A+B)
            if not closed and not cfg.get("scale_out") and tp_px is not None:
                tp_hit = (h >= tp_px) if pos == 1 else (l <= tp_px)
                if tp_hit:
                    record_trade(ts, tp_px, "HARD_TP", qty)
                    pos = 0
                    closed = True

            # (d) Update watermark & stepped TSL at bar close/extremum for NEXT bar
            if not closed and active_tsl is not None:
                if pos == 1:
                    if h > high_water:
                        high_water = h
                else:
                    if l < high_water:
                        high_water = l
                dpp = PT_VAL * qty
                peak_usd = (high_water - entry) * pos * dpp
                if peak_usd >= active_tsl["trigger_usd"]:
                    target_locked_usd = peak_usd - active_tsl["dist_usd"]
                    raw_sl = entry + pos * (target_locked_usd / dpp)
                    cand_sl = round_tick(raw_sl, "floor" if pos == 1 else "ceil")
                    imp_usd = (cand_sl - sl_px) * pos * dpp
                    if imp_usd > 0 and (tsl_moves == 0 or imp_usd >= active_tsl["step_usd"]):
                        # Ensure behind bar close by >= 1 tick (marketable safety)
                        if (pos == 1 and cand_sl < c - TICK) or (pos == -1 and cand_sl > c + TICK):
                            sl_px = cand_sl
                            tsl_moves += 1

            # (e) Signal flip / exit at bar close
            if not closed:
                if (pos == 1 and ex_long) or (pos == -1 and ex_short):
                    record_trade(ts, c, "FLIP", qty)
                    pos = 0

        # 2. Open new position / reversal at bar close
        if ent_buy and pos != 1:
            pos = 1
            qty = TOTAL_QTY
            entry = c
            entry_i = i
            entry_ts = ts
            entry_adx = sigs["adx"][i]
            leg1_pnl = 0.0
            tp1_filled = False
            tsl_moves = 0
            high_water = c
            sl_px = calc_sl_from_usd(entry, 1, cfg["sl_usd"], qty)
            active_tsl = None
            active_tp_usd = None
            tp_px = None
            tp1_px = None
            if cfg.get("scale_out"):
                tp1_px = calc_tp_from_usd(entry, 1, cfg["scale_out"]["tp1_usd_1c"], 1)
                active_tsl = None  # activates after TP1 fills (or optionally before if configured)
            elif cfg.get("regime_adx") is not None:
                if entry_adx is not None and entry_adx < cfg["regime_adx"]:
                    active_tp_usd = cfg["tp_usd"]
                else:
                    active_tsl = cfg["tsl"]
            else:
                active_tp_usd = cfg.get("tp_usd")
                active_tsl = cfg.get("tsl")
            if active_tp_usd:
                tp_px = calc_tp_from_usd(entry, 1, active_tp_usd, qty)

        elif ent_sell and pos != -1:
            pos = -1
            qty = TOTAL_QTY
            entry = c
            entry_i = i
            entry_ts = ts
            entry_adx = sigs["adx"][i]
            leg1_pnl = 0.0
            tp1_filled = False
            tsl_moves = 0
            high_water = c
            sl_px = calc_sl_from_usd(entry, -1, cfg["sl_usd"], qty)
            active_tsl = None
            active_tp_usd = None
            tp_px = None
            tp1_px = None
            if cfg.get("scale_out"):
                tp1_px = calc_tp_from_usd(entry, -1, cfg["scale_out"]["tp1_usd_1c"], 1)
                active_tsl = None
            elif cfg.get("regime_adx") is not None:
                if entry_adx is not None and entry_adx < cfg["regime_adx"]:
                    active_tp_usd = cfg["tp_usd"]
                else:
                    active_tsl = cfg["tsl"]
            else:
                active_tp_usd = cfg.get("tp_usd")
                active_tsl = cfg.get("tsl")
            if active_tp_usd:
                tp_px = calc_tp_from_usd(entry, -1, active_tp_usd, qty)

    return trades


def summarize(trades):
    n = len(trades)
    if n == 0:
        return {"n": 0}
    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    net = sum(pnls)
    gp = sum(wins)
    gl = abs(sum(losses))
    pf = gp / gl if gl > 0 else float("inf")
    aw = gp / len(wins) if wins else 0.0
    al = gl / len(losses) if losses else 0.0
    rr = aw / al if al > 0 else float("inf")
    eq = 0.0
    peak = 0.0
    mdd = 0.0
    for p in pnls:
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
    reasons = defaultdict(int)
    for t in trades:
        reasons[t["reason"]] += 1
    tp1_cnt = sum(1 for t in trades if t["tp1_filled"])
    by_sess = {}
    for s in ["Asia", "London", "NY/ETH"]:
        sp = [t["pnl"] for t in trades if t["session"] == s]
        sw = [p for p in sp if p > 0]
        by_sess[s] = {
            "n": len(sp),
            "net": round(sum(sp), 2),
            "wr": round(len(sw) / len(sp) * 100, 1) if sp else 0.0,
        }
    return {
        "n": n,
        "w": len(wins),
        "l": len(losses),
        "wr": round(len(wins) / n * 100, 1),
        "net": round(net, 2),
        "pf": round(pf, 2) if pf != float("inf") else 999.0,
        "aw": round(aw, 2),
        "al": round(al, 2),
        "rr": round(rr, 2) if rr != float("inf") else 999.0,
        "mdd": round(mdd, 2),
        "exp": round(net / n, 2),
        "tp1_rate": round(tp1_cnt / n * 100, 1),
        "reasons": dict(reasons),
        "sessions": by_sess,
    }


def main():
    raw = json.load(open("reports/mgc1_5m_oct_dec19_2026.json"))
    bars = raw["bars"]
    print(f"Loaded {len(bars)} MGC1! 5m bars")

    presets = [
        ("P3_AsiaCore", dict(entry_a=2.5, exit_a=3.0, atr_len=10, min_adx=0.0, decoupled=True)),
        ("P1_Fast", dict(entry_a=1.7, exit_a=1.7, atr_len=14, min_adx=20.0, decoupled=False)),
    ]

    strategies = [
        ("Baseline ($150 SL, Flip)", dict(sl_usd=150)),
        ("Stress: $50 TP / $150 SL", dict(sl_usd=150, tp_usd=50)),
        ("A1: TSL $100/$75/$20 ($150 SL)", dict(sl_usd=150, tsl=dict(trigger_usd=100, dist_usd=75, step_usd=20))),
        ("A2: TSL $150/$100/$25 ($150 SL)", dict(sl_usd=150, tsl=dict(trigger_usd=150, dist_usd=100, step_usd=25))),
        ("A3: TSL $200/$120/$30 ($150 SL)", dict(sl_usd=150, tsl=dict(trigger_usd=200, dist_usd=120, step_usd=30))),
        ("B1: Hard TP $75 / $75 SL", dict(sl_usd=75, tp_usd=75)),
        ("B2: Hard TP $100 / $100 SL", dict(sl_usd=100, tp_usd=100)),
        ("B3: Hard TP $150 / $150 SL", dict(sl_usd=150, tp_usd=150)),
        ("B4: Hard TP $200 / $150 SL", dict(sl_usd=150, tp_usd=200)),
        ("AB1: TSL $150/$100 + $200 TP cap", dict(sl_usd=150, tp_usd=200, tsl=dict(trigger_usd=150, dist_usd=100, step_usd=25))),
        ("AB2: ADX<20:$100TP | >=20:TSL150/100", dict(sl_usd=150, tp_usd=100, regime_adx=20.0, tsl=dict(trigger_usd=150, dist_usd=100, step_usd=25))),
        ("C1: 1x $50 TP + 1x BE + TSL $75/$50", dict(sl_usd=150, scale_out=dict(tp1_usd_1c=50, be_on_tp1=True, be_offset_usd=0, tsl_1c=dict(trigger_usd=75, dist_usd=50, step_usd=15)))),
        ("C2: 1x $75 TP + 1x BE + TSL $100/$60", dict(sl_usd=150, scale_out=dict(tp1_usd_1c=75, be_on_tp1=True, be_offset_usd=0, tsl_1c=dict(trigger_usd=100, dist_usd=60, step_usd=15)))),
        ("C3: 1x $100 TP + 1x BE + TSL $125/$75", dict(sl_usd=150, scale_out=dict(tp1_usd_1c=100, be_on_tp1=True, be_offset_usd=0, tsl_1c=dict(trigger_usd=125, dist_usd=75, step_usd=20)))),
        ("C4: 1x $50 TP + 1x BE (no TSL, Flip)", dict(sl_usd=150, scale_out=dict(tp1_usd_1c=50, be_on_tp1=True, be_offset_usd=0, tsl_1c=None))),
        ("C5: 1x $75 TP + 1x BE (no TSL, Flip)", dict(sl_usd=150, scale_out=dict(tp1_usd_1c=75, be_on_tp1=True, be_offset_usd=0, tsl_1c=None))),
    ]

    all_results = {}
    for pname, pcfg in presets:
        sigs = build_signals(
            bars,
            entry_a=pcfg["entry_a"],
            exit_a=pcfg["exit_a"],
            atr_len=pcfg["atr_len"],
            min_adx=pcfg["min_adx"],
            early_offset=0.2,
            early_prox=0.2,
            early_one_shot=True,
        )
        for mode_key in ["modeA", "modeC"]:
            label = f"{pname}_{mode_key}"
            all_results[label] = {}
            print(f"\n================ {label} ================")
            print(f"{'Strategy':<38} {'N':>4} {'WR%':>6} {'Net$':>9} {'PF':>5} {'AvgW':>7} {'AvgL':>7} {'R:R':>5} {'MDD$':>8} | {'Asia$':>8} {'Lon$':>8} {'NY$':>8}")
            for sname, scfg in strategies:
                tr = simulate(bars, sigs, mode_key, scfg, decoupled=pcfg["decoupled"])
                st = summarize(tr)
                all_results[label][sname] = st
                sa = st["sessions"]["Asia"]["net"]
                sl_ = st["sessions"]["London"]["net"]
                sn = st["sessions"]["NY/ETH"]["net"]
                print(f"{sname:<38} {st['n']:>4} {st['wr']:>5.1f}% {st['net']:>9.2f} {st['pf']:>5.2f} {st['aw']:>7.1f} {st['al']:>7.1f} {st['rr']:>5.2f} {st['mdd']:>8.1f} | {sa:>8.1f} {sl_:>8.1f} {sn:>8.1f}")

    json.dump(all_results, open("reports/mgc1_5m_tsl_vs_tp_results.json", "w"), indent=2)
    print("\nSaved -> reports/mgc1_5m_tsl_vs_tp_results.json")


if __name__ == "__main__":
    main()
