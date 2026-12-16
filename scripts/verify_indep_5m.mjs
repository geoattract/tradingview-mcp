import fs from 'node:fs';
import path from 'node:path';

const FEE_PER_ENTRY = 2.0;

const DATASETS = [
  {
    key: 'MNQ1',
    file: 'reports/tv_max_MNQ1_5m.json',
    mult: 2.0,
  },
  {
    key: 'MGC1',
    file: 'reports/tv_max_MGC1_5m.json',
    mult: 10.0,
  },
];

const PRESETS = [
  { id: 'preset1', name: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { id: 'preset2', name: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

function buildSlLevels() {
  const levels = [0];
  for (let sl = 10; sl <= 2000; sl += 5) {
    levels.push(sl);
  }
  return levels;
}

function computeSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Array(n);
  const atr = new Array(n).fill(null);
  const stopLine = new Array(n).fill(null);
  const rawBuy = new Array(n).fill(false);
  const rawSell = new Array(n).fill(false);

  let trSumInit = 0;
  let buyCount = 0;
  let sellCount = 0;

  for (let i = 0; i < n; i++) {
    const b = bars[i];
    if (i === 0) {
      tr[i] = b.high - b.low;
    } else {
      const prevClose = bars[i - 1].close;
      tr[i] = Math.max(
        b.high - b.low,
        Math.abs(b.high - prevClose),
        Math.abs(b.low - prevClose)
      );
    }

    if (i < c - 1) {
      trSumInit += tr[i];
      continue;
    } else if (i === c - 1) {
      trSumInit += tr[i];
      atr[i] = trSumInit / c;
    } else {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
    }

    const nLoss = a * atr[i];
    const prevS = i > 0 ? stopLine[i - 1] : null;

    if (prevS === null) {
      stopLine[i] = b.close - nLoss;
    } else {
      const prevClose = bars[i - 1].close;
      let s;
      if (b.close > prevS && prevClose > prevS) {
        s = Math.max(prevS, b.close - nLoss);
      } else if (b.close < prevS && prevClose < prevS) {
        s = Math.min(prevS, b.close + nLoss);
      } else if (b.close > prevS) {
        s = b.close - nLoss;
      } else {
        s = b.close + nLoss;
      }
      stopLine[i] = s;

      const isBuy = prevClose <= prevS && b.close > s;
      const isSell = prevClose >= prevS && b.close < s;
      rawBuy[i] = isBuy;
      rawSell[i] = isSell;
      if (isBuy) buyCount++;
      if (isSell) sellCount++;
    }
  }

  return { rawBuy, rawSell, buyCount, sellCount };
}

function runBacktest(bars, signals, mult, slUsd, startIdx = 14) {
  const { rawBuy, rawSell } = signals;
  const n = bars.length;

  let pos = null; // { side: 'LONG' | 'SHORT', entryPrice: number, entryBar: number }
  let closedNetPnl = 0;
  let wins = 0;
  let losses = 0;
  let grossWinSum = 0;
  let grossLossSum = 0;
  let slHits = 0;
  let signalExits = 0;

  let cumPnl = 0;
  let peakPnl = 0;
  let maxDD = 0;

  const recordClose = (netPnl, isSl) => {
    closedNetPnl += netPnl;
    if (netPnl > 0) {
      wins++;
      grossWinSum += netPnl;
    } else {
      losses++;
      grossLossSum += netPnl;
    }
    if (isSl) slHits++;
    else signalExits++;

    cumPnl += netPnl;
    if (cumPnl > peakPnl) peakPnl = cumPnl;
    const dd = peakPnl - cumPnl;
    if (dd > maxDD) maxDD = dd;
  };

  for (let i = startIdx; i < n; i++) {
    const b = bars[i];
    let stoppedOutSide = null;

    // 1. Intrabar Dollar Stop Loss strictly after entry bar
    if (pos !== null && slUsd > 0 && i > pos.entryBar) {
      if (pos.side === 'LONG') {
        const stopPrice = pos.entryPrice - slUsd / mult;
        if (b.low <= stopPrice) {
          const netPnl = (stopPrice - pos.entryPrice) * mult - FEE_PER_ENTRY;
          recordClose(netPnl, true);
          stoppedOutSide = 'LONG';
          pos = null;
        }
      } else {
        const stopPrice = pos.entryPrice + slUsd / mult;
        if (b.high >= stopPrice) {
          const netPnl = (pos.entryPrice - stopPrice) * mult - FEE_PER_ENTRY;
          recordClose(netPnl, true);
          stoppedOutSide = 'SHORT';
          pos = null;
        }
      }
    }

    // 2. Bar-close signal processing
    const sig = rawBuy[i] ? 'LONG' : rawSell[i] ? 'SHORT' : null;
    if (sig !== null) {
      if (pos !== null) {
        if (sig !== pos.side) {
          const gross =
            pos.side === 'LONG'
              ? (b.close - pos.entryPrice) * mult
              : (pos.entryPrice - b.close) * mult;
          recordClose(gross - FEE_PER_ENTRY, false);
          pos = { side: sig, entryPrice: b.close, entryBar: i };
        }
      } else {
        // Flat: if stopped out on this bar, do not re-enter same direction on same bar
        if (stoppedOutSide !== sig) {
          pos = { side: sig, entryPrice: b.close, entryBar: i };
        }
      }
    }
  }

  // Mark-to-market for open position at final bar close
  let openUnrealizedNet = 0;
  if (pos !== null) {
    const lastClose = bars[n - 1].close;
    const openGross =
      pos.side === 'LONG'
        ? (lastClose - pos.entryPrice) * mult
        : (pos.entryPrice - lastClose) * mult;
    openUnrealizedNet = openGross - FEE_PER_ENTRY;
  }

  const totalTrades = wins + losses;
  const winRate = totalTrades > 0 ? (wins / totalTrades) * 100 : 0;
  const profitFactor =
    grossLossSum < 0
      ? grossWinSum / Math.abs(grossLossSum)
      : grossWinSum > 0
        ? null
        : 0;

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(closedNetPnl),
    closed_net_pnl_raw: closedNetPnl,
    mtm_pnl: round2(closedNetPnl + openUnrealizedNet),
    open_position: pos ? pos.side : null,
    total_trades: totalTrades,
    wins,
    losses,
    win_rate_pct: round2(winRate),
    profit_factor: profitFactor === null ? null : round4(profitFactor),
    max_drawdown: round2(maxDD),
    max_drawdown_raw: maxDD,
    sl_hits: slHits,
    signal_exits: signalExits,
  };
}

function round2(v) {
  return Math.round(v * 100) / 100;
}

function round4(v) {
  return Math.round(v * 10000) / 10000;
}

function isBetter(cand, best) {
  const eps = 1e-9;
  if (cand.closed_net_pnl_raw > best.closed_net_pnl_raw + eps) return true;
  if (Math.abs(cand.closed_net_pnl_raw - best.closed_net_pnl_raw) <= eps) {
    if (cand.max_drawdown_raw < best.max_drawdown_raw - eps) return true;
    if (Math.abs(cand.max_drawdown_raw - best.max_drawdown_raw) <= eps) {
      if (cand.sl_usd > best.sl_usd) return true;
    }
  }
  return false;
}

function stripRaw(m) {
  const { closed_net_pnl_raw, max_drawdown_raw, ...rest } = m;
  return rest;
}

function main() {
  const rootDir = process.cwd();
  const slLevels = buildSlLevels();
  const combos = [];
  const sweepByCombo = {};

  for (const ds of DATASETS) {
    const absPath = path.join(rootDir, ds.file);
    const raw = JSON.parse(fs.readFileSync(absPath, 'utf8'));
    const bars = raw.bars;

    for (const preset of PRESETS) {
      const comboKey = `${ds.key}_${preset.id}`;
      const signals = computeSignals(bars, preset.a, preset.c);
      const sweep = [];
      let best = null;
      let bestWithSlOnly = null;
      let noSl = null;

      for (const sl of slLevels) {
        const res = runBacktest(bars, signals, ds.mult, sl, preset.c);
        sweep.push(res);
        if (sl === 0) noSl = res;
        if (best === null || isBetter(res, best)) best = res;
        if (sl > 0 && (bestWithSlOnly === null || isBetter(res, bestWithSlOnly))) {
          bestWithSlOnly = res;
        }
      }

      sweepByCombo[comboKey] = sweep;
      combos.push({
        combo: comboKey,
        symbol: ds.key,
        tv_symbol: raw.tv_symbol,
        timeframe: raw.timeframe,
        mult: ds.mult,
        preset_id: preset.id,
        preset_name: preset.name,
        a: preset.a,
        c: preset.c,
        first_bar_utc: raw.first_bar_utc,
        last_bar_utc: raw.last_bar_utc,
        total_bars: bars.length,
        buy_signals: signals.buyCount,
        sell_signals: signals.sellCount,
        total_signals: signals.buyCount + signals.sellCount,
        no_sl: stripRaw(noSl),
        optimal_overall: stripRaw(best),
        optimal_sl_gt_0: stripRaw(bestWithSlOnly),
      });
    }
  }

  // Aggregate best single SL across all 4 combinations and per symbol
  const aggregateSweep = (keys) => {
    let best = null;
    let bestGt0 = null;
    for (let idx = 0; idx < slLevels.length; idx++) {
      const sl = slLevels[idx];
      let sumNet = 0;
      let sumMtm = 0;
      let sumDD = 0;
      let maxDD = 0;
      const breakdown = {};
      for (const k of keys) {
        const r = sweepByCombo[k][idx];
        sumNet += r.closed_net_pnl_raw;
        sumMtm += r.mtm_pnl;
        sumDD += r.max_drawdown_raw;
        if (r.max_drawdown_raw > maxDD) maxDD = r.max_drawdown_raw;
        breakdown[k] = {
          closed_net_pnl: r.closed_net_pnl,
          mtm_pnl: r.mtm_pnl,
          max_drawdown: r.max_drawdown,
          profit_factor: r.profit_factor,
          win_rate_pct: r.win_rate_pct,
        };
      }
      const cand = {
        sl_usd: sl,
        closed_net_pnl: round2(sumNet),
        closed_net_pnl_raw: sumNet,
        mtm_pnl: round2(sumMtm),
        sum_max_drawdown: round2(sumDD),
        max_drawdown_raw: sumDD,
        worst_combo_drawdown: round2(maxDD),
        breakdown,
      };
      if (best === null || isBetter(cand, best)) best = cand;
      if (sl > 0 && (bestGt0 === null || isBetter(cand, bestGt0))) bestGt0 = cand;
    }
    return {
      best_overall: stripRaw(best),
      best_sl_gt_0: stripRaw(bestGt0),
    };
  };

  const crossSummary = {
    all_4_combos: aggregateSweep(Object.keys(sweepByCombo)),
    MNQ1_both_presets: aggregateSweep(['MNQ1_preset1', 'MNQ1_preset2']),
    MGC1_both_presets: aggregateSweep(['MGC1_preset1', 'MGC1_preset2']),
  };

  const output = {
    generated_utc: new Date().toISOString(),
    spec: {
      indicator: 'UT Bot Universal [V1] All Buy/Sell (Color + Grey)',
      fee_per_entry_usd: FEE_PER_ENTRY,
      sl_sweep: '0, 10..2000 step 5',
      start_bar_index: 14,
      tie_break: 'highest closed_net_pnl -> lowest max_drawdown -> highest sl_usd',
    },
    combinations: combos,
    cross_combination_optimal_sl: crossSummary,
    sweeps: Object.fromEntries(
      Object.entries(sweepByCombo).map(([k, arr]) => [k, arr.map(stripRaw)])
    ),
  };

  const outPath = path.join(rootDir, 'reports/verify_indep_5m.json');
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2));

  // Print concise table to stdout
  console.log('Saved:', outPath);
  for (const c of combos) {
    console.log(`\n=== ${c.combo} (${c.preset_name}) ===`);
    console.log(`Range: ${c.first_bar_utc} -> ${c.last_bar_utc} | Bars: ${c.total_bars}`);
    console.log(`Signals: ${c.total_signals} (Buy: ${c.buy_signals}, Sell: ${c.sell_signals})`);
    console.log('No-SL:', JSON.stringify(c.no_sl));
    console.log('Optimal Overall:', JSON.stringify(c.optimal_overall));
    if (c.optimal_overall.sl_usd !== c.optimal_sl_gt_0.sl_usd) {
      console.log('Optimal SL>0:', JSON.stringify(c.optimal_sl_gt_0));
    }
  }
  console.log('\n=== Cross-Combination Optimal Single SL ===');
  console.log('All 4:', JSON.stringify(crossSummary.all_4_combos.best_overall));
  console.log('MNQ1:', JSON.stringify(crossSummary.MNQ1_both_presets.best_overall));
  console.log('MGC1:', JSON.stringify(crossSummary.MGC1_both_presets.best_overall));
}

main();
