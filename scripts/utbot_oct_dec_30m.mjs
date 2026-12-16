import fs from 'node:fs';
import path from 'node:path';

const START_UNIX = 1790805600; // 2026-09-30T22:00:00Z / 2026-10-01 06:00:00 +08:00 (SGT)
const FEE_PER_ENTRY = 2.0;

const DATASETS = [
  { symbol: 'MNQ1', file: 'reports/tv_max_MNQ1_30m.json', mult: 2.0 },
  { symbol: 'MGC1', file: 'reports/tv_max_MGC1_30m.json', mult: 10.0 },
];

const PRESETS = [
  { id: 'P1', label: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { id: 'P2', label: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

const SL_LEVELS = [0];
for (let sl = 10; sl <= 3000; sl += 10) SL_LEVELS.push(sl);

const nyDateFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function getSgtMonth(unixSec) {
  return new Date((unixSec + 8 * 3600) * 1000).toISOString().slice(0, 7);
}

function getFuturesTradingDay(unixSec) {
  // Futures day rolls at 18:00 America/New_York (22:00 UTC in EDT, 23:00 UTC in EST)
  // Shifting +6h aligns 18:00 NY to 00:00 next calendar day in NY
  return nyDateFmt.format(new Date((unixSec + 6 * 3600) * 1000));
}

function computeUTBotSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Float64Array(n);
  const atr = new Float64Array(n);
  atr.fill(NaN);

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
  }

  // Wilder's RMA ATR(c): bar c-1 = SMA(TR[0..c-1]); bar i >= c = (prev_atr * (c - 1) + tr[i]) / c
  if (n >= c) {
    let sum = 0;
    for (let i = 0; i < c; i++) sum += tr[i];
    atr[c - 1] = sum / c;
    for (let i = c; i < n; i++) {
      atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
    }
  }

  // Trailing stop s & signals
  const signals = new Array(n).fill(null); // 'LONG' | 'SHORT' | null
  let prevS = null;

  for (let i = 0; i < n; i++) {
    if (Number.isNaN(atr[i])) continue;
    const close = bars[i].close;
    const prevClose = i > 0 ? bars[i - 1].close : close;
    const nLoss = a * atr[i];

    let s;
    if (prevS === null) {
      s = close - nLoss;
    } else {
      if (close > prevS && prevClose > prevS) {
        s = Math.max(prevS, close - nLoss);
      } else if (close < prevS && prevClose < prevS) {
        s = Math.min(prevS, close + nLoss);
      } else if (close > prevS) {
        s = close - nLoss;
      } else {
        s = close + nLoss;
      }

      if (i >= c) {
        const rawBuy = prevClose <= prevS && close > s;
        const rawSell = prevClose >= prevS && close < s;
        if (rawBuy) signals[i] = 'LONG';
        else if (rawSell) signals[i] = 'SHORT';
      }
    }
    prevS = s;
  }

  return signals;
}

function runBacktest(bars, signals, startIdx, mult, slUsd, barMonthSGT, barTradingDay) {
  const n = bars.length;
  let pos = null; // { side, entryPrice, entryBar }

  let closedNetPnl = 0;
  let trades = 0;
  let wins = 0;
  let losses = 0;
  let grossProfit = 0;
  let grossLoss = 0;
  let slHits = 0;
  let signalExits = 0;

  // Overall drawdown
  let eq = 0;
  let peak = 0;
  let maxDrawdown = 0;

  // Monthly tracking
  const monthlyPnl = { '2026-10': 0, '2026-11': 0, '2026-12': 0 };
  const monthlyState = {}; // month -> { eq, peak, maxDD }

  // Daily tracking
  let currentDay = null;
  let dayPnl = 0;
  let dayPeak = 0;
  let dayMaxDD = 0;
  let maxDailyDD = 0;
  let worstDayNetLoss = 0;

  function flushDay() {
    if (currentDay === null) return;
    const netLoss = dayPnl < 0 ? -dayPnl : 0;
    if (netLoss > worstDayNetLoss) worstDayNetLoss = netLoss;
    const effDailyDD = Math.max(netLoss, dayMaxDD);
    if (effDailyDD > maxDailyDD) maxDailyDD = effDailyDD;
  }

  function recordTrade(netPnl, barIdx, reason) {
    closedNetPnl += netPnl;
    trades++;
    if (netPnl > 0) {
      wins++;
      grossProfit += netPnl;
    } else if (netPnl < 0) {
      losses++;
      grossLoss += -netPnl;
    }
    if (reason === 'SL') slHits++;
    else signalExits++;

    // Overall equity & DD
    eq += netPnl;
    if (eq > peak) peak = eq;
    const dd = peak - eq;
    if (dd > maxDrawdown) maxDrawdown = dd;

    // Monthly P&L & DD
    const m = barMonthSGT[barIdx];
    monthlyPnl[m] = (monthlyPnl[m] || 0) + netPnl;
    let ms = monthlyState[m];
    if (!ms) {
      ms = { eq: 0, peak: 0, maxDD: 0 };
      monthlyState[m] = ms;
    }
    ms.eq += netPnl;
    if (ms.eq > ms.peak) ms.peak = ms.eq;
    const mdd = ms.peak - ms.eq;
    if (mdd > ms.maxDD) ms.maxDD = mdd;

    // Daily P&L & DD
    const d = barTradingDay[barIdx];
    if (d !== currentDay) {
      flushDay();
      currentDay = d;
      dayPnl = 0;
      dayPeak = 0;
      dayMaxDD = 0;
    }
    dayPnl += netPnl;
    if (dayPnl > dayPeak) dayPeak = dayPnl;
    const ddd = dayPeak - dayPnl;
    if (ddd > dayMaxDD) dayMaxDD = ddd;
  }

  for (let i = startIdx; i < n; i++) {
    const bar = bars[i];
    const sig = signals[i];
    let stoppedOutSide = null;

    // 1. Check intrabar SL strictly AFTER entry bar
    if (pos !== null && slUsd > 0 && i > pos.entryBar) {
      if (pos.side === 'LONG') {
        const stopPrice = pos.entryPrice - slUsd / mult;
        if (bar.low <= stopPrice) {
          recordTrade(-slUsd - FEE_PER_ENTRY, i, 'SL');
          stoppedOutSide = 'LONG';
          pos = null;
        }
      } else {
        const stopPrice = pos.entryPrice + slUsd / mult;
        if (bar.high >= stopPrice) {
          recordTrade(-slUsd - FEE_PER_ENTRY, i, 'SL');
          stoppedOutSide = 'SHORT';
          pos = null;
        }
      }
    }

    // 2. Check close signal
    if (sig !== null) {
      if (stoppedOutSide !== null) {
        // Only enter opposite direction on the stop-out bar
        if (sig !== stoppedOutSide) {
          pos = { side: sig, entryPrice: bar.close, entryBar: i };
        }
      } else if (pos === null) {
        pos = { side: sig, entryPrice: bar.close, entryBar: i };
      } else if (pos.side !== sig) {
        const gross =
          pos.side === 'LONG'
            ? (bar.close - pos.entryPrice) * mult
            : (pos.entryPrice - bar.close) * mult;
        recordTrade(gross - FEE_PER_ENTRY, i, 'SIGNAL');
        pos = { side: sig, entryPrice: bar.close, entryBar: i };
      }
    }
  }

  flushDay();

  // Compute MTM P&L (including open position if any)
  let openUnrealizedNet = 0;
  if (pos !== null) {
    const lastClose = bars[n - 1].close;
    const openGross =
      pos.side === 'LONG'
        ? (lastClose - pos.entryPrice) * mult
        : (pos.entryPrice - lastClose) * mult;
    openUnrealizedNet = openGross - FEE_PER_ENTRY;
  }
  const mtmPnl = closedNetPnl + openUnrealizedNet;

  let maxMonthlyDD = 0;
  const monthlyDD = {};
  for (const [m, st] of Object.entries(monthlyState)) {
    monthlyDD[m] = round2(st.maxDD);
    if (st.maxDD > maxMonthlyDD) maxMonthlyDD = st.maxDD;
  }

  const winRate = trades > 0 ? (wins / trades) * 100 : 0;
  const profitFactor = grossLoss > 0 ? grossProfit / grossLoss : grossProfit > 0 ? 999.99 : 0;
  const ftmoPass = maxDailyDD < 1000 && maxMonthlyDD < 3000 && maxDrawdown < 3000;

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(closedNetPnl),
    mtm_pnl: round2(mtmPnl),
    monthly_pnl: {
      '2026-10': round2(monthlyPnl['2026-10'] || 0),
      '2026-11': round2(monthlyPnl['2026-11'] || 0),
      '2026-12': round2(monthlyPnl['2026-12'] || 0),
    },
    trades,
    wins,
    losses,
    win_rate_pct: round2(winRate),
    profit_factor: round2(profitFactor),
    max_drawdown: round2(maxDrawdown),
    max_monthly_dd: round2(maxMonthlyDD),
    monthly_dd: monthlyDD,
    max_daily_dd: round2(maxDailyDD),
    worst_day_net_loss: round2(worstDayNetLoss),
    sl_hits: slHits,
    signal_exits: signalExits,
    ftmo_pass: ftmoPass,
  };
}

function round2(v) {
  return Math.round(v * 100) / 100;
}

function main() {
  const output = {
    generated_at_utc: new Date().toISOString(),
    timeframe: '30m',
    start_unix: START_UNIX,
    start_utc: new Date(START_UNIX * 1000).toISOString(),
    start_sgt: '2026-10-01 06:00:00 +08:00',
    fee_per_entry: FEE_PER_ENTRY,
    ftmo_rules: {
      max_daily_dd: 1000,
      max_monthly_dd: 3000,
      max_overall_dd: 3000,
    },
    results: {},
  };

  for (const ds of DATASETS) {
    const raw = JSON.parse(fs.readFileSync(path.resolve(ds.file), 'utf8'));
    const bars = raw.bars;
    const startIdx = bars.findIndex((b, idx) => idx >= 14 && b.time >= START_UNIX);
    if (startIdx === -1) {
      throw new Error(`No bars found >= ${START_UNIX} in ${ds.file}`);
    }

    // Precompute SGT month and NY Futures trading day for bars in window
    const barMonthSGT = new Array(bars.length);
    const barTradingDay = new Array(bars.length);
    for (let i = startIdx; i < bars.length; i++) {
      barMonthSGT[i] = getSgtMonth(bars[i].time);
      barTradingDay[i] = getFuturesTradingDay(bars[i].time);
    }

    const firstTradedUtc = new Date(bars[startIdx].time * 1000).toISOString();
    const lastTradedUtc = new Date(bars[bars.length - 1].time * 1000).toISOString();
    const barsInWindow = bars.length - startIdx;

    for (const preset of PRESETS) {
      const signals = computeUTBotSignals(bars, preset.a, preset.c);
      let signalsInWindow = 0;
      for (let i = startIdx; i < bars.length; i++) {
        if (signals[i] !== null) signalsInWindow++;
      }

      const sweep = [];
      let noSl = null;
      let bestOverall = null;
      let bestFtmo = null;

      for (const sl of SL_LEVELS) {
        const res = runBacktest(bars, signals, startIdx, ds.mult, sl, barMonthSGT, barTradingDay);
        sweep.push(res);
        if (sl === 0) noSl = res;
        if (bestOverall === null || res.closed_net_pnl > bestOverall.closed_net_pnl) {
          bestOverall = res;
        }
        if (res.ftmo_pass) {
          if (bestFtmo === null || res.closed_net_pnl > bestFtmo.closed_net_pnl) {
            bestFtmo = res;
          }
        }
      }

      const key = `${ds.symbol}_${preset.id}`;
      output.results[key] = {
        symbol: ds.symbol,
        tv_symbol: raw.tv_symbol,
        multiplier: ds.mult,
        preset: preset.id,
        preset_label: preset.label,
        a: preset.a,
        c: preset.c,
        total_bars_dataset: bars.length,
        start_bar_index: startIdx,
        first_traded_bar_utc: firstTradedUtc,
        last_traded_bar_utc: lastTradedUtc,
        bars_in_window: barsInWindow,
        signals_in_window: signalsInWindow,
        no_sl: noSl,
        best_overall: bestOverall,
        best_ftmo_compliant: bestFtmo,
        ftmo_compliant_sl_count: sweep.filter((r) => r.ftmo_pass).length,
        sweep,
      };
    }
  }

  const outPath = path.resolve('reports/utbot_oct_dec_30m.json');
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2));
  console.log(`Saved ${outPath}\n`);

  // Print concise summary table
  for (const [key, r] of Object.entries(output.results)) {
    console.log(`=== ${key} (${r.preset_label}) ===`);
    console.log(
      `Window: ${r.first_traded_bar_utc} -> ${r.last_traded_bar_utc} | Bars: ${r.bars_in_window} | Signals: ${r.signals_in_window}`
    );
    console.log(
      `No-SL: Net=$${r.no_sl.closed_net_pnl} | MTM=$${r.no_sl.mtm_pnl} | Oct=$${r.no_sl.monthly_pnl['2026-10']} Nov=$${r.no_sl.monthly_pnl['2026-11']} Dec=$${r.no_sl.monthly_pnl['2026-12']} | Trades=${r.no_sl.trades} WR=${r.no_sl.win_rate_pct}% PF=${r.no_sl.profit_factor} | MaxDD=$${r.no_sl.max_drawdown} MoDD=$${r.no_sl.max_monthly_dd} DayDD=$${r.no_sl.max_daily_dd} FTMO=${r.no_sl.ftmo_pass}`
    );
    const bo = r.best_overall;
    console.log(
      `Best Overall (SL=$${bo.sl_usd}): Net=$${bo.closed_net_pnl} | MTM=$${bo.mtm_pnl} | Oct=$${bo.monthly_pnl['2026-10']} Nov=$${bo.monthly_pnl['2026-11']} Dec=$${bo.monthly_pnl['2026-12']} | Trades=${bo.trades} WR=${bo.win_rate_pct}% PF=${bo.profit_factor} | MaxDD=$${bo.max_drawdown} MoDD=$${bo.max_monthly_dd} DayDD=$${bo.max_daily_dd} SL/Sig=${bo.sl_hits}/${bo.signal_exits} FTMO=${bo.ftmo_pass}`
    );
    if (!bo.ftmo_pass) {
      const bf = r.best_ftmo_compliant;
      if (bf) {
        console.log(
          `Best FTMO-Compliant (SL=$${bf.sl_usd}): Net=$${bf.closed_net_pnl} | MTM=$${bf.mtm_pnl} | Oct=$${bf.monthly_pnl['2026-10']} Nov=$${bf.monthly_pnl['2026-11']} Dec=$${bf.monthly_pnl['2026-12']} | Trades=${bf.trades} WR=${bf.win_rate_pct}% PF=${bf.profit_factor} | MaxDD=$${bf.max_drawdown} MoDD=$${bf.max_monthly_dd} DayDD=$${bf.max_daily_dd} SL/Sig=${bf.sl_hits}/${bf.signal_exits} FTMO=${bf.ftmo_pass}`
        );
      } else {
        console.log(`Best FTMO-Compliant: NONE (${r.ftmo_compliant_sl_count} compliant SL levels)`);
      }
    }
    console.log('');
  }
}

main();
