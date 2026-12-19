import fs from 'node:fs';

// =========================================================================
// Independent Node.js Verifier & Stability Auditor (Agent 2)
// Exact Pine v6 parity with TradView_UTBot_V1_081226.md (lines 75-175)
// =========================================================================

const START_TS  = Math.floor(Date.UTC(2026, 9, 9, 16, 0, 0) / 1000);   // 2026-10-10 00:00:00 SGT
const H2_TS     = Math.floor(Date.UTC(2026, 10, 12, 16, 0, 0) / 1000); // 2026-11-13 00:00:00 SGT
const CUTOFF_TS = Math.floor(Date.UTC(2026, 11, 15, 14, 0, 0) / 1000); // 2026-12-15 22:00:00 SGT

const HARD_SL_USD = 200.0;
const COMM_RT     = 5.0;

const INSTRUMENTS = [
  { name: 'MGC1!', file: 'reports/bars_mgc_5m_oct_dec26.json', ptVal: 10.0 },
  { name: 'MNQ1!', file: 'reports/bars_mnq_5m_oct_dec26.json', ptVal: 2.0 },
];

const TIMEFRAMES = [
  { label: '5m',  sec: 300 },
  { label: '15m', sec: 900 },
];

function load5m(path) {
  const raw = JSON.parse(fs.readFileSync(path, 'utf8'));
  let bars = raw
    .map(b => Array.isArray(b)
      ? { t: Math.trunc(b[0]), o: +b[1], h: +b[2], l: +b[3], c: +b[4] }
      : { t: Math.trunc(b.time), o: +b.open, h: +b.high, l: +b.low, c: +b.close })
    .sort((a, b) => a.t - b.t);
  if (bars.length && bars[bars.length - 1].t >= CUTOFF_TS) {
    bars = bars.slice(0, -1);
  }
  return bars;
}

function resample(bars5m, sec) {
  if (sec === 300) return bars5m;
  const map = new Map();
  for (const b of bars5m) {
    const k = Math.floor(b.t / sec) * sec;
    if (!map.has(k)) {
      map.set(k, { t: k, o: b.o, h: b.h, l: b.l, c: b.c });
    } else {
      const r = map.get(k);
      if (b.h > r.h) r.h = b.h;
      if (b.l < r.l) r.l = b.l;
      r.c = b.c;
    }
  }
  return Array.from(map.values());
}

function wilderAtr(bars, len) {
  const n = bars.length;
  const tr = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    if (i === 0) {
      tr[i] = bars[i].h - bars[i].l;
    } else {
      const pc = bars[i - 1].c;
      tr[i] = Math.max(
        bars[i].h - bars[i].l,
        Math.abs(bars[i].h - pc),
        Math.abs(bars[i].l - pc),
      );
    }
  }
  const atr = new Array(n).fill(null);
  if (n >= len) {
    let s = 0;
    for (let i = 0; i < len; i++) s += tr[i];
    s /= len;
    atr[len - 1] = s;
    for (let i = len; i < n; i++) {
      s = (s * (len - 1) + tr[i]) / len;
      atr[i] = s;
    }
  }
  return atr;
}

// Exact Pine v6 ta.dmi(14, 14) -> returns adx array
function wilderAdx(bars, diLen = 14, adxSmooth = 14) {
  const n = bars.length;
  const tr = new Array(n).fill(null);
  const plusDM = new Array(n).fill(null);
  const minusDM = new Array(n).fill(null);

  for (let i = 1; i < n; i++) {
    const up = bars[i].h - bars[i - 1].h;
    const down = bars[i - 1].l - bars[i].l;
    plusDM[i] = (up > down && up > 0) ? up : 0;
    minusDM[i] = (down > up && down > 0) ? down : 0;
    const pc = bars[i - 1].c;
    tr[i] = Math.max(
      bars[i].h - bars[i].l,
      Math.abs(bars[i].h - pc),
      Math.abs(bars[i].l - pc),
    );
  }

  function rma(arr, len) {
    const out = new Array(n).fill(null);
    let count = 0;
    let sum = 0;
    let prev = null;
    for (let i = 0; i < n; i++) {
      const v = arr[i];
      if (v === null) continue;
      if (prev === null) {
        sum += v;
        count++;
        if (count === len) {
          prev = sum / len;
          out[i] = prev;
        }
      } else {
        prev = (prev * (len - 1) + v) / len;
        out[i] = prev;
      }
    }
    return out;
  }

  const trRma = rma(tr, diLen);
  const pRma = rma(plusDM, diLen);
  const mRma = rma(minusDM, diLen);

  const dx = new Array(n).fill(null);
  for (let i = 0; i < n; i++) {
    if (trRma[i] === null || pRma[i] === null || mRma[i] === null) continue;
    const plus = trRma[i] === 0 ? 0 : (100 * pRma[i] / trRma[i]);
    const minus = trRma[i] === 0 ? 0 : (100 * mRma[i] / trRma[i]);
    const denom = plus + minus;
    dx[i] = 100 * Math.abs(plus - minus) / (denom === 0 ? 1 : denom);
  }

  return rma(dx, adxSmooth);
}

function buildTrailingStop(srcArr, atrArr, mult) {
  const n = srcArr.length;
  const stop = new Array(n).fill(null);
  for (let i = 0; i < n; i++) {
    if (atrArr[i] === null) continue;
    const nl = mult * atrArr[i];
    const src = srcArr[i];
    if (i === 0 || stop[i - 1] === null) {
      stop[i] = src - nl;
    } else {
      const ps = stop[i - 1];
      const pc = srcArr[i - 1];
      if (src > ps && pc > ps) stop[i] = Math.max(ps, src - nl);
      else if (src < ps && pc < ps) stop[i] = Math.min(ps, src + nl);
      else if (src > ps) stop[i] = src - nl;
      else stop[i] = src + nl;
    }
  }
  return stop;
}

// Session classification in SGT (UTC+8)
// Asia:   08:00 - 15:00 SGT [480, 900)
// London: 15:00 - 21:30 SGT [900, 1290)
// US:     21:30 - 05:00 SGT [1290, 1440) U [0, 300)
function getSessionSGT(tsSec) {
  const sgtSec = ((tsSec + 8 * 3600) % 86400 + 86400) % 86400;
  const mins = Math.floor(sgtSec / 60);
  if (mins >= 480 && mins < 900) return 'Asia';
  if (mins >= 900 && mins < 1290) return 'London';
  if (mins >= 1290 || mins < 300) return 'US';
  return 'Other'; // 05:00-08:00 SGT maintenance/pre-Asia
}

function summarizeTrades(trades) {
  let count = 0, wins = 0, gross = 0, net = 0, slHits = 0;
  let grossWin = 0, grossLoss = 0;
  let equity = 0, peak = 0, maxDd = 0;
  for (const tr of trades) {
    count++;
    gross += tr.gross;
    net += tr.net;
    if (tr.net > 0) { wins++; grossWin += tr.net; }
    else { grossLoss += Math.abs(tr.net); }
    if (tr.hitSl) slHits++;
    equity += tr.net;
    if (equity > peak) peak = equity;
    const dd = peak - equity;
    if (dd > maxDd) maxDd = dd;
  }
  const pf = grossLoss > 0 ? +(grossWin / grossLoss).toFixed(2) : (grossWin > 0 ? 999 : 0);
  const wr = count > 0 ? +(100 * wins / count).toFixed(1) : 0;
  return {
    trades: count,
    wins,
    wr,
    pf,
    gross: +gross.toFixed(2),
    net: +net.toFixed(2),
    sl_hits: slHits,
    max_dd: +maxDd.toFixed(2),
  };
}

function runBacktest(bars, ptVal, cfg, cache) {
  const { a, c, exitA = a, adxMin = 0, srcMode = 'close' } = cfg;
  const n = bars.length;

  let atr = cache.atr.get(c);
  if (!atr) {
    atr = wilderAtr(bars, c);
    cache.atr.set(c, atr);
  }
  const srcArr = srcMode === 'ohlc4' ? cache.ohlc4 : cache.close;
  const adxArr = adxMin > 0 ? cache.adx : null;

  const entryStop = buildTrailingStop(srcArr, atr, a);
  const exitStop = (exitA === a) ? entryStop : buildTrailingStop(srcArr, atr, exitA);

  const slPts = HARD_SL_USD / ptVal;
  let pos = 0;
  let entryPx = 0;
  let entryBar = -1;
  let entryTs = 0;

  const trades = [];
  const signals = []; // confirmed entry signals (buySig / sellSig) inside window

  for (let i = 1; i < n; i++) {
    const b = bars[i];
    if (b.t < START_TS) continue;
    if (entryStop[i] === null || entryStop[i - 1] === null) continue;
    if (exitStop[i] === null || exitStop[i - 1] === null) continue;

    const sCurr = srcArr[i];
    const sPrev = srcArr[i - 1];

    const xUpEntry = sCurr > entryStop[i] && sPrev <= entryStop[i - 1];
    const xDnEntry = sCurr < entryStop[i] && sPrev >= entryStop[i - 1];
    const xUpExit  = sCurr > exitStop[i]  && sPrev <= exitStop[i - 1];
    const xDnExit  = sCurr < exitStop[i]  && sPrev >= exitStop[i - 1];

    const adxOk = adxMin <= 0 || (adxArr[i] !== null && adxArr[i] >= adxMin);
    const buySig = xUpEntry && adxOk;
    const sellSig = xDnEntry && adxOk;

    if (buySig) signals.push({ bar: i, ts: b.t, dir: 1, close: b.c });
    else if (sellSig) signals.push({ bar: i, ts: b.t, dir: -1, close: b.c });

    // Exit logic (hard SL on real high/low, exit signal on exitStop)
    if (pos === 1 && i > entryBar) {
      const hitSl = b.l <= entryPx - slPts;
      if (hitSl || xDnExit) {
        const ex = hitSl ? entryPx - slPts : b.c;
        const g = (ex - entryPx) * ptVal;
        trades.push({
          dir: 1, entryBar, exitBar: i, entryTs, exitTs: b.t,
          entryPx, exitPx: ex, gross: g, net: g - COMM_RT, hitSl,
          session: getSessionSGT(entryTs),
          half: entryTs < H2_TS ? 'H1' : 'H2',
        });
        pos = 0;
      }
    } else if (pos === -1 && i > entryBar) {
      const hitSl = b.h >= entryPx + slPts;
      if (hitSl || xUpExit) {
        const ex = hitSl ? entryPx + slPts : b.c;
        const g = (entryPx - ex) * ptVal;
        trades.push({
          dir: -1, entryBar, exitBar: i, entryTs, exitTs: b.t,
          entryPx, exitPx: ex, gross: g, net: g - COMM_RT, hitSl,
          session: getSessionSGT(entryTs),
          half: entryTs < H2_TS ? 'H1' : 'H2',
        });
        pos = 0;
      }
    }

    // Entry logic: enter when flat (for standard flip, exit above just flattened pos -> 0)
    if (pos === 0) {
      if (buySig) {
        pos = 1; entryPx = b.c; entryBar = i; entryTs = b.t;
      } else if (sellSig) {
        pos = -1; entryPx = b.c; entryBar = i; entryTs = b.t;
      }
    }
  }

  return { trades, signals };
}

// Lead-time distribution of candidate signals vs Preset 3 baseline signals
function computeLeadTime(baseSignals, candSignals) {
  const nBase = baseSignals.length;
  if (nBase === 0) {
    return {
      base_signals: 0, cand_signals: candSignals.length,
      pct_0: 0, pct_1: 0, pct_2: 0, pct_3plus: 0, pct_later_or_missed: 0,
      avg_bars_earlier: 0, avg_bars_earlier_gt0: 0,
    };
  }

  // Index candidate signals by bar
  let c0 = 0, c1 = 0, c2 = 0, c3p = 0, cMiss = 0;
  let sumLeadMatched = 0, cntMatched = 0;
  let sumLeadGt0 = 0, cntGt0 = 0;

  // Pointer into candSignals for O(N) scan
  for (let bi = 0; bi < nBase; bi++) {
    const bs = baseSignals[bi];
    const prevBaseBar = bi > 0 ? baseSignals[bi - 1].bar : -1;

    // Find the last candidate signal at bar <= bs.bar and > prevBaseBar
    let lastSig = null;
    for (let ci = candSignals.length - 1; ci >= 0; ci--) {
      const cs = candSignals[ci];
      if (cs.bar > bs.bar) continue;
      if (cs.bar <= prevBaseBar) break;
      lastSig = cs;
      break;
    }

    if (lastSig && lastSig.dir === bs.dir) {
      const lead = bs.bar - lastSig.bar;
      sumLeadMatched += lead;
      cntMatched++;
      if (lead === 0) c0++;
      else if (lead === 1) { c1++; sumLeadGt0 += lead; cntGt0++; }
      else if (lead === 2) { c2++; sumLeadGt0 += lead; cntGt0++; }
      else { c3p++; sumLeadGt0 += lead; cntGt0++; }
    } else {
      cMiss++;
    }
  }

  return {
    base_signals: nBase,
    cand_signals: candSignals.length,
    cnt_0: c0,
    cnt_1: c1,
    cnt_2: c2,
    cnt_3plus: c3p,
    cnt_later_or_missed: cMiss,
    pct_0: +(100 * c0 / nBase).toFixed(1),
    pct_1: +(100 * c1 / nBase).toFixed(1),
    pct_2: +(100 * c2 / nBase).toFixed(1),
    pct_3plus: +(100 * c3p / nBase).toFixed(1),
    pct_later_or_missed: +(100 * cMiss / nBase).toFixed(1),
    avg_bars_earlier: cntMatched > 0 ? +(sumLeadMatched / cntMatched).toFixed(2) : 0,
    avg_bars_earlier_gt0: cntGt0 > 0 ? +(sumLeadGt0 / cntGt0).toFixed(2) : 0,
  };
}

// Trade-by-trade entry improvement audit vs Preset 3 baseline
function auditEntryImprovement(baseTrades, candTrades, ptVal) {
  const matchedCandIdx = new Set();
  const earlierPairs = [];
  const sameBarPairs = [];
  let unmatchedBase = 0;

  for (let bi = 0; bi < baseTrades.length; bi++) {
    const bt = baseTrades[bi];
    const prevBaseEntryBar = bi > 0 ? baseTrades[bi - 1].entryBar : -1;

    // Find last candidate trade entered at entryBar <= bt.entryBar and > prevBaseEntryBar
    let foundIdx = -1;
    for (let ci = candTrades.length - 1; ci >= 0; ci--) {
      const ct = candTrades[ci];
      if (ct.entryBar > bt.entryBar) continue;
      if (ct.entryBar <= prevBaseEntryBar) break;
      if (ct.dir === bt.dir) foundIdx = ci;
      break;
    }

    if (foundIdx !== -1 && !matchedCandIdx.has(foundIdx)) {
      matchedCandIdx.add(foundIdx);
      const ct = candTrades[foundIdx];
      const lead = bt.entryBar - ct.entryBar;
      const impPts = bt.dir === 1 ? (bt.entryPx - ct.entryPx) : (ct.entryPx - bt.entryPx);
      const impUsd = impPts * ptVal;
      const pair = { lead, impPts, impUsd, baseNet: bt.net, candNet: ct.net, netDiff: ct.net - bt.net };
      if (lead >= 1) earlierPairs.push(pair);
      else sameBarPairs.push(pair);
    } else {
      unmatchedBase++;
    }
  }

  const extraTrades = [];
  for (let ci = 0; ci < candTrades.length; ci++) {
    if (!matchedCandIdx.has(ci)) extraTrades.push(candTrades[ci]);
  }

  const nEarlier = earlierPairs.length;
  const avgImpPts = nEarlier > 0 ? +(earlierPairs.reduce((s, p) => s + p.impPts, 0) / nEarlier).toFixed(2) : 0;
  const avgImpUsd = nEarlier > 0 ? +(earlierPairs.reduce((s, p) => s + p.impUsd, 0) / nEarlier).toFixed(2) : 0;
  const totalImpUsd = +(earlierPairs.reduce((s, p) => s + p.impUsd, 0)).toFixed(2);
  const earlierRealizedNetDiff = +(earlierPairs.reduce((s, p) => s + p.netDiff, 0)).toFixed(2);
  const sameBarRealizedNetDiff = +(sameBarPairs.reduce((s, p) => s + p.netDiff, 0)).toFixed(2);

  const extraSum = summarizeTrades(extraTrades);

  return {
    base_trades: baseTrades.length,
    cand_trades: candTrades.length,
    matched_earlier_count: nEarlier,
    matched_same_bar_count: sameBarPairs.length,
    unmatched_base_count: unmatchedBase,
    avg_entry_improvement_pts: avgImpPts,
    avg_entry_improvement_usd: avgImpUsd,
    total_entry_improvement_usd: totalImpUsd,
    earlier_matched_realized_net_diff: earlierRealizedNetDiff,
    same_bar_matched_realized_net_diff: sameBarRealizedNetDiff,
    extra_whipsaw_trades: extraTrades.length,
    extra_whipsaw_net_pnl: extraSum.net,
    extra_whipsaw_avg_net: extraTrades.length > 0 ? +(extraSum.net / extraTrades.length).toFixed(2) : 0,
    extra_whipsaw_wr: extraSum.wr,
    extra_whipsaw_sl_hits: extraSum.sl_hits,
  };
}

function buildConfigs() {
  const cfgs = [];
  // 1. Main grid: a x c (ADX=0, close, standard flip)
  const aVals = [1.0, 1.2, 1.4, 1.5, 1.7, 2.0, 2.2, 2.5];
  const cVals = [5, 7, 10, 14];
  for (const c of cVals) {
    for (const a of aVals) {
      const isBase = (a === 2.5 && c === 10);
      cfgs.push({
        id: isBase ? 'P3_BASE_a2.5_c10' : `GRID_a${a}_c${c}`,
        group: isBase ? 'baseline' : 'grid',
        a, c, exitA: a, adxMin: 0, srcMode: 'close',
      });
    }
  }
  // 2. Preset 3 decoupled exit (a=2.5, c=10, exitA=3.0)
  cfgs.push({
    id: 'P3_DECOUPLED_a2.5_ex3.0_c10',
    group: 'baseline_decoupled',
    a: 2.5, c: 10, exitA: 3.0, adxMin: 0, srcMode: 'close',
  });
  // 3. src = ohlc4 for a in [1.7, 2.0, 2.5], c=10
  for (const a of [1.7, 2.0, 2.5]) {
    cfgs.push({
      id: `OHLC4_a${a}_c10`,
      group: 'ohlc4',
      a, c: 10, exitA: a, adxMin: 0, srcMode: 'ohlc4',
    });
  }
  // 4. ADX >= 20 for a in [1.5, 1.7, 2.0], c in [10, 14]
  for (const c of [10, 14]) {
    for (const a of [1.5, 1.7, 2.0]) {
      cfgs.push({
        id: `ADX20_a${a}_c${c}`,
        group: 'adx20',
        a, c, exitA: a, adxMin: 20, srcMode: 'close',
      });
    }
  }
  return cfgs;
}

const CONFIGS = buildConfigs();
const output = {
  meta: {
    start_ts: START_TS,
    h2_ts: H2_TS,
    cutoff_ts: CUTOFF_TS,
    hard_sl_usd: HARD_SL_USD,
    comm_rt: COMM_RT,
    total_configs: CONFIGS.length,
    sessions_sgt: {
      Asia: '08:00-15:00 SGT',
      London: '15:00-21:30 SGT',
      US: '21:30-05:00 SGT',
    },
  },
  results: {},
  top_audits: {},
};

for (const inst of INSTRUMENTS) {
  const bars5m = load5m(inst.file);
  output.results[inst.name] = {};
  output.top_audits[inst.name] = {};

  for (const tf of TIMEFRAMES) {
    const bars = resample(bars5m, tf.sec);
    const cache = {
      atr: new Map(),
      close: bars.map(b => b.c),
      ohlc4: bars.map(b => (b.o + b.h + b.l + b.c) / 4),
      adx: wilderAdx(bars, 14, 14),
    };

    // Run baseline first
    const baseCfg = CONFIGS.find(x => x.id === 'P3_BASE_a2.5_c10');
    const baseRun = runBacktest(bars, inst.ptVal, baseCfg, cache);

    const tfMap = {};
    const runsById = new Map();

    for (const cfg of CONFIGS) {
      const run = (cfg.id === 'P3_BASE_a2.5_c10') ? baseRun : runBacktest(bars, inst.ptVal, cfg, cache);
      runsById.set(cfg.id, run);

      const allSum = summarizeTrades(run.trades);
      const asiaSum = summarizeTrades(run.trades.filter(t => t.session === 'Asia'));
      const lonSum  = summarizeTrades(run.trades.filter(t => t.session === 'London'));
      const usSum   = summarizeTrades(run.trades.filter(t => t.session === 'US'));
      const h1Sum   = summarizeTrades(run.trades.filter(t => t.half === 'H1'));
      const h2Sum   = summarizeTrades(run.trades.filter(t => t.half === 'H2'));

      const lead = computeLeadTime(baseRun.signals, run.signals);
      const extraTrades = allSum.trades - baseRun.trades.length;

      tfMap[cfg.id] = {
        cfg,
        all: allSum,
        sessions: { Asia: asiaSum, London: lonSum, US: usSum },
        oos: {
          H1: h1Sum,
          H2: h2Sum,
          both_positive: h1Sum.net > 0 && h2Sum.net > 0,
        },
        lead_vs_p3: {
          ...lead,
          extra_whipsaw_trades: extraTrades,
        },
      };
    }

    output.results[inst.name][tf.label] = tfMap;

    // Pick top earlier-trigger candidate (avg_bars_earlier > 0, excluding baseline & decoupled)
    // Rank by All-Sessions Net P&L, and also find best Asia-session earlier trigger
    const earlierCands = Object.entries(tfMap)
      .filter(([id, v]) => v.cfg.group !== 'baseline' && v.cfg.group !== 'baseline_decoupled' && v.lead_vs_p3.avg_bars_earlier > 0);

    earlierCands.sort((a, b) => b[1].all.net - a[1].all.net);
    const topAllId = earlierCands[0][0];

    const earlierAsia = [...earlierCands].sort((a, b) => b[1].sessions.Asia.net - a[1].sessions.Asia.net);
    const topAsiaId = earlierAsia[0][0];

    // Also audit a few key benchmark earlier configs for comparison
    const auditIds = Array.from(new Set([
      topAllId,
      topAsiaId,
      'GRID_a2_c10',
      'GRID_a1.7_c10',
      'GRID_a1.7_c14',
      'GRID_a2.2_c10',
      'OHLC4_a2_c10',
      'OHLC4_a2.5_c10',
    ])).filter(id => runsById.has(id));

    const audits = {};
    for (const id of auditIds) {
      audits[id] = {
        is_top_all: id === topAllId,
        is_top_asia: id === topAsiaId,
        audit: auditEntryImprovement(baseRun.trades, runsById.get(id).trades, inst.ptVal),
      };
    }
    output.top_audits[inst.name][tf.label] = audits;
  }
}

fs.writeFileSync('reports/preset3_earlier_verify_node_oct_dec26.json', JSON.stringify(output, null, 2));
console.log('Saved reports/preset3_earlier_verify_node_oct_dec26.json');

// Print concise summary tables for verification
for (const inst of INSTRUMENTS) {
  for (const tf of TIMEFRAMES) {
    console.log(`\n==================== ${inst.name} ${tf.label} ====================`);
    const tfMap = output.results[inst.name][tf.label];
    const base = tfMap['P3_BASE_a2.5_c10'];
    const dec  = tfMap['P3_DECOUPLED_a2.5_ex3.0_c10'];
    console.log(`BASE (a=2.5,c=10):      T=${base.all.trades} Net=$${base.all.net} WR=${base.all.wr}% PF=${base.all.pf} SL=${base.all.sl_hits} | H1=$${base.oos.H1.net} H2=$${base.oos.H2.net} | Asia=$${base.sessions.Asia.net} Lon=$${base.sessions.London.net} US=$${base.sessions.US.net}`);
    console.log(`DECOUPLED (ex=3.0):     T=${dec.all.trades} Net=$${dec.all.net} WR=${dec.all.wr}% PF=${dec.all.pf} SL=${dec.all.sl_hits} | H1=$${dec.oos.H1.net} H2=$${dec.oos.H2.net} | Asia=$${dec.sessions.Asia.net} Lon=$${dec.sessions.London.net} US=$${dec.sessions.US.net}`);

    const sorted = Object.entries(tfMap)
      .filter(([, v]) => v.cfg.group !== 'baseline' && v.cfg.group !== 'baseline_decoupled')
      .sort((a, b) => b[1].all.net - a[1].all.net)
      .slice(0, 6);

    console.log('Top 6 by All-Session Net P&L:');
    for (const [id, v] of sorted) {
      const l = v.lead_vs_p3;
      console.log(
        `  ${id.padEnd(20)} T=${String(v.all.trades).padStart(4)} (${l.extra_whipsaw_trades >= 0 ? '+' : ''}${l.extra_whipsaw_trades}) ` +
        `Net=$${String(v.all.net).padStart(8)} PF=${String(v.all.pf).padStart(4)} | ` +
        `H1=$${String(v.oos.H1.net).padStart(7)} H2=$${String(v.oos.H2.net).padStart(7)} | ` +
        `Asia=$${String(v.sessions.Asia.net).padStart(7)} Lon=$${String(v.sessions.London.net).padStart(7)} US=$${String(v.sessions.US.net).padStart(7)} | ` +
        `Lead: 0b=${l.pct_0}% 1b=${l.pct_1}% 2b=${l.pct_2}% 3+b=${l.pct_3plus}% miss=${l.pct_later_or_missed}% avg=${l.avg_bars_earlier}b`
      );
    }

    const audits = output.top_audits[inst.name][tf.label];
    console.log('Entry Improvement Audits:');
    for (const [id, obj] of Object.entries(audits)) {
      const a = obj.audit;
      const tag = obj.is_top_all ? '[TOP_ALL]' : (obj.is_top_asia ? '[TOP_ASIA]' : '');
      console.log(
        `  ${id.padEnd(18)} ${tag.padEnd(10)} Earlier=${a.matched_earlier_count} avgImp=${a.avg_entry_improvement_pts}pt ($${a.avg_entry_improvement_usd}) totImp=$${a.total_entry_improvement_usd} | ` +
        `Extra=${a.extra_whipsaw_trades} Net=$${a.extra_whipsaw_net_pnl} (avg=$${a.extra_whipsaw_avg_net}, WR=${a.extra_whipsaw_wr}%)`
      );
    }
  }
}
