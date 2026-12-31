#!/usr/bin/env node

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import {
  INSTRUMENT_SPECS,
  roundToTick,
  resolveEffectiveTpUsd,
  calculateTpPrice,
  buildPositionKey,
  evaluateManualTpWatcherTick,
  evaluateOrphanExitOrderCleanup,
  resolveOnlyIfInProfit,
  resolvePositionUnrealizedPlUsd,
  evaluateInProfitGuard,
  shouldAllowStandaloneEntryProtection,
  loadRuntimeConfigFromDisk,
  updateRuntimeConfig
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
// 1. Tick-Rounded TP Price Math (Long & Short, MGC/MNQ/MES)
// -------------------------------------------------------------
test('TP math: MGC 1x, 2x, 3x at $100 and $150 (Long & Short)', () => {
  // MGC: pointValue=10, tick=0.1
  // $100 / (1 * 10) = 10.0 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3000.0, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 3010.0);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3000.0, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 2990.0);

  // $100 / (2 * 10) = 5.0 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3000.0, qty: 2, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 3005.0);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3000.0, qty: 2, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 2995.0);

  // $100 / (3 * 10) = 3.3333... -> rounds to 0.1 tick => 3003.3 (Long), 2996.7 (Short)
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3000.0, qty: 3, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 3003.3);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3000.0, qty: 3, tpUsd: 100, spec: INSTRUMENT_SPECS.MGC }), 2996.7);

  // $150 on MGC: 1x = 15.0 pts, 2x = 7.5 pts, 3x = 5.0 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3012.4, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 3027.4);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3012.4, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 2997.4);
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3012.4, qty: 2, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 3019.9);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3012.4, qty: 2, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 3004.9);
  assert.equal(calculateTpPrice({ side: 1, basePrice: 3012.4, qty: 3, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 3017.4);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 3012.4, qty: 3, tpUsd: 150, spec: INSTRUMENT_SPECS.MGC }), 3007.4);
});

test('TP math: MNQ 1x, 2x at $100 and $150 (Long & Short)', () => {
  // MNQ: pointValue=2, tick=0.25
  // $100 / (1 * 2) = 50.0 pts; $100 / (2 * 2) = 25.0 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 20500.25, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MNQ }), 20550.25);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 20500.25, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MNQ }), 20450.25);
  assert.equal(calculateTpPrice({ side: 1, basePrice: 20500.25, qty: 2, tpUsd: 100, spec: INSTRUMENT_SPECS.MNQ }), 20525.25);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 20500.25, qty: 2, tpUsd: 100, spec: INSTRUMENT_SPECS.MNQ }), 20475.25);

  // $150 / (1 * 2) = 75.0 pts; $150 / (2 * 2) = 37.5 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 20500.5, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MNQ }), 20575.5);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 20500.5, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MNQ }), 20425.5);
  assert.equal(calculateTpPrice({ side: 1, basePrice: 20500.5, qty: 2, tpUsd: 150, spec: INSTRUMENT_SPECS.MNQ }), 20538.0);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 20500.5, qty: 2, tpUsd: 150, spec: INSTRUMENT_SPECS.MNQ }), 20463.0);
});

test('TP math: MES 1x at $100 and $150 (Long & Short) + tick rounding', () => {
  // MES: pointValue=5, tick=0.25
  // $100 / (1 * 5) = 20.0 pts; $150 / (1 * 5) = 30.0 pts
  assert.equal(calculateTpPrice({ side: 1, basePrice: 5800.75, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MES }), 5820.75);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 5800.75, qty: 1, tpUsd: 100, spec: INSTRUMENT_SPECS.MES }), 5780.75);
  assert.equal(calculateTpPrice({ side: 1, basePrice: 5800.75, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MES }), 5830.75);
  assert.equal(calculateTpPrice({ side: -1, basePrice: 5800.75, qty: 1, tpUsd: 150, spec: INSTRUMENT_SPECS.MES }), 5770.75);
  assert.equal(roundToTick(5800.37, 0.25), 5800.25);
  assert.equal(roundToTick(5800.38, 0.25), 5800.5);
});

test('Effective TP USD precedence: explicit 0 overrides enabled runtimeConfig', () => {
  const cfgOn = { tpEnabled: true, tpUsd: 150 };
  const cfgOff = { tpEnabled: false, tpUsd: 150 };

  assert.equal(resolveEffectiveTpUsd(0, cfgOn), 0);
  assert.equal(resolveEffectiveTpUsd(200, cfgOn), 200);
  assert.equal(resolveEffectiveTpUsd(null, cfgOn), 150);
  assert.equal(resolveEffectiveTpUsd(undefined, cfgOn), 150);
  assert.equal(resolveEffectiveTpUsd(null, cfgOff), 0);
});

// -------------------------------------------------------------
// 2. Manual TP Watcher State Machine
// -------------------------------------------------------------
test('Manual TP watcher: attaches once, respects user cancel while open, prunes when flat and re-attaches on next trade', () => {
  const processed = new Set();
  const cfg = { tpEnabled: true, tpUsd: 100, tpApplyManual: true };
  const manualPos = { id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0 };

  // Tick 1: New manual position -> attaches +$100 Limit TP @ 3010.0
  const t1 = evaluateManualTpWatcherTick({
    positions: [manualPos],
    orders: [],
    config: cfg,
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(t1.active, true);
  assert.equal(t1.actions.length, 1);
  assert.equal(t1.actions[0].tpPrice, 3010.0);
  assert.equal(t1.actions[0].orderSide, -1);
  assert.equal(t1.actions[0].qty, 1);
  assert.equal(processed.size, 1);

  // Tick 2: User cancelled the green TP line on TradingView (orders = []), position still open -> MUST NOT re-attach!
  const t2 = evaluateManualTpWatcherTick({
    positions: [manualPos],
    orders: [],
    config: cfg,
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(t2.active, true);
  assert.equal(t2.actions.length, 0);
  assert.equal(processed.size, 1);

  // Tick 3: Position closes (flat) -> key MUST be pruned!
  const t3 = evaluateManualTpWatcherTick({
    positions: [],
    orders: [],
    config: cfg,
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(t3.active, true);
  assert.equal(t3.prunedKeys.length, 1);
  assert.equal(processed.size, 0);

  // Tick 4: User opens a brand new manual trade (even at exact same price) -> MUST attach fresh TP!
  const t4 = evaluateManualTpWatcherTick({
    positions: [manualPos],
    orders: [],
    config: cfg,
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(t4.active, true);
  assert.equal(t4.actions.length, 1);
  assert.equal(t4.actions[0].tpPrice, 3010.0);
});

test('Manual TP watcher: skips if working opposite-side Limit TP already exists', () => {
  const processed = new Set();
  const cfg = { tpEnabled: true, tpUsd: 100, tpApplyManual: true };
  const pos = { id: 'p2', symbol: 'CME_MINI:MNQH2027', side: -1, qty: 2, avgPrice: 20500.0 };
  const existingLimitTp = {
    id: 'o1',
    symbol: 'CME_MINI:MNQH2027',
    side: 1, // opposite of short (-1)
    type: 1, // Limit
    qty: 2,
    limitPrice: 20475.0,
    status: 6 // Working
  };

  const res = evaluateManualTpWatcherTick({
    positions: [pos],
    orders: [existingLimitTp],
    config: cfg,
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(res.actions.length, 0);
  assert.equal(res.skippedKeys.length, 1);
  assert.equal(res.skippedKeys[0].reason, 'existing_limit_tp');
  assert.equal(processed.size, 1);
});

test('Manual TP watcher: inactive when tpEnabled=false, tpApplyManual=false, or entryInFlight > 0', () => {
  const processed = new Set();
  const pos = { id: 'p3', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000.0 };

  const r1 = evaluateManualTpWatcherTick({
    positions: [pos],
    orders: [],
    config: { tpEnabled: false, tpUsd: 100, tpApplyManual: true },
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(r1.active, false);
  assert.equal(r1.actions.length, 0);

  const r2 = evaluateManualTpWatcherTick({
    positions: [pos],
    orders: [],
    config: { tpEnabled: true, tpUsd: 100, tpApplyManual: false },
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(r2.active, false);
  assert.equal(r2.actions.length, 0);

  const r3 = evaluateManualTpWatcherTick({
    positions: [pos],
    orders: [],
    config: { tpEnabled: true, tpUsd: 100, tpApplyManual: true },
    processedKeys: processed,
    entryInFlightCount: 1
  });
  assert.equal(r3.active, false);
  assert.equal(r3.actions.length, 0);
  assert.equal(processed.size, 0);
});

test('Manual TP watcher: canonical position key format & unknown instrument safety', () => {
  const key = buildPositionKey({
    symbolRoot: 'MGC',
    symbol: 'COMEX_MINI:MGCJ2027',
    side: 1,
    qty: 2,
    avgPrice: 3012.5
  });
  assert.equal(key, 'MGC|COMEX_MINI:MGCJ2027|1|2|3012.5000');

  const processed = new Set();
  const res = evaluateManualTpWatcherTick({
    positions: [{ id: 'p4', symbol: 'NASDAQ:AAPL', side: 1, qty: 10, avgPrice: 200 }],
    orders: [],
    config: { tpEnabled: true, tpUsd: 100, tpApplyManual: true },
    processedKeys: processed,
    entryInFlightCount: 0
  });
  assert.equal(res.actions.length, 0);
  assert.equal(res.skippedKeys[0].reason, 'unknown_instrument');
});

// -------------------------------------------------------------
// 3. Real-Broker In-Profit Guard
// -------------------------------------------------------------
test('In-profit guard: skips when unrealizedPl = -42.50', () => {
  const res = evaluateInProfitGuard({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000, unrealizedPl: -42.5 }],
    onlyIfInProfit: true,
    actionLabel: 'exit_long'
  });
  assert.equal(res.allSkipped, true);
  assert.equal(res.toClose.length, 0);
  assert.equal(res.skippedPositions.length, 1);
  assert.equal(res.skipResponse.actionTaken, 'skipped_not_in_profit');
  assert.equal(res.skipResponse.skipped, true);
  assert.equal(res.skipResponse.unrealizedPl, -42.5);
  assert.match(res.skipResponse.message, /-\$42\.50/);
});

test('In-profit guard: skips when unrealizedPl = 0', () => {
  const res = evaluateInProfitGuard({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000, unrealizedPl: 0 }],
    onlyIfInProfit: true,
    actionLabel: 'exit_long'
  });
  assert.equal(res.allSkipped, true);
  assert.equal(res.toClose.length, 0);
  assert.equal(res.skipResponse.unrealizedPl, 0);
  assert.match(res.skipResponse.message, /\$0\.00/);
});

test('In-profit guard: closes when unrealizedPl = +12.50', () => {
  const res = evaluateInProfitGuard({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 1, avgPrice: 3000, unrealizedPl: 12.5 }],
    onlyIfInProfit: true,
    actionLabel: 'exit_long'
  });
  assert.equal(res.allSkipped, false);
  assert.equal(res.toClose.length, 1);
  assert.equal(res.toClose[0].unrealizedPl, 12.5);
  assert.equal(res.skippedPositions.length, 0);
});

test('In-profit guard: accurate fallback P&L when broker unrealizedPl is missing + fail-safe skip when price unavailable', () => {
  // MGC Short 2x @ 3010.0, livePrice 3005.0 => (3005 - 3010) * -1 * 2 * 10 = +$100.00
  const shortProfit = resolvePositionUnrealizedPlUsd(
    { id: 'p2', symbol: 'COMEX_MINI:MGCJ2027', side: -1, qty: 2, avgPrice: 3010.0 },
    { livePrice: 3005.0 }
  );
  assert.equal(shortProfit.source, 'computed');
  assert.equal(shortProfit.pnlUsd, 100);

  // MNQ Long 1x @ 20500.0, reqPrice 20490.0 => (20490 - 20500) * 1 * 1 * 2 = -$20.00
  const longLossEval = evaluateInProfitGuard({
    positions: [{ id: 'p3', symbol: 'CME_MINI:MNQH2027', side: 1, qty: 1, avgPrice: 20500.0 }],
    onlyIfInProfit: true,
    reqPrice: 20490.0,
    actionLabel: 'exit_long'
  });
  assert.equal(longLossEval.allSkipped, true);
  assert.equal(longLossEval.skipResponse.unrealizedPl, -20);

  // Missing unrealizedPl AND no price -> fail-safe skip
  const unknownEval = evaluateInProfitGuard({
    positions: [{ id: 'p4', symbol: 'CME_MINI:MNQH2027', side: 1, qty: 1, avgPrice: 20500.0 }],
    onlyIfInProfit: true,
    actionLabel: 'exit_long'
  });
  assert.equal(unknownEval.allSkipped, true);
  assert.equal(unknownEval.skipResponse.unrealizedPl, null);
  assert.match(unknownEval.skippedPositions[0].reason, /Could not verify live broker P&L/i);
});

test('In-profit guard: NEVER blocks flatten_all, flatten, or close', () => {
  const cfgGuardOn = { hollowExitInProfitOnly: true };

  assert.equal(resolveOnlyIfInProfit({ action: 'flatten_all', payloadOnlyIfInProfit: true, config: cfgGuardOn }), false);
  assert.equal(resolveOnlyIfInProfit({ action: 'flatten', payloadOnlyIfInProfit: true, config: cfgGuardOn }), false);
  assert.equal(resolveOnlyIfInProfit({ action: 'close', payloadOnlyIfInProfit: true, config: cfgGuardOn }), false);

  // Active for exit_long / exit_short and respects explicit payload override
  assert.equal(resolveOnlyIfInProfit({ action: 'exit_long', payloadOnlyIfInProfit: undefined, config: cfgGuardOn }), true);
  assert.equal(resolveOnlyIfInProfit({ action: 'exit_short', payloadOnlyIfInProfit: undefined, config: cfgGuardOn }), true);
  assert.equal(resolveOnlyIfInProfit({ action: 'exit_long', payloadOnlyIfInProfit: false, config: cfgGuardOn }), false);
  assert.equal(resolveOnlyIfInProfit({ action: 'exit_short', payloadOnlyIfInProfit: true, config: { hollowExitInProfitOnly: false } }), true);
});

// -------------------------------------------------------------
// 4. Runtime Config Disk Persistence
// -------------------------------------------------------------
test('Runtime config: atomic save and reload from disk', () => {
  const tmpFile = path.join(os.tmpdir(), `tv_bridge_cfg_test_${process.pid}_${Date.now()}.json`);
  try {
    const saved = updateRuntimeConfig({
      tpEnabled: true,
      tpUsd: 150,
      tpApplyManual: true,
      hollowExitInProfitOnly: true
    }, tmpFile);
    assert.equal(saved.tpEnabled, true);
    assert.equal(saved.tpUsd, 150);
    assert.equal(saved.tpApplyManual, true);
    assert.equal(saved.hollowExitInProfitOnly, true);
    assert.equal(saved.synced, true);
    assert.ok(saved.updatedAt);

    // Mutate in-memory then reload from disk
    updateRuntimeConfig({ tpEnabled: false, tpUsd: 50, hollowExitInProfitOnly: false }, path.join(os.tmpdir(), `tv_bridge_cfg_other_${process.pid}.json`));
    const reloaded = loadRuntimeConfigFromDisk(tmpFile);
    assert.equal(reloaded.tpEnabled, true);
    assert.equal(reloaded.tpUsd, 150);
    assert.equal(reloaded.tpApplyManual, true);
    assert.equal(reloaded.hollowExitInProfitOnly, true);
    assert.equal(reloaded.synced, true);
  } finally {
    try { fs.unlinkSync(tmpFile); } catch { /* ignore */ }
    try { fs.unlinkSync(path.join(os.tmpdir(), `tv_bridge_cfg_other_${process.pid}.json`)); } catch { /* ignore */ }
  }
});

test('Orphan exit cleanup: cancels leftover opposite-side SL/TP when position goes flat and preserves same-side resting entry', () => {
  const tracked = new Map();

  // Tick 1: LONG MGC1! is open with both a SELL Stop (SL) and a separate BUY Limit (entry)
  const r1 = evaluateOrphanExitOrderCleanup({
    positions: [{ id: 'p1', symbol: 'COMEX_MINI:MGC1!', side: 1, qty: 2 }],
    orders: [
      { id: 'sl1', symbol: 'COMEX_MINI:MGC1!', side: -1, type: 3, stopPrice: 3600, status: 6 },
      { id: 'entry2', symbol: 'COMEX_MINI:MGC1!', side: 1, type: 1, limitPrice: 3590, status: 6 }
    ],
    trackedOpenPositions: tracked
  });
  assert.equal(r1.cancelOrders.length, 0);
  assert.equal(tracked.size, 1);

  // Tick 2: Position closed (e.g. TP filled or manual close) -> sl1 cancelled, entry2 untouched
  const r2 = evaluateOrphanExitOrderCleanup({
    positions: [],
    orders: [
      { id: 'sl1', symbol: 'COMEX_MINI:MGC1!', side: -1, type: 3, stopPrice: 3600, status: 6 },
      { id: 'entry2', symbol: 'COMEX_MINI:MGC1!', side: 1, type: 1, limitPrice: 3590, status: 6 }
    ],
    trackedOpenPositions: tracked
  });
  assert.deepEqual(r2.closedSymbols, ['COMEX_MINI:MGC1!']);
  assert.deepEqual(r2.cancelOrders.map(o => o.id), ['sl1']);
  assert.equal(tracked.size, 0);

  // Tick 3: Still flat -> does not re-trigger
  const r3 = evaluateOrphanExitOrderCleanup({
    positions: [],
    orders: [{ id: 'sl1', symbol: 'COMEX_MINI:MGC1!', side: -1, type: 3, stopPrice: 3600, status: 6 }],
    trackedOpenPositions: tracked
  });
  assert.equal(r3.cancelOrders.length, 0);
});

test('Orphan exit cleanup: skips during entryInFlightCount > 0', () => {
  const tracked = new Map([['COMEX_MINI:MGC1!', { side: -1, qty: 2 }]]);
  const res = evaluateOrphanExitOrderCleanup({
    positions: [],
    orders: [{ id: 'sl2', symbol: 'COMEX_MINI:MGC1!', side: 1, type: 3, stopPrice: 3650, status: 6 }],
    trackedOpenPositions: tracked,
    entryInFlightCount: 1
  });
  assert.equal(res.cancelOrders.length, 0);
  assert.equal(tracked.size, 1);
});

// -------------------------------------------------------------
// 5. Layer-2 Standalone Entry Protection Guard (filledPosition)
// -------------------------------------------------------------
test('Standalone entry protection guard: blocks standalone SL and TP when filledPosition is null or zero qty', () => {
  const nullRes = shouldAllowStandaloneEntryProtection({
    filledPosition: null,
    slAttached: false,
    tpAttached: false
  });
  assert.equal(nullRes.hasConfirmedPosition, false);
  assert.equal(nullRes.allowStandaloneSl, false);
  assert.equal(nullRes.allowStandaloneTp, false);
  assert.equal(nullRes.slSkippedReason, 'no_confirmed_position');
  assert.equal(nullRes.tpSkippedReason, 'no_confirmed_position');

  const zeroQtyRes = shouldAllowStandaloneEntryProtection({
    filledPosition: { symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 0, avgPrice: 3000 },
    slAttached: false,
    tpAttached: false
  });
  assert.equal(zeroQtyRes.hasConfirmedPosition, false);
  assert.equal(zeroQtyRes.allowStandaloneSl, false);
  assert.equal(zeroQtyRes.allowStandaloneTp, false);
  assert.equal(zeroQtyRes.slSkippedReason, 'no_confirmed_position');
  assert.equal(zeroQtyRes.tpSkippedReason, 'no_confirmed_position');

  // If bracket SL was already attached, only TP reports no_confirmed_position
  const partialRes = shouldAllowStandaloneEntryProtection({
    filledPosition: null,
    slAttached: true,
    tpAttached: false
  });
  assert.equal(partialRes.allowStandaloneSl, false);
  assert.equal(partialRes.allowStandaloneTp, false);
  assert.equal(partialRes.slSkippedReason, null);
  assert.equal(partialRes.tpSkippedReason, 'no_confirmed_position');
});

test('Standalone entry protection guard: allows standalone SL and TP when filledPosition is confirmed', () => {
  const confirmedPos = { symbol: 'COMEX_MINI:MGCJ2027', side: 1, qty: 2, avgPrice: 3012.5 };

  const bothNeeded = shouldAllowStandaloneEntryProtection({
    filledPosition: confirmedPos,
    slAttached: false,
    tpAttached: false
  });
  assert.equal(bothNeeded.hasConfirmedPosition, true);
  assert.equal(bothNeeded.allowStandaloneSl, true);
  assert.equal(bothNeeded.allowStandaloneTp, true);
  assert.equal(bothNeeded.slSkippedReason, null);
  assert.equal(bothNeeded.tpSkippedReason, null);

  const bracketSlOnly = shouldAllowStandaloneEntryProtection({
    filledPosition: confirmedPos,
    slAttached: true,
    tpAttached: false
  });
  assert.equal(bracketSlOnly.hasConfirmedPosition, true);
  assert.equal(bracketSlOnly.allowStandaloneSl, false);
  assert.equal(bracketSlOnly.allowStandaloneTp, true);
  assert.equal(bracketSlOnly.slSkippedReason, null);
  assert.equal(bracketSlOnly.tpSkippedReason, null);

  const bothAttached = shouldAllowStandaloneEntryProtection({
    filledPosition: confirmedPos,
    slAttached: true,
    tpAttached: true
  });
  assert.equal(bothAttached.hasConfirmedPosition, true);
  assert.equal(bothAttached.allowStandaloneSl, false);
  assert.equal(bothAttached.allowStandaloneTp, false);
  assert.equal(bothAttached.slSkippedReason, null);
  assert.equal(bothAttached.tpSkippedReason, null);
});

console.log(`\nSummary: ${passed} passed, ${failed} failed`);
if (failed > 0) process.exit(1);
