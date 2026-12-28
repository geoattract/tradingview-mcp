#!/usr/bin/env node

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import {
  INSTRUMENT_SPECS,
  getInstrumentSpec,
  isWorkingStopOrder,
  calculateInitialSlPrice,
  computeQuantizedTslStop,
  evaluateTslAndManualSlTick,
  evaluateRepriceSlOrder,
  buildPositionKey,
  loadRuntimeConfigFromDisk,
  updateRuntimeConfig,
  loadTslStateFromDisk,
  saveTslStateToDisk
} from './tv_middlebridge.mjs';

let passed = 0;
let failed = 0;

function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log(`✅ PASS: ${name}`);
  } catch (err) {
    failed += 1;
    console.error(`❌ FAIL: ${name}\n   ${err.message}`);
  }
}

// -------------------------------------------------------------
// 1. Universal Instrument Spec Lookup & Helper Sanity
// -------------------------------------------------------------
test('getInstrumentSpec: futures roots & stock fallback', () => {
  assert.deepEqual(getInstrumentSpec('COMEX_MINI:MGCJ2027'), INSTRUMENT_SPECS.MGC);
  assert.deepEqual(getInstrumentSpec('CME_MINI:MNQ1!'), INSTRUMENT_SPECS.MNQ);
  assert.deepEqual(getInstrumentSpec('NASDAQ:NVDA'), { pointValue: 1, tick: 0.01 });
  assert.deepEqual(getInstrumentSpec('PDD'), { pointValue: 1, tick: 0.01 });
});

test('isWorkingStopOrder: matches working opposite-side stop orders & rejects limits/same-side/filled', () => {
  const stopOrd = { id: 's1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, stopPrice: 2980.0, status: 6 };
  const stopLimitOrd = { id: 's2', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 4, stopPrice: 2980.0, status: 'working' };
  const limitOrd = { id: 'l1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 1, limitPrice: 3010.0, status: 6 };
  const sameSideStop = { id: 's3', symbol: 'COMEX_MINI:MGCJ2027', side: 1, type: 3, stopPrice: 3020.0, status: 6 };
  const filledStop = { id: 's4', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, stopPrice: 2980.0, status: 2 };

  assert.equal(isWorkingStopOrder(stopOrd, { posSide: 1, symbol: 'COMEX_MINI:MGCJ2027', symbolRoot: 'MGC' }), true);
  assert.equal(isWorkingStopOrder(stopLimitOrd, { posSide: 1, symbol: 'COMEX_MINI:MGCJ2027', symbolRoot: 'MGC' }), true);
  assert.equal(isWorkingStopOrder(limitOrd, { posSide: 1, symbol: 'COMEX_MINI:MGCJ2027', symbolRoot: 'MGC' }), false);
  assert.equal(isWorkingStopOrder(sameSideStop, { posSide: 1, symbol: 'COMEX_MINI:MGCJ2027', symbolRoot: 'MGC' }), false);
  assert.equal(isWorkingStopOrder(filledStop, { posSide: 1, symbol: 'COMEX_MINI:MGCJ2027', symbolRoot: 'MGC' }), false);
});

test('calculateInitialSlPrice: USD, points, off, futures & stocks', () => {
  // MGC 1x LONG @ 3000.0, -$200 => 20 pts => 2980.0
  assert.equal(calculateInitialSlPrice({ side: 1, basePrice: 3000.0, qty: 1, slMode: 'usd', slValue: 200, symbol: 'COMEX_MINI:MGCJ2027' }), 2980.0);
  // MGC 2x SHORT @ 3000.0, -$200 => 10 pts => 3010.0
  assert.equal(calculateInitialSlPrice({ side: -1, basePrice: 3000.0, qty: 2, slMode: 'usd', slValue: 200, symbol: 'COMEX_MINI:MGCJ2027' }), 3010.0);
  // MNQ 2x LONG @ 20500.25, 15 points => 20485.25
  assert.equal(calculateInitialSlPrice({ side: 1, basePrice: 20500.25, qty: 2, slMode: 'points', slValue: 15, symbol: 'CME_MINI:MNQH2027' }), 20485.25);
  // Stock NVDA 100 shares LONG @ 120.00, -$200 => $2.00/sh => 118.00
  assert.equal(calculateInitialSlPrice({ side: 1, basePrice: 120.0, qty: 100, slMode: 'usd', slValue: 200, symbol: 'NASDAQ:NVDA' }), 118.0);
  // Off or zero
  assert.equal(calculateInitialSlPrice({ side: 1, basePrice: 3000.0, qty: 1, slMode: 'off', slValue: 200, symbol: 'MGC' }), null);
  assert.equal(calculateInitialSlPrice({ side: 1, basePrice: 3000.0, qty: 1, slMode: 'usd', slValue: 0, symbol: 'MGC' }), null);
});

// -------------------------------------------------------------
// 2. Stepped Monotonic Auto-TSL: Default Trigger $100 / Trail $50 / Step $25
// -------------------------------------------------------------
function runTslProgressionScenario({ label, symbol, side, qty, avgPrice, initialStop, expectedAt50, expectedAt75, expectedAt100 }) {
  const cfg = {
    slApplyManual: false,
    slMode: 'off',
    slValue: 0,
    tslEnabled: true,
    tslTriggerUsd: 100,
    tslTrailUsd: 50,
    tslStepUsd: 25
  };
  const watermarks = new Map();
  const processedSl = new Set();
  const verifiedSl = new Set();
  const cancelledSl = new Set();
  const stopOrder = {
    id: 'sl_1',
    symbol,
    side: -side,
    type: 3,
    qty,
    stopPrice: initialStop,
    status: 6,
    customFields: { outsideRTH: true }
  };

  // Peak $99 -> not armed, 0 modify actions
  const t99 = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 99 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t99.active, true, `${label}: active at $99`);
  assert.equal(t99.tslModifyActions.length, 0, `${label}: no modify at $99`);
  const key = buildPositionKey({ symbol, side, qty, avgPrice });
  assert.equal(watermarks.get(key).armed, false, `${label}: not armed at $99`);
  assert.equal(watermarks.get(key).peakPnlUsd, 99, `${label}: peak=99`);

  // Peak $100 -> armed, locks +$50
  const t100 = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 100 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(watermarks.get(key).armed, true, `${label}: armed at $100`);
  assert.equal(t100.tslModifyActions.length, 1, `${label}: 1 modify at $100`);
  assert.equal(t100.tslModifyActions[0].lockedPnlUsd, 50, `${label}: locked $50`);
  assert.equal(t100.tslModifyActions[0].newStopPrice, expectedAt50, `${label}: stop at +$50`);
  stopOrder.stopPrice = expectedAt50;

  // Peak $118 -> stays at +$50 (step filter prevents spam)
  const t118 = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 118 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(watermarks.get(key).peakPnlUsd, 118, `${label}: peak=118`);
  assert.equal(t118.tslModifyActions.length, 0, `${label}: 0 modify at $118 (step filter)`);

  // Peak $125 -> ratchets to +$75
  const t125 = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 125 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t125.tslModifyActions.length, 1, `${label}: 1 modify at $125`);
  assert.equal(t125.tslModifyActions[0].lockedPnlUsd, 75, `${label}: locked $75`);
  assert.equal(t125.tslModifyActions[0].newStopPrice, expectedAt75, `${label}: stop at +$75`);
  stopOrder.stopPrice = expectedAt75;

  // Peak $150 -> ratchets to +$100
  const t150 = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 150 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t150.tslModifyActions.length, 1, `${label}: 1 modify at $150`);
  assert.equal(t150.tslModifyActions[0].lockedPnlUsd, 100, `${label}: locked $100`);
  assert.equal(t150.tslModifyActions[0].newStopPrice, expectedAt100, `${label}: stop at +$100`);
  stopOrder.stopPrice = expectedAt100;

  // Pullback from $150 to $110 -> watermark stays $150, SL NEVER widens
  const tPullback = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side, qty, avgPrice, unrealizedPl: 110 }],
    orders: [stopOrder],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(watermarks.get(key).peakPnlUsd, 150, `${label}: watermark stays $150 on pullback`);
  assert.equal(tPullback.tslModifyActions.length, 0, `${label}: 0 modify on pullback`);
  assert.equal(stopOrder.stopPrice, expectedAt100, `${label}: SL never widens`);
}

test('TSL progression ($100/$50/$25): MGC 1x & 2x (LONG & SHORT)', () => {
  // MGC: pointValue=10, tick=0.1
  runTslProgressionScenario({
    label: 'MGC 1x LONG',
    symbol: 'COMEX_MINI:MGCJ2027',
    side: 1,
    qty: 1,
    avgPrice: 3000.0,
    initialStop: 2980.0,
    expectedAt50: 3005.0,
    expectedAt75: 3007.5,
    expectedAt100: 3010.0
  });
  runTslProgressionScenario({
    label: 'MGC 1x SHORT',
    symbol: 'COMEX_MINI:MGCJ2027',
    side: -1,
    qty: 1,
    avgPrice: 3000.0,
    initialStop: 3020.0,
    expectedAt50: 2995.0,
    expectedAt75: 2992.5,
    expectedAt100: 2990.0
  });
  runTslProgressionScenario({
    label: 'MGC 2x LONG',
    symbol: 'COMEX_MINI:MGCJ2027',
    side: 1,
    qty: 2,
    avgPrice: 3000.0,
    initialStop: 2990.0,
    expectedAt50: 3002.5,
    expectedAt75: 3003.8, // 75 / 20 = 3.75 -> rounds to 0.1 tick => 3003.8
    expectedAt100: 3005.0
  });
  runTslProgressionScenario({
    label: 'MGC 2x SHORT',
    symbol: 'COMEX_MINI:MGCJ2027',
    side: -1,
    qty: 2,
    avgPrice: 3000.0,
    initialStop: 3010.0,
    expectedAt50: 2997.5,
    expectedAt75: 2996.3, // 3000 - 3.75 = 2996.25 -> Math.round(29962.5)/10 = 2996.3
    expectedAt100: 2995.0
  });
});

test('TSL progression ($100/$50/$25): MNQ 2x (LONG & SHORT)', () => {
  // MNQ: pointValue=2, tick=0.25 => 2x = $4/pt
  // +$50 = 12.5 pts, +$75 = 18.75 pts, +$100 = 25.0 pts
  runTslProgressionScenario({
    label: 'MNQ 2x LONG',
    symbol: 'CME_MINI:MNQH2027',
    side: 1,
    qty: 2,
    avgPrice: 20500.0,
    initialStop: 20450.0,
    expectedAt50: 20512.5,
    expectedAt75: 20518.75,
    expectedAt100: 20525.0
  });
  runTslProgressionScenario({
    label: 'MNQ 2x SHORT',
    symbol: 'CME_MINI:MNQH2027',
    side: -1,
    qty: 2,
    avgPrice: 20500.0,
    initialStop: 20550.0,
    expectedAt50: 20487.5,
    expectedAt75: 20481.25,
    expectedAt100: 20475.0
  });
});

test('TSL progression ($100/$50/$25): Stock NVDA 100 shares (LONG & SHORT)', () => {
  // NVDA: pointValue=1, tick=0.01 => 100 shares = $100/pt
  // +$50 = $0.50, +$75 = $0.75, +$100 = $1.00
  runTslProgressionScenario({
    label: 'NVDA 100 LONG',
    symbol: 'NASDAQ:NVDA',
    side: 1,
    qty: 100,
    avgPrice: 120.0,
    initialStop: 118.0,
    expectedAt50: 120.5,
    expectedAt75: 120.75,
    expectedAt100: 121.0
  });
  runTslProgressionScenario({
    label: 'NVDA 100 SHORT',
    symbol: 'NASDAQ:NVDA',
    side: -1,
    qty: 100,
    avgPrice: 120.0,
    initialStop: 122.0,
    expectedAt50: 119.5,
    expectedAt75: 119.25,
    expectedAt100: 119.0
  });
});

// -------------------------------------------------------------
// 3. Tight Trail ($100 / $25 / $25) -> locks +$75 at $100 peak
// -------------------------------------------------------------
test('TSL Trigger $100 / Trail $25 / Step $25 locks +$75 at $100 peak', () => {
  const watermarks = new Map();
  const res = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0, unrealizedPl: 100 }],
    orders: [{ id: 'sl1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, qty: 1, stopPrice: 2980.0, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 100, tslTrailUsd: 25, tslStepUsd: 25 },
    watermarks,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(res.tslModifyActions.length, 1);
  assert.equal(res.tslModifyActions[0].lockedPnlUsd, 75);
  assert.equal(res.tslModifyActions[0].newStopPrice, 3007.5);
});

// -------------------------------------------------------------
// 4. Monotonic Respect for Manual Tighter SL Drag
// -------------------------------------------------------------
test('Monotonic respect: skips if user manually dragged SL tighter than TSL target', () => {
  const watermarks = new Map();
  // Peak $125 with $100/$50/$25 -> TSL wants +$75 (3007.5 on MGC 1x LONG)
  // User manually dragged SL to +$90 (3009.0) -> TSL MUST emit 0 modify actions!
  const resLong = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0, unrealizedPl: 125 }],
    orders: [{ id: 'sl1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, qty: 1, stopPrice: 3009.0, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 },
    watermarks,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(resLong.tslModifyActions.length, 0);

  // SHORT equivalent: TSL wants +$75 (2992.5), user manually dragged SL to +$90 (2991.0) -> 0 modify actions
  const resShort = evaluateTslAndManualSlTick({
    positions: [{ id: 'p2', symbol: 'COMEX_MINI:MGCJ2027', side: -1, qty: 1, avgPrice: 3000.0, unrealizedPl: 125 }],
    orders: [{ id: 'sl2', symbol: 'COMEX_MINI:MGCJ2027', side: 1, type: 3, qty: 1, stopPrice: 2991.0, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 },
    watermarks: new Map(),
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(resShort.tslModifyActions.length, 0);
});

// -------------------------------------------------------------
// 5. Market-Safety Check
// -------------------------------------------------------------
test('Market-safety: never moves Long SL above markPrice or Short SL below markPrice', () => {
  // Long MGC 1x @ 3000.0, watermark already peaked at $150 (wants SL @ 3010.0),
  // but current markPrice gapped down to 3008.0 while curStop is 3005.0 -> MUST NOT move SL to 3010.0 above 3008.0!
  const wmLong = new Map();
  const keyLong = buildPositionKey({ symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0 });
  wmLong.set(keyLong, { peakPnlUsd: 150, armed: true });

  const resLong = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0, last: 3008.0, unrealizedPl: 80 }],
    orders: [{ id: 'sl1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, qty: 1, stopPrice: 3005.0, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 },
    watermarks: wmLong,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(resLong.tslModifyActions.length, 0);

  // Short MGC 1x @ 3000.0, watermark peaked at $150 (wants SL @ 2990.0),
  // but current markPrice bounced to 2992.0 while curStop is 2995.0 -> MUST NOT move SL to 2990.0 below 2992.0!
  const wmShort = new Map();
  const keyShort = buildPositionKey({ symbol: 'COMEX_MINI:MGCJ2027', side: -1, qty: 1, avgPrice: 3000.0 });
  wmShort.set(keyShort, { peakPnlUsd: 150, armed: true });

  const resShort = evaluateTslAndManualSlTick({
    positions: [{ id: 'p2', symbol: 'COMEX_MINI:MGCJ2027', side: -1, qty: 1, avgPrice: 3000.0, last: 2992.0, unrealizedPl: 80 }],
    orders: [{ id: 'sl2', symbol: 'COMEX_MINI:MGCJ2027', side: 1, type: 3, qty: 1, stopPrice: 2995.0, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 },
    watermarks: wmShort,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(resShort.tslModifyActions.length, 0);
});

test('Market-safe fallback (SHORT): stale peak +$153 past markPrice +$54 ratchets SL to 3633.7 (+$35) instead of freezing at 3638.2', () => {
  const symbol = 'COMEX_MINI:MGCJ2027';
  const wm = new Map();
  const key = buildPositionKey({ symbol, side: -1, qty: 3, avgPrice: 3634.9 });
  wm.set(key, { peakPnlUsd: 153, armed: true });

  // Verify pure helper computes 3630.4 for stale peak +$153 and 3633.7 for live +$54
  const staleCalc = computeQuantizedTslStop({
    peakOrPnlUsd: 153,
    triggerUsd: 30,
    trailUsd: 15,
    stepUsd: 10,
    avgPrice: 3634.9,
    absQty: 3,
    posSide: -1,
    spec: INSTRUMENT_SPECS.MGC
  });
  assert.equal(staleCalc.quantizedLockUsd, 135);
  assert.equal(staleCalc.stopPrice, 3630.4);

  const res = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side: -1, qty: 3, avgPrice: 3634.9, markPrice: 3633.1, unrealizedPl: 54 }],
    orders: [{ id: 'sl1', symbol, side: 1, type: 3, qty: 3, stopPrice: 3638.2, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 30, tslTrailUsd: 15, tslStepUsd: 10 },
    watermarks: wm,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(res.tslModifyActions.length, 1);
  assert.equal(res.tslModifyActions[0].newStopPrice, 3633.7);
  assert.equal(res.tslModifyActions[0].lockedPnlUsd, 35);
  assert.ok(res.tslModifyActions[0].newStopPrice > 3633.1, 'SHORT stop must stay above markPrice');
});

test('Market-safe fallback (LONG): stale peak +$153 past markPrice +$54 ratchets SL cleanly below markPrice', () => {
  const symbol = 'COMEX_MINI:MGCJ2027';
  const wm = new Map();
  const key = buildPositionKey({ symbol, side: 1, qty: 3, avgPrice: 3634.9 });
  wm.set(key, { peakPnlUsd: 153, armed: true });

  const res = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side: 1, qty: 3, avgPrice: 3634.9, markPrice: 3636.7, unrealizedPl: 54 }],
    orders: [{ id: 'sl1', symbol, side: -1, type: 3, qty: 3, stopPrice: 3631.6, status: 6 }],
    config: { slApplyManual: false, slMode: 'off', slValue: 0, tslEnabled: true, tslTriggerUsd: 30, tslTrailUsd: 15, tslStepUsd: 10 },
    watermarks: wm,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(res.tslModifyActions.length, 1);
  assert.equal(res.tslModifyActions[0].newStopPrice, 3636.1);
  assert.equal(res.tslModifyActions[0].lockedPnlUsd, 35);
  assert.ok(res.tslModifyActions[0].newStopPrice < 3636.7, 'LONG stop must stay below markPrice');
});

test('Smart TSL restore with stale peak past markPrice restores at market-safe TSL price instead of -$100 initial SL', () => {
  const symbol = 'COMEX_MINI:MGCJ2027';
  const wm = new Map();
  const key = buildPositionKey({ symbol, side: -1, qty: 3, avgPrice: 3634.9 });
  wm.set(key, { peakPnlUsd: 153, armed: true });

  const res = evaluateTslAndManualSlTick({
    positions: [{ id: 'p1', symbol, side: -1, qty: 3, avgPrice: 3634.9, markPrice: 3633.1, unrealizedPl: 54 }],
    orders: [], // Missing SL -> triggers Smart TSL Restore
    config: { slApplyManual: true, slMode: 'usd', slValue: 100, tslEnabled: true, tslTriggerUsd: 30, tslTrailUsd: 15, tslStepUsd: 10 },
    watermarks: wm,
    processedSlKeys: new Set(),
    verifiedSlKeys: new Set(),
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(res.initialSlActions.length, 1);
  assert.equal(res.initialSlActions[0].slSource, 'tsl_restore');
  assert.equal(res.initialSlActions[0].stopPrice, 3633.7);
  assert.ok(res.initialSlActions[0].stopPrice > 3633.1, 'Restored SHORT SL must be above markPrice');
});

// -------------------------------------------------------------
// 6. Manual Initial SL Auto-Attach State Machine
// -------------------------------------------------------------
test('Manual initial SL auto-attach: attaches once, skips if stop exists, respects user cancel, prunes when flat & re-attaches', () => {
  const cfg = { slApplyManual: true, slMode: 'usd', slValue: 200, tslEnabled: false, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 };
  const watermarks = new Map();
  const processedSl = new Set();
  const verifiedSl = new Set();
  const cancelledSl = new Set();
  const pos = { id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0 };

  // Tick 1: No stop -> emits initialSlActions @ 2980.0
  const t1 = evaluateTslAndManualSlTick({
    positions: [pos],
    orders: [],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t1.initialSlActions.length, 1);
  assert.equal(t1.initialSlActions[0].stopPrice, 2980.0);
  assert.equal(t1.initialSlActions[0].orderSide, -1);
  // Simulate broker verification after placing SL
  verifiedSl.add(t1.initialSlActions[0].key);

  // Tick 2: Working stop exists -> 0 actions
  const t2 = evaluateTslAndManualSlTick({
    positions: [pos],
    orders: [{ id: 's1', symbol: 'COMEX_MINI:MGCJ2027', side: -1, type: 3, qty: 1, stopPrice: 2980.0, status: 6 }],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t2.initialSlActions.length, 0);

  // Tick 3: User cancels the SL on TradingView while position stays open -> MUST NOT re-place!
  const t3 = evaluateTslAndManualSlTick({
    positions: [pos],
    orders: [],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t3.initialSlActions.length, 0);
  assert.equal(cancelledSl.size, 1);

  // Tick 4: Position closes (flat) -> all sets pruned
  const t4 = evaluateTslAndManualSlTick({
    positions: [],
    orders: [],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(processedSl.size, 0);
  assert.equal(verifiedSl.size, 0);
  assert.equal(cancelledSl.size, 0);
  assert.ok(t4.prunedKeys.length >= 1);

  // Tick 5: New manual trade opens -> re-attaches fresh SL
  const t5 = evaluateTslAndManualSlTick({
    positions: [pos],
    orders: [],
    config: cfg,
    watermarks,
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: cancelledSl,
    entryInFlightCount: 0
  });
  assert.equal(t5.initialSlActions.length, 1);
  assert.equal(t5.initialSlActions[0].stopPrice, 2980.0);
});

test('Manual initial SL auto-attach: skips immediately when Stop order already exists on first sight', () => {
  const cfg = { slApplyManual: true, slMode: 'usd', slValue: 200, tslEnabled: false, tslTriggerUsd: 100, tslTrailUsd: 50, tslStepUsd: 25 };
  const processedSl = new Set();
  const verifiedSl = new Set();
  const pos = { id: 'p2', symbol: 'NASDAQ:NVDA', side: 1, qty: 100, avgPrice: 120.0 };
  const existingStop = { id: 's2', symbol: 'NASDAQ:NVDA', side: -1, type: 3, qty: 100, stopPrice: 118.0, status: 6 };

  const res = evaluateTslAndManualSlTick({
    positions: [pos],
    orders: [existingStop],
    config: cfg,
    watermarks: new Map(),
    processedSlKeys: processedSl,
    verifiedSlKeys: verifiedSl,
    cancelledSlKeys: new Set(),
    entryInFlightCount: 0
  });
  assert.equal(res.initialSlActions.length, 0);
  assert.equal(processedSl.size, 1);
  assert.equal(verifiedSl.size, 1);
});

// -------------------------------------------------------------
// 7. Disk Persistence: Runtime Config (SL & TSL fields) + TSL Watermarks
// -------------------------------------------------------------
test('Runtime config persistence: SL & TSL fields (camelCase & snake_case) save and reload', () => {
  const tmpCfg = path.join(os.tmpdir(), `tv_bridge_sl_tsl_cfg_${process.pid}_${Date.now()}.json`);
  const tmpOther = path.join(os.tmpdir(), `tv_bridge_sl_tsl_other_${process.pid}_${Date.now()}.json`);
  try {
    const saved = updateRuntimeConfig({
      sl_mode: 'points',
      sl_value: 15,
      sl_apply_manual: false,
      tsl_enabled: true,
      tsl_trigger_usd: 120,
      tsl_trail_usd: 40,
      tsl_step_usd: 20
    }, tmpCfg);
    assert.equal(saved.slMode, 'points');
    assert.equal(saved.slValue, 15);
    assert.equal(saved.slApplyManual, false);
    assert.equal(saved.tslEnabled, true);
    assert.equal(saved.tslTriggerUsd, 120);
    assert.equal(saved.tslTrailUsd, 40);
    assert.equal(saved.tslStepUsd, 20);

    // Mutate in-memory then reload from tmpCfg
    updateRuntimeConfig({
      slMode: 'usd',
      slValue: 200,
      slApplyManual: true,
      tslEnabled: false,
      tslTriggerUsd: 100,
      tslTrailUsd: 50,
      tslStepUsd: 25
    }, tmpOther);
    const reloaded = loadRuntimeConfigFromDisk(tmpCfg);
    assert.equal(reloaded.slMode, 'points');
    assert.equal(reloaded.slValue, 15);
    assert.equal(reloaded.slApplyManual, false);
    assert.equal(reloaded.tslEnabled, true);
    assert.equal(reloaded.tslTriggerUsd, 120);
    assert.equal(reloaded.tslTrailUsd, 40);
    assert.equal(reloaded.tslStepUsd, 20);
  } finally {
    try { fs.unlinkSync(tmpCfg); } catch { /* ignore */ }
    try { fs.unlinkSync(tmpOther); } catch { /* ignore */ }
  }
});

test('TSL watermark disk persistence: atomic save and reload round-trip', () => {
  const tmpTsl = path.join(os.tmpdir(), `tv_bridge_tsl_state_${process.pid}_${Date.now()}.json`);
  try {
    const mapOut = new Map();
    const key = buildPositionKey({ symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0 });
    mapOut.set(key, {
      peakPnlUsd: 150,
      armed: true,
      lastLockedPnlUsd: 100,
      lastSlPrice: 3010.0,
      modifications: 3,
      symbol: 'COMEX_MINI:MGCJ2027',
      symbolRoot: 'MGC',
      posSide: 1,
      qty: 1,
      avgPrice: 3000.0,
      updatedAt: '2026-12-23T03:00:00.000Z'
    });

    assert.equal(saveTslStateToDisk(mapOut, tmpTsl), true);

    const mapIn = new Map();
    loadTslStateFromDisk(tmpTsl, mapIn);
    assert.equal(mapIn.size, 1);
    const loaded = mapIn.get(key);
    assert.ok(loaded);
    assert.equal(loaded.peakPnlUsd, 150);
    assert.equal(loaded.armed, true);
    assert.equal(loaded.lastLockedPnlUsd, 100);
    assert.equal(loaded.lastSlPrice, 3010.0);
    assert.equal(loaded.modifications, 3);
    assert.equal(loaded.symbol, 'COMEX_MINI:MGCJ2027');
  } finally {
    try { fs.unlinkSync(tmpTsl); } catch { /* ignore */ }
  }
});

test('SL Auto-Move: moves working SL when slValue changes ($100 -> $150) for LONG and SHORT', () => {
  // LONG 2x MGC @ 3600.0, current SL @ 3595.0 ($100), new SL = $150 -> 3592.5
  const rLong = evaluateRepriceSlOrder({
    pos: { symbol: 'COMEX_MINI:MGC1!', side: 1, qty: 2, avgPrice: 3600.0, markPrice: 3599.0 },
    slOrder: { id: 'sl1', stopPrice: 3595.0 },
    slMode: 'usd',
    slValue: 150,
    watermarks: new Map()
  });
  assert.equal(rLong.action, 'move');
  assert.equal(rLong.oldStop, 3595.0);
  assert.equal(rLong.newStop, 3592.5);

  // SHORT 2x MGC @ 3600.0, current SL @ 3605.0 ($100), new SL = $150 -> 3607.5
  const rShort = evaluateRepriceSlOrder({
    pos: { symbol: 'COMEX_MINI:MGC1!', side: -1, qty: 2, avgPrice: 3600.0, markPrice: 3601.0 },
    slOrder: { id: 'sl2', stopPrice: 3605.0 },
    slMode: 'usd',
    slValue: 150,
    watermarks: new Map()
  });
  assert.equal(rShort.action, 'move');
  assert.equal(rShort.oldStop, 3605.0);
  assert.equal(rShort.newStop, 3607.5);
});

test('SL Auto-Move Guard 1: never overwrites a TSL-armed or already-in-profit SL', () => {
  const wm = new Map();
  const key = buildPositionKey({ symbolRoot: 'MGC', symbol: 'COMEX_MINI:MGC1!', side: 1, qty: 2, avgPrice: 3600.0 });
  wm.set(key, { armed: true, peakPnlUsd: 80 });

  const rTsl = evaluateRepriceSlOrder({
    pos: { symbol: 'COMEX_MINI:MGC1!', side: 1, qty: 2, avgPrice: 3600.0, markPrice: 3604.0 },
    slOrder: { id: 'sl1', stopPrice: 3601.3 },
    slMode: 'usd',
    slValue: 150,
    watermarks: wm
  });
  assert.equal(rTsl.action, 'skip');
  assert.equal(rTsl.reason, 'tsl_armed_profit_locked');

  // Even without TSL watermark, if user manually dragged SL into profit, do not pull it back into a loss
  const rProfit = evaluateRepriceSlOrder({
    pos: { symbol: 'COMEX_MINI:MGC1!', side: -1, qty: 2, avgPrice: 3600.0, markPrice: 3595.0 },
    slOrder: { id: 'sl2', stopPrice: 3598.0 },
    slMode: 'usd',
    slValue: 150,
    watermarks: new Map()
  });
  assert.equal(rProfit.action, 'skip');
  assert.equal(rProfit.reason, 'sl_already_in_profit');
});

test('SL Auto-Move Guard 2: skips if tightened SL would cross live markPrice', () => {
  // LONG 2x MGC @ 3600.0, currently down -$70 (markPrice = 3596.5). User tightens SL to $50 (3597.5 > 3596.5) -> skip!
  const rUnsafe = evaluateRepriceSlOrder({
    pos: { symbol: 'COMEX_MINI:MGC1!', side: 1, qty: 2, avgPrice: 3600.0, markPrice: 3596.5 },
    slOrder: { id: 'sl1', stopPrice: 3592.5 },
    slMode: 'usd',
    slValue: 50,
    watermarks: new Map()
  });
  assert.equal(rUnsafe.action, 'skip');
  assert.equal(rUnsafe.reason, 'unsafe_market_price');
});

console.log(`\nSummary: ${passed} passed, ${failed} failed`);
if (failed > 0) process.exit(1);
