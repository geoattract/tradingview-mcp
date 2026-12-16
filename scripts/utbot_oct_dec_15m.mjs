import fs from 'node:fs';
import path from 'node:path';

const START_TS = 1790805600; // 2026-09-30T22:00:00Z = 2026-10-01 06:00:00 +08:00 (SGT)
const FEE = 2.0;

const DATASETS = [
  { symbol: 'MNQ1', file: 'reports/tv_max_MNQ1_15m.json', mult: 2.0 },
  { symbol: 'MGC1', file: 'reports/tv_max_MGC1_15m.json', mult: 10.0 },
];

const PRESETS = [
  { id: 'P1', name: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { id: 'P2', name: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

const SL_LEVELS = [0];
for (let sl = 10; sl <= 2500; sl += 10) {
  SL_LEVELS.push(sl);
}

// Precompute SGT month ('YYYY-MM') and Futures trading day ('YYYY-MM-DD' in America/New_York + 6h)
const nyFormatter = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function getSgtMonth(unixSec) {
  return new Date((unixSec + 8 * 3600) * 1000).toISOString().slice(0, 7);
}

function getFuturesTradingDay(unixSec) {
  // Shift +6h so 18:00 America/New_York rolls over to 00:00 next calendar day
  return nyFormatter.format(new Date((unixSec + 6 * 3600) * 1000));
}

function computeUtBotSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Float64Array(n);
  const atr = new Float64Array(n);
  const s = new Float64Array(n);
  const signals = new Int8Array(n); // 1 = LONG (rawBuy), -1 = SHORT (rawSell), 0 = none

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
      atr[i] = NaN;
      s[i] = NaN;
    } else if (i === c - 1) {
      let sum = 0;
      for (let j = 0; j < c; j++) sum += tr[j];
      atr[i] = sum / c;
      const nLoss = a * atr[i];
      s[i] = b.close - nLoss; // prev_s is null -> close - nLoss
    } else {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
      const nLoss = a * atr[i];
      const prevS = s[i - 1];
      const prevClose = bars[i - 1].close;
      const close = b.close;

      let curS;
      if (Number.isNaN(prevS)) {
        curS = close - nLoss;
      } else if (close > prevS && prevClose > prevS) {
        curS = Math.max(prevS, close - nLoss);
      } else if (close < prevS && prevClose < prevS) {
        curS = Math.min(prevS, close + nLoss);
      } else if (close > prevS) {
        curS = close - nLoss;
      } else {
        curS = close + nLoss;
      }
      s[i] = curS;

      const rawBuy = prevClose <= prevS && close > curS;
      const rawSell = prevClose >= prevS && close < curS;
      if (rawBuy) signals[i] = 1;
      else if (rawSell) signals[i] = -1;
    }
  }

  return signals;
}

function runBacktest(bars, signals, barMonths, barDays, startIdx, mult, slUsd) {
  const n = bars.length;
  let pos = null; // { side: 1 | -1, entryPrice, entryBar, entryTime }

  let closedNetPnl = 0;
  let trades = 0;
  let wins = 0;
  let losses = 0;
  let grossWin = 0;
  let grossLoss = 0;
  let slHits = 0;
  let sigExits = 0;

  let peakEq = 0;
  let maxDrawdown = 0;

  // Monthly tracking
  const monthlyPnl = { '2026-10': 0, '2026-11': 0, '2026-12': 0 };
  const monthlyEq = {};
  const monthlyPeak = {};
  const monthlyMaxDd = {};

  // Daily tracking
  const dailyPnl = {};
  const dailyEq = {};
  const dailyPeak = {};
  const dailyMaxDd = {};

  function recordTrade(netPnl, exitIdx, isSl) {
    trades++;
    closedNetPnl += netPnl;
    if (netPnl > 0) {
      wins++;
      grossWin += netPnl;
    } else if (netPnl < 0) {
      losses++;
      grossLoss += -netPnl;
    }
    if (isSl) slHits++;
    else sigExits++;

    if (closedNetPnl > peakEq) peakEq = closedNetPnl;
    const dd = peakEq - closedNetPnl;
    if (dd > maxDrawdown) maxDrawdown = dd;

    const m = barMonths[exitIdx];
    monthlyPnl[m] = (monthlyPnl[m] || 0) + netPnl;
    const mEq = (monthlyEq[m] || 0) + netPnl;
    monthlyEq[m] = mEq;
    const mPeak = Math.max(monthlyPeak[m] || 0, mEq);
    monthlyPeak[m] = mPeak;
    const mDd = mPeak - mEq;
    if (mDd > (monthlyMaxDd[m] || 0)) monthlyMaxDd[m] = mDd;

    const d = barDays[exitIdx];
    dailyPnl[d] = (dailyPnl[d] || 0) + netPnl;
    const dEq = (dailyEq[d] || 0) + netPnl;
    dailyEq[d] = dEq;
    const dPeak = Math.max(dailyPeak[d] || 0, dEq);
    dailyPeak[d] = dPeak;
    const dDd = dPeak - dEq;
    if (dDd > (dailyMaxDd[d] || 0)) dailyMaxDd[d] = dDd;
  }

  for (let i = startIdx; i < n; i++) {
    const b = bars[i];
    const sig = signals[i]; // 1, -1, or 0
    let stoppedOutSide = 0;

    // 1. Intrabar SL check strictly after entry bar
    if (pos !== null && slUsd > 0 && i > pos.entryBar) {
      if (pos.side === 1) {
        const stopPrice = pos.entryPrice - slUsd / mult;
        if (b.low <= stopPrice) {
          recordTrade(-slUsd - FEE, i, true);
          stoppedOutSide = 1;
          pos = null;
        }
      } else {
        const stopPrice = pos.entryPrice + slUsd / mult;
        if (b.high >= stopPrice) {
          recordTrade(-slUsd - FEE, i, true);
          stoppedOutSide = -1;
          pos = null;
        }
      }
    }

    // 2. Bar close signal check
    if (sig !== 0) {
      if (pos === null) {
        // Enter if not stopped out in the same direction on this bar
        if (sig !== stoppedOutSide) {
          pos = { side: sig, entryPrice: b.close, entryBar: i, entryTime: b.time };
        }
      } else if (sig !== pos.side) {
        // Opposite label: exit at close and immediately reverse
        const gross =
          (pos.side === 1 ? b.close - pos.entryPrice : pos.entryPrice - b.close) * mult;
        recordTrade(gross - FEE, i, false);
        pos = { side: sig, entryPrice: b.close, entryBar: i, entryTime: b.time };
      }
    }
  }

  // Mark-to-market open position at final bar close
  let openUnrealized = 0;
  if (pos !== null) {
    const lastBar = bars[n - 1];
    const grossOpen =
      (pos.side === 1
        ? lastBar.close - pos.entryPrice
        : pos.entryPrice - lastBar.close) * mult;
    openUnrealized = grossOpen - FEE;
  }
  const mtmPnl = closedNetPnl + openUnrealized;

  let maxMonthlyDd = 0;
  for (const m of Object.keys(monthlyMaxDd)) {
    if (monthlyMaxDd[m] > maxMonthlyDd) maxMonthlyDd = monthlyMaxDd[m];
  }

  let worstDayNetLoss = 0;
  let worstIntradayDd = 0;
  for (const d of Object.keys(dailyPnl)) {
    const loss = Math.max(0, -dailyPnl[d]);
    if (loss > worstDayNetLoss) worstDayNetLoss = loss;
    if (dailyMaxDd[d] > worstIntradayDd) worstIntradayDd = dailyMaxDd[d];
  }
  const maxDailyDd = Math.max(worstDayNetLoss, worstIntradayDd);

  const winRate = trades > 0 ? (wins / trades) * 100 : 0;
  const profitFactor =
    grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : 0;
  const ftmoPass = maxDailyDd < 1000 && maxMonthlyDd < 3000 && maxDrawdown < 3000;

  const round2 = (v) => (Number.isFinite(v) ? Math.round(v * 100) / 100 : null);

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(closedNetPnl),
    mtm_pnl: round2(mtmPnl),
    open_unrealized_pnl: round2(openUnrealized),
    trades,
    wins,
    losses,
    win_rate_pct: round2(winRate),
    profit_factor: Number.isFinite(profitFactor) ? round2(profitFactor) : null,
    overall_max_dd: round2(maxDrawdown),
    max_monthly_dd: round2(maxMonthlyDd),
    max_daily_dd: round2(maxDailyDd),
    worst_day_net_loss: round2(worstDayNetLoss),
    worst_intraday_dd: round2(worstIntradayDd),
    sl_hits: slHits,
    signal_exits: sigExits,
    monthly_pnl: {
      '2026-10': round2(monthlyPnl['2026-10'] || 0),
      '2026-11': round2(monthlyPnl['2026-11'] || 0),
      '2026-12': round2(monthlyPnl['2026-12'] || 0),
    },
    monthly_max_dd: {
      '2026-10': round2(monthlyMaxDd['2026-10'] || 0),
      '2026-11': round2(monthlyMaxDd['2026-11'] || 0),
      '2026-12': round2(monthlyMaxDd['2026-12'] || 0),
    },
    ftmo_pass: ftmoPass,
  };
}

function main() {
  const results = {
    meta: {
      timeframe: '15m',
      target_start_ts: START_TS,
      target_start_utc: new Date(START_TS * 1000).toISOString(),
      target_start_sgt: '2026-10-01 06:00:00 +08:00',
      fee_per_entry_usd: FEE,
      sl_sweep_count: SL_LEVELS.length,
      sl_min: 0,
      sl_max: 2500,
      sl_step: 10,
      ftmo_rules: {
        account: 'FTMO Futures Pro 50k',
        max_daily_dd_usd: 1000,
        max_monthly_dd_usd: 3000,
        max_overall_dd_usd: 3000,
      },
      generated_at_utc: new Date().toISOString(),
    },
    combinations: {},
  };

  for (const ds of DATASETS) {
    const raw = JSON.parse(fs.readFileSync(path.resolve(ds.file), 'utf8'));
    const bars = raw.bars;
    const n = bars.length;

    const barMonths = new Array(n);
    const barDays = new Array(n);
    for (let i = 0; i < n; i++) {
      barMonths[i] = getSgtMonth(bars[i].time);
      barDays[i] = getFuturesTradingDay(bars[i].time);
    }

    let startIdx = -1;
    for (let i = 14; i < n; i++) {
      if (bars[i].time >= START_TS) {
        startIdx = i;
        break;
      }
    }
    if (startIdx === -1) {
      throw new Error(`No bars found >= ${START_TS} in ${ds.file}`);
    }

    const firstTradedUtc = new Date(bars[startIdx].time * 1000).toISOString();
    const lastTradedUtc = new Date(bars[n - 1].time * 1000).toISOString();
    const barsInWindow = n - startIdx;

    for (const preset of PRESETS) {
      const key = `${ds.symbol}_${preset.id}`;
      const signals = computeUtBotSignals(bars, preset.a, preset.c);

      let signalsInWindow = 0;
      let buySignalsInWindow = 0;
      let sellSignalsInWindow = 0;
      for (let i = startIdx; i < n; i++) {
        if (signals[i] === 1) {
          signalsInWindow++;
          buySignalsInWindow++;
        } else if (signals[i] === -1) {
          signalsInWindow++;
          sellSignalsInWindow++;
        }
      }

      const sweep = [];
      let bestOverall = null;
      let bestFtmo = null;
      let noSlResult = null;
      let ftmoPassCount = 0;

      for (const sl of SL_LEVELS) {
        const res = runBacktest(bars, signals, barMonths, barDays, startIdx, ds.mult, sl);
        sweep.push(res);
        if (sl === 0) noSlResult = res;

        if (
          bestOverall === null ||
          res.closed_net_pnl > bestOverall.closed_net_pnl
        ) {
          bestOverall = res;
        }
        if (res.ftmo_pass) {
          ftmoPassCount++;
          if (bestFtmo === null || res.closed_net_pnl > bestFtmo.closed_net_pnl) {
            bestFtmo = res;
          }
        }
      }

      results.combinations[key] = {
        symbol: ds.symbol,
        tv_symbol: raw.tv_symbol,
        mult: ds.mult,
        preset_id: preset.id,
        preset_name: preset.name,
        a: preset.a,
        c: preset.c,
        total_bars_file: n,
        warmup_bars_before_start: startIdx,
        start_bar_index: startIdx,
        first_traded_bar_utc: firstTradedUtc,
        last_traded_bar_utc: lastTradedUtc,
        bars_in_window: barsInWindow,
        signals_in_window: signalsInWindow,
        buy_signals_in_window: buySignalsInWindow,
        sell_signals_in_window: sellSignalsInWindow,
        ftmo_compliant_sl_count: ftmoPassCount,
        no_sl: noSlResult,
        best_overall: bestOverall,
        best_ftmo_compliant: bestFtmo,
        sweep,
      };

      console.log(
        `[${key}] bars=${barsInWindow} sigs=${signalsInWindow} | No-SL=$${noSlResult.closed_net_pnl} (FTMO:${noSlResult.ftmo_pass}) | Best=$${bestOverall.closed_net_pnl} @ SL=$${bestOverall.sl_usd} (FTMO:${bestOverall.ftmo_pass}) | BestFTMO=${bestFtmo ? `$${bestFtmo.closed_net_pnl} @ SL=$${bestFtmo.sl_usd}` : 'NONE'}`
      );
    }
  }

  const outPath = path.resolve('reports/utbot_oct_dec_15m.json');
  fs.writeFileSync(outPath, JSON.stringify(results, null, 2));
  console.log(`\nSaved results to ${outPath}`);
}

main();
