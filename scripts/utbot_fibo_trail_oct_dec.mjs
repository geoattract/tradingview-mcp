import fs from 'node:fs';

const OCT1_ASIAN_OPEN_TS = 1790805600; // 2026-09-30T22:00:00Z = 2026-10-01 06:00:00 +08:00
const FEE_PER_ENTRY = 2.0;
const SWING_LOOKBACK = 20; // 20-bar rolling swing High/Low Auto-Fibo
const FIBO_COEFFS = [
  -3.618, -2.618, -1.618, -1.272, -1.0, -0.786, -0.618, -0.5, -0.382, -0.236,
  0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.272, 1.618, 2.0, 2.618, 3.618, 4.236,
];

const CONFIGS = [
  // 5m
  { tf: '5m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_5m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 40, overallSL: 245 },
  { tf: '5m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_5m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 75, overallSL: 130 },
  { tf: '5m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_5m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 10, overallSL: 100 },
  { tf: '5m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_5m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 45, overallSL: 115 },
  // 15m
  { tf: '15m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_15m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 110, overallSL: 330 },
  { tf: '15m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_15m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 80, overallSL: 320 },
  { tf: '15m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_15m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 40, overallSL: 220 },
  { tf: '15m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_15m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 10, overallSL: 230 },
  // 30m
  { tf: '30m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_30m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 90, overallSL: 90 },
  { tf: '30m', sym: 'MGC1!', mult: 10, file: 'reports/tv_max_MGC1_30m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 90, overallSL: 90 },
  { tf: '30m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_30m.json', preset: 'P1', a: 1.7, c: 14, ftmoSL: 90, overallSL: 210 },
  { tf: '30m', sym: 'MNQ1!', mult: 2, file: 'reports/tv_max_MNQ1_30m.json', preset: 'P2', a: 2.0, c: 14, ftmoSL: 60, overallSL: 210 },
];

function getMonthKeySGT(ts) {
  const d = new Date((ts + 8 * 3600) * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, '0');
  return `${y}-${m}`;
}

function getFuturesDayKey(ts) {
  // CME/Globex day rolls at 18:00 America/New_York (22:00 UTC in Oct EDT, 23:00 UTC in Nov-Dec EST)
  // Using SGT - 6h (shifts 06:00 SGT -> 00:00) aligns cleanly with Asian session open
  const d = new Date((ts + 2 * 3600) * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, '0');
  const day = String(d.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function computeUTBotSignals(bars, a, c = 14) {
  const n = bars.length;
  const tr = new Array(n).fill(0);
  const atr = new Array(n).fill(null);
  const stopLine = new Array(n).fill(null);
  const rawBuy = new Array(n).fill(false);
  const rawSell = new Array(n).fill(false);

  let trSum = 0;
  for (let i = 0; i < n; i++) {
    const b = bars[i];
    if (i === 0) {
      tr[i] = b.high - b.low;
    } else {
      const pc = bars[i - 1].close;
      tr[i] = Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
    }
    if (i < c) {
      trSum += tr[i];
      if (i === c - 1) atr[i] = trSum / c;
    } else {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
    }

    if (atr[i] !== null) {
      const nLoss = a * atr[i];
      const prevS = i > 0 ? stopLine[i - 1] : null;
      if (prevS === null) {
        stopLine[i] = b.close - nLoss;
      } else {
        const pc = bars[i - 1].close;
        let s;
        if (b.close > prevS && pc > prevS) s = Math.max(prevS, b.close - nLoss);
        else if (b.close < prevS && pc < prevS) s = Math.min(prevS, b.close + nLoss);
        else if (b.close > prevS) s = b.close - nLoss;
        else s = b.close + nLoss;
        stopLine[i] = s;
        rawBuy[i] = pc <= prevS && b.close > s;
        rawSell[i] = pc >= prevS && b.close < s;
      }
    }
  }
  return { rawBuy, rawSell };
}

function buildSwingFiboLevels(bars, idx, lookback = SWING_LOOKBACK) {
  const start = Math.max(0, idx - lookback + 1);
  let hi = -Infinity;
  let lo = Infinity;
  for (let j = start; j <= idx; j++) {
    if (bars[j].high > hi) hi = bars[j].high;
    if (bars[j].low < lo) lo = bars[j].low;
  }
  const range = hi - lo;
  if (range <= 0) return null;
  return FIBO_COEFFS.map((coef) => lo + coef * range);
}

function simulate(bars, signals, mult, slUsd, useFiboTrail) {
  const { rawBuy, rawSell } = signals;
  const n = bars.length;

  let pos = null;
  // pos = { side, entryPrice, entryBar, activeSL, fiboLevels, curK, trailed }
  const trades = [];

  const openPosition = (side, barIdx) => {
    const close = bars[barIdx].close;
    const hardSL =
      slUsd > 0
        ? side === 'LONG'
          ? close - slUsd / mult
          : close + slUsd / mult
        : side === 'LONG'
          ? -Infinity
          : Infinity;

    let fiboLevels = null;
    let curK = -1;
    if (useFiboTrail) {
      fiboLevels = buildSwingFiboLevels(bars, barIdx, SWING_LOOKBACK);
      if (fiboLevels) {
        if (side === 'LONG') {
          // Find largest k such that fiboLevels[k] <= close
          curK = 0;
          for (let k = 0; k < fiboLevels.length; k++) {
            if (fiboLevels[k] <= close) curK = k;
            else break;
          }
        } else {
          // Find smallest k such that fiboLevels[k] >= close
          curK = fiboLevels.length - 1;
          for (let k = fiboLevels.length - 1; k >= 0; k--) {
            if (fiboLevels[k] >= close) curK = k;
            else break;
          }
        }
      }
    }

    pos = {
      side,
      entryPrice: close,
      entryBar: barIdx,
      activeSL: hardSL,
      hardSL,
      fiboLevels,
      curK,
      trailed: false,
    };
  };

  for (let i = 14; i < n; i++) {
    const b = bars[i];
    if (b.time < OCT1_ASIAN_OPEN_TS) continue;

    let stoppedOutSide = null;

    // 1. Check intrabar SL / Trailing SL strictly after entry bar
    if (pos !== null && i > pos.entryBar) {
      if (pos.side === 'LONG' && b.low <= pos.activeSL) {
        const net = (pos.activeSL - pos.entryPrice) * mult - FEE_PER_ENTRY;
        trades.push({
          exitTime: b.time,
          net,
          reason: pos.trailed ? 'FIBO_TRAIL' : 'SL',
        });
        stoppedOutSide = 'LONG';
        pos = null;
      } else if (pos.side === 'SHORT' && b.high >= pos.activeSL) {
        const net = (pos.entryPrice - pos.activeSL) * mult - FEE_PER_ENTRY;
        trades.push({
          exitTime: b.time,
          net,
          reason: pos.trailed ? 'FIBO_TRAIL' : 'SL',
        });
        stoppedOutSide = 'SHORT';
        pos = null;
      }
    }

    // 2. Check bar-close UT Bot signal
    const sig = rawBuy[i] ? 'LONG' : rawSell[i] ? 'SHORT' : null;
    if (sig !== null) {
      if (pos !== null) {
        if (sig !== pos.side) {
          const gross =
            pos.side === 'LONG'
              ? (b.close - pos.entryPrice) * mult
              : (pos.entryPrice - b.close) * mult;
          trades.push({
            exitTime: b.time,
            net: gross - FEE_PER_ENTRY,
            reason: 'SIGNAL',
          });
          openPosition(sig, i);
        }
      } else {
        if (sig !== stoppedOutSide) {
          openPosition(sig, i);
        }
      }
    }

    // 3. If still in position after bar close, ratchet 1-Fibo-space trailing SL on close
    if (useFiboTrail && pos !== null && i > pos.entryBar && pos.fiboLevels) {
      const lvls = pos.fiboLevels;
      if (pos.side === 'LONG') {
        while (pos.curK + 1 < lvls.length && b.close > lvls[pos.curK + 1]) {
          const newSL = lvls[pos.curK];
          if (newSL > pos.activeSL) {
            pos.activeSL = newSL;
            pos.trailed = true;
          }
          pos.curK++;
        }
      } else {
        while (pos.curK - 1 >= 0 && b.close < lvls[pos.curK - 1]) {
          const newSL = lvls[pos.curK];
          if (newSL < pos.activeSL) {
            pos.activeSL = newSL;
            pos.trailed = true;
          }
          pos.curK--;
        }
      }
    }
  }

  // Metrics
  let netPnl = 0;
  let wins = 0;
  let losses = 0;
  let winSum = 0;
  let lossSum = 0;
  let cum = 0;
  let peak = 0;
  let maxDD = 0;
  let trailExits = 0;
  let slExits = 0;
  let sigExits = 0;

  const monthlyPnl = { '2026-10': 0, '2026-11': 0, '2026-12': 0 };
  const monthlyEq = {};
  const dailyEq = {};

  for (const t of trades) {
    netPnl += t.net;
    if (t.net > 0) {
      wins++;
      winSum += t.net;
    } else {
      losses++;
      lossSum += t.net;
    }
    if (t.reason === 'FIBO_TRAIL') trailExits++;
    else if (t.reason === 'SL') slExits++;
    else sigExits++;

    cum += t.net;
    if (cum > peak) peak = cum;
    if (peak - cum > maxDD) maxDD = peak - cum;

    const mk = getMonthKeySGT(t.exitTime);
    if (monthlyPnl[mk] === undefined) monthlyPnl[mk] = 0;
    monthlyPnl[mk] += t.net;

    if (!monthlyEq[mk]) monthlyEq[mk] = { cur: 0, peak: 0, dd: 0 };
    monthlyEq[mk].cur += t.net;
    if (monthlyEq[mk].cur > monthlyEq[mk].peak) monthlyEq[mk].peak = monthlyEq[mk].cur;
    if (monthlyEq[mk].peak - monthlyEq[mk].cur > monthlyEq[mk].dd) {
      monthlyEq[mk].dd = monthlyEq[mk].peak - monthlyEq[mk].cur;
    }

    const dk = getFuturesDayKey(t.exitTime);
    if (!dailyEq[dk]) dailyEq[dk] = { cur: 0, peak: 0, dd: 0 };
    dailyEq[dk].cur += t.net;
    if (dailyEq[dk].cur > dailyEq[dk].peak) dailyEq[dk].peak = dailyEq[dk].cur;
    if (dailyEq[dk].peak - dailyEq[dk].cur > dailyEq[dk].dd) {
      dailyEq[dk].dd = dailyEq[dk].peak - dailyEq[dk].cur;
    }
  }

  let maxMonthlyDD = 0;
  for (const v of Object.values(monthlyEq)) {
    if (v.dd > maxMonthlyDD) maxMonthlyDD = v.dd;
  }
  let maxDailyDD = 0;
  for (const v of Object.values(dailyEq)) {
    const d = Math.max(v.dd, v.cur < 0 ? -v.cur : 0);
    if (d > maxDailyDD) maxDailyDD = d;
  }

  const r2 = (x) => Math.round(x * 100) / 100;
  const pf = lossSum < 0 ? r2(winSum / Math.abs(lossSum)) : winSum > 0 ? 999 : 0;
  const wr = trades.length > 0 ? r2((wins / trades.length) * 100) : 0;
  const ftmoPass = maxDailyDD < 1000 && maxMonthlyDD < 3000 && maxDD < 3000;

  return {
    slUsd,
    useFiboTrail,
    netPnl: r2(netPnl),
    oct: r2(monthlyPnl['2026-10'] || 0),
    nov: r2(monthlyPnl['2026-11'] || 0),
    dec: r2(monthlyPnl['2026-12'] || 0),
    trades: trades.length,
    wr,
    pf,
    maxDD: r2(maxDD),
    monthlyDD: r2(maxMonthlyDD),
    dailyDD: r2(maxDailyDD),
    ftmoPass,
    exits: { trail: trailExits, sl: slExits, sig: sigExits },
  };
}

const cache = {};
const results = [];

for (const cfg of CONFIGS) {
  if (!cache[cfg.file]) {
    cache[cfg.file] = JSON.parse(fs.readFileSync(cfg.file, 'utf8')).bars;
  }
  const bars = cache[cfg.file];
  const signals = computeUTBotSignals(bars, cfg.a, cfg.c);

  const baseFtmo = simulate(bars, signals, cfg.mult, cfg.ftmoSL, false);
  const trailFtmo = simulate(bars, signals, cfg.mult, cfg.ftmoSL, true);
  const baseOverall = simulate(bars, signals, cfg.mult, cfg.overallSL, false);
  const trailOverall = simulate(bars, signals, cfg.mult, cfg.overallSL, true);

  // Also test pure Fibo Trail with $0 initial SL vs $100 SL vs best FTMO SL with Fibo Trail
  let bestFiboFtmo = null;
  const slGrid = [0, 40, 50, 60, 75, 80, 90, 100, 110, 120, 130, 150, 200, 250, 300, 330];
  for (const sl of slGrid) {
    const res = simulate(bars, signals, cfg.mult, sl, true);
    if (res.ftmoPass) {
      if (!bestFiboFtmo || res.netPnl > bestFiboFtmo.netPnl) {
        bestFiboFtmo = res;
      }
    }
  }

  results.push({
    tf: cfg.tf,
    sym: cfg.sym,
    preset: cfg.preset,
    ftmoSL: cfg.ftmoSL,
    overallSL: cfg.overallSL,
    baseFtmo,
    trailFtmo,
    baseOverall,
    trailOverall,
    bestFiboFtmo,
  });
}

fs.writeFileSync('reports/utbot_fibo_trail_oct_dec.json', JSON.stringify(results, null, 2));

console.log('=== FTMO SL: FIXED vs 1-FIBO-SPACE TRAIL ===');
for (const r of results) {
  const diff = (r.trailFtmo.netPnl - r.baseFtmo.netPnl).toFixed(2);
  console.log(
    `${r.sym} ${r.tf.padEnd(3)} ${r.preset} (SL=$${r.ftmoSL}) | ` +
    `Fixed: $${r.baseFtmo.netPnl} (PF ${r.baseFtmo.pf}, WR ${r.baseFtmo.wr}%, DD $${r.baseFtmo.maxDD}, DayDD $${r.baseFtmo.dailyDD}) | ` +
    `FiboTrail: $${r.trailFtmo.netPnl} (PF ${r.trailFtmo.pf}, WR ${r.trailFtmo.wr}%, DD $${r.trailFtmo.maxDD}, DayDD $${r.trailFtmo.dailyDD}, Pass:${r.trailFtmo.ftmoPass}) | ` +
    `Delta: ${diff >= 0 ? '+' : ''}$${diff} | TrailExits:${r.trailFtmo.exits.trail}`
  );
}

console.log('\n=== BEST OVERALL SL: FIXED vs 1-FIBO-SPACE TRAIL ===');
for (const r of results) {
  const diff = (r.trailOverall.netPnl - r.baseOverall.netPnl).toFixed(2);
  console.log(
    `${r.sym} ${r.tf.padEnd(3)} ${r.preset} (SL=$${r.overallSL}) | ` +
    `Fixed: $${r.baseOverall.netPnl} (PF ${r.baseOverall.pf}, DD $${r.baseOverall.maxDD}, DayDD $${r.baseOverall.dailyDD}, Pass:${r.baseOverall.ftmoPass}) | ` +
    `FiboTrail: $${r.trailOverall.netPnl} (PF ${r.trailOverall.pf}, DD $${r.trailOverall.maxDD}, DayDD $${r.trailOverall.dailyDD}, Pass:${r.trailOverall.ftmoPass}) | ` +
    `Delta: ${diff >= 0 ? '+' : ''}$${diff}`
  );
}

console.log('\n=== BEST FTMO-COMPLIANT SL WITH 1-FIBO-SPACE TRAIL ===');
for (const r of results) {
  const b = r.bestFiboFtmo;
  if (b) {
    console.log(
      `${r.sym} ${r.tf.padEnd(3)} ${r.preset} | BestFiboFTMO SL=$${b.slUsd} | Net: $${b.netPnl} (Oct $${b.oct}, Nov $${b.nov}, Dec $${b.dec}) | WR ${b.wr}% | PF ${b.pf} | MaxDD $${b.maxDD} | DayDD $${b.dailyDD}`
    );
  } else {
    console.log(`${r.sym} ${r.tf.padEnd(3)} ${r.preset} | None passed FTMO`);
  }
}
