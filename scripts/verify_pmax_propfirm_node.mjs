#!/usr/bin/env node
/**
 * Independent Node.js Verification Script for PMax Buy/Sell Trend [V1 Subpane]
 * Source spec: TradView_PMaxBuySellTrend_V1_271226.md
 *
 * Sweeps all 48 combinations:
 *   - 8 MA types: ["SMA", "EMA", "WMA", "TMA", "VAR", "WWMA", "ZLEMA", "TSF"]
 *   - 6 ATR Multipliers: [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
 * Fixed V1 parameters:
 *   - Source = hl2 = (H + L) / 2
 *   - MA Length = 10, ATR Length = 10, Wilder RMA ATR (ta.atr(10))
 *   - PMax one-way ratchet + Blue Line 3/4 Body Clearance (75%) gate
 * Datasets:
 *   - MGC1! ($10/pt): reports/bars_mgc_5m_oct_dec26.json + reports/mgc1_5m_oct_dec19_2026.json
 *   - MNQ1! ($2/pt):  reports/bars_mnq_5m_oct_dec26.json + reports/tv_max_MNQ1_5m.json
 * Execution:
 *   - 2 Contracts, Hard SL = $200, Round-Trip fee = $5.00 ($2.50 x 2)
 *   - Sessions: asian (08:00-14:30 SGT = 00:00-06:30 UTC; close open at session end) & 24h
 *   - Modes: NoTSL_SL200 & TSL_50_25_15 (stepped monotonic TSL 50/25/15 + Hard SL $200)
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, '..');
const REPORTS_DIR = path.join(ROOT, 'reports');

const MA_TYPES = ['SMA', 'EMA', 'WMA', 'TMA', 'VAR', 'WWMA', 'ZLEMA', 'TSF'];
const ATR_MULTS = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0];
const MA_LEN = 10;
const ATR_LEN = 10;
const QTY = 2;
const HARD_SL_USD = 200.0;
const RT_FEE_USD = 5.0; // $2.50 x 2 contracts
const REQ_BODY_RATIO = 0.75; // 3/4 Body Clearance (75%)

const INSTRUMENTS = [
  {
    symbol: 'MGC1!',
    pointValue: 10.0,
    files: ['bars_mgc_5m_oct_dec26.json', 'mgc1_5m_oct_dec19_2026.json'],
  },
  {
    symbol: 'MNQ1!',
    pointValue: 2.0,
    files: ['bars_mnq_5m_oct_dec26.json', 'tv_max_MNQ1_5m.json'],
  },
];

// =========================================================================
// 1. DATA LOADING & MERGING
// =========================================================================
function loadAndMergeBars(fileNames) {
  const byTime = new Map();
  for (const fname of fileNames) {
    const fullPath = path.join(REPORTS_DIR, fname);
    const raw = JSON.parse(fs.readFileSync(fullPath, 'utf8'));
    const arr = Array.isArray(raw) ? raw : raw.bars;
    for (const row of arr) {
      let bar;
      if (Array.isArray(row)) {
        bar = {
          t: Number(row[0]),
          o: Number(row[1]),
          h: Number(row[2]),
          l: Number(row[3]),
          c: Number(row[4]),
          v: Number(row[5] ?? 0),
        };
      } else {
        bar = {
          t: Number(row.time),
          o: Number(row.open),
          h: Number(row.high),
          l: Number(row.low),
          c: Number(row.close),
          v: Number(row.volume ?? 0),
        };
      }
      // Later file overwrites earlier file on overlapping timestamps (fresher/closed bar)
      byTime.set(bar.t, bar);
    }
  }
  const bars = Array.from(byTime.values()).sort((a, b) => a.t - b.t);
  return bars;
}

// =========================================================================
// 2. PINE SCRIPT v6 EXACT INDICATOR IMPLEMENTATIONS
// =========================================================================
function calcWilderATR(bars, len) {
  const n = bars.length;
  const tr = new Float64Array(n);
  const atr = new Float64Array(n).fill(NaN);

  for (let i = 0; i < n; i++) {
    if (i === 0) {
      tr[i] = bars[i].h - bars[i].l;
    } else {
      const pc = bars[i - 1].c;
      tr[i] = Math.max(
        bars[i].h - bars[i].l,
        Math.abs(bars[i].h - pc),
        Math.abs(bars[i].l - pc)
      );
    }
  }

  if (n < len) return atr;

  // Pine ta.rma seeds at index len - 1 with SMA of first len TR values
  let sum = 0;
  for (let i = 0; i < len; i++) sum += tr[i];
  let rma = sum / len;
  atr[len - 1] = rma;

  const alpha = 1.0 / len;
  for (let i = len; i < n; i++) {
    rma = alpha * tr[i] + (1.0 - alpha) * rma;
    atr[i] = rma;
  }
  return atr;
}

function calcSMA(src, len) {
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  let sum = 0;
  let validCount = 0;

  for (let i = 0; i < n; i++) {
    const v = src[i];
    if (!Number.isNaN(v)) {
      sum += v;
      validCount++;
    }
    if (i >= len) {
      const old = src[i - len];
      if (!Number.isNaN(old)) {
        sum -= old;
        validCount--;
      }
    }
    if (i >= len - 1 && validCount === len) {
      out[i] = sum / len;
    }
  }
  return out;
}

function calcEMA(src, len) {
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  if (n < len) return out;

  // Pine ta.ema seeds with first len non-na values' SMA
  const alpha = 2.0 / (len + 1.0);
  let sum = 0;
  let count = 0;
  let prev = NaN;

  for (let i = 0; i < n; i++) {
    const v = src[i];
    if (Number.isNaN(v)) continue;
    if (Number.isNaN(prev)) {
      sum += v;
      count++;
      if (count === len) {
        prev = sum / len;
        out[i] = prev;
      }
    } else {
      prev = alpha * v + (1.0 - alpha) * prev;
      out[i] = prev;
    }
  }
  return out;
}

function calcWMA(src, len) {
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  const denom = (len * (len + 1)) / 2;

  for (let i = len - 1; i < n; i++) {
    let acc = 0;
    let ok = true;
    for (let k = 0; k < len; k++) {
      const v = src[i - k];
      if (Number.isNaN(v)) {
        ok = false;
        break;
      }
      acc += (len - k) * v;
    }
    if (ok) out[i] = acc / denom;
  }
  return out;
}

function calcTMA(src, len) {
  // Pine: tma1 = int(math.ceil(maLen / 2.0)), tma2 = int(math.floor(maLen / 2.0)) + 1
  const tma1 = Math.ceil(len / 2.0);
  const tma2 = Math.floor(len / 2.0) + 1;
  return calcSMA(calcSMA(src, tma1), tma2);
}

function calcVAR(src, len) {
  // Pine:
  // valpha = 2.0 / (maLen + 1.0)
  // vud1 = src > src[1] ? (src - src[1]) : 0.0
  // vdd1 = src < src[1] ? (src[1] - src) : 0.0
  // vUD = math.sum(vud1, 9)
  // vDD = math.sum(vdd1, 9)
  // vCMO = (vUD + vDD) > 0.0 ? (vUD - vDD) / (vUD + vDD) : 0.0
  // maVar := na(maVar[1]) ? src : (valpha * math.abs(vCMO)) * src + (1.0 - valpha * math.abs(vCMO)) * maVar[1]
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  const vud1 = new Float64Array(n);
  const vdd1 = new Float64Array(n);

  for (let i = 1; i < n; i++) {
    if (src[i] > src[i - 1]) {
      vud1[i] = src[i] - src[i - 1];
    } else if (src[i] < src[i - 1]) {
      vdd1[i] = src[i - 1] - src[i];
    }
  }

  const valpha = 2.0 / (len + 1.0);
  let sumUD = 0;
  let sumDD = 0;
  let prev = NaN;

  for (let i = 0; i < n; i++) {
    sumUD += vud1[i];
    sumDD += vdd1[i];
    if (i >= 9) {
      sumUD -= vud1[i - 9];
      sumDD -= vdd1[i - 9];
    }
    let vCMO = 0.0;
    if (i >= 8 && sumUD + sumDD > 0.0) {
      vCMO = (sumUD - sumDD) / (sumUD + sumDD);
    }
    if (Number.isNaN(prev)) {
      prev = src[i];
    } else {
      const k = valpha * Math.abs(vCMO);
      prev = k * src[i] + (1.0 - k) * prev;
    }
    out[i] = prev;
  }
  return out;
}

function calcWWMA(src, len) {
  // Pine:
  // wwAlpha = 1.0 / maLen
  // maWwma := na(maWwma[1]) ? src : wwAlpha * src + (1.0 - wwAlpha) * maWwma[1]
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  const alpha = 1.0 / len;
  let prev = NaN;

  for (let i = 0; i < n; i++) {
    if (Number.isNaN(prev)) {
      prev = src[i];
    } else {
      prev = alpha * src[i] + (1.0 - alpha) * prev;
    }
    out[i] = prev;
  }
  return out;
}

function calcZLEMA(src, len) {
  // Pine:
  // zxLag = maLen % 2 == 0 ? int(maLen / 2) : int((maLen - 1) / 2)
  // zxEmaData = src + (src - nz(src[zxLag], src))
  // maZlema = ta.ema(zxEmaData, maLen)
  const n = src.length;
  const lag = len % 2 === 0 ? len / 2 : (len - 1) / 2;
  const zxData = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const lagged = i >= lag ? src[i - lag] : src[i];
    zxData[i] = src[i] + (src[i] - lagged);
  }
  return calcEMA(zxData, len);
}

function calcLinreg(src, len, offset) {
  // Pine ta.linreg(source, length, offset):
  // OLS over x = 0..len-1 (0 = oldest, len-1 = newest), evaluated at x = (len - 1) - offset
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  const xMean = (len - 1) / 2.0;
  let sxx = 0;
  for (let j = 0; j < len; j++) {
    const dx = j - xMean;
    sxx += dx * dx;
  }
  const xEval = len - 1 - offset;

  for (let i = len - 1; i < n; i++) {
    let ySum = 0;
    for (let j = 0; j < len; j++) {
      ySum += src[i - (len - 1) + j];
    }
    const yMean = ySum / len;
    let sxy = 0;
    for (let j = 0; j < len; j++) {
      sxy += (j - xMean) * (src[i - (len - 1) + j] - yMean);
    }
    const slope = sxy / sxx;
    const intercept = yMean - slope * xMean;
    out[i] = intercept + slope * xEval;
  }
  return out;
}

function calcTSF(src, len) {
  // Pine: lrc0 = ta.linreg(src, maLen, 0), lrc1 = ta.linreg(src, maLen, 1), maTsf = lrc0 + (lrc0 - lrc1)
  const lrc0 = calcLinreg(src, len, 0);
  const lrc1 = calcLinreg(src, len, 1);
  const n = src.length;
  const out = new Float64Array(n).fill(NaN);
  for (let i = 0; i < n; i++) {
    if (!Number.isNaN(lrc0[i]) && !Number.isNaN(lrc1[i])) {
      out[i] = lrc0[i] + (lrc0[i] - lrc1[i]);
    }
  }
  return out;
}

function computeAllMAs(src, len) {
  return {
    SMA: calcSMA(src, len),
    EMA: calcEMA(src, len),
    WMA: calcWMA(src, len),
    TMA: calcTMA(src, len),
    VAR: calcVAR(src, len),
    WWMA: calcWWMA(src, len),
    ZLEMA: calcZLEMA(src, len),
    TSF: calcTSF(src, len),
  };
}

// =========================================================================
// 3. PMAX ENGINE + 3/4 BODY CLEARANCE SIGNAL STATE MACHINE
// =========================================================================
function generateSignals(bars, mavg, xATR, atrMult) {
  const n = bars.length;
  // +1 = buySig, -1 = sellSig, 0 = none
  const signals = new Int8Array(n);

  let longStop = NaN;
  let shortStop = NaN;
  let pmaxDir = 1;
  let sigState = 0;

  for (let i = 0; i < n; i++) {
    const ma = mavg[i];
    const atr = xATR[i];
    if (Number.isNaN(ma) || Number.isNaN(atr)) continue;

    const rawLongStop = ma - atrMult * atr;
    const prevLongStop = Number.isNaN(longStop) ? rawLongStop : longStop;
    longStop = ma > prevLongStop ? Math.max(rawLongStop, prevLongStop) : rawLongStop;

    const rawShortStop = ma + atrMult * atr;
    const prevShortStop = Number.isNaN(shortStop) ? rawShortStop : shortStop;
    shortStop = ma < prevShortStop ? Math.min(rawShortStop, prevShortStop) : rawShortStop;

    const prevDir = pmaxDir;
    if (prevDir === -1 && ma > prevShortStop) {
      pmaxDir = 1;
    } else if (prevDir === 1 && ma < prevLongStop) {
      pmaxDir = -1;
    }

    const pmax = pmaxDir === 1 ? longStop : shortStop;
    if (Number.isNaN(pmax)) continue;

    const { o, c } = bars[i];
    const bodyTop = Math.max(o, c);
    const bodyBot = Math.min(o, c);
    const bodyLen = bodyTop - bodyBot;

    let bodyAboveBlue;
    if (bodyLen === 0.0) {
      bodyAboveBlue = c > ma;
    } else if (bodyBot >= ma) {
      bodyAboveBlue = true;
    } else if (bodyTop <= ma) {
      bodyAboveBlue = false;
    } else {
      bodyAboveBlue = (bodyTop - ma) / bodyLen >= REQ_BODY_RATIO;
    }

    let bodyBelowBlue;
    if (bodyLen === 0.0) {
      bodyBelowBlue = c < ma;
    } else if (bodyTop <= ma) {
      bodyBelowBlue = true;
    } else if (bodyBot >= ma) {
      bodyBelowBlue = false;
    } else {
      bodyBelowBlue = (ma - bodyBot) / bodyLen >= REQ_BODY_RATIO;
    }

    if (pmaxDir === 1 && bodyAboveBlue && sigState !== 1) {
      signals[i] = 1;
      sigState = 1;
    } else if (pmaxDir === -1 && bodyBelowBlue && sigState !== -1) {
      signals[i] = -1;
      sigState = -1;
    }
  }

  return signals;
}

// =========================================================================
// 4. PRECOMPUTE TIME HELPERS (UTC MINUTES & SGT DATE)
// =========================================================================
function precomputeTimeInfo(bars) {
  const n = bars.length;
  const inAsian = new Uint8Array(n);
  const sgtDate = new Array(n);

  for (let i = 0; i < n; i++) {
    const tSec = bars[i].t;
    // UTC minutes since midnight: [0, 1440)
    const secOfDayUtc = ((tSec % 86400) + 86400) % 86400;
    const utcMin = secOfDayUtc / 60;
    // Asian session: 08:00 - 14:30 SGT = 00:00 - 06:30 UTC (bars 00:00 .. 06:25)
    inAsian[i] = utcMin >= 0 && utcMin < 390 ? 1 : 0;

    // SGT = UTC + 8h
    const dSgt = new Date((tSec + 8 * 3600) * 1000);
    const yyyy = dSgt.getUTCFullYear();
    const mm = String(dSgt.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(dSgt.getUTCDate()).padStart(2, '0');
    sgtDate[i] = `${yyyy}-${mm}-${dd}`;
  }

  return { inAsian, sgtDate };
}

// =========================================================================
// 5. BACKTEST ENGINE & METRICS
// =========================================================================
function runBacktest(bars, signals, timeInfo, pointValue, session, mode) {
  const n = bars.length;
  const usdPerPt = pointValue * QTY;
  const slPts = HARD_SL_USD / usdPerPt;
  const useTsl = mode === 'TSL_50_25_15';
  const isAsian = session === 'asian';
  const { inAsian, sgtDate } = timeInfo;

  let pos = 0; // +1 long, -1 short, 0 flat
  let entryPx = 0;
  let entryBar = -1;
  let stopPx = 0;
  let peakUsd = 0;

  let trades = 0;
  let wins = 0;
  let netPnl = 0;
  let grossWins = 0;
  let grossLosses = 0;
  let equity = 0;
  let peakEquity = 0;
  let maxDd = 0;
  const dailyPnl = new Map();

  function closeTrade(exitPx, exitBarIdx) {
    const pnlPts = pos === 1 ? exitPx - entryPx : entryPx - exitPx;
    const tradeNet = pnlPts * usdPerPt - RT_FEE_USD;
    trades++;
    if (tradeNet > 0) {
      wins++;
      grossWins += tradeNet;
    } else if (tradeNet < 0) {
      grossLosses += Math.abs(tradeNet);
    }
    netPnl += tradeNet;
    equity += tradeNet;
    if (equity > peakEquity) peakEquity = equity;
    const dd = peakEquity - equity;
    if (dd > maxDd) maxDd = dd;

    const dayKey = sgtDate[exitBarIdx];
    dailyPnl.set(dayKey, (dailyPnl.get(dayKey) ?? 0) + tradeNet);

    pos = 0;
    entryPx = 0;
    entryBar = -1;
    stopPx = 0;
    peakUsd = 0;
  }

  function openTrade(dir, px, barIdx) {
    pos = dir;
    entryPx = px;
    entryBar = barIdx;
    stopPx = dir === 1 ? px - slPts : px + slPts;
    peakUsd = 0;
  }

  for (let i = 0; i < n; i++) {
    const bar = bars[i];
    const sig = signals[i];
    const inSess = isAsian ? inAsian[i] === 1 : true;

    // 1. If in Asian mode and we stepped outside session with an open trade, close at open of first out-of-session bar
    if (isAsian && !inSess && pos !== 0) {
      closeTrade(bar.o, i);
      continue;
    }

    // 2. Manage open position on bars after entry bar
    if (pos !== 0 && i > entryBar) {
      if (pos === 1) {
        // Check active stop (Hard SL or previously ratcheted TSL) first
        if (bar.l <= stopPx) {
          closeTrade(stopPx, i);
        } else {
          // Update TSL peak & ratchet monotonically from bar's high
          if (useTsl) {
            const favUsd = (bar.h - entryPx) * usdPerPt;
            if (favUsd > peakUsd) peakUsd = favUsd;
            if (peakUsd >= 50.0) {
              const steps = Math.floor((peakUsd - 50.0) / 15.0);
              const lockUsd = 25.0 + steps * 15.0;
              const candStop = entryPx + lockUsd / usdPerPt;
              if (candStop > stopPx) stopPx = candStop;
            }
          }
          // Opposite signal exit at bar close
          if (sig === -1) {
            closeTrade(bar.c, i);
          }
        }
      } else {
        // Short position
        if (bar.h >= stopPx) {
          closeTrade(stopPx, i);
        } else {
          if (useTsl) {
            const favUsd = (entryPx - bar.l) * usdPerPt;
            if (favUsd > peakUsd) peakUsd = favUsd;
            if (peakUsd >= 50.0) {
              const steps = Math.floor((peakUsd - 50.0) / 15.0);
              const lockUsd = 25.0 + steps * 15.0;
              const candStop = entryPx - lockUsd / usdPerPt;
              if (candStop < stopPx) stopPx = candStop;
            }
          }
          if (sig === 1) {
            closeTrade(bar.c, i);
          }
        }
      }
    }

    // 3. Entry on confirmed bar close if in session
    if (inSess) {
      if (sig === 1 && pos !== 1) {
        openTrade(1, bar.c, i);
      } else if (sig === -1 && pos !== -1) {
        openTrade(-1, bar.c, i);
      }
    }
  }

  // Close any open trade at end of dataset
  if (pos !== 0) {
    closeTrade(bars[n - 1].c, n - 1);
  }

  let worstDayPnl = 0;
  for (const val of dailyPnl.values()) {
    if (val < worstDayPnl) worstDayPnl = val;
  }

  const winRate = trades > 0 ? (wins / trades) * 100.0 : 0.0;
  const roi50kPct = (netPnl / 50000.0) * 100.0;
  const pf = grossLosses > 0 ? grossWins / grossLosses : grossWins > 0 ? 999.0 : 0.0;
  const retToDd = maxDd > 0 ? netPnl / maxDd : netPnl > 0 ? 999.0 : 0.0;
  const propSafe = maxDd <= 2000.0 && worstDayPnl >= -1000.0;

  return {
    trades,
    win_rate: Number(winRate.toFixed(2)),
    net_pnl: Number(netPnl.toFixed(2)),
    roi_50k_pct: Number(roi50kPct.toFixed(2)),
    pf: Number(pf.toFixed(3)),
    max_dd: Number(maxDd.toFixed(2)),
    worst_day_pnl: Number(worstDayPnl.toFixed(2)),
    ret_to_dd: Number(retToDd.toFixed(3)),
    prop_safe: propSafe,
  };
}

// =========================================================================
// 6. MAIN SWEEP
// =========================================================================
function main() {
  const t0 = Date.now();
  const output = {
    meta: {
      engine: 'Node.js Independent Verifier',
      spec: 'TradView_PMaxBuySellTrend_V1_271226.md',
      generated_at_utc: new Date().toISOString(),
      ma_types: MA_TYPES,
      atr_mults: ATR_MULTS,
      ma_len: MA_LEN,
      atr_len: ATR_LEN,
      source: 'hl2',
      body_clearance: '3/4 (75%)',
      contracts: QTY,
      hard_sl_usd: HARD_SL_USD,
      rt_fee_usd: RT_FEE_USD,
      sessions: ['asian', '24h'],
      modes: ['NoTSL_SL200', 'TSL_50_25_15'],
    },
    instruments: {},
  };

  for (const inst of INSTRUMENTS) {
    const bars = loadAndMergeBars(inst.files);
    const n = bars.length;
    const hl2 = new Float64Array(n);
    for (let i = 0; i < n; i++) hl2[i] = (bars[i].h + bars[i].l) / 2.0;

    const xATR = calcWilderATR(bars, ATR_LEN);
    const allMAs = computeAllMAs(hl2, MA_LEN);
    const timeInfo = precomputeTimeInfo(bars);

    const results = [];

    for (const maType of MA_TYPES) {
      const mavg = allMAs[maType];
      for (const atrMult of ATR_MULTS) {
        const signals = generateSignals(bars, mavg, xATR, atrMult);
        let buyCount = 0;
        let sellCount = 0;
        for (let i = 0; i < n; i++) {
          if (signals[i] === 1) buyCount++;
          else if (signals[i] === -1) sellCount++;
        }

        const comboEntry = {
          ma_type: maType,
          atr_mult: atrMult,
          total_buy_signals: buyCount,
          total_sell_signals: sellCount,
          asian: {},
          '24h': {},
        };

        for (const session of ['asian', '24h']) {
          for (const mode of ['NoTSL_SL200', 'TSL_50_25_15']) {
            comboEntry[session][mode] = runBacktest(
              bars,
              signals,
              timeInfo,
              inst.pointValue,
              session,
              mode
            );
          }
        }

        results.push(comboEntry);
      }
    }

    output.instruments[inst.symbol] = {
      symbol: inst.symbol,
      point_value: inst.pointValue,
      bars_count: n,
      first_bar_utc: new Date(bars[0].t * 1000).toISOString(),
      last_bar_utc: new Date(bars[n - 1].t * 1000).toISOString(),
      combos: results,
    };

    // Print Top 5 summary for each session & mode
    console.log(`\n====================================================================`);
    console.log(`${inst.symbol} (${n} bars: ${output.instruments[inst.symbol].first_bar_utc} -> ${output.instruments[inst.symbol].last_bar_utc})`);
    console.log(`====================================================================`);
    for (const session of ['asian', '24h']) {
      for (const mode of ['NoTSL_SL200', 'TSL_50_25_15']) {
        const ranked = [...results].sort((a, b) => b[session][mode].net_pnl - a[session][mode].net_pnl);
        console.log(`\n--- ${inst.symbol} | ${session.toUpperCase()} | ${mode} (Top 5 by Net P&L) ---`);
        for (let k = 0; k < 5; k++) {
          const r = ranked[k];
          const m = r[session][mode];
          console.log(
            `#${k + 1} ${r.ma_type.padEnd(5)} x${r.atr_mult.toFixed(1)} | ` +
            `Trades:${String(m.trades).padStart(4)} | WR:${m.win_rate.toFixed(2).padStart(6)}% | ` +
            `Net:$${m.net_pnl.toFixed(2).padStart(9)} | ROI:${m.roi_50k_pct.toFixed(2).padStart(6)}% | ` +
            `PF:${m.pf.toFixed(3).padStart(5)} | MaxDD:$${m.max_dd.toFixed(2).padStart(8)} | ` +
            `WorstDay:$${m.worst_day_pnl.toFixed(2).padStart(8)} | Ret/DD:${m.ret_to_dd.toFixed(3).padStart(6)} | Safe:${m.prop_safe}`
          );
        }
      }
    }
  }

  const outPath = path.join(REPORTS_DIR, 'pmax_propfirm_node_verify.json');
  fs.writeFileSync(outPath, JSON.stringify(output, null, 2));
  console.log(`\nSaved full results to ${outPath} in ${Date.now() - t0} ms.`);
}

main();
