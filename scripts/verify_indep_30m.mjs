import fs from 'node:fs';
import path from 'node:path';

const WORKSPACE = '/Users/melvin/Documents/IDE-VS Code/tradingview-mcp';

const INSTRUMENTS = [
  {
    name: 'MNQ1',
    file: path.join(WORKSPACE, 'reports', 'tv_max_MNQ1_30m.json'),
    mult: 2.0,
  },
  {
    name: 'MGC1',
    file: path.join(WORKSPACE, 'reports', 'tv_max_MGC1_30m.json'),
    mult: 10.0,
  },
];

const PRESETS = [
  { name: 'Preset 1', key: 'preset_1', a: 1.7, c: 14 },
  { name: 'Preset 2', key: 'preset_2', a: 2.0, c: 14 },
];

const FEE_PER_ENTRY = 2.0;
const START_BAR_IDX = 14;

const SL_LEVELS = [0];
for (let sl = 10; sl <= 3000; sl += 10) {
  SL_LEVELS.push(sl);
}

/**
 * Compute UT Bot Universal [V1] ("All Buy / Sell (Color + Grey)") signals.
 */
function computeSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Float64Array(n);
  const atr = new Array(n).fill(null);
  const s = new Array(n).fill(null);
  const rawBuy = new Uint8Array(n);
  const rawSell = new Uint8Array(n);

  let trSum = 0;

  for (let i = 0; i < n; i++) {
    const { high, low, close } = bars[i];
    if (i === 0) {
      tr[i] = high - low;
    } else {
      const prevClose = bars[i - 1].close;
      const hl = high - low;
      const hc = Math.abs(high - prevClose);
      const lc = Math.abs(low - prevClose);
      tr[i] = Math.max(hl, hc, lc);
    }

    if (i < c - 1) {
      trSum += tr[i];
      atr[i] = null;
    } else if (i === c - 1) {
      trSum += tr[i];
      atr[i] = trSum / c;
    } else {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
    }

    if (atr[i] !== null) {
      const nLoss = a * atr[i];
      const prevS = i > 0 ? s[i - 1] : null;
      if (prevS === null) {
        s[i] = close - nLoss;
      } else {
        const prevClose = bars[i - 1].close;
        if (close > prevS && prevClose > prevS) {
          s[i] = Math.max(prevS, close - nLoss);
        } else if (close < prevS && prevClose < prevS) {
          s[i] = Math.min(prevS, close + nLoss);
        } else if (close > prevS) {
          s[i] = close - nLoss;
        } else {
          s[i] = close + nLoss;
        }

        if (prevClose <= prevS && close > s[i]) {
          rawBuy[i] = 1;
        }
        if (prevClose >= prevS && close < s[i]) {
          rawSell[i] = 1;
        }
      }
    }
  }

  let buyCount = 0;
  let sellCount = 0;
  for (let i = START_BAR_IDX; i < n; i++) {
    if (rawBuy[i]) buyCount++;
    if (rawSell[i]) sellCount++;
  }

  return { rawBuy, rawSell, buyCount, sellCount };
}

/**
 * Run single backtest for a given SL level (slUsd = 0 means no SL).
 */
function runBacktest(bars, rawBuy, rawSell, mult, slUsd) {
  const n = bars.length;

  // Position state: 0 = flat, 1 = LONG, -1 = SHORT
  let posDir = 0;
  let entryPrice = 0;
  let entryBar = -1;

  let closedNetPnl = 0;
  let trades = 0;
  let wins = 0;
  let losses = 0;
  let sumWinPnl = 0;
  let sumLossPnl = 0;
  let slHits = 0;
  let signalExits = 0;

  let equity = 0;
  let peak = 0;
  let maxDrawdown = 0;

  const recordClosedTrade = (dir, ePrice, xPrice, isSlHit) => {
    const gross = dir === 1 ? (xPrice - ePrice) * mult : (ePrice - xPrice) * mult;
    const net = gross - FEE_PER_ENTRY;
    closedNetPnl += net;
    trades++;
    if (net > 0) {
      wins++;
      sumWinPnl += net;
    } else {
      losses++;
      sumLossPnl += net;
    }
    if (isSlHit) {
      slHits++;
    } else {
      signalExits++;
    }

    equity += net;
    if (equity > peak) peak = equity;
    const dd = peak - equity;
    if (dd > maxDrawdown) maxDrawdown = dd;
  };

  const slPoints = slUsd > 0 ? slUsd / mult : 0;

  for (let i = START_BAR_IDX; i < n; i++) {
    const bar = bars[i];
    let stoppedDir = 0;

    // 1. Check intrabar Dollar Stop Loss strictly after entry bar
    if (slUsd > 0 && posDir !== 0 && i > entryBar) {
      if (posDir === 1) {
        const stopPrice = entryPrice - slPoints;
        if (bar.low <= stopPrice) {
          recordClosedTrade(1, entryPrice, stopPrice, true);
          stoppedDir = 1;
          posDir = 0;
          entryPrice = 0;
          entryBar = -1;
        }
      } else if (posDir === -1) {
        const stopPrice = entryPrice + slPoints;
        if (bar.high >= stopPrice) {
          recordClosedTrade(-1, entryPrice, stopPrice, true);
          stoppedDir = -1;
          posDir = 0;
          entryPrice = 0;
          entryBar = -1;
        }
      }
    }

    // 2. Process close-of-bar signal
    const isBuy = rawBuy[i] === 1;
    const isSell = rawSell[i] === 1;

    if (isBuy) {
      if (posDir === -1) {
        // Exit SHORT at close, immediately open LONG at close
        recordClosedTrade(-1, entryPrice, bar.close, false);
        posDir = 1;
        entryPrice = bar.close;
        entryBar = i;
      } else if (posDir === 0) {
        // Do NOT re-enter in same direction if stopped out on this bar
        if (stoppedDir !== 1) {
          posDir = 1;
          entryPrice = bar.close;
          entryBar = i;
        }
      }
    } else if (isSell) {
      if (posDir === 1) {
        // Exit LONG at close, immediately open SHORT at close
        recordClosedTrade(1, entryPrice, bar.close, false);
        posDir = -1;
        entryPrice = bar.close;
        entryBar = i;
      } else if (posDir === 0) {
        // Do NOT re-enter in same direction if stopped out on this bar
        if (stoppedDir !== -1) {
          posDir = -1;
          entryPrice = bar.close;
          entryBar = i;
        }
      }
    }
  }

  // Mark-to-market P&L at final bar close
  let openUnrealizedNet = 0;
  if (posDir !== 0) {
    const lastClose = bars[n - 1].close;
    const gross = posDir === 1 ? (lastClose - entryPrice) * mult : (entryPrice - lastClose) * mult;
    openUnrealizedNet = gross - FEE_PER_ENTRY;
  }
  const mtmPnl = closedNetPnl + openUnrealizedNet;

  const winRate = trades > 0 ? (wins / trades) * 100 : 0;
  const profitFactor =
    sumLossPnl < 0 ? sumWinPnl / Math.abs(sumLossPnl) : sumWinPnl > 0 ? Infinity : 0;

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(closedNetPnl),
    mtm_pnl: round2(mtmPnl),
    trades,
    wins,
    losses,
    win_rate_pct: round2(winRate),
    profit_factor: profitFactor === Infinity ? null : round4(profitFactor),
    max_drawdown: round2(maxDrawdown),
    sl_hits: slHits,
    signal_exits: signalExits,
    open_position_dir: posDir === 1 ? 'LONG' : posDir === -1 ? 'SHORT' : 'FLAT',
    _raw_closed_net_pnl: closedNetPnl,
    _raw_max_drawdown: maxDrawdown,
  };
}

function round2(v) {
  return Math.round(v * 100) / 100;
}

function round4(v) {
  return Math.round(v * 10000) / 10000;
}

/**
 * Tie-breaking: highest closed-trade Net P&L, then lowest Max Drawdown, then highest SL.
 */
function selectOptimal(results) {
  const EPS = 1e-9;
  let best = results[0];
  for (let i = 1; i < results.length; i++) {
    const r = results[i];
    if (r._raw_closed_net_pnl > best._raw_closed_net_pnl + EPS) {
      best = r;
    } else if (Math.abs(r._raw_closed_net_pnl - best._raw_closed_net_pnl) <= EPS) {
      if (r._raw_max_drawdown < best._raw_max_drawdown - EPS) {
        best = r;
      } else if (Math.abs(r._raw_max_drawdown - best._raw_max_drawdown) <= EPS) {
        if (r.sl_usd > best.sl_usd) {
          best = r;
        }
      }
    }
  }
  return best;
}

function stripRaw(r) {
  const { _raw_closed_net_pnl, _raw_max_drawdown, ...clean } = r;
  return clean;
}

function main() {
  const output = {
    generated_at_utc: new Date().toISOString(),
    timeframe: '30m',
    fee_per_entry_usd: FEE_PER_ENTRY,
    start_bar_idx: START_BAR_IDX,
    sl_sweep_range: { min: 0, step: 10, max: 3000, count: SL_LEVELS.length },
    results: {},
  };

  for (const inst of INSTRUMENTS) {
    const raw = JSON.parse(fs.readFileSync(inst.file, 'utf8'));
    const bars = raw.bars;
    const firstUtc = new Date(bars[0].time * 1000).toISOString();
    const lastUtc = new Date(bars[bars.length - 1].time * 1000).toISOString();

    output.results[inst.name] = {
      symbol: raw.symbol,
      tv_symbol: raw.tv_symbol,
      multiplier_usd_per_pt: inst.mult,
      bar_count: bars.length,
      first_bar_utc: firstUtc,
      last_bar_utc: lastUtc,
      presets: {},
    };

    for (const preset of PRESETS) {
      const { rawBuy, rawSell, buyCount, sellCount } = computeSignals(bars, preset.a, preset.c);
      const sweep = SL_LEVELS.map((sl) => runBacktest(bars, rawBuy, rawSell, inst.mult, sl));
      const noSl = sweep[0];
      const optimal = selectOptimal(sweep);
      const optimalSlOnly = selectOptimal(sweep.slice(1));

      output.results[inst.name].presets[preset.key] = {
        preset_name: preset.name,
        a: preset.a,
        c: preset.c,
        signals: {
          buy: buyCount,
          sell: sellCount,
          total: buyCount + sellCount,
        },
        no_sl: stripRaw(noSl),
        optimal: stripRaw(optimal),
        optimal_sl_gt_0: stripRaw(optimalSlOnly),
        sweep: sweep.map(stripRaw),
      };

      console.log(
        `${inst.name} | ${preset.name} (a=${preset.a}, c=${preset.c}) | Bars=${bars.length} (${firstUtc} .. ${lastUtc}) | Signals: B=${buyCount}, S=${sellCount}, Total=${buyCount + sellCount}`
      );
      console.log(
        `  No-SL:   Net=$${noSl.closed_net_pnl.toFixed(2)} | MTM=$${noSl.mtm_pnl.toFixed(2)} | Trades=${noSl.trades} | WR=${noSl.win_rate_pct.toFixed(2)}% | PF=${noSl.profit_factor} | MaxDD=$${noSl.max_drawdown.toFixed(2)} | SL/Sig=${noSl.sl_hits}/${noSl.signal_exits}`
      );
      console.log(
        `  Optimal: SL=$${optimal.sl_usd} | Net=$${optimal.closed_net_pnl.toFixed(2)} | MTM=$${optimal.mtm_pnl.toFixed(2)} | Trades=${optimal.trades} | WR=${optimal.win_rate_pct.toFixed(2)}% | PF=${optimal.profit_factor} | MaxDD=$${optimal.max_drawdown.toFixed(2)} | SL/Sig=${optimal.sl_hits}/${optimal.signal_exits}`
      );
      if (optimal.sl_usd === 0) {
        console.log(
          `  Best SL>0: SL=$${optimalSlOnly.sl_usd} | Net=$${optimalSlOnly.closed_net_pnl.toFixed(2)} | MTM=$${optimalSlOnly.mtm_pnl.toFixed(2)} | Trades=${optimalSlOnly.trades} | WR=${optimalSlOnly.win_rate_pct.toFixed(2)}% | PF=${optimalSlOnly.profit_factor} | MaxDD=$${optimalSlOnly.max_drawdown.toFixed(2)} | SL/Sig=${optimalSlOnly.sl_hits}/${optimalSlOnly.signal_exits}`
        );
      }
    }
  }

  const outPath = path.join(WORKSPACE, 'reports', 'verify_indep_30m.json');
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2), 'utf8');
  console.log(`\nSaved independent results to ${outPath}`);
}

main();
