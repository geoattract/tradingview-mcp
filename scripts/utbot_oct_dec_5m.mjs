#!/usr/bin/env node
/**
 * UT Bot Universal [V1] ("All Buy / Sell (Color + Grey)") 5m Backtest
 * Period: From 2026-10-01 06:00:00 +08:00 SGT (2026-09-30T22:00:00Z, Unix 1790805600)
 *         or earliest available 5m bar >= index 14, to latest bar.
 * Instruments: MNQ1! ($2/pt), MGC1! ($10/pt), 1 contract, $2 flat fee per entry.
 * Presets: P1 (a=1.7, c=14), P2 (a=2.0, c=14).
 * SL Sweep: 0 (No SL), $10 to $2000 in $5 increments.
 * Risk: Monthly P&L breakdown (SGT), FTMO Futures Pro 50k ($1,000 daily DD, $3,000 monthly/overall DD).
 */

import fs from "node:fs";
import path from "node:path";

const START_UNIX = 1790805600; // 2026-09-30T22:00:00Z = 2026-10-01 06:00:00 +08:00 SGT
const FLAT_FEE = 2.0;

const INSTRUMENTS = [
  { key: "MNQ1", label: "MNQ1!", file: "reports/tv_max_MNQ1_5m.json", mult: 2.0 },
  { key: "MGC1", label: "MGC1!", file: "reports/tv_max_MGC1_5m.json", mult: 10.0 },
];

const PRESETS = [
  { key: "P1", label: "Preset 1 (a=1.7, c=14)", a: 1.7, c: 14 },
  { key: "P2", label: "Preset 2 (a=2.0, c=14)", a: 2.0, c: 14 },
];

const SL_LEVELS = [0];
for (let sl = 10; sl <= 2000; sl += 5) SL_LEVELS.push(sl);

const nyDateFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

function getSgtMonth(unixSec) {
  return new Date((unixSec + 8 * 3600) * 1000).toISOString().slice(0, 7);
}

function getSgtIso(unixSec) {
  return new Date((unixSec + 8 * 3600) * 1000).toISOString().replace("Z", "+08:00");
}

function getFuturesTradingDay(unixSec) {
  // Futures trading day rolls at 18:00 America/New_York (22:00 UTC EDT / 23:00 UTC EST).
  // Adding 6 hours shifts 18:00 NY to 00:00 next calendar day in NY timezone.
  return nyDateFmt.format(new Date((unixSec + 6 * 3600) * 1000));
}

function round2(v) {
  return Math.round(v * 100) / 100;
}

/**
 * Compute UT Bot Universal [V1] signals across the ENTIRE bar array.
 * Returns arrays: signals (0=none, 1=LONG, -1=SHORT), atr, trailStop.
 */
function computeUtBotSignals(bars, a, c) {
  const n = bars.length;
  const tr = new Float64Array(n);
  const atr = new Float64Array(n);
  const signals = new Int8Array(n); // 1 = BUY/LONG, -1 = SELL/SHORT, 0 = none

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

  let sumTr = 0;
  for (let i = 0; i < c; i++) sumTr += tr[i];
  atr[c - 1] = sumTr / c;

  for (let i = c; i < n; i++) {
    atr[i] = (atr[i - 1] * (c - 1) + tr[i]) / c;
  }

  let prevS = null;
  for (let i = c - 1; i < n; i++) {
    const close = bars[i].close;
    const prevClose = i > 0 ? bars[i - 1].close : close;
    const nLoss = a * atr[i];
    let s;
    if (prevS === null) {
      s = close - nLoss;
    } else if (close > prevS && prevClose > prevS) {
      s = Math.max(prevS, close - nLoss);
    } else if (close < prevS && prevClose < prevS) {
      s = Math.min(prevS, close + nLoss);
    } else if (close > prevS) {
      s = close - nLoss;
    } else {
      s = close + nLoss;
    }

    if (prevS !== null) {
      const rawBuy = prevClose <= prevS && close > s;
      const rawSell = prevClose >= prevS && close < s;
      if (rawBuy) signals[i] = 1;
      else if (rawSell) signals[i] = -1;
    }
    prevS = s;
  }

  return signals;
}

/**
 * Run backtest for a single SL level (0 = No SL, >0 = intrabar USD SL).
 */
function runBacktest(bars, signals, barMonth, barDay, startIdx, mult, slUsd) {
  const n = bars.length;
  let posSide = 0; // 0=flat, 1=LONG, -1=SHORT
  let entryPrice = 0;
  let entryBar = -1;

  let totalClosedNetPnl = 0;
  let trades = 0;
  let wins = 0;
  let losses = 0;
  let grossProfit = 0;
  let grossLoss = 0;
  let slHits = 0;
  let signalExits = 0;

  // Overall DD
  let eq = 0;
  let peak = 0;
  let overallMaxDd = 0;

  // Monthly P&L & Monthly DD (keyed by YYYY-MM in SGT)
  const monthlyPnl = { "2026-10": 0, "2026-11": 0, "2026-12": 0 };
  const monthlyState = Object.create(null); // month -> { eq, peak, maxDd }

  // Daily P&L & Intraday DD (keyed by Futures trading day YYYY-MM-DD)
  const dailyState = Object.create(null); // day -> { eq, peak, maxDd }

  function recordTrade(netPnl, exitIdx, isSl) {
    trades++;
    totalClosedNetPnl += netPnl;
    if (netPnl > 0) {
      wins++;
      grossProfit += netPnl;
    } else {
      losses++;
      grossLoss += -netPnl;
    }
    if (isSl) slHits++;
    else signalExits++;

    // Overall equity & DD
    eq += netPnl;
    if (eq > peak) peak = eq;
    const dd = peak - eq;
    if (dd > overallMaxDd) overallMaxDd = dd;

    // Monthly P&L & DD
    const m = barMonth[exitIdx];
    monthlyPnl[m] = (monthlyPnl[m] || 0) + netPnl;
    let ms = monthlyState[m];
    if (!ms) {
      ms = { eq: 0, peak: 0, maxDd: 0 };
      monthlyState[m] = ms;
    }
    ms.eq += netPnl;
    if (ms.eq > ms.peak) ms.peak = ms.eq;
    const mdd = ms.peak - ms.eq;
    if (mdd > ms.maxDd) ms.maxDd = mdd;

    // Daily P&L & Intraday DD
    const d = barDay[exitIdx];
    let ds = dailyState[d];
    if (!ds) {
      ds = { eq: 0, peak: 0, maxDd: 0 };
      dailyState[d] = ds;
    }
    ds.eq += netPnl;
    if (ds.eq > ds.peak) ds.peak = ds.eq;
    const ddd = ds.peak - ds.eq;
    if (ddd > ds.maxDd) ds.maxDd = ddd;
  }

  for (let i = startIdx; i < n; i++) {
    const b = bars[i];
    const sig = signals[i];
    let stoppedOutSide = 0;

    // 1. Intrabar SL check strictly AFTER entry bar
    if (posSide !== 0 && slUsd > 0 && i > entryBar) {
      if (posSide === 1) {
        const stopPrice = entryPrice - slUsd / mult;
        if (b.low <= stopPrice) {
          recordTrade(-slUsd - FLAT_FEE, i, true);
          stoppedOutSide = 1;
          posSide = 0;
        }
      } else {
        const stopPrice = entryPrice + slUsd / mult;
        if (b.high >= stopPrice) {
          recordTrade(-slUsd - FLAT_FEE, i, true);
          stoppedOutSide = -1;
          posSide = 0;
        }
      }
    }

    // 2. Bar close signal handling
    if (sig !== 0) {
      if (posSide === 0) {
        // Enter if not stopped out in the same direction on this bar
        if (sig !== stoppedOutSide) {
          posSide = sig;
          entryPrice = b.close;
          entryBar = i;
        }
      } else if (sig !== posSide) {
        // Opposite signal: close existing position and immediately reverse
        const gross =
          posSide === 1
            ? (b.close - entryPrice) * mult
            : (entryPrice - b.close) * mult;
        recordTrade(gross - FLAT_FEE, i, false);
        posSide = sig;
        entryPrice = b.close;
        entryBar = i;
      }
    }
  }

  // Open position MTM at final bar close
  let openNetPnl = 0;
  if (posSide !== 0) {
    const lastClose = bars[n - 1].close;
    const openGross =
      posSide === 1
        ? (lastClose - entryPrice) * mult
        : (entryPrice - lastClose) * mult;
    openNetPnl = openGross - FLAT_FEE;
  }
  const mtmPnl = totalClosedNetPnl + openNetPnl;

  // Aggregate Monthly DD
  let maxMonthlyDd = 0;
  const monthlyDd = { "2026-10": 0, "2026-11": 0, "2026-12": 0 };
  for (const m of Object.keys(monthlyState)) {
    const mdd = monthlyState[m].maxDd;
    monthlyDd[m] = round2(mdd);
    if (mdd > maxMonthlyDd) maxMonthlyDd = mdd;
  }

  // Aggregate Daily DD (max of worst single-day net loss and worst intraday peak-to-trough DD)
  let worstDayLoss = 0;
  let worstIntradayDd = 0;
  let worstDayDate = null;
  for (const d of Object.keys(dailyState)) {
    const ds = dailyState[d];
    const dayLoss = ds.eq < 0 ? -ds.eq : 0;
    if (dayLoss > worstDayLoss) worstDayLoss = dayLoss;
    if (ds.maxDd > worstIntradayDd) {
      worstIntradayDd = ds.maxDd;
      worstDayDate = d;
    }
  }
  const maxDailyDd = Math.max(worstDayLoss, worstIntradayDd);

  const ftmoPass =
    maxDailyDd < 1000 && maxMonthlyDd < 3000 && overallMaxDd < 3000;

  const profitFactor =
    grossLoss > 0 ? grossProfit / grossLoss : grossProfit > 0 ? 999999 : 0;

  return {
    sl_usd: slUsd,
    closed_net_pnl: round2(totalClosedNetPnl),
    mtm_pnl: round2(mtmPnl),
    open_position_pnl: round2(openNetPnl),
    trades,
    wins,
    losses,
    win_rate_pct: trades > 0 ? round2((wins / trades) * 100) : 0,
    profit_factor: round2(profitFactor),
    sl_hits: slHits,
    signal_exits: signalExits,
    overall_max_dd: round2(overallMaxDd),
    max_monthly_dd: round2(maxMonthlyDd),
    max_daily_dd: round2(maxDailyDd),
    worst_day_loss: round2(worstDayLoss),
    worst_intraday_dd: round2(worstIntradayDd),
    worst_day_date: worstDayDate,
    ftmo_pass: ftmoPass,
    monthly_pnl: {
      "2026-10": round2(monthlyPnl["2026-10"] || 0),
      "2026-11": round2(monthlyPnl["2026-11"] || 0),
      "2026-12": round2(monthlyPnl["2026-12"] || 0),
    },
    monthly_dd: monthlyDd,
  };
}

function main() {
  const output = {
    generated_at_utc: new Date().toISOString(),
    timeframe: "5m",
    target_start_utc: "2026-09-30T22:00:00Z",
    target_start_sgt: "2026-10-01T06:00:00+08:00",
    fee_per_entry_usd: FLAT_FEE,
    ftmo_rules: {
      account: "FTMO Futures Pro 50k",
      max_daily_dd_usd: 1000,
      max_monthly_dd_usd: 3000,
      max_overall_dd_usd: 3000,
    },
    sl_sweep: {
      includes_no_sl: true,
      min_usd: 10,
      max_usd: 2000,
      step_usd: 5,
      total_levels: SL_LEVELS.length,
    },
    results: {},
  };

  for (const inst of INSTRUMENTS) {
    const raw = JSON.parse(fs.readFileSync(inst.file, "utf8"));
    const bars = raw.bars;
    const n = bars.length;

    // Precompute SGT month and Futures trading day per bar
    const barMonth = new Array(n);
    const barDay = new Array(n);
    for (let i = 0; i < n; i++) {
      barMonth[i] = getSgtMonth(bars[i].time);
      barDay[i] = getFuturesTradingDay(bars[i].time);
    }

    // First bar i >= 14 with bar.time >= START_UNIX
    let startIdx = -1;
    for (let i = 14; i < n; i++) {
      if (bars[i].time >= START_UNIX) {
        startIdx = i;
        break;
      }
    }
    if (startIdx === -1) {
      throw new Error(`No bars found >= START_UNIX for ${inst.key}`);
    }

    for (const preset of PRESETS) {
      const comboKey = `${inst.key}_${preset.key}`;
      const signals = computeUtBotSignals(bars, preset.a, preset.c);

      let totalSignalsInRange = 0;
      let buySignalsInRange = 0;
      let sellSignalsInRange = 0;
      for (let i = startIdx; i < n; i++) {
        if (signals[i] === 1) {
          totalSignalsInRange++;
          buySignalsInRange++;
        } else if (signals[i] === -1) {
          totalSignalsInRange++;
          sellSignalsInRange++;
        }
      }

      const sweep = [];
      let noSlResult = null;
      let bestOverall = null;
      let bestFtmo = null;
      let ftmoPassCount = 0;

      for (const sl of SL_LEVELS) {
        const res = runBacktest(
          bars,
          signals,
          barMonth,
          barDay,
          startIdx,
          inst.mult,
          sl
        );
        sweep.push(res);
        if (sl === 0) noSlResult = res;
        if (!bestOverall || res.closed_net_pnl > bestOverall.closed_net_pnl) {
          bestOverall = res;
        }
        if (res.ftmo_pass) {
          ftmoPassCount++;
          if (!bestFtmo || res.closed_net_pnl > bestFtmo.closed_net_pnl) {
            bestFtmo = res;
          }
        }
      }

      output.results[comboKey] = {
        symbol: inst.label,
        preset: preset.label,
        a: preset.a,
        c: preset.c,
        multiplier_usd_per_pt: inst.mult,
        total_bars_in_file: n,
        traded_bars: n - startIdx,
        first_bar_in_file_utc: new Date(bars[0].time * 1000).toISOString(),
        first_traded_bar_idx: startIdx,
        first_traded_bar_utc: new Date(bars[startIdx].time * 1000).toISOString(),
        first_traded_bar_sgt: getSgtIso(bars[startIdx].time),
        last_traded_bar_utc: new Date(bars[n - 1].time * 1000).toISOString(),
        last_traded_bar_sgt: getSgtIso(bars[n - 1].time),
        signals_in_range: {
          total: totalSignalsInRange,
          buy: buySignalsInRange,
          sell: sellSignalsInRange,
        },
        ftmo_compliant_sl_count: ftmoPassCount,
        no_sl: noSlResult,
        best_overall_sl: bestOverall,
        best_ftmo_sl: bestFtmo,
        sweep,
      };
    }
  }

  const outPath = path.resolve("reports/utbot_oct_dec_5m.json");
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2));

  // Print concise summary table to stdout
  console.log("=== UT Bot v1 5m Backtest Summary (Oct–Dec 2026) ===");
  for (const [k, r] of Object.entries(output.results)) {
    console.log(`\n[${k}] ${r.symbol} | ${r.preset}`);
    console.log(
      `  Range: ${r.first_traded_bar_utc} to ${r.last_traded_bar_utc} (SGT: ${r.first_traded_bar_sgt} to ${r.last_traded_bar_sgt})`
    );
    console.log(
      `  Bars: ${r.traded_bars}/${r.total_bars_in_file} | Signals: ${r.signals_in_range.total} (Buy ${r.signals_in_range.buy}, Sell ${r.signals_in_range.sell})`
    );
    console.log(
      `  No-SL: Closed=$${r.no_sl.closed_net_pnl}, MTM=$${r.no_sl.mtm_pnl}, Oct=$${r.no_sl.monthly_pnl["2026-10"]}, Nov=$${r.no_sl.monthly_pnl["2026-11"]}, Dec=$${r.no_sl.monthly_pnl["2026-12"]}, Trades=${r.no_sl.trades}, WR=${r.no_sl.win_rate_pct}%, PF=${r.no_sl.profit_factor}, MaxDD=$${r.no_sl.overall_max_dd}, MoDD=$${r.no_sl.max_monthly_dd}, DayDD=$${r.no_sl.max_daily_dd}, FTMO=${r.no_sl.ftmo_pass}`
    );
    const bo = r.best_overall_sl;
    console.log(
      `  Best Overall SL=$${bo.sl_usd}: Closed=$${bo.closed_net_pnl}, MTM=$${bo.mtm_pnl}, Oct=$${bo.monthly_pnl["2026-10"]}, Nov=$${bo.monthly_pnl["2026-11"]}, Dec=$${bo.monthly_pnl["2026-12"]}, Trades=${bo.trades} (SL:${bo.sl_hits}/Sig:${bo.signal_exits}), WR=${bo.win_rate_pct}%, PF=${bo.profit_factor}, MaxDD=$${bo.overall_max_dd}, MoDD=$${bo.max_monthly_dd}, DayDD=$${bo.max_daily_dd}, FTMO=${bo.ftmo_pass}`
    );
    if (!bo.ftmo_pass) {
      const bf = r.best_ftmo_sl;
      if (bf) {
        console.log(
          `  Best FTMO SL=$${bf.sl_usd}: Closed=$${bf.closed_net_pnl}, MTM=$${bf.mtm_pnl}, Oct=$${bf.monthly_pnl["2026-10"]}, Nov=$${bf.monthly_pnl["2026-11"]}, Dec=$${bf.monthly_pnl["2026-12"]}, Trades=${bf.trades} (SL:${bf.sl_hits}/Sig:${bf.signal_exits}), WR=${bf.win_rate_pct}%, PF=${bf.profit_factor}, MaxDD=$${bf.overall_max_dd}, MoDD=$${bf.max_monthly_dd}, DayDD=$${bf.max_daily_dd}, FTMO=${bf.ftmo_pass} (${r.ftmo_compliant_sl_count}/${SL_LEVELS.length} SL levels pass)`
        );
      } else {
        console.log(`  Best FTMO SL: NONE (0/${SL_LEVELS.length} SL levels pass)`);
      }
    } else {
      console.log(
        `  Best Overall SL is already FTMO-compliant (${r.ftmo_compliant_sl_count}/${SL_LEVELS.length} SL levels pass).`
      );
    }
  }
  console.log(`\nSaved JSON to ${outPath}`);
}

main();
