import fs from 'node:fs';
import path from 'node:path';

const DATASETS = [
  { key: 'MNQ1', file: 'reports/tv_max_MNQ1_15m.json', mult: 2.0 },
  { key: 'MGC1', file: 'reports/tv_max_MGC1_15m.json', mult: 10.0 },
];

const PRESETS = [
  { key: 'preset1', name: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { key: 'preset2', name: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

const FEE_PER_ENTRY = 2.0;

// Build SL sweep list: 0 (no SL), 10, 20, ..., 2500
const SL_LEVELS = [0];
for (let sl = 10; sl <= 2500; sl += 10) {
  SL_LEVELS.push(sl);
}

/**
 * Compute UT Bot Universal [V1] signals on OHLCV bars.
 */
function computeUTBotSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Array(n);
  const atr = new Array(n).fill(null);
  const stop = new Array(n).fill(null);
  const rawBuy = new Array(n).fill(false);
  const rawSell = new Array(n).fill(false);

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

    if (i === c - 1) {
      let sum = 0;
      for (let j = 0; j < c; j++) sum += tr[j];
      atr[i] = sum / c;
    } else if (i >= c) {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
    }

    if (atr[i] !== null) {
      const nLoss = a * atr[i];
      const prevS = i > 0 ? stop[i - 1] : null;
      if (prevS === null) {
        stop[i] = b.close - nLoss;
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
        stop[i] = s;

        const isBuy = prevClose <= prevS && b.close > s;
        const isSell = prevClose >= prevS && b.close < s;
        rawBuy[i] = isBuy;
        rawSell[i] = isSell;
        if (isBuy) buyCount++;
        if (isSell) sellCount++;
      }
    }
  }

  return { rawBuy, rawSell, buyCount, sellCount };
}

/**
 * Run backtest for a single SL level (slUsd === 0 means No SL).
 */
function runBacktest(bars, signals, mult, slUsd, startIdx = 14) {
  const { rawBuy, rawSell } = signals;
  const n = bars.length;

  let pos = 0; // 0 = flat, 1 = long, -1 = short
  let entryPrice = 0;
  let entryBar = -1;

  let closedNetPnl = 0;
  let totalTrades = 0;
  let wins = 0;
  let losses = 0;
  let grossWin = 0;
  let grossLoss = 0;
  let slHits = 0;
  let signalExits = 0;

  let cumPnl = 0;
  let peakPnl = 0;
  let maxDrawdown = 0;

  const recordTrade = (netPnl, reason) => {
    totalTrades++;
    closedNetPnl += netPnl;
    if (netPnl > 0) {
      wins++;
      grossWin += netPnl;
    } else {
      losses++;
      grossLoss += netPnl;
    }
    if (reason === 'SL') slHits++;
    else signalExits++;

    cumPnl += netPnl;
    if (cumPnl > peakPnl) peakPnl = cumPnl;
    const dd = peakPnl - cumPnl;
    if (dd > maxDrawdown) maxDrawdown = dd;
  };

  for (let i = startIdx; i < n; i++) {
    const bar = bars[i];
    let stoppedDir = 0;

    // 1. Intrabar Dollar Stop Loss check strictly after entry bar
    if (slUsd > 0 && pos !== 0 && i > entryBar) {
      if (pos === 1) {
        const stopPrice = entryPrice - slUsd / mult;
        if (bar.low <= stopPrice) {
          const netPnl = (stopPrice - entryPrice) * mult - FEE_PER_ENTRY;
          recordTrade(netPnl, 'SL');
          stoppedDir = 1;
          pos = 0;
        }
      } else if (pos === -1) {
        const stopPrice = entryPrice + slUsd / mult;
        if (bar.high >= stopPrice) {
          const netPnl = (entryPrice - stopPrice) * mult - FEE_PER_ENTRY;
          recordTrade(netPnl, 'SL');
          stoppedDir = -1;
          pos = 0;
        }
      }
    }

    // 2. Signal handling at bar close
    const sig = rawBuy[i] ? 1 : rawSell[i] ? -1 : 0;
    if (sig !== 0) {
      if (pos !== 0) {
        if (sig !== pos) {
          const exitPrice = bar.close;
          const netPnl =
            (pos === 1 ? exitPrice - entryPrice : entryPrice - exitPrice) * mult -
            FEE_PER_ENTRY;
          recordTrade(netPnl, 'SIGNAL');

          // Immediately open opposite position
          pos = sig;
          entryPrice = bar.close;
          entryBar = i;
        }
      } else {
        // Flat (either previously flat, or just stopped out on this bar)
        if (stoppedDir !== sig) {
          pos = sig;
          entryPrice = bar.close;
          entryBar = i;
        }
      }
    }
  }

  // Open position MTM at final bar close
  let openPosition = null;
  let unrealizedPnl = 0;
  if (pos !== 0) {
    const lastClose = bars[n - 1].close;
    unrealizedPnl =
      (pos === 1 ? lastClose - entryPrice : entryPrice - lastClose) * mult -
      FEE_PER_ENTRY;
    openPosition = {
      direction: pos === 1 ? 'LONG' : 'SHORT',
      entry_bar: entryBar,
      entry_price: entryPrice,
      last_close: lastClose,
      unrealized_net_pnl: round2(unrealizedPnl),
    };
  }

  const mtmPnl = closedNetPnl + unrealizedPnl;
  const winRate = totalTrades > 0 ? (wins / totalTrades) * 100 : 0;
  const profitFactor =
    grossLoss < 0 ? grossWin / Math.abs(grossLoss) : grossWin > 0 ? Infinity : 0;

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(closedNetPnl),
    mtm_pnl: round2(mtmPnl),
    trades: totalTrades,
    wins,
    losses,
    win_rate_pct: round2(winRate),
    profit_factor: Number.isFinite(profitFactor) ? round4(profitFactor) : null,
    max_drawdown: round2(maxDrawdown),
    sl_hits: slHits,
    signal_exits: signalExits,
    open_position: openPosition,
    _raw: {
      closedNetPnl,
      maxDrawdown,
    },
  };
}

function round2(v) {
  return Math.round(v * 100) / 100;
}

function round4(v) {
  return Math.round(v * 10000) / 10000;
}

function selectOptimal(sweepResults) {
  const EPS = 1e-9;
  let best = sweepResults[0];
  for (let i = 1; i < sweepResults.length; i++) {
    const cur = sweepResults[i];
    const pnlDiff = cur._raw.closedNetPnl - best._raw.closedNetPnl;
    if (pnlDiff > EPS) {
      best = cur;
    } else if (Math.abs(pnlDiff) <= EPS) {
      const ddDiff = cur._raw.maxDrawdown - best._raw.maxDrawdown;
      if (ddDiff < -EPS) {
        best = cur;
      } else if (Math.abs(ddDiff) <= EPS) {
        // Tie-breaker: highest SL (note: sl_usd=0 is No-SL, numerically 0 vs positive SL)
        if (cur.sl_usd > best.sl_usd) {
          best = cur;
        }
      }
    }
  }

  // Find all SLs tied with best on closedNetPnl and maxDrawdown
  const ties = sweepResults
    .filter(
      (r) =>
        Math.abs(r._raw.closedNetPnl - best._raw.closedNetPnl) <= EPS &&
        Math.abs(r._raw.maxDrawdown - best._raw.maxDrawdown) <= EPS
    )
    .map((r) => r.sl_usd);

  return { best, ties };
}

function stripRaw(r) {
  const { _raw, ...clean } = r;
  return clean;
}

function main() {
  const output = {
    generated_utc: new Date().toISOString(),
    timeframe: '15m',
    fee_per_entry_usd: FEE_PER_ENTRY,
    sl_sweep_spec: '0 (no SL), 10..2500 step 10',
    results: {},
  };

  for (const ds of DATASETS) {
    const fullPath = path.resolve(ds.file);
    const raw = JSON.parse(fs.readFileSync(fullPath, 'utf8'));
    const bars = raw.bars;

    output.results[ds.key] = {
      symbol: raw.symbol,
      tv_symbol: raw.tv_symbol,
      timeframe: raw.timeframe,
      multiplier: ds.mult,
      bar_count: bars.length,
      first_bar_utc: raw.first_bar_utc,
      last_bar_utc: raw.last_bar_utc,
      presets: {},
    };

    for (const preset of PRESETS) {
      const signals = computeUTBotSignals(bars, preset.a, preset.c);
      const sweep = SL_LEVELS.map((sl) =>
        runBacktest(bars, signals, ds.mult, sl, preset.c)
      );

      const noSl = sweep[0];
      const { best: optimalAll, ties: optimalAllTies } = selectOptimal(sweep);
      const { best: optimalPositiveSl, ties: optimalPosTies } = selectOptimal(
        sweep.slice(1)
      );

      // Edge-case diagnostics: ultra-tight SL ($10, $20, $50) and SLs with 0 SL hits
      const zeroSlHitLevels = sweep
        .slice(1)
        .filter((r) => r.sl_hits === 0)
        .map((r) => r.sl_usd);

      const top5 = [...sweep]
        .sort((a, b) => {
          const dPnl = b._raw.closedNetPnl - a._raw.closedNetPnl;
          if (Math.abs(dPnl) > 1e-9) return dPnl;
          const dDd = a._raw.maxDrawdown - b._raw.maxDrawdown;
          if (Math.abs(dDd) > 1e-9) return dDd;
          return b.sl_usd - a.sl_usd;
        })
        .slice(0, 5)
        .map(stripRaw);

      output.results[ds.key].presets[preset.key] = {
        name: preset.name,
        a: preset.a,
        c: preset.c,
        signals: {
          total: signals.buyCount + signals.sellCount,
          buy: signals.buyCount,
          sell: signals.sellCount,
        },
        no_sl: stripRaw(noSl),
        optimal: stripRaw(optimalAll),
        optimal_ties_sl_usd: optimalAllTies,
        optimal_positive_sl: stripRaw(optimalPositiveSl),
        optimal_positive_sl_ties: optimalPosTies,
        diagnostics: {
          sl_10: stripRaw(sweep[1]),
          sl_20: stripRaw(sweep[2]),
          sl_50: stripRaw(sweep[5]),
          first_zero_sl_hit_usd:
            zeroSlHitLevels.length > 0 ? zeroSlHitLevels[0] : null,
          zero_sl_hit_count: zeroSlHitLevels.length,
          top5_by_closed_net_pnl: top5,
        },
        sweep: sweep.map(stripRaw),
      };
    }
  }

  const outPath = path.resolve('reports/verify_indep_15m.json');
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2), 'utf8');

  // Print concise console summary
  for (const ds of DATASETS) {
    const r = output.results[ds.key];
    console.log(
      `\n=== ${ds.key} (${r.tv_symbol}, mult=$${r.multiplier}/pt) | ${r.bar_count} bars | ${r.first_bar_utc} -> ${r.last_bar_utc} ===`
    );
    for (const preset of PRESETS) {
      const p = r.presets[preset.key];
      const n = p.no_sl;
      const o = p.optimal;
      console.log(`  ${p.name}`);
      console.log(
        `    Signals: ${p.signals.total} (Buy: ${p.signals.buy}, Sell: ${p.signals.sell})`
      );
      console.log(
        `    No-SL : Closed=$${n.closed_net_pnl}, MTM=$${n.mtm_pnl}, Trades=${n.trades} (W:${n.wins}/L:${n.losses}), WR=${n.win_rate_pct}%, PF=${n.profit_factor}, MaxDD=$${n.max_drawdown}, SL/Sig=${n.sl_hits}/${n.signal_exits}`
      );
      console.log(
        `    OptSL : SL=$${o.sl_usd} (ties: ${p.optimal_ties_sl_usd.length > 5 ? `${p.optimal_ties_sl_usd.length} levels [${p.optimal_ties_sl_usd[0]}..${p.optimal_ties_sl_usd[p.optimal_ties_sl_usd.length - 1]}]` : JSON.stringify(p.optimal_ties_sl_usd)})`
      );
      console.log(
        `            Closed=$${o.closed_net_pnl}, MTM=$${o.mtm_pnl}, Trades=${o.trades} (W:${o.wins}/L:${o.losses}), WR=${o.win_rate_pct}%, PF=${o.profit_factor}, MaxDD=$${o.max_drawdown}, SL/Sig=${o.sl_hits}/${o.signal_exits}`
      );
      console.log(
        `    SL=$10: Closed=$${p.diagnostics.sl_10.closed_net_pnl}, Trades=${p.diagnostics.sl_10.trades}, WR=${p.diagnostics.sl_10.win_rate_pct}%, SL/Sig=${p.diagnostics.sl_10.sl_hits}/${p.diagnostics.sl_10.signal_exits}`
      );
      console.log(
        `    Zero-SL-hit starts at: ${p.diagnostics.first_zero_sl_hit_usd !== null ? '$' + p.diagnostics.first_zero_sl_hit_usd : 'never (up to $2500)'} (${p.diagnostics.zero_sl_hit_count} levels)`
      );
    }
  }
}

main();
