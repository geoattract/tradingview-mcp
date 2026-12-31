#!/usr/bin/env node

/**
 * tv_middlebridge.mjs
 * 
 * Local TradingView Middle-Bridge Webhook Listener
 * 
 * Flow:
 * 1. Listens for incoming HTTP POST webhooks from TradingView / n8n / Cloudflare Tunnel
 * 2. Authenticates payload via shared secret
 * 3. Connects to TradingView Desktop (CDP port 9222)
 * 4. Executes Long/Short entries (with duplicate guard, clean reversal & 2-layer hard SL)
 *    and direction-aware or universal position closes / flattens on active broker (Tradovate)
 * 5. Fires macOS audio chime and notification banner
 * 
 * Usage:
 *   node scripts/tv_middlebridge.mjs
 *   pm2 start scripts/tv_middlebridge.mjs --name tv-bridge
 */

import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { exec } from 'node:child_process';
import CDP from 'chrome-remote-interface';

// -------------------------------------------------------------
// Configuration & Runtime State
// -------------------------------------------------------------
const PORT = Number(process.env.BRIDGE_PORT) || 3000;
const AUTH_SECRET = process.env.BRIDGE_SECRET || 'melvin_trading_secure';
const CDP_HOST = process.env.TV_CDP_HOST || '127.0.0.1';
const CDP_PORT = Number(process.env.TV_CDP_PORT) || 9222;
const RUNTIME_CONFIG_PATH = path.join(os.homedir(), '.tv_bridge_runtime_config.json');
const TSL_STATE_PATH = path.join(os.homedir(), '.tv_bridge_tsl_state.json');

export const INSTRUMENT_SPECS = {
  MGC: { pointValue: 10, tick: 0.1 },
  GC:  { pointValue: 100, tick: 0.1 },
  MNQ: { pointValue: 2, tick: 0.25 },
  NQ:  { pointValue: 20, tick: 0.25 },
  MES: { pointValue: 5, tick: 0.25 },
  ES:  { pointValue: 50, tick: 0.25 },
  MYM: { pointValue: 0.5, tick: 1.0 },
  YM:  { pointValue: 5, tick: 1.0 },
  M2K: { pointValue: 5, tick: 0.1 },
  MCL: { pointValue: 100, tick: 0.01 }
};

export function getInstrumentSpec(symbol, specs = INSTRUMENT_SPECS) {
  const root = extractSymbolRootHost(symbol);
  if (root && specs && specs[root]) {
    return specs[root];
  }
  return { pointValue: 1, tick: 0.01 };
}

let runtimeConfig = {
  tpEnabled: false,
  tpUsd: 100,
  tpApplyManual: true,
  hollowExitInProfitOnly: false,
  slMode: 'usd',
  slValue: 200,
  slApplyManual: true,
  tslEnabled: false,
  tslTriggerUsd: 100,
  tslTrailUsd: 50,
  tslStepUsd: 25,
  synced: false,
  updatedAt: null
};

const processedTpPositions = new Set();
const verifiedTpPositions = new Set();
const userCancelledTpPositions = new Set();
const processedSlPositions = new Set();
const verifiedSlPositions = new Set();
const userCancelledSlPositions = new Set();
const tslWatermarks = new Map(); // positionKey -> { peakPnlUsd, armed, lastLockedPnlUsd, lastSlPrice, modifications, symbol, symbolRoot, posSide, qty, avgPrice, updatedAt }
const lastSeenOpenPositions = new Map(); // symbol -> { symbol, side, qty, avgPrice, markPrice, unrealizedPl, seenAt }
const syntheticClosedFills = []; // fallback fills when broker executions() lags/stalls (e.g. IBKR Paper)
let entryInFlight = 0;

function recordOpenPositionsSnapshot(positions = []) {
  const nowMs = Date.now();
  const currentSymbols = new Set();
  for (const p of (positions || [])) {
    if (!p || !p.symbol || !(Math.abs(Number(p.qty) || 0) > 0)) continue;
    const sym = String(p.symbol).toUpperCase().trim();
    currentSymbols.add(sym);
    const sideNum = Number(p.side) === -1 ? -1 : 1;
    const qtyNum = Math.abs(Number(p.qty) || 1);
    const avgNum = Number(p.avgPrice) || 0;
    const plNum = (p.unrealizedPl !== undefined && p.unrealizedPl !== null && String(p.unrealizedPl).trim() !== '' && Number.isFinite(Number(p.unrealizedPl)))
      ? Number(p.unrealizedPl)
      : null;
    let mark = Number(p.markPrice ?? p.last ?? p.marketPrice ?? 0);
    // Back-calculate exact markPrice from broker unrealizedPl when broker omits p.last (e.g. IBKR)
    if (!(Number.isFinite(mark) && mark > 0) && avgNum > 0 && plNum !== null) {
      const spec = getInstrumentSpec(p.symbol);
      if (spec && spec.pointValue > 0) {
        const derived = avgNum + (plNum / (qtyNum * spec.pointValue)) * sideNum;
        const rounded = roundToTick(derived, spec.tick || 0.01);
        if (rounded !== null && rounded > 0) mark = rounded;
      }
    }
    const prev = lastSeenOpenPositions.get(sym);
    lastSeenOpenPositions.set(sym, {
      symbol: p.symbol,
      side: sideNum,
      qty: qtyNum,
      avgPrice: avgNum || (prev ? prev.avgPrice : 0),
      markPrice: Number.isFinite(mark) && mark > 0 ? mark : (prev ? prev.markPrice : 0),
      unrealizedPl: plNum !== null ? plNum : (prev ? prev.unrealizedPl : null),
      tpPrice: prev ? prev.tpPrice : null,
      slPrice: prev ? prev.slPrice : null,
      seenAt: nowMs
    });
  }
  for (const [sym, prev] of Array.from(lastSeenOpenPositions.entries())) {
    if (!currentSymbols.has(sym)) {
      lastSeenOpenPositions.delete(sym);
      const fallbackExit = (prev && prev.tpPrice > 0 && prev.unrealizedPl !== null && prev.unrealizedPl > 0)
        ? prev.tpPrice
        : (prev && prev.markPrice > 0 ? prev.markPrice : (prev && prev.avgPrice > 0 ? prev.avgPrice : 0));
      if (prev && fallbackExit > 0 && (nowMs - prev.seenAt) <= 120_000 && (nowMs - startTime) >= 15_000) {
        syntheticClosedFills.unshift({
          id: `last_seen:${sym}:${nowMs}`,
          symbol: prev.symbol,
          side: -prev.side,
          type: (prev.tpPrice > 0 && fallbackExit === prev.tpPrice) ? 1 : 2,
          qty: prev.qty,
          avgPrice: fallbackExit,
          stopPrice: null,
          status: 2,
          updateTime: nowMs
        });
        if (syntheticClosedFills.length > 15) syntheticClosedFills.length = 15;
      }
    }
  }
}

function mergeSyntheticClosedFills(realClosedOrders = []) {
  const nowMs = Date.now();
  while (syntheticClosedFills.length > 0 && (nowMs - syntheticClosedFills[syntheticClosedFills.length - 1].updateTime) > 600_000) {
    syntheticClosedFills.pop();
  }
  const merged = Array.isArray(realClosedOrders) ? [...realClosedOrders] : [];
  for (const synth of syntheticClosedFills) {
    const hasRealMatch = merged.some(o =>
      String(o.symbol || '').toUpperCase() === String(synth.symbol || '').toUpperCase() &&
      Number(o.side) === Number(synth.side) &&
      Math.abs((Number(o.updateTime) || 0) - synth.updateTime) <= 60_000
    );
    if (!hasRealMatch) merged.push(synth);
  }
  return merged
    .sort((a, b) => (Number(b.updateTime) || 0) - (Number(a.updateTime) || 0))
    .slice(0, 15);
}
let tpWatcherBusy = false;
let tpWatcherInterval = null;
let lastTpWatcherErrorLog = null;
let lastTslWatcherErrorLog = null;
const tslModifyFailCooldown = new Map(); // positionKey -> cooldownUntilMs
const TSL_MODIFY_FAIL_COOLDOWN_MS = 20_000;
const tpWatcherState = {
  lastCheckAt: null,
  lastAttachedAt: null,
  lastFlattenAt: null,
  lastError: null
};
const tslWatcherState = {
  lastCheckAt: null,
  lastModifyAt: null,
  lastSlAttachedAt: null,
  lastError: null
};

function normalizeSlMode(val) {
  if (val === undefined || val === null) return null;
  const s = String(val).trim().toLowerCase();
  if (s === 'usd' || s === 'points' || s === 'off') return s;
  return null;
}

export function loadTslStateFromDisk(filePath = TSL_STATE_PATH, targetMap = tslWatermarks) {
  try {
    if (!fs.existsSync(filePath)) return targetMap;
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    const entriesObj = (parsed && typeof parsed === 'object' && parsed.watermarks && typeof parsed.watermarks === 'object')
      ? parsed.watermarks
      : parsed;
    if (entriesObj && typeof entriesObj === 'object') {
      targetMap.clear();
      for (const [k, v] of Object.entries(entriesObj)) {
        if (!v || typeof v !== 'object') continue;
        const peak = Number(v.peakPnlUsd);
        targetMap.set(k, {
          peakPnlUsd: Number.isFinite(peak) ? peak : -Infinity,
          armed: Boolean(v.armed),
          lastLockedPnlUsd: Number.isFinite(Number(v.lastLockedPnlUsd)) ? Number(v.lastLockedPnlUsd) : null,
          lastSlPrice: Number.isFinite(Number(v.lastSlPrice)) ? Number(v.lastSlPrice) : null,
          modifications: Number.isFinite(Number(v.modifications)) ? Math.max(0, Number(v.modifications)) : 0,
          symbol: v.symbol ?? '',
          symbolRoot: v.symbolRoot ?? extractSymbolRootHost(v.symbol),
          posSide: Number(v.posSide) === -1 ? -1 : 1,
          qty: Math.abs(Number(v.qty) || 0),
          avgPrice: Number.isFinite(Number(v.avgPrice)) ? Number(v.avgPrice) : 0,
          updatedAt: v.updatedAt ?? null
        });
      }
    }
  } catch (err) {
    console.warn(`⚠️ Could not load TSL state from ${filePath}: ${err.message}`);
  }
  return targetMap;
}

export function saveTslStateToDisk(watermarks = tslWatermarks, filePath = TSL_STATE_PATH) {
  try {
    const obj = {};
    if (watermarks instanceof Map) {
      for (const [k, v] of watermarks.entries()) {
        if (!v || typeof v !== 'object') continue;
        obj[k] = {
          ...v,
          peakPnlUsd: Number.isFinite(Number(v.peakPnlUsd)) ? Number(v.peakPnlUsd) : null
        };
      }
    } else if (watermarks && typeof watermarks === 'object') {
      Object.assign(obj, watermarks);
    }
    const payload = {
      version: 1,
      updatedAt: new Date().toISOString(),
      watermarks: obj
    };
    const tmpPath = `${filePath}.tmp.${process.pid}.${Date.now()}`;
    fs.writeFileSync(tmpPath, JSON.stringify(payload, null, 2), 'utf8');
    fs.renameSync(tmpPath, filePath);
    return true;
  } catch (err) {
    console.warn(`⚠️ Could not persist TSL state to ${filePath}: ${err.message}`);
    return false;
  }
}

export function loadRuntimeConfigFromDisk(filePath = RUNTIME_CONFIG_PATH) {
  try {
    if (!fs.existsSync(filePath)) return { ...runtimeConfig };
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      const slModeNorm = normalizeSlMode(parsed.slMode ?? parsed.sl_mode);
      const slValueRaw = parsed.slValue ?? parsed.sl_value;
      const slApplyManualRaw = parsed.slApplyManual ?? parsed.sl_apply_manual;
      const tslEnabledRaw = parsed.tslEnabled ?? parsed.tsl_enabled;
      const tslTriggerRaw = parsed.tslTriggerUsd ?? parsed.tsl_trigger_usd;
      const tslTrailRaw = parsed.tslTrailUsd ?? parsed.tsl_trail_usd;
      const tslStepRaw = parsed.tslStepUsd ?? parsed.tsl_step_usd;

      runtimeConfig = {
        ...runtimeConfig,
        ...(parsed.tpEnabled !== undefined ? { tpEnabled: Boolean(parsed.tpEnabled) } : {}),
        ...(parsed.tpUsd !== undefined && Number.isFinite(Number(parsed.tpUsd)) ? { tpUsd: Math.max(0, Number(parsed.tpUsd)) } : {}),
        ...(parsed.tpApplyManual !== undefined ? { tpApplyManual: Boolean(parsed.tpApplyManual) } : {}),
        ...(parsed.hollowExitInProfitOnly !== undefined ? { hollowExitInProfitOnly: Boolean(parsed.hollowExitInProfitOnly) } : {}),
        ...(slModeNorm !== null ? { slMode: slModeNorm } : {}),
        ...(slValueRaw !== undefined && Number.isFinite(Number(slValueRaw)) ? { slValue: Math.max(0, Number(slValueRaw)) } : {}),
        ...(slApplyManualRaw !== undefined ? { slApplyManual: Boolean(slApplyManualRaw) } : {}),
        ...(tslEnabledRaw !== undefined ? { tslEnabled: Boolean(tslEnabledRaw) } : {}),
        ...(tslTriggerRaw !== undefined && Number.isFinite(Number(tslTriggerRaw)) ? { tslTriggerUsd: Math.max(0, Number(tslTriggerRaw)) } : {}),
        ...(tslTrailRaw !== undefined && Number.isFinite(Number(tslTrailRaw)) ? { tslTrailUsd: Math.max(0, Number(tslTrailRaw)) } : {}),
        ...(tslStepRaw !== undefined && Number.isFinite(Number(tslStepRaw)) ? { tslStepUsd: Math.max(0, Number(tslStepRaw)) } : {}),
        updatedAt: parsed.updatedAt ?? runtimeConfig.updatedAt,
        synced: true
      };
    }
  } catch (err) {
    console.warn(`⚠️ Could not load runtime config from ${filePath}: ${err.message}`);
  }
  return { ...runtimeConfig };
}

export function saveRuntimeConfigToDisk(cfg = runtimeConfig, filePath = RUNTIME_CONFIG_PATH) {
  try {
    const tmpPath = `${filePath}.tmp.${process.pid}.${Date.now()}`;
    fs.writeFileSync(tmpPath, JSON.stringify(cfg, null, 2), 'utf8');
    fs.renameSync(tmpPath, filePath);
    return true;
  } catch (err) {
    console.warn(`⚠️ Could not persist runtime config to ${filePath}: ${err.message}`);
    return false;
  }
}

export function updateRuntimeConfig(patch = {}, filePath = RUNTIME_CONFIG_PATH) {
  const parseBool = (val) => {
    if (typeof val === 'boolean') return val;
    if (typeof val === 'number') return val !== 0;
    const s = String(val).trim().toLowerCase();
    return s === 'true' || s === '1' || s === 'yes' || s === 'on';
  };
  const tpEnabledRaw = patch.tpEnabled ?? patch.tp_enabled;
  const tpUsdRaw = patch.tpUsd ?? patch.tp_usd;
  const tpApplyManualRaw = patch.tpApplyManual ?? patch.tp_apply_manual;
  const hollowGuardRaw = patch.hollowExitInProfitOnly ?? patch.hollow_exit_in_profit_only;
  const slModeRaw = patch.slMode ?? patch.sl_mode;
  const slValueRaw = patch.slValue ?? patch.sl_value;
  const slApplyManualRaw = patch.slApplyManual ?? patch.sl_apply_manual;
  const tslEnabledRaw = patch.tslEnabled ?? patch.tsl_enabled;
  const tslTriggerRaw = patch.tslTriggerUsd ?? patch.tsl_trigger_usd;
  const tslTrailRaw = patch.tslTrailUsd ?? patch.tsl_trail_usd;
  const tslStepRaw = patch.tslStepUsd ?? patch.tsl_step_usd;

  const prevTpEnabled = runtimeConfig.tpEnabled;
  const prevTpUsd = runtimeConfig.tpUsd;
  const prevTpApplyManual = runtimeConfig.tpApplyManual;
  const prevSlMode = runtimeConfig.slMode;
  const prevSlValue = runtimeConfig.slValue;
  const prevSlApplyManual = runtimeConfig.slApplyManual;
  const prevTslEnabled = runtimeConfig.tslEnabled;
  const prevTslTrigger = runtimeConfig.tslTriggerUsd;
  const prevTslTrail = runtimeConfig.tslTrailUsd;
  const prevTslStep = runtimeConfig.tslStepUsd;

  if (tpEnabledRaw !== undefined && tpEnabledRaw !== null && String(tpEnabledRaw).trim() !== '') {
    runtimeConfig.tpEnabled = parseBool(tpEnabledRaw);
  }
  if (tpUsdRaw !== undefined && tpUsdRaw !== null && String(tpUsdRaw).trim() !== '') {
    const n = Number(tpUsdRaw);
    if (Number.isFinite(n) && n >= 0) runtimeConfig.tpUsd = n;
  }
  if (tpApplyManualRaw !== undefined && tpApplyManualRaw !== null && String(tpApplyManualRaw).trim() !== '') {
    runtimeConfig.tpApplyManual = parseBool(tpApplyManualRaw);
  }
  if (hollowGuardRaw !== undefined && hollowGuardRaw !== null && String(hollowGuardRaw).trim() !== '') {
    runtimeConfig.hollowExitInProfitOnly = parseBool(hollowGuardRaw);
  }
  if (slModeRaw !== undefined && slModeRaw !== null && String(slModeRaw).trim() !== '') {
    const norm = normalizeSlMode(slModeRaw);
    if (norm !== null) runtimeConfig.slMode = norm;
  }
  if (slValueRaw !== undefined && slValueRaw !== null && String(slValueRaw).trim() !== '') {
    const n = Number(slValueRaw);
    if (Number.isFinite(n) && n >= 0) runtimeConfig.slValue = n;
  }
  if (slApplyManualRaw !== undefined && slApplyManualRaw !== null && String(slApplyManualRaw).trim() !== '') {
    runtimeConfig.slApplyManual = parseBool(slApplyManualRaw);
  }
  if (tslEnabledRaw !== undefined && tslEnabledRaw !== null && String(tslEnabledRaw).trim() !== '') {
    runtimeConfig.tslEnabled = parseBool(tslEnabledRaw);
  }
  if (tslTriggerRaw !== undefined && tslTriggerRaw !== null && String(tslTriggerRaw).trim() !== '') {
    const n = Number(tslTriggerRaw);
    if (Number.isFinite(n) && n >= 0) runtimeConfig.tslTriggerUsd = n;
  }
  if (tslTrailRaw !== undefined && tslTrailRaw !== null && String(tslTrailRaw).trim() !== '') {
    const n = Number(tslTrailRaw);
    if (Number.isFinite(n) && n >= 0) runtimeConfig.tslTrailUsd = n;
  }
  if (tslStepRaw !== undefined && tslStepRaw !== null && String(tslStepRaw).trim() !== '') {
    const n = Number(tslStepRaw);
    if (Number.isFinite(n) && n >= 0) runtimeConfig.tslStepUsd = n;
  }

  // If Hard TP was just enabled or its target USD changed, re-arm watcher for any open positions
  if (
    runtimeConfig.tpEnabled &&
    (!prevTpEnabled || runtimeConfig.tpUsd !== prevTpUsd || (!prevTpApplyManual && runtimeConfig.tpApplyManual))
  ) {
    processedTpPositions.clear();
    verifiedTpPositions.clear();
    userCancelledTpPositions.clear();
  }

  // If Manual Hard SL OR Auto-TSL was just enabled/updated, re-arm watcher so any open position without an SL restores it
  const slConfigChanged =
    runtimeConfig.slApplyManual &&
    runtimeConfig.slMode !== 'off' &&
    runtimeConfig.slValue > 0 &&
    (!prevSlApplyManual || prevSlMode === 'off' || runtimeConfig.slMode !== prevSlMode || runtimeConfig.slValue !== prevSlValue);

  const tslConfigArmedOrChanged =
    runtimeConfig.tslEnabled &&
    runtimeConfig.tslTriggerUsd > 0 &&
    runtimeConfig.tslTrailUsd > 0 &&
    (!prevTslEnabled ||
      runtimeConfig.tslTriggerUsd !== prevTslTrigger ||
      runtimeConfig.tslTrailUsd !== prevTslTrail ||
      runtimeConfig.tslStepUsd !== prevTslStep);

  if (slConfigChanged || tslConfigArmedOrChanged) {
    processedSlPositions.clear();
    verifiedSlPositions.clear();
    userCancelledSlPositions.clear();
  }

  runtimeConfig.synced = true;
  runtimeConfig.updatedAt = new Date().toISOString();
  saveRuntimeConfigToDisk(runtimeConfig, filePath);
  return { ...runtimeConfig };
}

export function getRuntimeConfig() {
  return { ...runtimeConfig };
}

// -------------------------------------------------------------
// Pure Helpers: Tick Rounding, TP Math, Position Keys, Guards
// -------------------------------------------------------------
export function roundToTick(price, tick = 0.01) {
  const p = Number(price);
  const t = Number(tick) || 0.01;
  if (!Number.isFinite(p) || t <= 0) return null;
  const decimals = (String(t).split('.')[1] || '').length;
  return Number((Math.round(p / t) * t).toFixed(decimals));
}

export function resolveEffectiveTpUsd(tpUsd = null, cfg = runtimeConfig) {
  if (tpUsd !== null && tpUsd !== undefined && String(tpUsd).trim() !== '') {
    const n = Number(tpUsd);
    if (Number.isFinite(n)) return Math.max(0, n);
  }
  if (cfg && cfg.tpEnabled && Number(cfg.tpUsd) > 0) {
    return Number(cfg.tpUsd);
  }
  return 0;
}

export function calculateTpPrice({ side, basePrice, qty = 1, tpUsd = 0, spec = null, symbol = null, specs = INSTRUMENT_SPECS }) {
  const reqSide = Number(side) === -1 ? -1 : 1;
  const base = Number(basePrice);
  const absQty = Math.abs(Number(qty) || 0);
  const usd = Number(tpUsd);
  const resolvedSpec = spec || (symbol ? specs[extractSymbolRootHost(symbol)] : null);

  if (!Number.isFinite(base) || base <= 0) return null;
  if (!Number.isFinite(absQty) || absQty <= 0) return null;
  if (!Number.isFinite(usd) || usd <= 0) return null;
  if (!resolvedSpec || !(Number(resolvedSpec.pointValue) > 0)) return null;

  const tpPoints = usd / (absQty * resolvedSpec.pointValue);
  const rawTp = reqSide === 1 ? (base + tpPoints) : (base - tpPoints);
  if (!Number.isFinite(rawTp) || rawTp <= 0) return null;
  return roundToTick(rawTp, resolvedSpec.tick || 0.01);
}

export function buildPositionKey({ symbolRoot = '', symbol = '', side = 1, qty = 0, avgPrice = 0 }) {
  const root = symbolRoot || extractSymbolRootHost(symbol);
  const actualSymbol = String(symbol || '').trim();
  const posSide = Number(side) === -1 ? -1 : 1;
  const absQty = Math.abs(Number(qty) || 0);
  const avg = Number.isFinite(Number(avgPrice)) ? Number(avgPrice).toFixed(4) : '0.0000';
  return `${root}|${actualSymbol}|${posSide}|${absQty}|${avg}`;
}

export function isWorkingLimitTpOrder(order, { posSide, symbol = '', symbolRoot = '' }) {
  if (!order || typeof order !== 'object') return false;
  const isWorking = order.status === 6 || order.status === 3 || String(order.status || '').toLowerCase() === 'working';
  const isLimit = Number(order.type) === 1;
  const isOppSide = Number(order.side) === -posSide;
  if (!isWorking || !isLimit || !isOppSide) return false;
  const oSym = String(order.symbol || '').toUpperCase().trim();
  const oRoot = extractSymbolRootHost(order.symbol);
  const targetSym = String(symbol || '').toUpperCase().trim();
  const targetRoot = symbolRoot || extractSymbolRootHost(symbol);
  if (targetSym && oSym && oSym === targetSym) return true;
  if (targetRoot && oRoot && oRoot === targetRoot) return true;
  return !targetSym && !targetRoot;
}

export function isWorkingStopOrder(order, { posSide, symbol = '', symbolRoot = '' } = {}) {
  if (!order || typeof order !== 'object') return false;
  const isWorking = order.status === 6 || order.status === 3 || String(order.status || '').toLowerCase() === 'working';
  const orderType = Number(order.type);
  const isStop = orderType === 3 || orderType === 4 || (Number(order.stopPrice) > 0 && orderType !== 1);
  const isOppSide = Number(order.side) === -posSide;
  if (!isWorking || !isStop || !isOppSide) return false;
  const oSym = String(order.symbol || '').toUpperCase().trim();
  const oRoot = extractSymbolRootHost(order.symbol);
  const targetSym = String(symbol || '').toUpperCase().trim();
  const targetRoot = symbolRoot || extractSymbolRootHost(symbol);
  if (targetSym && oSym && oSym === targetSym) return true;
  if (targetRoot && oRoot && oRoot === targetRoot) return true;
  return !targetSym && !targetRoot;
}

export function shouldAllowStandaloneEntryProtection({
  filledPosition = null,
  slAttached = false,
  tpAttached = false
} = {}) {
  const hasConfirmedPosition = Boolean(
    filledPosition &&
    typeof filledPosition === 'object' &&
    Math.abs(Number(filledPosition.qty) || 0) > 0
  );
  return {
    hasConfirmedPosition,
    allowStandaloneSl: hasConfirmedPosition && !slAttached,
    allowStandaloneTp: hasConfirmedPosition && !tpAttached,
    slSkippedReason: !slAttached && !hasConfirmedPosition ? 'no_confirmed_position' : null,
    tpSkippedReason: !tpAttached && !hasConfirmedPosition ? 'no_confirmed_position' : null
  };
}

export function calculateInitialSlPrice({
  side,
  basePrice,
  qty = 1,
  slMode = 'usd',
  slValue = 0,
  symbol = '',
  spec = null,
  specs = INSTRUMENT_SPECS
} = {}) {
  const mode = String(slMode || 'off').trim().toLowerCase();
  if (mode === 'off') return null;

  const val = Number(slValue);
  if (!Number.isFinite(val) || val <= 0) return null;

  const reqSide = Number(side) === -1 ? -1 : 1;
  const base = Number(basePrice);
  const absQty = Math.abs(Number(qty) || 0);
  if (!Number.isFinite(base) || base <= 0) return null;
  if (!Number.isFinite(absQty) || absQty <= 0) return null;

  const resolvedSpec = spec || getInstrumentSpec(symbol, specs);
  if (!resolvedSpec || !(Number(resolvedSpec.pointValue) > 0)) return null;

  let slPoints = 0;
  if (mode === 'points') {
    slPoints = val;
  } else if (mode === 'usd') {
    slPoints = val / (absQty * resolvedSpec.pointValue);
  } else {
    return null;
  }

  const rawStop = reqSide === 1 ? (base - slPoints) : (base + slPoints);
  if (!Number.isFinite(rawStop) || rawStop <= 0) return null;
  return roundToTick(rawStop, resolvedSpec.tick || 0.01);
}

export function computeQuantizedTslStop({
  peakOrPnlUsd,
  triggerUsd,
  trailUsd,
  stepUsd = 0,
  avgPrice,
  absQty,
  posSide,
  spec
} = {}) {
  const pnl = Number(peakOrPnlUsd);
  const trigger = Number(triggerUsd);
  const trail = Number(trailUsd);
  const step = Math.max(0, Number(stepUsd) || 0);
  const baseLock = trigger - trail;
  const extraSteps = step > 0
    ? Math.floor(((pnl - trigger) / step) + 1e-9) * step
    : (pnl - trigger);
  const quantizedLockUsd = baseLock + extraSteps;

  if (
    !Number.isFinite(avgPrice) || avgPrice <= 0 ||
    !Number.isFinite(absQty) || absQty <= 0 ||
    !spec || !(Number(spec.pointValue) > 0)
  ) {
    return { quantizedLockUsd, stopPrice: null };
  }

  const lockPoints = quantizedLockUsd / (absQty * spec.pointValue);
  const rawStop = posSide === 1 ? (avgPrice + lockPoints) : (avgPrice - lockPoints);
  const tick = spec.tick || 0.01;
  const stopPrice = (Number.isFinite(rawStop) && rawStop > 0) ? roundToTick(rawStop, tick) : null;
  return { quantizedLockUsd, stopPrice };
}

export function evaluateTslAndManualSlTick({
  positions = [],
  orders = [],
  config = runtimeConfig,
  watermarks = tslWatermarks,
  processedSlKeys = processedSlPositions,
  verifiedSlKeys = verifiedSlPositions,
  cancelledSlKeys = userCancelledSlPositions,
  entryInFlightCount = entryInFlight,
  specs = INSTRUMENT_SPECS
} = {}) {
  const manualSlActive = Boolean(
    config &&
    config.slApplyManual &&
    String(config.slMode || 'off').trim().toLowerCase() !== 'off' &&
    Number(config.slValue) > 0
  );
  const tslActive = Boolean(
    config &&
    config.tslEnabled &&
    Number(config.tslTriggerUsd) > 0 &&
    Number(config.tslTrailUsd) > 0
  );

  if ((!manualSlActive && !tslActive) || entryInFlightCount > 0) {
    return {
      active: false,
      manualSlActive: false,
      tslActive: false,
      initialSlActions: [],
      tslModifyActions: [],
      prunedKeys: [],
      watermarkDirty: false
    };
  }

  const activePositions = (positions || []).filter(p => p && Math.abs(Number(p.qty) || 0) > 0);
  const openKeys = new Set();
  const posEntries = activePositions.map(pos => {
    const symbolRoot = extractSymbolRootHost(pos.symbol);
    const posSide = Number(pos.side) === -1 ? -1 : 1;
    const absQty = Math.abs(Number(pos.qty) || 0);
    const avgPrice = Number(pos.avgPrice);
    const key = buildPositionKey({ symbolRoot, symbol: pos.symbol, side: posSide, qty: absQty, avgPrice });
    openKeys.add(key);
    return { pos, symbolRoot, posSide, absQty, avgPrice, key };
  });

  const prunedSet = new Set();
  let watermarkDirty = false;
  for (const existingKey of Array.from(watermarks.keys())) {
    if (!openKeys.has(existingKey)) {
      watermarks.delete(existingKey);
      prunedSet.add(existingKey);
      watermarkDirty = true;
    }
  }
  for (const existingKey of Array.from(processedSlKeys)) {
    if (!openKeys.has(existingKey)) {
      processedSlKeys.delete(existingKey);
      prunedSet.add(existingKey);
    }
  }
  for (const existingKey of Array.from(verifiedSlKeys)) {
    if (!openKeys.has(existingKey)) {
      verifiedSlKeys.delete(existingKey);
      prunedSet.add(existingKey);
    }
  }
  for (const existingKey of Array.from(cancelledSlKeys)) {
    if (!openKeys.has(existingKey)) {
      cancelledSlKeys.delete(existingKey);
      prunedSet.add(existingKey);
    }
  }

  const initialSlActions = [];
  const tslModifyActions = [];
  const nowIso = new Date().toISOString();

  for (const entry of posEntries) {
    const { pos, symbolRoot, posSide, absQty, avgPrice, key } = entry;
    const existingStop = (orders || []).find(o =>
      isWorkingStopOrder(o, { posSide, symbol: pos.symbol, symbolRoot })
    ) || null;

    // 1. Manual Initial Hard SL Auto-Attach (or Smart TSL Restore when SL is missing)
    const canAttachMissingSl = manualSlActive || (tslActive && String(config.slMode || 'off').trim().toLowerCase() !== 'off' && Number(config.slValue) > 0);
    if (canAttachMissingSl) {
      if (verifiedSlKeys.has(key) && !existingStop) {
        // Previously verified SL disappeared while position remained open -> user manually cancelled it
        verifiedSlKeys.delete(key);
        cancelledSlKeys.add(key);
      } else if (existingStop) {
        processedSlKeys.add(key);
        verifiedSlKeys.add(key);
      } else if (!processedSlKeys.has(key) && !cancelledSlKeys.has(key)) {
        const spec = getInstrumentSpec(pos.symbol, specs);
        const { pnlUsd: livePnlUsd } = resolvePositionUnrealizedPlUsd(pos, { specs });
        let markPrice = null;
        for (const mc of [pos.markPrice, pos.last, pos.marketPrice, pos.currentPrice]) {
          if (mc !== undefined && mc !== null && String(mc).trim() !== '') {
            const n = Number(mc);
            if (Number.isFinite(n) && n > 0) { markPrice = n; break; }
          }
        }
        if (markPrice === null && livePnlUsd !== null && Number.isFinite(avgPrice) && avgPrice > 0 && absQty > 0 && spec.pointValue > 0) {
          const derived = avgPrice + (livePnlUsd / (absQty * spec.pointValue)) * posSide;
          if (Number.isFinite(derived) && derived > 0) markPrice = derived;
        }

        // If TSL is active and trade already reached/exceeded Trigger, restore SL directly at TSL locked-profit price
        let stopPrice = null;
        let slSource = 'initial_sl';
        if (tslActive && Number.isFinite(avgPrice) && avgPrice > 0 && absQty > 0 && spec.pointValue > 0) {
          const wmPrev = watermarks.get(key);
          const bestPeak = Math.max(
            wmPrev && Number.isFinite(wmPrev.peakPnlUsd) ? wmPrev.peakPnlUsd : -Infinity,
            livePnlUsd !== null ? livePnlUsd : -Infinity
          );
          const triggerUsd = Number(config.tslTriggerUsd);
          const trailUsd = Number(config.tslTrailUsd);
          if (Number.isFinite(bestPeak) && bestPeak >= triggerUsd) {
            const step = Math.max(0, Number(config.tslStepUsd) || 0);
            const tick = spec.tick || 0.01;
            const hasMark = Number.isFinite(markPrice) && markPrice > 0;
            const checkSafe = (candidate) => !hasMark
              ? true
              : (posSide === 1 ? (candidate < markPrice) : (candidate > markPrice));

            let { stopPrice: tslCandidate } = computeQuantizedTslStop({
              peakOrPnlUsd: bestPeak,
              triggerUsd,
              trailUsd,
              stepUsd: step,
              avgPrice,
              absQty,
              posSide,
              spec
            });
            let isMarketSafe = tslCandidate !== null && tslCandidate > 0 && checkSafe(tslCandidate);

            if (!isMarketSafe && livePnlUsd !== null && livePnlUsd >= triggerUsd) {
              const fb = computeQuantizedTslStop({
                peakOrPnlUsd: livePnlUsd,
                triggerUsd,
                trailUsd,
                stepUsd: step,
                avgPrice,
                absQty,
                posSide,
                spec
              });
              tslCandidate = fb.stopPrice;
              isMarketSafe = tslCandidate !== null && tslCandidate > 0 && checkSafe(tslCandidate);
              if (hasMark && tslCandidate !== null && (!isMarketSafe || Math.abs(markPrice - tslCandidate) < tick - 1e-9)) {
                const nudgedRaw = posSide === 1 ? (markPrice - tick) : (markPrice + tick);
                const nudged = nudgedRaw > 0 ? roundToTick(nudgedRaw, tick) : null;
                if (nudged !== null && nudged > 0 && checkSafe(nudged)) {
                  tslCandidate = nudged;
                  isMarketSafe = true;
                }
              }
            }

            if (tslCandidate !== null && tslCandidate > 0 && isMarketSafe) {
              stopPrice = tslCandidate;
              slSource = 'tsl_restore';
            }
          }
        }

        if (stopPrice === null) {
          stopPrice = calculateInitialSlPrice({
            side: posSide,
            basePrice: avgPrice,
            qty: absQty,
            slMode: config.slMode,
            slValue: config.slValue,
            symbol: pos.symbol,
            specs
          });
        }

        if (stopPrice !== null && stopPrice > 0) {
          processedSlKeys.add(key);
          initialSlActions.push({
            key,
            symbol: pos.symbol,
            symbolRoot,
            posSide,
            orderSide: -posSide,
            qty: absQty,
            avgPrice,
            stopPrice,
            slSource,
            slMode: String(config.slMode || 'usd').trim().toLowerCase(),
            slValue: Number(config.slValue)
          });
        } else if (Number.isFinite(avgPrice) && avgPrice > 0) {
          processedSlKeys.add(key);
        }
      }
    }

    // 2. Stepped Monotonic Auto-TSL
    if (tslActive) {
      const spec = getInstrumentSpec(pos.symbol, specs);
      const { pnlUsd: livePnlUsd } = resolvePositionUnrealizedPlUsd(pos, { specs });

      let markPrice = null;
      const markCandidates = [pos.markPrice, pos.last, pos.marketPrice, pos.currentPrice];
      for (const mc of markCandidates) {
        if (mc !== undefined && mc !== null && String(mc).trim() !== '') {
          const n = Number(mc);
          if (Number.isFinite(n) && n > 0) {
            markPrice = n;
            break;
          }
        }
      }
      if (markPrice === null && livePnlUsd !== null && Number.isFinite(avgPrice) && avgPrice > 0 && absQty > 0 && spec.pointValue > 0) {
        const derived = avgPrice + (livePnlUsd / (absQty * spec.pointValue)) * posSide;
        if (Number.isFinite(derived) && derived > 0) markPrice = derived;
      }

      let wm = watermarks.get(key);
      if (!wm) {
        wm = {
          peakPnlUsd: livePnlUsd !== null ? livePnlUsd : -Infinity,
          armed: false,
          lastLockedPnlUsd: null,
          lastSlPrice: existingStop && Number.isFinite(Number(existingStop.stopPrice)) ? Number(existingStop.stopPrice) : null,
          modifications: 0,
          symbol: pos.symbol,
          symbolRoot,
          posSide,
          qty: absQty,
          avgPrice,
          updatedAt: nowIso
        };
        watermarks.set(key, wm);
        if (livePnlUsd !== null) watermarkDirty = true;
      } else if (livePnlUsd !== null && livePnlUsd > (wm.peakPnlUsd ?? -Infinity)) {
        wm.peakPnlUsd = livePnlUsd;
        wm.updatedAt = nowIso;
        watermarkDirty = true;
      }

      const triggerUsd = Number(config.tslTriggerUsd);
      const trailUsd = Number(config.tslTrailUsd);
      if (Number.isFinite(wm.peakPnlUsd) && wm.peakPnlUsd >= triggerUsd) {
        if (!wm.armed) {
          wm.armed = true;
          wm.updatedAt = nowIso;
          watermarkDirty = true;
        }

        const step = Math.max(0, Number(config.tslStepUsd) || 0);

        if (Number.isFinite(avgPrice) && avgPrice > 0 && absQty > 0 && spec.pointValue > 0) {
          const tick = spec.tick || 0.01;
          const hasMark = Number.isFinite(markPrice) && markPrice > 0;
          const checkSafe = (candidate) => !hasMark
            ? true
            : (posSide === 1 ? (candidate < markPrice) : (candidate > markPrice));

          let { quantizedLockUsd, stopPrice: newStopPrice } = computeQuantizedTslStop({
            peakOrPnlUsd: wm.peakPnlUsd,
            triggerUsd,
            trailUsd,
            stepUsd: step,
            avgPrice,
            absQty,
            posSide,
            spec
          });

          if (existingStop) {
            let isMarketSafe = newStopPrice !== null && newStopPrice > 0 && checkSafe(newStopPrice);

            if (!isMarketSafe && livePnlUsd !== null && livePnlUsd >= triggerUsd) {
              const fb = computeQuantizedTslStop({
                peakOrPnlUsd: livePnlUsd,
                triggerUsd,
                trailUsd,
                stepUsd: step,
                avgPrice,
                absQty,
                posSide,
                spec
              });
              quantizedLockUsd = fb.quantizedLockUsd;
              newStopPrice = fb.stopPrice;
              isMarketSafe = newStopPrice !== null && newStopPrice > 0 && checkSafe(newStopPrice);
              if (hasMark && newStopPrice !== null && (!isMarketSafe || Math.abs(markPrice - newStopPrice) < tick - 1e-9)) {
                const nudgedRaw = posSide === 1 ? (markPrice - tick) : (markPrice + tick);
                const nudged = nudgedRaw > 0 ? roundToTick(nudgedRaw, tick) : null;
                if (nudged !== null && nudged > 0 && checkSafe(nudged)) {
                  newStopPrice = nudged;
                  quantizedLockUsd = Number(((posSide === 1 ? (newStopPrice - avgPrice) : (avgPrice - newStopPrice)) * absQty * spec.pointValue).toFixed(2));
                  isMarketSafe = true;
                }
              }
            }

            if (newStopPrice !== null && newStopPrice > 0 && isMarketSafe) {
              const curStop = Number(existingStop.stopPrice);
              const hasValidCurStop = Number.isFinite(curStop) && curStop > 0;
              const halfTick = tick * 0.5;
              const isStrictlyTighter = !hasValidCurStop
                ? true
                : (posSide === 1
                  ? (newStopPrice > curStop + halfTick)
                  : (newStopPrice < curStop - halfTick));

              if (isStrictlyTighter) {
                tslModifyActions.push({
                  key,
                  symbol: pos.symbol,
                  symbolRoot,
                  posSide,
                  qty: absQty,
                  avgPrice,
                  tick,
                  order: existingStop,
                  oldStopPrice: hasValidCurStop ? curStop : null,
                  newStopPrice,
                  peakPnlUsd: wm.peakPnlUsd,
                  lockedPnlUsd: quantizedLockUsd
                });
              }
            }
          }
        }
      }
    }
  }

  return {
    active: true,
    manualSlActive,
    tslActive,
    initialSlActions,
    tslModifyActions,
    prunedKeys: Array.from(prunedSet),
    watermarkDirty
  };
}

export function evaluateManualTpWatcherTick({
  positions = [],
  orders = [],
  config = runtimeConfig,
  processedKeys = processedTpPositions,
  verifiedKeys = verifiedTpPositions,
  cancelledKeys = userCancelledTpPositions,
  entryInFlightCount = entryInFlight,
  specs = INSTRUMENT_SPECS
} = {}) {
  if (!config || !config.tpEnabled || !(Number(config.tpUsd) > 0) || !config.tpApplyManual || entryInFlightCount > 0) {
    return { active: false, actions: [], flattenActions: [], prunedKeys: [], skippedKeys: [] };
  }

  const targetTpUsd = Number(config.tpUsd);
  const activePositions = (positions || []).filter(p => p && Math.abs(Number(p.qty) || 0) > 0);
  const openKeys = new Set();
  const posEntries = activePositions.map(pos => {
    const symbolRoot = extractSymbolRootHost(pos.symbol);
    const posSide = Number(pos.side) === -1 ? -1 : 1;
    const absQty = Math.abs(Number(pos.qty) || 0);
    const avgPrice = Number(pos.avgPrice);
    const key = buildPositionKey({ symbolRoot, symbol: pos.symbol, side: posSide, qty: absQty, avgPrice });
    openKeys.add(key);
    return { pos, symbolRoot, posSide, absQty, avgPrice, key };
  });

  const prunedKeys = [];
  for (const existingKey of Array.from(processedKeys)) {
    if (!openKeys.has(existingKey)) {
      processedKeys.delete(existingKey);
      verifiedKeys.delete(existingKey);
      cancelledKeys.delete(existingKey);
      prunedKeys.push(existingKey);
    }
  }
  for (const existingKey of Array.from(verifiedKeys)) {
    if (!openKeys.has(existingKey)) verifiedKeys.delete(existingKey);
  }
  for (const existingKey of Array.from(cancelledKeys)) {
    if (!openKeys.has(existingKey)) cancelledKeys.delete(existingKey);
  }

  const actions = [];
  const flattenActions = [];
  const skippedKeys = [];

  for (const entry of posEntries) {
    const { pos, symbolRoot, posSide, absQty, avgPrice, key } = entry;
    const hasExistingTp = (orders || []).some(o =>
      isWorkingLimitTpOrder(o, { posSide, symbol: pos.symbol, symbolRoot })
    );

    // If a previously verified native Limit TP disappeared while position stayed open, user cancelled it on chart
    if (verifiedKeys.has(key) && !hasExistingTp) {
      verifiedKeys.delete(key);
      cancelledKeys.add(key);
    }

    // Live P&L Safety-Net Flatten: if user did NOT manually cancel a verified TP and live P&L >= targetTpUsd, close immediately!
    const { pnlUsd } = resolvePositionUnrealizedPlUsd(pos, { specs });
    if (!cancelledKeys.has(key) && pnlUsd !== null && pnlUsd >= targetTpUsd) {
      processedKeys.add(key);
      flattenActions.push({
        key,
        id: pos.id,
        symbol: pos.symbol,
        symbolRoot,
        posSide,
        qty: absQty,
        unrealizedPl: pnlUsd,
        tpUsd: targetTpUsd
      });
      continue;
    }

    if (processedKeys.has(key)) continue;

    if (hasExistingTp) {
      processedKeys.add(key);
      verifiedKeys.add(key);
      skippedKeys.push({ key, reason: 'existing_limit_tp' });
      continue;
    }

    const spec = specs[symbolRoot];
    if (!spec) {
      processedKeys.add(key);
      skippedKeys.push({ key, reason: 'unknown_instrument' });
      continue;
    }

    if (!Number.isFinite(avgPrice) || avgPrice <= 0) {
      skippedKeys.push({ key, reason: 'missing_avg_price' });
      continue;
    }

    const tpPrice = calculateTpPrice({
      side: posSide,
      basePrice: avgPrice,
      qty: absQty,
      tpUsd: targetTpUsd,
      spec
    });

    if (tpPrice !== null && tpPrice > 0) {
      processedKeys.add(key);
      actions.push({
        key,
        symbol: pos.symbol,
        symbolRoot,
        posSide,
        orderSide: -posSide,
        qty: absQty,
        avgPrice,
        tpPrice,
        tpUsd: targetTpUsd
      });
    } else {
      processedKeys.add(key);
      skippedKeys.push({ key, reason: 'invalid_tp_price' });
    }
  }

  return { active: true, actions, flattenActions, prunedKeys, skippedKeys };
}

export function evaluateOrphanExitOrderCleanup({
  positions = [],
  orders = [],
  trackedOpenPositions = new Map(),
  entryInFlightCount = 0
} = {}) {
  if (entryInFlightCount > 0) {
    return { cancelOrders: [], closedSymbols: [] };
  }

  const activeBySym = new Map();
  for (const p of (Array.isArray(positions) ? positions : [])) {
    const qty = Math.abs(Number(p && p.qty) || 0);
    if (qty <= 0) continue;
    const sym = String(p.symbol || '').toUpperCase().trim();
    if (!sym) continue;
    const sRaw = String(p.side ?? '').toLowerCase();
    const side = (Number(p.side) === 1 || sRaw === 'buy' || sRaw === 'long') ? 1 : -1;
    activeBySym.set(sym, { side, qty });
  }

  const cancelOrders = [];
  const closedSymbols = [];

  for (const [sym, prev] of Array.from(trackedOpenPositions.entries())) {
    if (activeBySym.has(sym)) continue;
    closedSymbols.push(sym);
    const expectedExitSide = -prev.side;
    for (const o of (Array.isArray(orders) ? orders : [])) {
      if (!o || !o.id) continue;
      if (String(o.symbol || '').toUpperCase().trim() !== sym) continue;
      const st = o.status;
      const isWorking =
        st === 6 ||
        st === 'working' ||
        st === 'Working' ||
        st === 'active' ||
        st === 'placing' ||
        st === undefined ||
        st === null;
      if (!isWorking) continue;
      const oRaw = String(o.side ?? '').toLowerCase();
      const oSide = (Number(o.side) === 1 || oRaw === 'buy') ? 1 : -1;
      if (oSide !== expectedExitSide) continue;
      const isStopOrLimit =
        Number(o.type) === 1 ||
        Number(o.type) === 3 ||
        Number(o.type) === 4 ||
        Number(o.stopPrice) > 0 ||
        Number(o.limitPrice) > 0;
      if (!isStopOrLimit) continue;
      cancelOrders.push({
        id: o.id,
        symbol: o.symbol,
        side: oSide,
        type: o.type,
        stopPrice: o.stopPrice ?? null,
        limitPrice: o.limitPrice ?? null
      });
    }
    trackedOpenPositions.delete(sym);
  }

  for (const [sym, info] of activeBySym.entries()) {
    trackedOpenPositions.set(sym, info);
  }

  return { cancelOrders, closedSymbols };
}

export function evaluateRepriceSlOrder({
  pos,
  slOrder,
  slMode = 'usd',
  slValue = 0,
  watermarks = null,
  specs = INSTRUMENT_SPECS
} = {}) {
  const mode = String(slMode || 'off').trim().toLowerCase();
  const val = Number(slValue);
  if (!pos || !slOrder || mode === 'off' || !(val > 0)) {
    return { action: 'skip', reason: 'disabled_or_missing' };
  }
  const posSide = Number(pos.side) === -1 ? -1 : 1;
  const absQty = Math.abs(Number(pos.qty) || 0);
  const avgPrice = Number(pos.avgPrice);
  if (!(absQty > 0) || !Number.isFinite(avgPrice) || avgPrice <= 0) {
    return { action: 'skip', reason: 'invalid_position' };
  }
  const spec = getInstrumentSpec(pos.symbol, specs);
  const tick = Number(spec.tick) || 0.01;
  const newStop = calculateInitialSlPrice({
    side: posSide,
    basePrice: avgPrice,
    qty: absQty,
    slMode: mode,
    slValue: val,
    spec
  });
  if (newStop === null || !(newStop > 0)) {
    return { action: 'skip', reason: 'invalid_new_stop' };
  }

  const curStop = Number(slOrder.stopPrice);
  const symRoot = extractSymbolRootHost(pos.symbol);
  const posKey = buildPositionKey({
    symbolRoot: symRoot,
    symbol: pos.symbol,
    side: posSide,
    qty: absQty,
    avgPrice
  });

  // Safety Guard 1: Never overwrite a profit-locked TSL (or manually profit-locked SL)
  const wm = watermarks && typeof watermarks.get === 'function' ? watermarks.get(posKey) : null;
  const isTslArmed = Boolean(wm && wm.armed);
  const isAlreadyInProfit = Number.isFinite(curStop) && curStop > 0 && (
    posSide === 1 ? curStop >= avgPrice : curStop <= avgPrice
  );
  if (isTslArmed || isAlreadyInProfit) {
    return {
      action: 'skip',
      reason: isTslArmed ? 'tsl_armed_profit_locked' : 'sl_already_in_profit',
      oldStop: curStop,
      newStop
    };
  }

  // Safety Guard 2: Market-price safety (never push SL across live mark price)
  const rawMark = Number(pos.markPrice ?? pos.last ?? pos.lastPrice);
  if (Number.isFinite(rawMark) && rawMark > 0) {
    const unsafe = posSide === 1 ? (newStop >= rawMark - tick * 0.5) : (newStop <= rawMark + tick * 0.5);
    if (unsafe) {
      return {
        action: 'skip',
        reason: 'unsafe_market_price',
        oldStop: curStop,
        newStop,
        markPrice: rawMark
      };
    }
  }

  if (Number.isFinite(curStop) && Math.abs(curStop - newStop) < 1e-6) {
    return { action: 'unchanged', oldStop: curStop, newStop, tick };
  }

  return { action: 'move', oldStop: curStop, newStop, tick, posKey };
}

export function resolveOnlyIfInProfit({ action = '', payloadOnlyIfInProfit = undefined, config = runtimeConfig } = {}) {
  const act = String(action || '').trim().toLowerCase();
  if (act !== 'exit_long' && act !== 'exit_short') return false;
  if (payloadOnlyIfInProfit !== undefined && payloadOnlyIfInProfit !== null && String(payloadOnlyIfInProfit).trim() !== '') {
    if (typeof payloadOnlyIfInProfit === 'boolean') return payloadOnlyIfInProfit;
    if (typeof payloadOnlyIfInProfit === 'number') return payloadOnlyIfInProfit !== 0;
    const s = String(payloadOnlyIfInProfit).trim().toLowerCase();
    return s === 'true' || s === '1' || s === 'yes' || s === 'on';
  }
  return Boolean(config && config.hollowExitInProfitOnly);
}

export function resolvePositionUnrealizedPlUsd(pos, { livePrice = null, reqPrice = null, specs = INSTRUMENT_SPECS } = {}) {
  if (!pos || typeof pos !== 'object') return { pnlUsd: null, source: 'unavailable' };

  const directCandidates = [pos.unrealizedPl, pos.pl, pos.profit, pos.extra && pos.extra.pl];
  for (const val of directCandidates) {
    if (val !== undefined && val !== null && String(val).trim() !== '') {
      const n = Number(val);
      if (Number.isFinite(n)) return { pnlUsd: n, source: 'broker' };
    }
  }

  const priceCandidates = [pos.lastPrice, pos.last, pos.marketPrice, pos.currentPrice, pos.bid, pos.ask, livePrice, reqPrice];
  let markPrice = null;
  for (const cp of priceCandidates) {
    if (cp !== undefined && cp !== null && String(cp).trim() !== '') {
      const n = Number(cp);
      if (Number.isFinite(n) && n > 0) {
        markPrice = n;
        break;
      }
    }
  }

  const avgPrice = Number(pos.avgPrice);
  const absQty = Math.abs(Number(pos.qty) || 0);
  const posSide = Number(pos.side) === -1 ? -1 : 1;
  const spec = getInstrumentSpec(pos.symbol, specs);

  if (markPrice !== null && Number.isFinite(avgPrice) && avgPrice > 0 && absQty > 0 && spec && Number(spec.pointValue) > 0) {
    const computed = Number(((markPrice - avgPrice) * posSide * absQty * spec.pointValue).toFixed(2));
    return { pnlUsd: computed, source: 'computed' };
  }

  return { pnlUsd: null, source: 'unavailable' };
}

export function evaluateInProfitGuard({
  positions = [],
  onlyIfInProfit = false,
  livePrice = null,
  reqPrice = null,
  actionLabel = 'exit',
  specs = INSTRUMENT_SPECS
} = {}) {
  const toClose = [];
  const skippedPositions = [];

  for (const pos of (positions || [])) {
    const { pnlUsd, source } = resolvePositionUnrealizedPlUsd(pos, { livePrice, reqPrice, specs });
    if (!onlyIfInProfit) {
      toClose.push({ pos, unrealizedPl: pnlUsd, pnlSource: source });
      continue;
    }
    if (pnlUsd === null) {
      skippedPositions.push({
        id: pos.id,
        symbol: pos.symbol,
        side: pos.side,
        qty: pos.qty,
        avgPrice: pos.avgPrice,
        unrealizedPl: null,
        reason: 'Could not verify live broker P&L for in-profit guard'
      });
    } else if (pnlUsd <= 0) {
      skippedPositions.push({
        id: pos.id,
        symbol: pos.symbol,
        side: pos.side,
        qty: pos.qty,
        avgPrice: pos.avgPrice,
        unrealizedPl: pnlUsd,
        reason: 'Live broker P&L is not in profit'
      });
    } else {
      toClose.push({ pos, unrealizedPl: pnlUsd, pnlSource: source });
    }
  }

  const allSkipped = onlyIfInProfit && toClose.length === 0 && skippedPositions.length > 0;
  let skipResponse = null;
  if (allSkipped) {
    const firstSkippedPnl = skippedPositions[0].unrealizedPl;
    const formattedUsd = firstSkippedPnl === null
      ? 'unknown'
      : (firstSkippedPnl < 0 ? `-$${Math.abs(firstSkippedPnl).toFixed(2)}` : `$${firstSkippedPnl.toFixed(2)}`);
    skipResponse = {
      success: true,
      actionTaken: 'skipped_not_in_profit',
      skipped: true,
      unrealizedPl: firstSkippedPnl,
      skippedPositions,
      message: `Skipped ${actionLabel}: live broker P&L (${formattedUsd}) is not in profit`
    };
  }

  return { toClose, skippedPositions, allSkipped, skipResponse };
}

const startTime = Date.now();
const FRONT_CONTRACT_CACHE_TTL_MS = 6 * 60 * 60 * 1000; // 6 hours
const frontContractCache = new Map(); // root -> { symbol, cachedAt }

function getCachedFrontContract(root) {
  if (!root) return '';
  const entry = frontContractCache.get(root);
  if (!entry) return '';
  if (Date.now() - entry.cachedAt > FRONT_CONTRACT_CACHE_TTL_MS) {
    frontContractCache.delete(root);
    return '';
  }
  return entry.symbol;
}

function setCachedFrontContract(root, resolvedSymbol) {
  if (!root || !resolvedSymbol || /[0-9]?!+$/.test(resolvedSymbol)) return;
  frontContractCache.set(root, { symbol: resolvedSymbol, cachedAt: Date.now() });
}

// -------------------------------------------------------------
// Mac Notifications & Audio Alerts
// -------------------------------------------------------------
function sendMacNotification(title, subtitle, message) {
  if (process.platform !== 'darwin') return;
  const cleanTitle = String(title || '').replace(/"/g, '\\"');
  const cleanSub = String(subtitle || '').replace(/"/g, '\\"');
  const cleanMsg = String(message || '').replace(/"/g, '\\"');
  const script = `display notification "${cleanMsg}" with title "${cleanTitle}" subtitle "${cleanSub}" sound name "Glass"`;
  exec(`osascript -e '${script}'`, (err) => {
    if (err) console.error('Notification error:', err.message);
  });
}

function playSound(sound = 'Glass') {
  if (process.platform !== 'darwin') return;
  exec(`afplay /System/Library/Sounds/${sound}.aiff`, () => {});
}

// -------------------------------------------------------------
// TradingView CDP Interaction Helpers
// -------------------------------------------------------------
export function extractSymbolRootHost(s) {
  if (!s) return '';
  let str = String(s).toUpperCase().trim();
  if (str.includes(':')) str = str.split(':')[1];
  str = str.replace(/[0-9]?!+$/, '');
  str = str.replace(/[FGHJKMNQUVXZ]\d{1,4}$/, '');
  return str;
}

async function getTradingViewClient(preferredSymbol = null) {
  try {
    const listResp = await fetch(`http://${CDP_HOST}:${CDP_PORT}/json/list`);
    const targets = await listResp.json();
    const chartTargets = targets.filter(t => t.type === 'page' && /tradingview\.com\/chart/i.test(t.url));
    const preferredRoot = extractSymbolRootHost(preferredSymbol);

    let chartTarget = null;
    if (preferredRoot && chartTargets.length > 1) {
      const rootRe = new RegExp(`\\b${preferredRoot}(?:[0-9]?!|[FGHJKMNQUVXZ]\\d{1,4})?\\b`, 'i');
      chartTarget = chartTargets.find(t => rootRe.test(t.title || ''));
    }
    chartTarget = chartTarget
      || chartTargets[0]
      || targets.find(t => t.type === 'page' && /tradingview/i.test(t.url));

    if (!chartTarget) {
      throw new Error('No TradingView chart window found on port 9222. Ensure TradingView is running with remote debugging.');
    }

    const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: chartTarget.id });
    await client.Runtime.enable();
    return { client, target: chartTarget };
  } catch (err) {
    throw new Error(`Failed to connect to TradingView CDP on port ${CDP_PORT}: ${err.message}`);
  }
}

/**
 * Execute Long/Short entry inside TradingView page context
 * Includes:
 * - Duplicate-direction guard (never pyramids into existing same-side position)
 * - Clean reversal (closes opposite position + cancels working orders + polls until flat)
 * - 2-layer Hard Stop Loss (Layer 1: native bracket stopLoss; Layer 2: 500ms verification + standalone Stop order fallback)
 * - 2-layer Hard Take Profit (Layer 1: native bracket takeProfit; Layer 2: 500ms verification + standalone Limit order fallback)
 */
async function executeEnterPosition({
  side,
  symbol = null,
  brokerSymbol = null,
  contracts = 1,
  reverse = true,
  slUsd = null,
  slPoints = null,
  tpUsd = null,
  price = null
}) {
  entryInFlight += 1;
  let client = null;
  try {
    const conn = await getTradingViewClient(brokerSymbol || symbol);
    client = conn.client;
    const hostTargetRoot = extractSymbolRootHost(brokerSymbol || symbol);
    const cachedFrontSym = !brokerSymbol ? getCachedFrontContract(hostTargetRoot) : '';
    const effectiveTpUsd = resolveEffectiveTpUsd(tpUsd, runtimeConfig);

    const expr = `(async () => {
      const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
      if (!t) return { success: false, error: "Trading service not found on active tab" };

      const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
      if (!bc) return { success: false, error: "Broker commands UI not available" };

      const broker = bc._activeBroker;
      if (!broker) return { success: false, error: "No active broker connected" };

      const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";

      // Enable instant execution / disable confirmation dialogs
      if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') {
        t.noConfirmEnabled.setValue(true);
      }
      if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') {
        bc._noConfirmEnabled.setValue(true);
      }

      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        str = str.replace(/[0-9]?!+$/, "");
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      function roundToTickLocal(val, tick) {
        const p = Number(val);
        const tk = Number(tick) || 0.01;
        if (!Number.isFinite(p) || tk <= 0) return null;
        const decimals = (String(tk).split('.')[1] || '').length;
        return Number((Math.round(p / tk) * tk).toFixed(decimals));
      }

      const INSTRUMENT_SPECS = ${JSON.stringify(INSTRUMENT_SPECS)};

      const side = ${Number(side) === -1 ? -1 : 1};
      const qty = ${Math.max(1, Number(contracts) || 1)};
      const allowReverse = ${Boolean(reverse)};
      const reqSlUsd = ${slUsd !== null && !isNaN(Number(slUsd)) ? Number(slUsd) : 0};
      const reqSlPoints = ${slPoints !== null && !isNaN(Number(slPoints)) ? Number(slPoints) : 0};
      const reqTpUsd = ${effectiveTpUsd > 0 ? effectiveTpUsd : 0};
      const reqPrice = ${price !== null && !isNaN(Number(price)) ? Number(price) : 0};

      let targetSymbol = ${JSON.stringify(symbol || '')}.toUpperCase().trim();
      if (targetSymbol.includes("{{") || targetSymbol.includes("}}")) targetSymbol = "";

      let explicitBrokerSym = ${JSON.stringify(brokerSymbol || '')}.trim();
      if (explicitBrokerSym.includes("{{") || explicitBrokerSym.includes("}}")) explicitBrokerSym = "";

      let chartSymbol = "";
      let chartWidget = null;
      try {
        chartWidget = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
        if (chartWidget) chartSymbol = chartWidget.symbol() || "";
      } catch (e) {}

      const targetRoot = extractRoot(explicitBrokerSym || targetSymbol || chartSymbol);
      const chartRoot = extractRoot(chartSymbol);

      // 1. Check current positions for duplicate guard & reversal
      const allPositions = await broker.positions();
      const activePositions = (allPositions || []).filter(p => Math.abs(p.qty || 0) > 0);
      const matchingPositions = activePositions.filter(p => {
        if (!targetRoot) return true;
        const pRoot = extractRoot(p.symbol);
        const pSym = (p.symbol || '').toUpperCase();
        return pRoot === targetRoot || (targetSymbol && pSym === targetSymbol);
      });

      // Duplicate guard: never pyramid if already in same direction on matching root
      const sameDirPos = matchingPositions.find(p => Number(p.side) === side);
      if (sameDirPos) {
        const dirLabel = side === 1 ? "LONG" : "SHORT";
        return {
          success: true,
          actionTaken: "none",
          skipped: true,
          broker: brokerTitle,
          symbol: sameDirPos.symbol,
          message: "Already in " + dirLabel + " position on " + sameDirPos.symbol
        };
      }

      // Clean reversal if opposite position is open
      const oppPositions = matchingPositions.filter(p => Number(p.side) === -side);
      let reversedFrom = null;
      if (oppPositions.length > 0) {
        if (!allowReverse) {
          const oppLabel = side === 1 ? "SHORT" : "LONG";
          return {
            success: true,
            actionTaken: "none",
            skipped: true,
            broker: brokerTitle,
            symbol: oppPositions[0].symbol,
            message: "Opposite " + oppLabel + " position open on " + oppPositions[0].symbol + " and reverse=false."
          };
        }

        reversedFrom = oppPositions.map(p => ({ id: p.id, symbol: p.symbol, qty: p.qty, side: p.side }));
        for (const pos of oppPositions) {
          try {
            if (typeof broker.closePosition === 'function') {
              await broker.closePosition(pos.id);
            } else if (typeof bc.closePosition === 'function') {
              await bc.closePosition(pos.id);
            }
          } catch (err) {
            try {
              if (typeof bc.closePosition === 'function') await bc.closePosition(pos.id);
            } catch (e) {}
          }
        }

        try {
          if (typeof bc.cancelOrders === 'function') {
            await Promise.race([
              Promise.resolve(bc.cancelOrders()),
              new Promise(r => setTimeout(r, 2500))
            ]);
          }
        } catch (err) {}

        // Auto-click any close confirmation dialog
        await new Promise(r => setTimeout(r, 150));
        const closeConfirmBtns = Array.from(document.querySelectorAll('button')).filter(b => {
          const txt = (b.innerText || '').trim().toLowerCase();
          return txt === 'close position' || txt === 'confirm' || txt === 'yes';
        });
        for (const btn of closeConfirmBtns) {
          if (btn.offsetParent !== null) btn.click();
        }

        // Poll broker.positions() up to 2500ms in 200ms intervals until flat on targetRoot
        let isFlatAfterReverse = false;
        const pollStart = Date.now();
        while (Date.now() - pollStart < 2500) {
          await new Promise(r => setTimeout(r, 200));
          try {
            const checkPos = await broker.positions();
            const stillOpen = (checkPos || []).some(p =>
              Math.abs(p.qty || 0) > 0 && (!targetRoot || extractRoot(p.symbol) === targetRoot)
            );
            if (!stillOpen) {
              isFlatAfterReverse = true;
              break;
            }
          } catch (e) {
            // Transient poll error: keep waiting until timeout rather than assuming flat
          }
        }

        if (!isFlatAfterReverse) {
          try {
            const finalPos = await broker.positions();
            const stillOpen = (finalPos || []).some(p =>
              Math.abs(p.qty || 0) > 0 && (!targetRoot || extractRoot(p.symbol) === targetRoot)
            );
            if (!stillOpen) isFlatAfterReverse = true;
          } catch (e) {}
        }

        if (!isFlatAfterReverse) {
          return {
            success: false,
            actionTaken: "reversal_timeout",
            broker: brokerTitle,
            symbol: oppPositions[0].symbol,
            reversedFrom: reversedFrom,
            error: "Reversal timed out waiting for opposite position to flatten; aborted new entry to prevent double-entry."
          };
        }
      }

      // 2. Resolve execution symbol when flat (using 6h front-contract cache first, then TradingView resolver)
      const cachedFront = ${JSON.stringify(cachedFrontSym)};
      let fromContractCache = false;
      let execSymbol = "";
      if (explicitBrokerSym) {
        execSymbol = explicitBrokerSym;
      } else if (cachedFront && (!targetRoot || extractRoot(cachedFront) === targetRoot)) {
        execSymbol = cachedFront;
        fromContractCache = true;
      } else if (chartSymbol && (!targetSymbol || !targetRoot || chartRoot === targetRoot)) {
        execSymbol = chartSymbol;
      } else if (reversedFrom && reversedFrom.length > 0 && reversedFrom[0].symbol) {
        execSymbol = reversedFrom[0].symbol;
      } else if (targetSymbol) {
        execSymbol = targetSymbol;
      }

      if (!execSymbol) {
        return { success: false, broker: brokerTitle, error: "Could not resolve execution symbol." };
      }

      // Resolve continuous futures symbols (e.g. CME_MINI:MNQ1! -> CME_MINI:MNQH2027, COMEX_MINI:MGC1! -> COMEX_MINI:MGCG2027)
      async function resolveTradableSymbol(candidate) {
        let sym = String(candidate || "").trim();
        if (!sym) return sym;
        const isContinuous = /[0-9]?!+$/.test(sym);

        // Step A: TradingView's native continuous-to-front-contract resolver
        if (isContinuous && typeof t.getActualSymbol === 'function') {
          try {
            const actual = await t.getActualSymbol(sym);
            if (typeof actual === 'string' && actual.trim() && !/[0-9]?!+$/.test(actual.trim())) {
              sym = actual.trim();
            }
          } catch (e) {}
        }

        // Step B: Fallback to chart mainSeries().symbolInfo().front_contract
        if (/[0-9]?!+$/.test(sym) && chartWidget) {
          try {
            const si = chartWidget._chartWidget.model().mainSeries().symbolInfo();
            if (si && si.front_contract) {
              const siRoot = extractRoot(si.root || si.name || "");
              const symRoot = extractRoot(sym);
              if (!symRoot || siRoot === symRoot) {
                const exch = si.listed_exchange || si.exchange || (sym.includes(":") ? sym.split(":")[0] : "");
                sym = exch ? (exch + ":" + si.front_contract) : si.front_contract;
              }
            }
          } catch (e) {}
        }

        // Step C: Only call prepareSymbol on cache miss to avoid extra pre-order latency
        if (!fromContractCache && typeof broker.prepareSymbol === 'function') {
          try {
            await broker.prepareSymbol(sym);
          } catch (e) {}
        }
        return sym;
      }

      execSymbol = await resolveTradableSymbol(execSymbol);

      const execRoot = extractRoot(execSymbol) || targetRoot;
      const spec = INSTRUMENT_SPECS[execRoot] || { pointValue: 1, tick: 0.01 };

      // 3. Compute 2-Layer Hard Stop Loss price
      let effectiveSlPoints = 0;
      if (reqSlPoints > 0) {
        effectiveSlPoints = reqSlPoints;
      } else if (reqSlUsd > 0 && spec && spec.pointValue > 0) {
        effectiveSlPoints = reqSlUsd / (spec.pointValue * qty);
      }

      let refPrice = reqPrice > 0 ? reqPrice : 0;
      if (!refPrice && chartWidget) {
        try {
          const bars = chartWidget._chartWidget.model().mainSeries().bars();
          const lastBar = bars && bars.last();
          if (lastBar && lastBar.value && lastBar.value[4]) {
            refPrice = Number(lastBar.value[4]);
          }
        } catch (e) {}
      }

      let stopPrice = null;
      if (effectiveSlPoints > 0 && refPrice > 0) {
        const rawStop = side === 1 ? (refPrice - effectiveSlPoints) : (refPrice + effectiveSlPoints);
        if (rawStop > 0) {
          stopPrice = roundToTickLocal(rawStop, spec ? spec.tick : 0.01);
        }
      }

      let tpPrice = null;
      if (reqTpUsd > 0 && refPrice > 0 && spec && spec.pointValue > 0) {
        const tpPoints = reqTpUsd / (qty * spec.pointValue);
        const rawTp = side === 1 ? (refPrice + tpPoints) : (refPrice - tpPoints);
        if (rawTp > 0) {
          tpPrice = roundToTickLocal(rawTp, spec.tick || 0.01);
        }
      }

      // 3-step universal order placement helper
      async function placeBrokerOrder(specObj, preferDirectPlaceOrder = false) {
        let lastErr = null;
        if (preferDirectPlaceOrder && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            return { placed: true, method: "placeOrder" };
          } catch (e) { lastErr = e; }
        }
        if (typeof broker.createPlaceOrderContext === 'function') {
          try {
            const ctx = await broker.createPlaceOrderContext({ order: specObj, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              return { placed: true, method: "createPlaceOrderContext" };
            }
          } catch (e) { lastErr = e; }
        }
        if (!preferDirectPlaceOrder && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            return { placed: true, method: "placeOrder" };
          } catch (e) { lastErr = e; }
        }
        if (typeof t.createOrder === 'function') {
          try {
            await t.createOrder(specObj);
            return { placed: true, method: "createOrder" };
          } catch (e) { lastErr = e; }
        }
        return { placed: false, error: lastErr ? lastErr.message : "No broker order method succeeded" };
      }

      async function autoClickEntryConfirm() {
        await new Promise(r => setTimeout(r, 150));
        const confirmBtns = Array.from(document.querySelectorAll('button')).filter(b => {
          const txt = (b.innerText || '').trim().toLowerCase();
          return txt === 'buy' || txt === 'sell' || txt === 'confirm' || txt === 'place order' || txt === 'yes';
        });
        for (const btn of confirmBtns) {
          if (btn.offsetParent !== null) btn.click();
        }
      }

      // 4. Layer 1: Place Market Entry Order (with native bracket stopLoss & takeProfit if requested)
      // On Interactive Brokers:
      // - outsideRTH is ONLY supported on Stop (3) / StopLimit (4), NOT on Market (2).
      // - Bracket Stop Loss uses 'stopLoss.outsideRTH': true (supportModify: false).
      // - Use direct broker.placeOrder() first so createPlaceOrderContext does not overwrite
      //   customFields with an unchecked saved Order Ticket default.
      const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');
      const orderSpec = {
        symbol: execSymbol,
        type: 2, // 2 = Market
        side: side,
        qty: qty,
        ...(stopPrice !== null ? { stopLoss: stopPrice } : {}),
        ...(tpPrice !== null && tpPrice > 0 ? { takeProfit: tpPrice } : {}),
        ...(isIbkr && stopPrice !== null ? {
          customFields: { 'stopLoss.outsideRTH': true }
        } : {})
      };

      const entryRes = await placeBrokerOrder(orderSpec, isIbkr && stopPrice !== null);
      if (!entryRes.placed) {
        return {
          success: false,
          broker: brokerTitle,
          symbol: execSymbol,
          error: "Failed to transmit entry order: " + (entryRes.error || "unknown error")
        };
      }

      await autoClickEntryConfirm();

      // 5. Layer 2: Settle + Verify Hard Stop Loss & Hard Take Profit (fallback to standalone orders if bracket wasn't attached)
      if (stopPrice !== null || reqTpUsd > 0) {
        await new Promise(r => setTimeout(r, 500));
      } else {
        await new Promise(r => setTimeout(r, 250));
      }

      let workingOrdersPost = [];
      try {
        if (typeof broker.orders === 'function') {
          workingOrdersPost = (await broker.orders()) || [];
        }
      } catch (e) {
        workingOrdersPost = [];
      }

      // Read back actual broker fill avgPrice & filled position
      let fillPrice = null;
      let actualPos = null;
      try {
        const postPositions = await broker.positions();
        actualPos = (postPositions || []).find(p =>
          Math.abs(p.qty || 0) > 0 &&
          Number(p.side) === side &&
          (!execRoot || extractRoot(p.symbol) === execRoot)
        ) || null;
        if (actualPos && Number.isFinite(Number(actualPos.avgPrice)) && Number(actualPos.avgPrice) > 0) {
          fillPrice = Number(actualPos.avgPrice);
        }
      } catch (e) {}

      const hasConfirmedPosition = Boolean(actualPos && Math.abs(Number(actualPos.qty) || 0) > 0);

      let slAttached = false;
      let slMethod = "none";
      let slSkippedReason = null;
      if (stopPrice !== null) {
        const foundStopOrder = workingOrdersPost.find(o => {
          const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
          const oType = Number(o.type);
          const isStop = oType === 3 || oType === 4 || (oType !== 1 && Number(o.stopPrice) > 0);
          const isOppSide = Number(o.side) === -side;
          const isSameRoot = !execRoot || extractRoot(o.symbol) === execRoot;
          return isWorking && isStop && isOppSide && isSameRoot;
        }) || null;

        if (foundStopOrder) {
          slAttached = true;
          slMethod = "bracket";
        } else if (!hasConfirmedPosition) {
          slAttached = false;
          slMethod = "skipped_no_position";
          slSkippedReason = "no_confirmed_position";
        } else {
          const slOrderSpec = {
            symbol: actualPos.symbol || execSymbol,
            type: 3, // 3 = Stop
            side: -side,
            qty: Math.abs(Number(actualPos.qty)) || qty,
            stopPrice: stopPrice,
            ...(isIbkr ? { customFields: { outsideRTH: true } } : {})
          };
          const slRes = await placeBrokerOrder(slOrderSpec, isIbkr);
          if (slRes.placed) {
            await autoClickEntryConfirm();
            slAttached = true;
            slMethod = "standalone_stop";
          } else {
            slAttached = false;
            slMethod = "failed";
          }
        }
      }

      let tpAttached = false;
      let tpLayer = "none";
      let tpSkippedReason = null;
      if (reqTpUsd > 0) {
        const posSide = actualPos ? (Number(actualPos.side) === -1 ? -1 : 1) : side;
        const actualSymbol = (actualPos && actualPos.symbol) ? actualPos.symbol : execSymbol;
        const actualRoot = extractRoot(actualSymbol) || execRoot;
        const actualQty = (actualPos && Math.abs(Number(actualPos.qty) || 0) > 0) ? Math.abs(Number(actualPos.qty)) : qty;
        const actualSpec = INSTRUMENT_SPECS[actualRoot] || spec;

        const foundLimitOrder = workingOrdersPost.find(o => {
          const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
          const isLimit = Number(o.type) === 1;
          const isOppSide = Number(o.side) === -posSide;
          const isSameSym = (!actualRoot && !actualSymbol)
            || (actualSymbol && String(o.symbol || '').toUpperCase() === String(actualSymbol).toUpperCase())
            || (actualRoot && extractRoot(o.symbol) === actualRoot);
          return isWorking && isLimit && isOppSide && isSameSym;
        }) || null;

        if (foundLimitOrder) {
          tpAttached = true;
          tpLayer = "bracket";
          if (Number.isFinite(Number(foundLimitOrder.limitPrice)) && Number(foundLimitOrder.limitPrice) > 0) {
            tpPrice = Number(foundLimitOrder.limitPrice);
          }
        } else if (!hasConfirmedPosition) {
          tpAttached = false;
          tpLayer = "skipped_no_position";
          tpSkippedReason = "no_confirmed_position";
        } else {
          const baseForTp = (fillPrice !== null && fillPrice > 0) ? fillPrice : refPrice;
          if (baseForTp > 0 && actualSpec && actualSpec.pointValue > 0) {
            const tpPoints = reqTpUsd / (actualQty * actualSpec.pointValue);
            const rawTp = posSide === 1 ? (baseForTp + tpPoints) : (baseForTp - tpPoints);
            const recalcTp = rawTp > 0 ? roundToTickLocal(rawTp, actualSpec.tick || 0.01) : null;
            if (recalcTp !== null && recalcTp > 0) {
              tpPrice = recalcTp;
              const tpOrderSpec = {
                symbol: actualSymbol,
                side: -posSide,
                type: 1, // 1 = Limit (IBKR rejects outsideRTH on Limit orders)
                qty: actualQty,
                limitPrice: tpPrice
              };
              const tpRes = await placeBrokerOrder(tpOrderSpec, isIbkr);
              if (tpRes.placed) {
                await autoClickEntryConfirm();
                tpAttached = true;
                tpLayer = "standalone_limit";
              } else {
                tpAttached = false;
                tpLayer = "none";
              }
            }
          }
        }
      }

      // Auto-draw 1px dotted horizontal Entry line on chart (no auto SL line)
      let entryLineDrawn = false;
      const entryLinePrice = fillPrice || refPrice || null;
      if (entryLinePrice !== null && entryLinePrice > 0 && chartWidget) {
        try {
          const nowSec = Math.floor(Date.now() / 1000);
          const entryColor = side === 1 ? "#00E676" : "#FF5252";
          const entryLabel = (side === 1 ? "LONG ENTRY @ " : "SHORT ENTRY @ ") + entryLinePrice;
          await chartWidget.createShape(
            { time: nowSec, price: entryLinePrice },
            {
              shape: "horizontal_line",
              overrides: {
                linecolor: entryColor,
                linewidth: 1,
                linestyle: 1,
                showLabel: true,
                textcolor: entryColor
              },
              text: entryLabel
            }
          );
          entryLineDrawn = true;
        } catch (e) {}
      }

      return {
        success: true,
        actionTaken: side === 1 ? "entered_long" : "entered_short",
        broker: brokerTitle,
        symbol: execSymbol,
        fromContractCache: fromContractCache,
        side: side,
        qty: qty,
        fillPrice: fillPrice,
        refPrice: refPrice || null,
        reversedFrom: reversedFrom,
        orderMethod: entryRes.method,
        slAttached: slAttached,
        slMethod: slMethod,
        slSkippedReason: slSkippedReason,
        slPrice: stopPrice,
        tpPrice: tpPrice,
        tpAttached: tpAttached,
        tpLayer: tpLayer,
        tpSkippedReason: tpSkippedReason,
        filledPosition: actualPos ? {
          symbol: actualPos.symbol,
          side: Number(actualPos.side),
          qty: Math.abs(Number(actualPos.qty) || qty),
          avgPrice: Number(actualPos.avgPrice)
        } : null,
        entryLineDrawn: entryLineDrawn
      };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });

    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text || 'Error evaluating TradingView entry');
    }

    const out = res.result.value;
    if (out && out.success && out.symbol) {
      const resolvedRoot = extractSymbolRootHost(out.symbol) || hostTargetRoot;
      setCachedFrontContract(resolvedRoot, out.symbol);
    }
    if (out && out.success && !out.skipped && out.filledPosition) {
      const posInfo = out.filledPosition;
      const posKey = buildPositionKey({
        symbolRoot: extractSymbolRootHost(posInfo.symbol),
        symbol: posInfo.symbol,
        side: posInfo.side,
        qty: posInfo.qty,
        avgPrice: posInfo.avgPrice
      });
      if (out.tpAttached || !out.tpSkippedReason) {
        processedTpPositions.add(posKey);
      }
      if (out.tpAttached) {
        verifiedTpPositions.add(posKey);
        userCancelledTpPositions.delete(posKey);
      }
      if (out.slAttached) {
        processedSlPositions.add(posKey);
        verifiedSlPositions.add(posKey);
        userCancelledSlPositions.delete(posKey);
      }
      // Seed lastSeenOpenPositions immediately so even a 1-second TP fill has a valid exit fallback
      if (posInfo.symbol) {
        const seedSym = String(posInfo.symbol).toUpperCase().trim();
        lastSeenOpenPositions.set(seedSym, {
          symbol: posInfo.symbol,
          side: Number(posInfo.side) === -1 ? -1 : 1,
          qty: Math.abs(Number(posInfo.qty) || 1),
          avgPrice: Number(posInfo.avgPrice) || 0,
          markPrice: Number(posInfo.avgPrice) || 0,
          unrealizedPl: 0,
          tpPrice: Number(out.tpPrice) > 0 ? Number(out.tpPrice) : null,
          slPrice: Number(out.slPrice) > 0 ? Number(out.slPrice) : null,
          seenAt: Date.now()
        });
      }
    }
    return out;
  } finally {
    if (client) {
      try { await client.close(); } catch { /* ignore */ }
    }
    entryInFlight = Math.max(0, entryInFlight - 1);
  }
}

/**
 * Execute close position inside TradingView page context
 * Supports full flatten, partial contracts close, direction-aware close (sideFilter: 1 for Long, -1 for Short),
 * and optional real-broker in-profit guard (onlyIfInProfit: true for exit_long / exit_short).
 */
async function executeClosePosition({ symbol = null, all = false, contracts = null, sideFilter = null, onlyIfInProfit = false, price = null }) {
  const { client } = await getTradingViewClient(symbol);

  try {
    const expr = `(async () => {
      const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
      if (!t) return { success: false, error: "Trading service not found on active tab" };

      const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
      if (!bc) return { success: false, error: "Broker commands UI not available" };

      const broker = bc._activeBroker;
      if (!broker) return { success: false, error: "No active broker connected" };

      const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
      const allPositions = await broker.positions();
      const activePositions = (allPositions || []).filter(p => Math.abs(p.qty || 0) > 0);
      const reqSideFilter = ${sideFilter === 1 ? 1 : (sideFilter === -1 ? -1 : 'null')};
      const reqOnlyIfInProfit = ${Boolean(onlyIfInProfit)};
      const reqPrice = ${price !== null && !isNaN(Number(price)) ? Number(price) : 'null'};
      const actionLabel = reqSideFilter === 1 ? 'exit_long' : (reqSideFilter === -1 ? 'exit_short' : 'close');
      const INSTRUMENT_SPECS = ${JSON.stringify(INSTRUMENT_SPECS)};

      if (activePositions.length === 0) {
        return {
          success: true,
          actionTaken: "none",
          broker: brokerTitle,
          message: reqSideFilter === 1
            ? "No open LONG position found."
            : (reqSideFilter === -1
              ? "No open SHORT position found."
              : "No open positions found (account is already flat).")
        };
      }

      // Helper function to extract base root symbol (e.g. CME_MINI:MNQZ2026 -> MNQ, MNQ1! -> MNQ, COMEX_MINI:MGCZ2026 -> MGC)
      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        // Strip continuous contract notation: 1!, 2!, !
        str = str.replace(/[0-9]?!+$/, "");
        // Strip futures month and year code: e.g. Z2026, H2025, M26, Z6
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      // Determine active chart symbol and live market price as reference BEFORE closing
      let chartSymbol = "";
      let liveExitPrice = null;
      try {
        const chart = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
        if (chart) {
          chartSymbol = chart.symbol() || "";
          try {
            const bars = chart._chartWidget && chart._chartWidget.model().mainSeries().bars();
            const lastBar = bars && bars.last();
            if (lastBar && lastBar.value && Number.isFinite(Number(lastBar.value[4])) && Number(lastBar.value[4]) > 0) {
              liveExitPrice = Number(lastBar.value[4]);
            }
          } catch (e) {}
        }
      } catch (e) {}

      let targetSymbol = ${JSON.stringify(symbol || '')}.toUpperCase().trim();
      if (targetSymbol.includes("{{") || targetSymbol.includes("}}")) {
        targetSymbol = "";
      }

      const closeAll = ${Boolean(all)};
      const requestedQty = ${contracts !== null && !isNaN(Number(contracts)) ? Number(contracts) : 'null'};

      const targetRoot = extractRoot(targetSymbol);
      const chartRoot = extractRoot(chartSymbol);

      // Direction-aware pre-filter when exit_long (1) or exit_short (-1) is requested
      const candidatePositions = reqSideFilter !== null
        ? activePositions.filter(p => Number(p.side) === reqSideFilter)
        : activePositions;

      if (reqSideFilter !== null && candidatePositions.length === 0) {
        return {
          success: true,
          actionTaken: "none",
          broker: brokerTitle,
          message: reqSideFilter === 1 ? "No open LONG position found." : "No open SHORT position found.",
          existingPositions: activePositions.map(p => ({ id: p.id, symbol: p.symbol, qty: p.qty, side: p.side }))
        };
      }

      const toClose = candidatePositions.filter(p => {
        if (closeAll) return true;
        // Backwards-compatible: if generic close and account has only 1 active position, close it automatically
        if (reqSideFilter === null && activePositions.length === 1) return true;
        // If no target specified, match chart root if available, otherwise match all candidates
        if (!targetSymbol && !targetRoot) {
          if (chartRoot) {
            const pRoot = extractRoot(p.symbol);
            return pRoot === chartRoot || (reqSideFilter === null && (pRoot.includes(chartRoot) || chartRoot.includes(pRoot)));
          }
          return true;
        }
        const pSym = (p.symbol || '').toUpperCase();
        const pRoot = extractRoot(p.symbol);
        // Direct match, root match (exact for direction-aware, substring fallback for generic close)
        if (pSym === targetSymbol) return true;
        if (targetRoot && pRoot === targetRoot) return true;
        if (reqSideFilter === null) {
          if (pSym.includes(targetSymbol) || targetSymbol.includes(pSym)) return true;
          if (targetRoot && (pRoot.includes(targetRoot) || targetRoot.includes(pRoot))) return true;
        }
        return false;
      });

      if (toClose.length === 0) {
        return {
          success: true,
          actionTaken: "none",
          broker: brokerTitle,
          message: reqSideFilter === 1
            ? "No open LONG position found."
            : (reqSideFilter === -1
              ? "No open SHORT position found."
              : "No open positions matched symbol: " + targetSymbol),
          existingPositions: activePositions.map(p => ({ id: p.id, symbol: p.symbol, qty: p.qty, side: p.side }))
        };
      }

      // Enable instant execution / disable confirmation dialogs
      if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') {
        t.noConfirmEnabled.setValue(true);
      }
      if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') {
        bc._noConfirmEnabled.setValue(true);
      }

      function computePosLivePnlUsd(pos, fallbackPrice) {
        const directVals = [pos.unrealizedPl, pos.pl, pos.profit];
        for (const v of directVals) {
          if (v !== undefined && v !== null && String(v).trim() !== '') {
            const n = Number(v);
            if (Number.isFinite(n)) return n;
          }
        }
        const priceVals = [pos.last, pos.marketPrice, pos.currentPrice, pos.bid, pos.ask, fallbackPrice, reqPrice];
        let mark = null;
        for (const cp of priceVals) {
          if (cp !== undefined && cp !== null && String(cp).trim() !== '') {
            const n = Number(cp);
            if (Number.isFinite(n) && n > 0) {
              mark = n;
              break;
            }
          }
        }
        const avg = Number(pos.avgPrice);
        const absQty = Math.abs(Number(pos.qty) || 0);
        const posSide = Number(pos.side) === -1 ? -1 : 1;
        const pRoot = extractRoot(pos.symbol);
        const spec = INSTRUMENT_SPECS[pRoot];
        if (mark !== null && Number.isFinite(avg) && avg > 0 && absQty > 0 && spec && spec.pointValue > 0) {
          return Number(((mark - avg) * posSide * absQty * spec.pointValue).toFixed(2));
        }
        return null;
      }

      const closed = [];
      const skippedPositions = [];
      for (const pos of toClose) {
        const currentQty = Math.abs(pos.qty || 1);
        const shouldPartial = !closeAll && requestedQty !== null && requestedQty > 0 && requestedQty < currentQty;
        const qtyToClose = shouldPartial ? requestedQty : currentQty;

        // Capture live exit price BEFORE closing
        const candidatePrices = [pos.last, pos.marketPrice, pos.currentPrice, liveExitPrice, reqPrice];
        let posExitPrice = null;
        for (const cp of candidatePrices) {
          if (cp !== undefined && cp !== null && Number.isFinite(Number(cp)) && Number(cp) > 0) {
            posExitPrice = Number(cp);
            break;
          }
        }

        const livePnlUsd = computePosLivePnlUsd(pos, posExitPrice);
        if (reqOnlyIfInProfit) {
          if (livePnlUsd === null) {
            skippedPositions.push({
              id: pos.id,
              symbol: pos.symbol,
              side: pos.side,
              qty: pos.qty,
              avgPrice: pos.avgPrice,
              unrealizedPl: null,
              reason: 'Could not verify live broker P&L for in-profit guard'
            });
            continue;
          }
          if (livePnlUsd <= 0) {
            skippedPositions.push({
              id: pos.id,
              symbol: pos.symbol,
              side: pos.side,
              qty: pos.qty,
              avgPrice: pos.avgPrice,
              unrealizedPl: livePnlUsd,
              reason: 'Live broker P&L is not in profit'
            });
            continue;
          }
        }

        try {
          if (shouldPartial) {
            let partialSuccess = false;
            // 1. Only call native broker partial close IF broker explicitly configures support
            const supportsNativePartial = broker.config && Boolean(broker.config.supportPartialClosePosition);
            if (supportsNativePartial && typeof broker.closePosition === 'function') {
              try {
                const res = await broker.closePosition(pos.id, qtyToClose);
                if (res !== false) partialSuccess = true;
              } catch (e) {
                partialSuccess = false;
              }
            }
            // 2. Direct Instant Offsetting Market Order (Universal standard for Tradovate, IBKR, etc.)
            if (!partialSuccess) {
              // Determine opposite side to scale down:
              // In TradingView positions, pos.side is 1 for Long, -1 for Short (qty is unsigned positive).
              // To scale down a Short (pos.side === -1), we must BUY (side: 1).
              // To scale down a Long (pos.side === 1), we must SELL (side: -1).
              const isShort = pos.side === -1 || Number(pos.qty) < 0;
              const oppSide = isShort ? 1 : -1; // 1 = Buy (cover Short), -1 = Sell (reduce Long)
              const orderSpec = {
                symbol: pos.symbol,
                type: 2, // 2 = Market Order in TradingView (1 = Limit, 2 = Market, 3 = Stop)
                side: oppSide,
                qty: qtyToClose
              };
              let placed = false;

              // Step A: Primary instant execution via broker context send (exact TradingView instant button equivalent)
              if (typeof broker.createPlaceOrderContext === 'function') {
                try {
                  const ctx = await broker.createPlaceOrderContext({ order: orderSpec, source: "instant", isDisposable: true });
                  if (ctx && typeof ctx.send === 'function') {
                    await ctx.send();
                    placed = true;
                  }
                } catch (e) {
                  placed = false;
                }
              }

              // Step B: Direct broker adapter placeOrder fallback
              if (!placed && typeof broker.placeOrder === 'function') {
                try {
                  await broker.placeOrder(orderSpec);
                  placed = true;
                } catch (e) {
                  placed = false;
                }
              }

              // Step C: Trading service createOrder fallback
              if (!placed && typeof t.createOrder === 'function') {
                try {
                  await t.createOrder(orderSpec);
                  placed = true;
                } catch (e) {
                  placed = false;
                }
              }

              if (!placed) {
                throw new Error("Failed to transmit partial market order for " + pos.symbol);
              }
            }
          } else {
            // Full position close
            if (typeof broker.closePosition === 'function') {
              await broker.closePosition(pos.id);
            } else {
              await bc.closePosition(pos.id);
            }
          }
        } catch (err) {
          if (!shouldPartial) {
            await bc.closePosition(pos.id);
          }
        }
        closed.push({
          id: pos.id,
          symbol: pos.symbol,
          closedQty: qtyToClose,
          remainingQty: currentQty - qtyToClose,
          isPartial: shouldPartial,
          side: pos.side,
          avgPrice: pos.avgPrice,
          exitPrice: posExitPrice || null,
          unrealizedPl: livePnlUsd
        });
      }

      if (closed.length === 0 && skippedPositions.length > 0) {
        const firstSkippedPnl = skippedPositions[0].unrealizedPl;
        const formattedUsd = firstSkippedPnl === null
          ? 'unknown'
          : (firstSkippedPnl < 0 ? ('-$' + Math.abs(firstSkippedPnl).toFixed(2)) : ('$' + firstSkippedPnl.toFixed(2)));
        return {
          success: true,
          actionTaken: 'skipped_not_in_profit',
          skipped: true,
          broker: brokerTitle,
          unrealizedPl: firstSkippedPnl,
          skippedPositions: skippedPositions,
          message: 'Skipped ' + actionLabel + ': live broker P&L (' + formattedUsd + ') is not in profit'
        };
      }

      // Safety Layer: Auto-click any confirmation dialog button if one appeared in the UI
      await new Promise(r => setTimeout(r, 150));
      const confirmBtns = Array.from(document.querySelectorAll('button')).filter(b => {
        const txt = (b.innerText || '').trim().toLowerCase();
        return txt === 'close position' || txt === 'confirm' || txt === 'yes';
      });
      for (const btn of confirmBtns) {
        if (btn.offsetParent !== null) {
          btn.click();
        }
      }

      // If full flatten or full exit (including when qty === currentQty), also cancel open working bracket/standalone SL orders
      const didFullClose = closed.length > 0 && closed.every(c => !c.isPartial);
      if (closeAll || requestedQty === null || didFullClose) {
        try {
          if (typeof bc.cancelOrders === 'function') {
            await Promise.race([
              Promise.resolve(bc.cancelOrders()),
              new Promise(r => setTimeout(r, 2500))
            ]);
          }
        } catch (err) {
          // Non-critical if cancelOrders fails
        }
      }

      return {
        success: true,
        actionTaken: closed.some(c => c.isPartial) ? "partial_close" : "closed",
        broker: brokerTitle,
        exitPrice: closed[0]?.exitPrice ?? liveExitPrice ?? null,
        closedPositions: closed,
        ...(skippedPositions.length > 0 ? { skippedPositions } : {})
      };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });

    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text || 'Error evaluating TradingView close');
    }

    return res.result.value;
  } finally {
    try { await client.close(); } catch { /* ignore */ }
  }
}

/**
 * Draw a test horizontal line on chart
 */
async function executeDrawHorizontalLine({ price = null, text = 'ALERT TRIGGER' } = {}) {
  const { client } = await getTradingViewClient();
  try {
    const expr = `(async () => {
      const api = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
      if (!api) return { success: false, error: "Active chart widget not found" };

      let targetPrice = ${Number(price) || 0};
      const nowSec = Math.floor(Date.now() / 1000);

      if (!targetPrice || isNaN(targetPrice)) {
        try {
          const bars = api._chartWidget.model().mainSeries().bars();
          const lastBar = bars.last();
          targetPrice = lastBar ? lastBar.value[4] : 0;
        } catch (e) {
          targetPrice = 0;
        }
      }

      if (!targetPrice) return { success: false, error: "Could not determine price for line" };

      const shapeId = await api.createShape(
        { time: nowSec, price: targetPrice },
        {
          shape: "horizontal_line",
          overrides: {
            linecolor: "#00BCD4",
            linewidth: 2,
            linestyle: 0
          },
          text: ${JSON.stringify(text || 'WEBHOOK TEST')} + " @ " + targetPrice.toFixed(2)
        }
      );

      return {
        success: true,
        actionTaken: "line_drawn",
        price: targetPrice,
        shapeId: String(shapeId || 'drawn')
      };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });

    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text || 'Error creating line shape');
    }

    return res.result.value;
  } finally {
    try { await client.close(); } catch { /* ignore */ }
  }
}

/**
 * Draw a Hard Stop Loss horizontal line on the active chart based on slUsd or slPoints
 */
async function executeDrawHardSlLine({ side = null, symbol = null, contracts = 1, slUsd = null, slPoints = null, price = null } = {}) {
  const { client } = await getTradingViewClient(symbol);
  try {
    const expr = `(async () => {
      const api = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
      if (!api) return { success: false, error: "Active chart widget not found" };

      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        str = str.replace(/[0-9]?!+$/, "");
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      const INSTRUMENT_SPECS = {
        MGC: { pointValue: 10, tick: 0.1 },
        GC:  { pointValue: 100, tick: 0.1 },
        MNQ: { pointValue: 2, tick: 0.25 },
        NQ:  { pointValue: 20, tick: 0.25 },
        MES: { pointValue: 5, tick: 0.25 },
        ES:  { pointValue: 50, tick: 0.25 },
        MYM: { pointValue: 0.5, tick: 1.0 },
        YM:  { pointValue: 5, tick: 1.0 },
        M2K: { pointValue: 5, tick: 0.1 },
        MCL: { pointValue: 100, tick: 0.01 }
      };

      const chartSym = api.symbol() || "";
      const root = extractRoot(${JSON.stringify(symbol || '')} || chartSym);
      const spec = INSTRUMENT_SPECS[root] || { pointValue: 1, tick: 0.01 };
      const qty = ${Math.max(1, Number(contracts) || 1)};
      const reqSlUsd = ${slUsd !== null && !isNaN(Number(slUsd)) ? Number(slUsd) : 0};
      const reqSlPts = ${slPoints !== null && !isNaN(Number(slPoints)) ? Number(slPoints) : 0};
      let reqSide = ${side === -1 ? -1 : (side === 1 ? 1 : 0)};
      let refPrice = ${price !== null && !isNaN(Number(price)) ? Number(price) : 0};

      // If no explicit side/price provided, check if there's an open position on this root
      if (!reqSide || !refPrice) {
        try {
          const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
          const bc = t && (typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI);
          const broker = bc && bc._activeBroker;
          if (broker && typeof broker.positions === 'function') {
            const positions = await broker.positions();
            const match = (positions || []).find(p => Math.abs(p.qty || 0) > 0 && (!root || extractRoot(p.symbol) === root));
            if (match) {
              if (!reqSide) reqSide = Number(match.side) === -1 ? -1 : 1;
              if (!refPrice && Number(match.avgPrice) > 0) refPrice = Number(match.avgPrice);
            }
          }
        } catch (e) {}
      }

      if (!reqSide) reqSide = 1; // Default to Long SL preview if flat
      if (!refPrice) {
        try {
          const bars = api._chartWidget.model().mainSeries().bars();
          const lastBar = bars && bars.last();
          refPrice = lastBar ? Number(lastBar.value[4]) : 0;
        } catch (e) { refPrice = 0; }
      }

      if (!refPrice) return { success: false, error: "Could not determine chart price for SL line" };

      let slPts = 0;
      if (reqSlPts > 0) slPts = reqSlPts;
      else if (reqSlUsd > 0 && spec.pointValue > 0) slPts = reqSlUsd / (spec.pointValue * qty);
      if (slPts <= 0) return { success: false, error: "Hard SL value is 0 or disabled (sl_mode=off)" };

      const rawStop = reqSide === 1 ? (refPrice - slPts) : (refPrice + slPts);
      if (rawStop <= 0) return { success: false, error: "Computed SL price is non-positive" };

      const tick = spec.tick || 0.01;
      const decimals = (String(tick).split('.')[1] || '').length;
      const slPrice = Number((Math.round(rawStop / tick) * tick).toFixed(decimals));
      const nowSec = Math.floor(Date.now() / 1000);
      const dirTag = reqSide === 1 ? "LONG" : "SHORT";
      const label = reqSlUsd > 0
        ? (dirTag + " HARD SL (-$" + reqSlUsd + ") @ " + slPrice.toFixed(decimals))
        : (dirTag + " HARD SL (" + slPts.toFixed(decimals) + " pts) @ " + slPrice.toFixed(decimals));

      const shapeId = await api.createShape(
        { time: nowSec, price: slPrice },
        {
          shape: "horizontal_line",
          overrides: {
            linecolor: "#FF5252",
            linewidth: 2,
            linestyle: 2,
            showLabel: true,
            textcolor: "#FF5252"
          },
          text: label
        }
      );

      return {
        success: true,
        actionTaken: "sl_line_drawn",
        symbol: chartSym || root,
        side: reqSide,
        refPrice: refPrice,
        slPrice: slPrice,
        slPoints: slPts,
        label: label,
        shapeId: String(shapeId || 'drawn')
      };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });

    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text || 'Error creating Hard SL line');
    }

    return res.result.value;
  } finally {
    try { await client.close(); } catch { /* ignore */ }
  }
}

/**
 * Check current trading status without closing (positions with unrealizedPl + working orders)
 */
async function getTradingStatus() {
  try {
    const { client } = await getTradingViewClient();
    try {
      const expr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { tvConnected: true, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [] };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker) return { tvConnected: true, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [] };

        const positions = await broker.positions();
        const active = (positions || []).filter(p => Math.abs(p.qty || 0) > 0);

        function extractRoot(s) {
          if (!s) return "";
          let str = String(s).toUpperCase().trim();
          if (str.includes(":")) str = str.split(":")[1];
          str = str.replace(/[0-9]?!+$/, "");
          str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
          return str;
        }

        const POINT_VALUES = {
          MGC: 10, GC: 100, MNQ: 2, NQ: 20, MES: 5, ES: 50, MYM: 0.5, YM: 5, M2K: 5, MCL: 100
        };

        let chartSym = "";
        let chartFrontSym = "";
        let chartRoot = "";
        let chartLastPrice = null;
        try {
          const api = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
          if (api) {
            chartSym = api.symbol() || "";
            chartRoot = extractRoot(chartSym);
            try {
              const info = api._chartWidget && api._chartWidget.model && api._chartWidget.model().mainSeries().symbolInfo();
              if (info && info.front_contract) chartFrontSym = String(info.front_contract);
            } catch (e) {}
            const bars = api._chartWidget && api._chartWidget.model && api._chartWidget.model().mainSeries().bars();
            const lastBar = bars && bars.last();
            if (lastBar && lastBar.value && Number.isFinite(Number(lastBar.value[4]))) {
              chartLastPrice = Number(lastBar.value[4]);
            }
          }
        } catch (e) {}

        let allOrders = [];
        let workingOrders = [];
        try {
          if (typeof broker.orders === 'function') {
            allOrders = (await broker.orders()) || [];
            workingOrders = allOrders.filter(o =>
              o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working'
            );
          }
        } catch (e) {
          allOrders = [];
          workingOrders = [];
        }

        let recentClosedOrders = [];
        try {
          let rawHistory = [];
          const seenExecIds = new Set();
          const pushHistoryItem = (item, source) => {
            if (!item || typeof item !== 'object') return;
            const isExec = source === 'execution';
            const isFilled = isExec || item.status === 2 || String(item.status || '').toLowerCase() === 'filled';
            if (!isFilled) return;
            const fillP = item.avgPrice ?? item.filledPrice ?? item.price ?? item.stopPrice ?? null;
            const ts = item.updateTime ?? item.time ?? item.filledTime ?? item.executionTime ?? item.timestamp ?? null;
            const key = item.id != null
              ? (source + ':' + String(item.id))
              : (String(item.symbol || '') + ':' + String(item.side || '') + ':' + String(fillP ?? '') + ':' + String(ts ?? ''));
            const idOnlyKey = item.id != null ? ('id:' + String(item.id)) : null;
            if (seenExecIds.has(key) || (idOnlyKey && seenExecIds.has(idOnlyKey))) return;
            seenExecIds.add(key);
            if (idOnlyKey) seenExecIds.add(idOnlyKey);
            rawHistory.push({
              id: item.id ?? null,
              symbol: item.symbol ?? null,
              side: item.side ?? null,
              type: item.type ?? null,
              qty: item.qty ?? null,
              avgPrice: item.avgPrice ?? item.filledPrice ?? item.price ?? null,
              stopPrice: item.stopPrice ?? null,
              status: item.status ?? 2,
              updateTime: ts,
              source
            });
          };

          // Always merge all 3 standard TradingView broker fill sources (universal across IBKR, Tradovate, Paper Trading):
          // 1) Filled orders from broker.orders() (often updates fastest on IBKR/Tradovate)
          if (Array.isArray(allOrders) && allOrders.length > 0) {
            allOrders.forEach(o => pushHistoryItem(o, 'order'));
          }

          // 2) broker.ordersHistory() (completed orders history)
          if (typeof broker.ordersHistory === 'function') {
            try {
              const hist = await broker.ordersHistory();
              if (Array.isArray(hist)) hist.forEach(o => pushHistoryItem(o, 'history'));
            } catch (e) {}
          }

          // 3) broker.executions() (Trade history tab — works across IBKR, Tradovate, Paper Trading)
          if (typeof broker.executions === 'function') {
            let gotNoArgExecs = false;
            try {
              const noArgExecs = await broker.executions();
              if (Array.isArray(noArgExecs) && noArgExecs.length > 0) {
                gotNoArgExecs = true;
                noArgExecs.forEach(ex => pushHistoryItem(ex, 'execution'));
              }
            } catch (e) {}

            if (!gotNoArgExecs) {
              const symCandidates = new Set();
              if (chartFrontSym) symCandidates.add(chartFrontSym);
              if (chartSym) symCandidates.add(chartSym);
              for (const p of active) { if (p && p.symbol) symCandidates.add(p.symbol); }
              for (const o of allOrders) { if (o && o.symbol) symCandidates.add(o.symbol); }
              for (const sym of symCandidates) {
                try {
                  const symExecs = await broker.executions(sym);
                  if (Array.isArray(symExecs)) symExecs.forEach(ex => pushHistoryItem(ex, 'execution'));
                } catch (e) {}
              }
            }
          }
          if (rawHistory.length === 0 && typeof t.executions === 'function') {
            try {
              const svcExecs = await t.executions();
              if (Array.isArray(svcExecs)) svcExecs.forEach(ex => pushHistoryItem(ex, 'execution'));
            } catch (e) {}
          }

          const toFinitePos = (v) => {
            if (v === undefined || v === null || v === '') return null;
            const n = Number(v);
            return Number.isFinite(n) && n > 0 ? n : null;
          };

          recentClosedOrders = rawHistory
            .map((o, idx) => ({ o, idx }))
            .filter(({ o }) => {
              if (!o) return false;
              const isFilled = o.source === 'execution' || o.status === 2 || String(o.status || '').toLowerCase() === 'filled';
              if (!isFilled) return false;
              return toFinitePos(o.avgPrice) !== null
                || toFinitePos(o.filledPrice) !== null
                || toFinitePos(o.stopPrice) !== null;
            })
            .map(({ o, idx }) => ({
              _idx: idx,
              id: o.id ?? null,
              symbol: o.symbol ?? null,
              side: o.side ?? null,
              type: o.type ?? null,
              qty: o.qty ?? null,
              avgPrice: toFinitePos(o.avgPrice) ?? toFinitePos(o.filledPrice) ?? null,
              stopPrice: toFinitePos(o.stopPrice) ?? null,
              status: o.status ?? 2,
              updateTime: o.updateTime ?? o.time ?? o.filledTime ?? o.executionTime ?? null
            }))
            .sort((a, b) => {
              const tDiff = (Number(b.updateTime) || 0) - (Number(a.updateTime) || 0);
              if (tDiff !== 0) return tDiff;
              const aId = Number(a.id);
              const bId = Number(b.id);
              if (Number.isFinite(aId) && Number.isFinite(bId) && bId !== aId) return bId - aId;
              return b._idx - a._idx;
            })
            .slice(0, 15)
            .map(({ _idx, ...item }) => item);
        } catch (e) {
          recentClosedOrders = [];
        }

        return {
          tvConnected: true,
          brokerConnected: true,
          broker: broker.metainfo ? broker.metainfo().title : "Connected",
          openPositionsCount: active.length,
          positions: active.map(p => {
            const pRoot = extractRoot(p.symbol);
            const directPl = p.unrealizedPl ?? p.pl ?? (p.extra && p.extra.pl) ?? null;
            const rawMark = Number(p.lastPrice ?? p.last ?? p.marketPrice ?? p.currentPrice);
            const markPrice = (Number.isFinite(rawMark) && rawMark > 0)
              ? rawMark
              : (pRoot && pRoot === chartRoot && chartLastPrice ? chartLastPrice : null);
            let computedPl = directPl !== null && Number.isFinite(Number(directPl)) ? Number(directPl) : null;
            if (computedPl === null && markPrice !== null && Number.isFinite(Number(p.avgPrice)) && Number(p.avgPrice) > 0) {
              const sideNum = Number(p.side) === -1 ? -1 : 1;
              const qtyNum = Math.abs(Number(p.qty) || 1);
              const pv = POINT_VALUES[pRoot] || 1;
              computedPl = Number(((markPrice - Number(p.avgPrice)) * sideNum * qtyNum * pv).toFixed(2));
            }
            return {
              id: p.id,
              symbol: p.symbol,
              qty: p.qty,
              side: p.side,
              avgPrice: p.avgPrice,
              markPrice: markPrice,
              unrealizedPl: computedPl
            };
          }),
          workingOrdersCount: workingOrders.length,
          orders: workingOrders.map(o => ({
            id: o.id,
            symbol: o.symbol,
            side: o.side,
            type: o.type,
            qty: o.qty,
            stopPrice: o.stopPrice ?? null,
            limitPrice: o.limitPrice ?? null,
            status: o.status
          })),
          recentClosedOrders
        };
      })()`;

      const res = await client.Runtime.evaluate({
        expression: expr,
        returnByValue: true,
        awaitPromise: true
      });
      const healthVal = res.result.value || { tvConnected: true, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [] };
      if (healthVal.brokerConnected) {
        recordOpenPositionsSnapshot(healthVal.positions || []);
        healthVal.recentClosedOrders = mergeSyntheticClosedFills(healthVal.recentClosedOrders || []);
      }
      return healthVal;
    } finally {
      try { await client.close(); } catch { /* ignore */ }
    }
  } catch (err) {
    return { tvConnected: false, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [], error: err.message };
  }
}

// -------------------------------------------------------------
// Read-Only Alert Sync Check (Active Alerts vs Open Chart Tabs)
// -------------------------------------------------------------
function parseUtBotEffectiveSettings(inp) {
  if (!inp || typeof inp !== 'object') return null;
  // Detect V2.1 FiboTP (in_0 = utPreset string, in_1 = confirmOnClose bool) vs Legacy V2 (in_0 = bool, in_1 = utPreset string)
  const isV21 = typeof inp.in_0 === 'string' && /^(Preset [1234]|Custom)/i.test(inp.in_0.trim());
  const rawPreset = String(isV21 ? (inp.in_0 || '') : (inp.in_1 || '')).trim();
  const isCustom = rawPreset.toLowerCase().startsWith('custom');
  const isP1 = rawPreset.startsWith('Preset 1');
  const isP2 = rawPreset.startsWith('Preset 2');
  const isP3 = rawPreset.startsWith('Preset 3');
  const isP4 = rawPreset.startsWith('Preset 4');
  const isAsia = isP3 || isP4;
  const presetLabel = isCustom ? 'Custom' : (isP4 ? 'Preset 4' : (isP3 ? 'Preset 3' : (isP2 ? 'Preset 2' : (isP1 ? 'Preset 1' : (rawPreset || 'Unknown')))));
  const presetShort = isCustom ? 'Custom' : (isP4 ? 'P4' : (isP3 ? 'P3' : (isP2 ? 'P2' : (isP1 ? 'P1' : presetLabel))));

  const a = isCustom ? Number(inp.in_2) : (isP1 ? 1.7 : (isP2 ? 2.0 : (isAsia ? 2.5 : Number(inp.in_2))));
  const decoupled = isCustom ? Boolean(isV21 ? inp.in_4 : inp.in_3) : isAsia;
  const exitA = isCustom ? (decoupled ? Number(isV21 ? inp.in_5 : inp.in_4) : a) : (isAsia ? 3.0 : a);
  const c = isCustom ? Number(isV21 ? inp.in_3 : inp.in_5) : (isAsia ? 10 : 14);
  const trend = isCustom ? String(inp.in_6 || 'None') : (isP4 ? 'Ichimoku Tenkan/Kijun' : 'None');
  const adx = isCustom ? Number(isV21 ? (inp.in_9 || 0) : (inp.in_7 || 0)) : (isAsia ? 0 : 20);
  const ohlc4 = isCustom ? Boolean(isV21 ? inp.in_11 : inp.in_9) : false;
  const confirmOnClose = isV21 ? (inp.in_1 !== false) : (inp.in_0 !== false);

  // V2.1 Fibo Early TP settings (auto-detect slot shift when Fibo % Label Offset input is present)
  // Older V2.1: in_16 = level, in_17 = timing, in_18 = oneShot, in_19 = inProfit
  // Newer V2.1 (with Fibo % Label Offset at in_14): in_17 = level, in_18 = timing, in_19 = oneShot, in_20 = inProfit
  const hasLabelOffsetSlot = isV21 && typeof inp.in_17 === 'string' && /%/.test(inp.in_17);
  const fibBase = hasLabelOffsetSlot ? 17 : 16;
  const fiboTpLevel = isV21 && typeof inp[`in_${fibBase}`] === 'string' ? inp[`in_${fibBase}`] : null;
  const fiboTpTiming = isV21 && typeof inp[`in_${fibBase + 1}`] === 'string' ? inp[`in_${fibBase + 1}`] : null;
  const fiboTpOneShot = isV21 && inp[`in_${fibBase + 2}`] !== undefined ? Boolean(inp[`in_${fibBase + 2}`]) : null;
  const fiboTpInProfit = isV21 && inp[`in_${fibBase + 3}`] !== undefined ? Boolean(inp[`in_${fibBase + 3}`]) : null;
  const earlyOffset = !isV21 && inp.in_32 !== undefined ? Number(inp.in_32) : null;
  const earlyProx = !isV21 && inp.in_33 !== undefined ? Number(inp.in_33) : null;
  const earlyOneShot = !isV21 ? (inp.in_34 !== false) : null;
  const preCloseSec = !isV21 && inp.in_43 !== undefined ? Number(inp.in_43) : null;

  const parts = [`a=${Number.isFinite(a) ? a : '?'}`, `c=${Number.isFinite(c) ? c : '?'}`];
  if (decoupled && Number.isFinite(exitA) && exitA !== a) parts.push(`exit=${exitA}`);
  if (ohlc4) parts.push('HA(ohlc4)');
  if (trend && trend !== 'None') parts.push(trend === 'Ichimoku Tenkan/Kijun' ? 'TK' : trend);
  if (adx > 0) parts.push(`ADX>=${adx}`);
  const summary = `${presetShort} (${parts.join(', ')})`;

  return {
    isV21,
    presetLabel,
    presetShort,
    isCustom,
    a,
    decoupled,
    exitA,
    c,
    trend,
    adx,
    ohlc4,
    confirmOnClose,
    fiboTpLevel,
    fiboTpTiming,
    fiboTpOneShot,
    fiboTpInProfit,
    earlyOffset,
    earlyProx,
    earlyOneShot,
    preCloseSec,
    summary,
  };
}

const PMAX_MA_TYPES = new Set(['SMA', 'EMA', 'WMA', 'TMA', 'VAR', 'WWMA', 'ZLEMA', 'TSF']);

function isPmaxV1Inputs(inputs) {
  if (!inputs || typeof inputs !== 'object') return false;
  return (
    typeof inputs.in_2 === 'string' &&
    PMAX_MA_TYPES.has(inputs.in_2) &&
    Number.isFinite(Number(inputs.in_3)) &&
    Number.isFinite(Number(inputs.in_4)) &&
    Number.isFinite(Number(inputs.in_5)) &&
    typeof inputs.in_7 === 'string' &&
    /Body Clearance|Classic PMax/i.test(inputs.in_7)
  );
}

function parsePmaxEffectiveSettings(inputs) {
  const inp = inputs || {};
  const src = typeof inp.in_0 === 'string' ? inp.in_0 : 'hl2';
  const confirmOnClose = inp.in_1 !== false;
  const mav = typeof inp.in_2 === 'string' ? inp.in_2 : '?';
  const maLen = Number(inp.in_3);
  const atrLen = Number(inp.in_4);
  const atrMult = Number(inp.in_5);
  const useWilderAtr = inp.in_6 !== false;
  const bodyClearMode = typeof inp.in_7 === 'string' ? inp.in_7 : '';

  let bodyShort = '3/4 Body';
  if (/Full Body/i.test(bodyClearMode)) bodyShort = 'Full Body';
  else if (/Classic/i.test(bodyClearMode)) bodyShort = 'Classic';

  const parts = [
    `${mav}(${Number.isFinite(maLen) ? maLen : '?'})`,
    `ATR(${Number.isFinite(atrLen) ? atrLen : '?'})×${Number.isFinite(atrMult) ? atrMult : '?'}`,
    bodyShort,
  ];
  if (src && src !== 'hl2') parts.push(src);
  if (!useWilderAtr) parts.push('SMA-ATR');
  const summary = `PMax ${parts.join(', ')}`;

  return {
    src,
    confirmOnClose,
    mav,
    maLen,
    atrLen,
    atrMult,
    useWilderAtr,
    bodyClearMode,
    bodyShort,
    summary,
  };
}

async function executeCheckAlertSync() {
  const listResp = await fetch(`http://${CDP_HOST}:${CDP_PORT}/json/list`);
  const targets = await listResp.json();
  const chartTargets = targets.filter(t => t.type === 'page' && /tradingview\.com\/chart/i.test(t.url));
  if (!chartTargets.length) {
    return { success: false, error: 'No TradingView chart window found on port 9222. Ensure TradingView Desktop is running.' };
  }

  // 1. Scan all open chart tabs for symbol, timeframe, and UT Bot study inputs (and fetch alerts from first tab)
  let rawAlerts = null;
  let alertsError = null;
  const charts = [];

  for (let i = 0; i < chartTargets.length; i++) {
    const target = chartTargets[i];
    const shouldFetchAlerts = rawAlerts === null;
    let client = null;
    try {
      client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: target.id });
      await client.Runtime.enable();
      const expr = `(async () => {
        const api = window.TradingViewApi;
        const chart = api && typeof api.activeChart === 'function' ? api.activeChart() : null;
        let chartInfo = null;
        if (chart) {
          const symbol = typeof chart.symbol === 'function' ? chart.symbol() : '';
          const resolution = typeof chart.resolution === 'function' ? String(chart.resolution()) : '';
          const allStudies = typeof chart.getAllStudies === 'function' ? chart.getAllStudies() : [];
          let utStudy = null;
          let pmaxStudy = null;
          for (const st of allStudies) {
            const stName = String(st.name || '');
            if (!utStudy && /ut\\s*bot/i.test(stName)) {
              const obj = typeof chart.getStudyById === 'function' ? chart.getStudyById(st.id) : null;
              const vals = obj && typeof obj.getInputValues === 'function' ? obj.getInputValues() : [];
              const inp = {};
              let pineId = null;
              for (const item of vals) {
                if (item.id === 'text') continue;
                if (item.id === 'pineId') pineId = item.value;
                inp[item.id] = item.value;
              }
              utStudy = { id: st.id, name: st.name, pineId, inputs: inp };
            } else if (!pmaxStudy && /pmax/i.test(stName)) {
              const obj = typeof chart.getStudyById === 'function' ? chart.getStudyById(st.id) : null;
              const vals = obj && typeof obj.getInputValues === 'function' ? obj.getInputValues() : [];
              const inp = {};
              let pineId = null;
              for (const item of vals) {
                if (item.id === 'text') continue;
                if (item.id === 'pineId') pineId = item.value;
                inp[item.id] = item.value;
              }
              pmaxStudy = { id: st.id, name: st.name, pineId, inputs: inp };
            }
          }
          chartInfo = { symbol, resolution, utStudy, pmaxStudy };
        }
        let alertsResp = null;
        if (${shouldFetchAlerts ? 'true' : 'false'}) {
          try {
            const r = await fetch('https://pricealerts.tradingview.com/list_alerts', { credentials: 'include' });
            const d = await r.json();
            if (d && d.s === 'ok' && Array.isArray(d.r)) {
              alertsResp = {
                ok: true,
                alerts: d.r.map(a => {
                  let sym = '';
                  try { sym = JSON.parse(String(a.symbol || '').replace(/^=/, '')).symbol || a.symbol; } catch { sym = a.symbol; }
                  const cond = a.condition || {};
                  const series0 = Array.isArray(cond.series) ? cond.series[0] : null;
                  const series1 = Array.isArray(cond.series) ? cond.series[1] : null;
                  const cleanInputs = {};
                  if (series0 && series0.inputs && typeof series0.inputs === 'object') {
                    for (const [k, v] of Object.entries(series0.inputs)) {
                      if (k === 'text') continue;
                      cleanInputs[k] = v;
                    }
                  }
                  const priceValue = series1 && series1.type === 'value' && Number.isFinite(Number(series1.value))
                    ? Number(series1.value)
                    : null;
                  return {
                    alertId: a.alert_id,
                    name: a.name || '',
                    symbol: sym,
                    type: a.type,
                    active: Boolean(a.active),
                    resolution: String(a.resolution || cond.resolution || ''),
                    frequency: String(cond.frequency || ''),
                    condType: String(cond.type || ''),
                    condId: String(cond.alert_cond_id || ''),
                    priceValue,
                    pineId: series0 ? (series0.pine_id || null) : null,
                    seriesType: series0 ? (series0.type || null) : null,
                    inputs: cleanInputs,
                    message: String(a.message || ''),
                    created: a.create_time || null,
                    lastFired: a.last_fire_time || null,
                  };
                }),
              };
            } else {
              alertsResp = { ok: false, error: (d && d.errmsg) || 'Unexpected response from TradingView alerts API' };
            }
          } catch (e) {
            alertsResp = { ok: false, error: e.message };
          }
        }
        return { chartInfo, alertsResp };
      })()`;

      const res = await client.Runtime.evaluate({ expression: expr, returnByValue: true, awaitPromise: true });
      const val = res && res.result ? res.result.value : null;
      if (val && val.alertsResp) {
        if (val.alertsResp.ok) {
          rawAlerts = val.alertsResp.alerts;
          alertsError = null;
        } else {
          alertsError = val.alertsResp.error;
        }
      }
      if (val && val.chartInfo && val.chartInfo.symbol) {
        const eff = val.chartInfo.utStudy ? parseUtBotEffectiveSettings(val.chartInfo.utStudy.inputs) : null;
        const pmaxEff = val.chartInfo.pmaxStudy && isPmaxV1Inputs(val.chartInfo.pmaxStudy.inputs)
          ? parsePmaxEffectiveSettings(val.chartInfo.pmaxStudy.inputs)
          : null;
        charts.push({
          title: target.title || '',
          symbol: val.chartInfo.symbol,
          root: extractSymbolRootHost(val.chartInfo.symbol),
          resolution: val.chartInfo.resolution,
          pineId: val.chartInfo.utStudy ? val.chartInfo.utStudy.pineId : null,
          studyName: val.chartInfo.utStudy ? val.chartInfo.utStudy.name : null,
          ut: eff,
          utSummary: eff ? eff.summary : null,
          pmaxPineId: val.chartInfo.pmaxStudy ? val.chartInfo.pmaxStudy.pineId : null,
          pmaxStudyName: val.chartInfo.pmaxStudy ? val.chartInfo.pmaxStudy.name : null,
          pmax: pmaxEff,
          pmaxSummary: pmaxEff ? pmaxEff.summary : null,
        });
      }
    } catch {
      // Skip unresponsive background tab and continue scanning
    } finally {
      if (client) {
        try { await client.close(); } catch { /* ignore */ }
      }
    }
  }

  if (rawAlerts === null) {
    return { success: false, error: alertsError || 'Could not fetch active alerts from TradingView.' };
  }

  const knownPineIds = new Set(charts.map(c => c.pineId).filter(Boolean));
  const knownPmaxPineIds = new Set(charts.map(c => c.pmaxPineId).filter(Boolean));
  const FUTURES_ROOTS = new Set(['MGC', 'GC', 'MNQ', 'NQ', 'MES', 'ES', 'MYM', 'YM', 'M2K', 'MCL', 'CL', 'SI', 'RTY']);
  const COND_LABELS = {
    plot_8: 'Any Buy',
    plot_9: 'Any Sell',
    plot_10: 'Any Flip',
    plot_11: 'Pre-Close Green',
    plot_12: 'Pre-Close Red',
    plot_13: 'Pre-Close Flip',
    plot_14: 'Early Buy',
    plot_15: 'Early Sell',
    plot_16: 'Early Flip',
  };

  const activeAlerts = rawAlerts.filter(a => a.active);
  const items = [];
  let syncedCount = 0;
  let mismatchCount = 0;
  let noChartCount = 0;

  const AUTO_WEBHOOK_ACTIONS = new Set(['enter_long', 'enter_short', 'exit_long', 'exit_short', 'buy', 'sell', 'close', 'flatten', 'flatten_all']);
  const FREQ_LABELS = {
    on_first_fire: 'Only Once',
    on_bar_close: 'Once Per Bar Close',
    on_bar: 'Once Per Bar',
    every_time: 'Every Time',
  };

  for (const a of activeAlerts) {
    let msgJson = null;
    try { msgJson = JSON.parse(a.message); } catch { /* TradingView templates like {{close}} are unquoted */ }
    const rawMsg = String(a.message || '');
    const commentMatch = rawMsg.match(/"comment"\s*:\s*"([^"]+)"/i);
    const actionMatch = rawMsg.match(/"action"\s*:\s*"([^"]+)"/i);
    const comment = (msgJson && typeof msgJson.comment === 'string')
      ? msgJson.comment
      : (commentMatch ? commentMatch[1] : '');
    const webhookAction = (msgJson && typeof msgJson.action === 'string')
      ? msgJson.action.trim().toLowerCase()
      : (actionMatch ? actionMatch[1].trim().toLowerCase() : '');
    const hasUtPresetInputs = Boolean(
      (a.inputs && typeof a.inputs.in_0 === 'string' && /^(Preset [1234]|Custom)/i.test(a.inputs.in_0))
      || (a.inputs && typeof a.inputs.in_1 === 'string' && /^(Preset [1234]|Custom)/i.test(a.inputs.in_1))
    );
    const hasUtText = /ut\s*bot/i.test(comment) || /ut\s*bot/i.test(a.message);
    const hasPmaxInputs = isPmaxV1Inputs(a.inputs);
    const hasPmaxText = /pmax/i.test(comment) || /pmax/i.test(a.message);
    const isPmax = (a.pineId && knownPmaxPineIds.has(a.pineId))
      || hasPmaxInputs
      || (Boolean(a.pineId) && hasPmaxText);
    const isUt = !isPmax && (
      (a.pineId && knownPineIds.has(a.pineId))
      || hasUtPresetInputs
      || (Boolean(a.pineId) && hasUtText)
    );
    const isPriceLine = !isUt && !isPmax && !a.pineId && AUTO_WEBHOOK_ACTIONS.has(webhookAction);
    if (!isUt && !isPmax && !isPriceLine) continue;

    const aRoot = extractSymbolRootHost(a.symbol);
    const shortSym = String(a.symbol || '').includes(':') ? String(a.symbol).split(':')[1] : String(a.symbol || '');

    if (isPriceLine) {
      const issues = [];
      if (FUTURES_ROOTS.has(aRoot) && !shortSym.endsWith('!')) {
        issues.push(`Locked to fixed contract ${shortSym} — recreate on ${aRoot}1! so it rolls automatically.`);
      }
      const freqLabel = FREQ_LABELS[a.frequency] || a.frequency || 'Active';
      const levelPart = Number.isFinite(a.priceValue) ? `Price Line @ ${a.priceValue}` : (a.type === 'drawing' ? 'Drawing Line' : 'Price Line');
      const alertSummary = `${levelPart} · ${webhookAction} · ${freqLabel}`;
      const status = issues.length > 0 ? 'mismatch' : 'synced';
      if (status === 'mismatch') mismatchCount += 1;
      else syncedCount += 1;
      items.push({
        alertId: a.alertId,
        indicator: 'PriceLine',
        label: a.name || comment || levelPart,
        condLabel: comment || levelPart,
        symbol: shortSym,
        resolution: a.resolution || '—',
        frequency: a.frequency,
        alertSummary,
        chartSummary: null,
        chartResolution: null,
        status,
        issues,
      });
      continue;
    }

    if (isPmax) {
      const aPmax = parsePmaxEffectiveSettings(a.inputs);
      const condLabel = comment || a.name || a.condId || 'PMax Alert';
      const issues = [];

      if (aPmax.confirmOnClose && a.frequency && a.frequency !== 'on_bar_close') {
        issues.push(`Trigger is "${a.frequency}" — recommended "Once Per Bar Close" for zero-repaint.`);
      }
      if (FUTURES_ROOTS.has(aRoot) && !shortSym.endsWith('!')) {
        issues.push(`Locked to fixed contract ${shortSym} — recreate on ${aRoot}1! so it rolls automatically.`);
      }

      const chartMatch = charts.find(c => c.symbol === a.symbol && c.pmax)
        || charts.find(c => c.root === aRoot && c.pmax)
        || null;

      if (!chartMatch) {
        noChartCount += 1;
        items.push({
          alertId: a.alertId,
          indicator: 'PMax',
          label: a.name || comment || condLabel,
          condLabel,
          symbol: shortSym,
          resolution: a.resolution,
          frequency: a.frequency,
          alertSummary: aPmax.summary,
          chartSummary: null,
          chartResolution: null,
          status: issues.length > 0 ? 'mismatch' : 'no_chart',
          issues: issues.length > 0 ? issues : [`No open ${shortSym} chart tab with PMax Trend [V1] found to compare.`],
        });
        if (issues.length > 0) mismatchCount += 1;
        continue;
      }

      const cPmax = chartMatch.pmax;
      if (a.resolution && chartMatch.resolution && String(a.resolution) !== String(chartMatch.resolution)) {
        issues.push(`Timeframe: alert is ${a.resolution}m, chart is ${chartMatch.resolution}m.`);
      }
      if (aPmax.src !== cPmax.src) {
        issues.push(`Price Source: alert=${aPmax.src}, chart=${cPmax.src}.`);
      }
      if (aPmax.mav !== cPmax.mav) {
        issues.push(`Moving Average Type: alert=${aPmax.mav}, chart=${cPmax.mav}.`);
      }
      if (Number.isFinite(aPmax.maLen) && Number.isFinite(cPmax.maLen) && aPmax.maLen !== cPmax.maLen) {
        issues.push(`MA Length: alert=${aPmax.maLen}, chart=${cPmax.maLen}.`);
      }
      if (Number.isFinite(aPmax.atrLen) && Number.isFinite(cPmax.atrLen) && aPmax.atrLen !== cPmax.atrLen) {
        issues.push(`ATR Period: alert=${aPmax.atrLen}, chart=${cPmax.atrLen}.`);
      }
      if (Number.isFinite(aPmax.atrMult) && Number.isFinite(cPmax.atrMult) && aPmax.atrMult !== cPmax.atrMult) {
        issues.push(`ATR Multiplier: alert=${aPmax.atrMult}, chart=${cPmax.atrMult}.`);
      }
      if (aPmax.useWilderAtr !== cPmax.useWilderAtr) {
        issues.push(`Use Wilder ATR: alert=${aPmax.useWilderAtr ? 'ON' : 'OFF'}, chart=${cPmax.useWilderAtr ? 'ON' : 'OFF'}.`);
      }
      if (aPmax.bodyShort !== cPmax.bodyShort) {
        issues.push(`Body Clearance: alert=${aPmax.bodyShort}, chart=${cPmax.bodyShort}.`);
      }
      if (aPmax.confirmOnClose !== cPmax.confirmOnClose) {
        issues.push(`Confirm on Close: alert=${aPmax.confirmOnClose ? 'ON' : 'OFF'}, chart=${cPmax.confirmOnClose ? 'ON' : 'OFF'}.`);
      }

      const status = issues.length > 0 ? 'mismatch' : 'synced';
      if (status === 'mismatch') mismatchCount += 1;
      else syncedCount += 1;

      items.push({
        alertId: a.alertId,
        indicator: 'PMax',
        label: a.name || comment || condLabel,
        condLabel,
        symbol: shortSym,
        resolution: a.resolution,
        frequency: a.frequency,
        alertSummary: aPmax.summary,
        chartSummary: cPmax.summary,
        chartResolution: chartMatch.resolution,
        status,
        issues,
      });
      continue;
    }
    const aUt = parseUtBotEffectiveSettings(a.inputs);
    const condLabel = comment || a.name || COND_LABELS[a.condId] || a.condId || 'Alert';
    const isHollowTp = /hollow|fibo\s*tp|short\s*tp|long\s*tp/i.test(comment) || /hollow|fibo\s*tp/i.test(a.name || '');
    const isPreClose = !aUt?.isV21 && (a.condId === 'plot_11' || a.condId === 'plot_12' || a.condId === 'plot_13' || /pre-close/i.test(comment));
    const isEarly = !aUt?.isV21 && (a.condId === 'plot_14' || a.condId === 'plot_15' || a.condId === 'plot_16' || /early/i.test(comment));
    const isAnyLabel = (!aUt?.isV21 && (a.condId === 'plot_8' || a.condId === 'plot_9' || a.condId === 'plot_10')) || /color\s*(buy|sell)/i.test(comment);
    const issues = [];

    // Trigger mode checks (independent of open chart tab)
    if (isPreClose && a.frequency === 'on_bar_close') {
      issues.push('Trigger is "Once Per Bar Close" — Pre-Close alerts can NEVER fire. Change to "Once Per Bar".');
    } else if (isHollowTp && aUt?.isV21 && aUt.fiboTpTiming) {
      const wantIntrabar = /intrabar/i.test(aUt.fiboTpTiming);
      if (wantIntrabar && a.frequency === 'on_bar_close') {
        issues.push('Trigger is "Once Per Bar Close" — Intrabar Live Touch requires "Once Per Bar".');
      } else if (!wantIntrabar && a.frequency && a.frequency !== 'on_bar_close') {
        issues.push(`Trigger is "${a.frequency}" — On Bar Close Hollow TP should use "Once Per Bar Close".`);
      }
    } else if ((isEarly || isAnyLabel) && a.frequency && a.frequency !== 'on_bar_close') {
      issues.push(`Trigger is "${a.frequency}" — recommended "Once Per Bar Close" for zero-repaint.`);
    }

    // Fixed futures contract check
    if (FUTURES_ROOTS.has(aRoot) && !shortSym.endsWith('!')) {
      issues.push(`Locked to fixed contract ${shortSym} — recreate on ${aRoot}1! so it rolls automatically.`);
    }

    // Find matching open chart tab (prefer exact symbol, else root match with UT Bot)
    const chartMatch = charts.find(c => c.symbol === a.symbol && c.ut)
      || charts.find(c => c.root === aRoot && c.ut)
      || null;

    if (!chartMatch) {
      noChartCount += 1;
      items.push({
        alertId: a.alertId,
        label: a.name || comment || condLabel,
        condLabel,
        symbol: shortSym,
        resolution: a.resolution,
        frequency: a.frequency,
        alertSummary: aUt ? aUt.summary : 'Unknown',
        chartSummary: null,
        chartResolution: null,
        status: issues.length > 0 ? 'mismatch' : 'no_chart',
        issues: issues.length > 0 ? issues : [`No open ${shortSym} chart tab with UT Bot found to compare.`],
      });
      if (issues.length > 0) mismatchCount += 1;
      continue;
    }

    const cUt = chartMatch.ut;
    if (a.resolution && chartMatch.resolution && String(a.resolution) !== String(chartMatch.resolution)) {
      issues.push(`Timeframe: alert is ${a.resolution}m, chart is ${chartMatch.resolution}m.`);
    }
    if (aUt && cUt) {
      if (aUt.presetLabel !== cUt.presetLabel) {
        issues.push(`Preset: alert is frozen on ${aUt.presetLabel}, chart is on ${cUt.presetLabel}.`);
      } else {
        if (Number.isFinite(aUt.a) && Number.isFinite(cUt.a) && aUt.a !== cUt.a) {
          issues.push(`ATR multiplier (a): alert=${aUt.a}, chart=${cUt.a}.`);
        }
        if (Number.isFinite(aUt.c) && Number.isFinite(cUt.c) && aUt.c !== cUt.c) {
          issues.push(`ATR period (c): alert=${aUt.c}, chart=${cUt.c}.`);
        }
        if (aUt.ohlc4 !== cUt.ohlc4) {
          issues.push(`Heikin Ashi (ohlc4): alert=${aUt.ohlc4 ? 'ON' : 'OFF'}, chart=${cUt.ohlc4 ? 'ON' : 'OFF'}.`);
        }
        if (aUt.trend !== cUt.trend) {
          issues.push(`Trend Anchor: alert=${aUt.trend}, chart=${cUt.trend}.`);
        }
        if (aUt.adx !== cUt.adx) {
          issues.push(`Min ADX: alert=${aUt.adx}, chart=${cUt.adx}.`);
        }
      }
      if (aUt.confirmOnClose !== cUt.confirmOnClose) {
        issues.push(`Confirm on Close: alert=${aUt.confirmOnClose ? 'ON' : 'OFF'}, chart=${cUt.confirmOnClose ? 'ON' : 'OFF'}.`);
      }
      if (isHollowTp && aUt.isV21 && cUt.isV21) {
        if (aUt.fiboTpLevel && cUt.fiboTpLevel && aUt.fiboTpLevel !== cUt.fiboTpLevel) {
          issues.push(`Fibo Level: alert=${aUt.fiboTpLevel}, chart=${cUt.fiboTpLevel}.`);
        }
        if (aUt.fiboTpTiming && cUt.fiboTpTiming && aUt.fiboTpTiming !== cUt.fiboTpTiming) {
          issues.push(`Trigger Timing: alert=${aUt.fiboTpTiming}, chart=${cUt.fiboTpTiming}.`);
        }
        if (aUt.fiboTpOneShot !== null && cUt.fiboTpOneShot !== null && aUt.fiboTpOneShot !== cUt.fiboTpOneShot) {
          issues.push(`One-Shot Lock: alert=${aUt.fiboTpOneShot ? 'ON' : 'OFF'}, chart=${cUt.fiboTpOneShot ? 'ON' : 'OFF'}.`);
        }
        if (aUt.fiboTpInProfit !== null && cUt.fiboTpInProfit !== null && aUt.fiboTpInProfit !== cUt.fiboTpInProfit) {
          issues.push(`In-Profit Only: alert=${aUt.fiboTpInProfit ? 'ON' : 'OFF'}, chart=${cUt.fiboTpInProfit ? 'ON' : 'OFF'}.`);
        }
      }
      if (isEarly) {
        if (aUt.earlyOffset !== null && cUt.earlyOffset !== null && aUt.earlyOffset !== cUt.earlyOffset) {
          issues.push(`Early Offset: alert=${aUt.earlyOffset}, chart=${cUt.earlyOffset}.`);
        }
        if (aUt.earlyProx !== null && cUt.earlyProx !== null && aUt.earlyProx !== cUt.earlyProx) {
          issues.push(`Early Max Distance: alert=${aUt.earlyProx}, chart=${cUt.earlyProx}.`);
        }
        if (aUt.earlyOneShot !== cUt.earlyOneShot) {
          issues.push(`Early One-Shot: alert=${aUt.earlyOneShot ? 'ON' : 'OFF'}, chart=${cUt.earlyOneShot ? 'ON' : 'OFF'}.`);
        }
      }
      if (isPreClose && aUt.preCloseSec !== null && cUt.preCloseSec !== null && aUt.preCloseSec !== cUt.preCloseSec) {
        issues.push(`Pre-Close Window: alert=${aUt.preCloseSec}s, chart=${cUt.preCloseSec}s.`);
      }
    }

    const status = issues.length > 0 ? 'mismatch' : 'synced';
    if (status === 'mismatch') mismatchCount += 1;
    else syncedCount += 1;

    items.push({
      alertId: a.alertId,
      label: a.name || comment || condLabel,
      condLabel,
      symbol: shortSym,
      resolution: a.resolution,
      frequency: a.frequency,
      alertSummary: aUt ? aUt.summary : 'Unknown',
      chartSummary: cUt ? cUt.summary : null,
      chartResolution: chartMatch.resolution,
      status,
      issues,
    });
  }

  return {
    success: true,
    checkedAt: new Date().toISOString(),
    totalAlerts: rawAlerts.length,
    activeAlerts: activeAlerts.length,
    utAlertsChecked: items.length,
    syncedCount,
    mismatchCount,
    noChartCount,
    chartsScanned: charts.map(c => ({
      symbol: c.symbol,
      resolution: c.resolution,
      hasUtBot: Boolean(c.utSummary),
      utSummary: c.utSummary,
      hasPmax: Boolean(c.pmaxSummary),
      pmaxSummary: c.pmaxSummary,
    })),
    items,
  };
}

// -------------------------------------------------------------
// Unified 2-Second Watcher: Manual Hard TP, Manual Initial SL & Auto-TSL
// -------------------------------------------------------------
const orphanTrackedPositions = new Map();

async function runManualTpWatcherTick() {
  if (tpWatcherBusy) return;
  const tpWatchActive = Boolean(runtimeConfig.tpEnabled && runtimeConfig.tpUsd > 0 && runtimeConfig.tpApplyManual);
  const manualSlWatchActive = Boolean(runtimeConfig.slApplyManual && String(runtimeConfig.slMode || 'off').trim().toLowerCase() !== 'off' && runtimeConfig.slValue > 0);
  const tslWatchActive = Boolean(runtimeConfig.tslEnabled && runtimeConfig.tslTriggerUsd > 0 && runtimeConfig.tslTrailUsd > 0);
  const orphanWatchActive = orphanTrackedPositions.size > 0;
  if ((!tpWatchActive && !manualSlWatchActive && !tslWatchActive && !orphanWatchActive) || entryInFlight > 0) {
    return;
  }

  tpWatcherBusy = true;
  let client = null;
  try {
    const conn = await getTradingViewClient();
    client = conn.client;

    const inspectExpr = `(async () => {
      const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
      if (!t) return { brokerConnected: false, positions: [], orders: [] };
      const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
      const broker = bc ? bc._activeBroker : null;
      if (!broker) return { brokerConnected: false, positions: [], orders: [] };

      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        str = str.replace(/[0-9]?!+$/, "");
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      let chartSymbol = "";
      let chartLastPrice = null;
      try {
        const chartWidget = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
        if (chartWidget) {
          chartSymbol = chartWidget.symbol() || "";
          const bars = chartWidget._chartWidget && chartWidget._chartWidget.model().mainSeries().bars();
          const lastBar = bars && bars.last();
          if (lastBar && lastBar.value && Number.isFinite(Number(lastBar.value[4])) && Number(lastBar.value[4]) > 0) {
            chartLastPrice = Number(lastBar.value[4]);
          }
        }
      } catch (e) {}
      const chartRoot = extractRoot(chartSymbol);

      const positions = typeof broker.positions === 'function' ? ((await broker.positions()) || []) : [];
      const orders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
      return {
        brokerConnected: true,
        positions: positions.map(p => {
          const pRoot = extractRoot(p.symbol);
          const rawMark = Number(p.lastPrice ?? p.last ?? p.marketPrice ?? p.currentPrice ?? p.bid ?? p.ask);
          const markPrice = (Number.isFinite(rawMark) && rawMark > 0)
            ? rawMark
            : (pRoot && pRoot === chartRoot && chartLastPrice ? chartLastPrice : null);
          return {
            id: p.id,
            symbol: p.symbol,
            side: p.side,
            qty: p.qty,
            avgPrice: p.avgPrice,
            last: markPrice,
            markPrice: markPrice,
            unrealizedPl: p.unrealizedPl ?? p.pl ?? p.profit ?? (p.extra && p.extra.pl) ?? null
          };
        }),
        orders: orders.map(o => ({
          id: o.id,
          symbol: o.symbol,
          side: o.side,
          type: o.type,
          qty: o.qty,
          limitPrice: o.limitPrice ?? null,
          stopPrice: o.stopPrice ?? null,
          parentId: o.parentId ?? null,
          parentType: o.parentType ?? null,
          customFields: o.customFields ?? null,
          duration: o.duration ?? null,
          status: o.status
        }))
      };
    })()`;

    const inspectRes = await client.Runtime.evaluate({
      expression: inspectExpr,
      returnByValue: true,
      awaitPromise: true
    });

    const nowCheckIso = new Date().toISOString();
    if (tpWatchActive) tpWatcherState.lastCheckAt = nowCheckIso;
    if (manualSlWatchActive || tslWatchActive) tslWatcherState.lastCheckAt = nowCheckIso;

    if (inspectRes.exceptionDetails) {
      throw new Error(inspectRes.exceptionDetails.text || 'Error inspecting positions in watcher');
    }

    const snap = inspectRes.result.value;
    if (!snap || !snap.brokerConnected) {
      return;
    }

    // Track open positions every 2s so manual closes always have a fresh fallback markPrice if broker executions() stalls
    recordOpenPositionsSnapshot(snap.positions || []);

    // Re-check entryInFlight after async CDP inspect to avoid racing a webhook entry
    if (entryInFlight > 0) return;

    const tickResult = evaluateManualTpWatcherTick({
      positions: snap.positions,
      orders: snap.orders,
      config: runtimeConfig,
      processedKeys: processedTpPositions,
      verifiedKeys: verifiedTpPositions,
      cancelledKeys: userCancelledTpPositions,
      entryInFlightCount: entryInFlight,
      specs: INSTRUMENT_SPECS
    });

    const tslTickResult = evaluateTslAndManualSlTick({
      positions: snap.positions,
      orders: snap.orders,
      config: runtimeConfig,
      watermarks: tslWatermarks,
      processedSlKeys: processedSlPositions,
      verifiedSlKeys: verifiedSlPositions,
      cancelledSlKeys: userCancelledSlPositions,
      entryInFlightCount: entryInFlight,
      specs: INSTRUMENT_SPECS
    });

    if (tslTickResult.watermarkDirty) {
      saveTslStateToDisk(tslWatermarks);
    }
    for (const pk of (tslTickResult.prunedKeys || [])) {
      tslModifyFailCooldown.delete(pk);
    }

    // 0. Orphan SL/TP Auto-Cleanup: when a previously open position goes flat, cancel leftover opposite-side working Stop/Limit exit orders
    const orphanResult = evaluateOrphanExitOrderCleanup({
      positions: snap.positions,
      orders: snap.orders,
      trackedOpenPositions: orphanTrackedPositions,
      entryInFlightCount: entryInFlight
    });
    if (orphanResult.cancelOrders.length > 0) {
      const idsToCancel = orphanResult.cancelOrders.map(o => o.id);
      const cancelExpr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { cancelled: [] };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker || typeof broker.cancelOrder !== 'function') return { cancelled: [] };
        if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') t.noConfirmEnabled.setValue(true);
        if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') bc._noConfirmEnabled.setValue(true);
        const cancelled = [];
        for (const oid of ${JSON.stringify(idsToCancel)}) {
          try { await broker.cancelOrder(oid); cancelled.push(oid); } catch (e) {}
        }
        return { cancelled };
      })()`;
      try {
        const cRes = await client.Runtime.evaluate({ expression: cancelExpr, returnByValue: true, awaitPromise: true });
        const cOut = cRes && cRes.result ? cRes.result.value : null;
        const nCancelled = (cOut && Array.isArray(cOut.cancelled)) ? cOut.cancelled.length : 0;
        if (nCancelled > 0) {
          console.log(`🧹 [Orphan Cleanup] Cancelled ${nCancelled} leftover exit order(s) on ${orphanResult.closedSymbols.join(', ')} after position closed`);
        }
      } catch (e) {
        console.error('⚠️ [Orphan Cleanup] Error cancelling leftover exit order:', e.message);
      }
    }

    // 1. Live P&L Hard TP Flatten (fires immediately whenever live unrealizedPl >= tpUsd)
    for (const flat of (tickResult.flattenActions || [])) {
      const closeExpr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { closed: false, error: "Trading service unavailable" };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker) return { closed: false, error: "Broker unavailable" };

        if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') t.noConfirmEnabled.setValue(true);
        if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') bc._noConfirmEnabled.setValue(true);

        try {
          if (typeof broker.closePosition === 'function') {
            await broker.closePosition(${JSON.stringify(flat.id)});
          } else if (typeof bc.closePosition === 'function') {
            await bc.closePosition(${JSON.stringify(flat.id)});
          } else {
            return { closed: false, error: "closePosition not available" };
          }
          // Cancel any remaining working orders on this symbol
          if (typeof broker.orders === 'function' && typeof broker.cancelOrder === 'function') {
            const ords = (await broker.orders()) || [];
            for (const o of ords) {
              if (String(o.symbol || '').toUpperCase() === ${JSON.stringify(String(flat.symbol || '').toUpperCase())}) {
                try { await broker.cancelOrder(o.id); } catch (e) {}
              }
            }
          }
          return { closed: true };
        } catch (e) {
          return { closed: false, error: e && e.message ? e.message : String(e) };
        }
      })()`;

      const closeRes = await client.Runtime.evaluate({
        expression: closeExpr,
        returnByValue: true,
        awaitPromise: true
      });
      const closeOut = closeRes && closeRes.result ? closeRes.result.value : null;
      if (closeOut && closeOut.closed) {
        tpWatcherState.lastFlattenAt = new Date().toISOString();
        tpWatcherState.lastError = null;
        lastTpWatcherErrorLog = null;
        const dirLabel = flat.posSide === 1 ? 'LONG' : 'SHORT';
        console.log(`💰 [Hard TP Hit] Flattened ${dirLabel} ${flat.qty}x ${flat.symbol} at +$${Number(flat.unrealizedPl).toFixed(2)} (target: +$${flat.tpUsd})`);
        sendMacNotification(
          'Antigravity Trading Bridge',
          'Hard Take Profit Hit',
          `Closed ${dirLabel} ${flat.qty}x ${flat.symbol} at +$${Number(flat.unrealizedPl).toFixed(2)} (target +$${flat.tpUsd})`
        );
      } else {
        const errMsg = (closeOut && closeOut.error) ? closeOut.error : 'Failed to flatten position at Hard TP';
        tpWatcherState.lastError = errMsg;
        if (errMsg !== lastTpWatcherErrorLog) {
          console.warn(`⚠️ [Hard TP Flatten] ${errMsg}`);
          lastTpWatcherErrorLog = errMsg;
        }
      }
    }

    // 2. Attach Native Limit TP Order (with IBKR direct placeOrder + 350ms order verification)
    for (const act of tickResult.actions) {
      const placeExpr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { placed: false, error: "Trading service unavailable" };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker) return { placed: false, error: "Broker unavailable" };

        const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
        const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');

        if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') {
          t.noConfirmEnabled.setValue(true);
        }
        if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') {
          bc._noConfirmEnabled.setValue(true);
        }

        const specObj = {
          symbol: ${JSON.stringify(act.symbol)},
          side: ${act.orderSide},
          type: 1, // 1 = Limit (IBKR rejects outsideRTH on Limit orders)
          qty: ${act.qty},
          limitPrice: ${act.tpPrice}
        };

        let lastErr = null;
        let placedMethod = null;
        if (isIbkr && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            placedMethod = "placeOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && typeof broker.createPlaceOrderContext === 'function') {
          try {
            const ctx = await broker.createPlaceOrderContext({ order: specObj, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              placedMethod = "createPlaceOrderContext";
            }
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && !isIbkr && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            placedMethod = "placeOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && typeof t.createOrder === 'function') {
          try {
            await t.createOrder(specObj);
            placedMethod = "createOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod) {
          return { placed: false, verified: false, error: lastErr ? lastErr.message : "No broker order method succeeded" };
        }

        // Verify the Limit TP actually appeared as a working order on the broker
        await new Promise(r => setTimeout(r, 350));
        let verified = false;
        try {
          const postOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
          verified = postOrders.some(o => {
            const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
            return isWorking && Number(o.type) === 1 && Number(o.side) === ${act.orderSide} &&
              String(o.symbol || '').toUpperCase() === ${JSON.stringify(String(act.symbol || '').toUpperCase())};
          });
        } catch (e) {}

        return { placed: true, verified, method: placedMethod };
      })()`;

      const placeRes = await client.Runtime.evaluate({
        expression: placeExpr,
        returnByValue: true,
        awaitPromise: true
      });
      const out = placeRes && placeRes.result ? placeRes.result.value : null;
      if (out && out.placed && out.verified) {
        verifiedTpPositions.add(act.key);
        tpWatcherState.lastAttachedAt = new Date().toISOString();
        tpWatcherState.lastError = null;
        lastTpWatcherErrorLog = null;
        const dirLabel = act.posSide === 1 ? 'LONG' : 'SHORT';
        console.log(`🎯 [Manual TP Watcher] Verified +$${act.tpUsd} Limit TP @ ${act.tpPrice} for ${dirLabel} ${act.qty}x ${act.symbol} (${out.method})`);
        sendMacNotification(
          'Antigravity Trading Bridge',
          'Manual TP Attached',
          `${dirLabel} ${act.qty}x ${act.symbol} | Limit TP @ ${act.tpPrice} (+$${act.tpUsd})`
        );
      } else if (out && out.placed && !out.verified) {
        const dirLabel = act.posSide === 1 ? 'LONG' : 'SHORT';
        console.log(`🛡️ [Manual TP Watcher] Native Limit TP not confirmed in broker.orders() for ${dirLabel} ${act.qty}x ${act.symbol} — live P&L auto-flatten guard (+$${act.tpUsd}) active`);
      } else {
        const errMsg = (out && out.error) ? out.error : 'Failed to attach manual TP order';
        tpWatcherState.lastError = errMsg;
        if (errMsg !== lastTpWatcherErrorLog) {
          console.warn(`⚠️ [Manual TP Watcher] ${errMsg}`);
          lastTpWatcherErrorLog = errMsg;
        }
      }
    }

    // 3. Attach Initial Hard Stop Loss on Manual Trades (when missing)
    for (const act of (tslTickResult.initialSlActions || [])) {
      const placeSlExpr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { placed: false, verified: false, error: "Trading service unavailable" };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker) return { placed: false, verified: false, error: "Broker unavailable" };

        const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
        const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');

        if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') {
          t.noConfirmEnabled.setValue(true);
        }
        if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') {
          bc._noConfirmEnabled.setValue(true);
        }

        const specObj = {
          symbol: ${JSON.stringify(act.symbol)},
          side: ${act.orderSide},
          type: 3, // 3 = Stop
          qty: ${act.qty},
          stopPrice: ${act.stopPrice},
          ...(isIbkr ? { customFields: { outsideRTH: true } } : {})
        };

        let lastErr = null;
        let placedMethod = null;
        if (isIbkr && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            placedMethod = "placeOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && typeof broker.createPlaceOrderContext === 'function') {
          try {
            const ctx = await broker.createPlaceOrderContext({ order: specObj, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              placedMethod = "createPlaceOrderContext";
            }
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && !isIbkr && typeof broker.placeOrder === 'function') {
          try {
            await broker.placeOrder(specObj);
            placedMethod = "placeOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod && typeof t.createOrder === 'function') {
          try {
            await t.createOrder(specObj);
            placedMethod = "createOrder";
          } catch (e) { lastErr = e; }
        }
        if (!placedMethod) {
          return { placed: false, verified: false, error: lastErr ? lastErr.message : "No broker order method succeeded" };
        }

        await new Promise(r => setTimeout(r, 350));
        let verified = false;
        try {
          const postOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
          verified = postOrders.some(o => {
            const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
            const oType = Number(o.type);
            const isStop = oType === 3 || oType === 4 || (Number(o.stopPrice) > 0 && oType !== 1);
            return isWorking && isStop && Number(o.side) === ${act.orderSide} &&
              String(o.symbol || '').toUpperCase() === ${JSON.stringify(String(act.symbol || '').toUpperCase())};
          });
        } catch (e) {}

        return { placed: true, verified, method: placedMethod };
      })()`;

      const placeSlRes = await client.Runtime.evaluate({
        expression: placeSlExpr,
        returnByValue: true,
        awaitPromise: true
      });
      const out = placeSlRes && placeSlRes.result ? placeSlRes.result.value : null;
      if (out && out.placed && out.verified) {
        verifiedSlPositions.add(act.key);
        tslWatcherState.lastSlAttachedAt = new Date().toISOString();
        tslWatcherState.lastError = null;
        lastTslWatcherErrorLog = null;
        const prevSnap = lastSeenOpenPositions.get(String(act.symbol || '').toUpperCase().trim());
        if (prevSnap) prevSnap.slPrice = act.stopPrice;
        const dirLabel = act.posSide === 1 ? 'LONG' : 'SHORT';
        const slDesc = act.slMode === 'points' ? `${act.slValue} pts` : `-$${act.slValue}`;
        console.log(`🛡️ [Manual SL Watcher] Verified Hard SL @ ${act.stopPrice} (${slDesc}) for ${dirLabel} ${act.qty}x ${act.symbol} (${out.method})`);
        sendMacNotification(
          'Antigravity Trading Bridge',
          'Manual Hard SL Attached',
          `${dirLabel} ${act.qty}x ${act.symbol} | Stop @ ${act.stopPrice} (${slDesc})`
        );
      } else if (out && out.placed && !out.verified) {
        const dirLabel = act.posSide === 1 ? 'LONG' : 'SHORT';
        console.warn(`⚠️ [Manual SL Watcher] Stop order submitted for ${dirLabel} ${act.qty}x ${act.symbol} @ ${act.stopPrice} but not yet confirmed in broker.orders()`);
      } else {
        const errMsg = (out && out.error) ? out.error : 'Failed to attach manual Hard SL order';
        tslWatcherState.lastError = errMsg;
        if (errMsg !== lastTslWatcherErrorLog) {
          console.warn(`⚠️ [Manual SL Watcher] ${errMsg}`);
          lastTslWatcherErrorLog = errMsg;
        }
      }
    }

    // 4. Stepped Monotonic Auto-TSL Modify (4-Tier Verified Universal Order-Modify Engine)
    for (const act of (tslTickResult.tslModifyActions || [])) {
      const failUntil = tslModifyFailCooldown.get(act.key) || 0;
      if (Date.now() < failUntil) {
        continue;
      }
      const orderTick = Number(act.tick) || (getInstrumentSpec(act.symbol).tick) || 0.01;
      const modifySlExpr = `(async () => {
        const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
        if (!t) return { modified: false, verified: false, error: "Trading service unavailable" };
        const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
        const broker = bc ? bc._activeBroker : null;
        if (!broker) return { modified: false, verified: false, error: "Broker unavailable" };

        const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
        const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');

        if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') {
          t.noConfirmEnabled.setValue(true);
        }
        if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') {
          bc._noConfirmEnabled.setValue(true);
        }

        function extractRoot(s) {
          if (!s) return "";
          let str = String(s).toUpperCase().trim();
          if (str.includes(":")) str = str.split(":")[1];
          str = str.replace(/[0-9]?!+$/, "");
          str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
          return str;
        }

        const targetSym = ${JSON.stringify(String(act.symbol || '').toUpperCase().trim())};
        const targetRoot = ${JSON.stringify(String(act.symbolRoot || '').toUpperCase().trim())};
        const targetSide = ${-act.posSide};
        const newStop = ${act.newStopPrice};
        const tick = ${orderTick};

        const isMatchingStop = (o, exactOnly) => {
          if (!o || typeof o !== 'object') return false;
          const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
          const oType = Number(o.type);
          const isStop = oType === 3 || oType === 4 || (Number(o.stopPrice) > 0 && oType !== 1);
          if (!isWorking || !isStop || Number(o.side) !== targetSide) return false;
          const oSym = String(o.symbol || '').toUpperCase().trim();
          if (targetSym && oSym === targetSym) return true;
          if (!exactOnly && targetRoot && extractRoot(o.symbol) === targetRoot) return true;
          return false;
        };

        async function verifyStopMoved(targetStop, tk) {
          await new Promise(r => setTimeout(r, 250));
          try {
            const postOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
            const exact = postOrders.filter(o => isMatchingStop(o, true));
            const pool = exact.length > 0 ? exact : postOrders.filter(o => isMatchingStop(o, false));
            for (const m of pool) {
              const actual = Number(m.stopPrice);
              if (Number.isFinite(actual) && Math.abs(actual - targetStop) <= tk * 0.55) {
                return { ok: true, actualStopPrice: actual, orderId: m.id ?? null };
              }
            }
            const firstActual = pool.length > 0 && Number.isFinite(Number(pool[0].stopPrice)) ? Number(pool[0].stopPrice) : null;
            return { ok: false, actualStopPrice: firstActual, orderId: pool.length > 0 ? (pool[0].id ?? null) : null };
          } catch (e) {
            return { ok: false, actualStopPrice: null, orderId: null };
          }
        }

        const liveOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
        const liveOrder = liveOrders.find(o => isMatchingStop(o, true)) || liveOrders.find(o => isMatchingStop(o, false)) || null;
        if (!liveOrder) {
          return { modified: false, verified: false, error: "Working Stop Loss order not found for " + targetSym };
        }

        // Clone the FULL live broker order object so customFields, duration, parentId, parentType, extra are preserved
        const modifiedOrder = { ...liveOrder, stopPrice: newStop };

        let lastErr = null;
        let verifiedMethod = null;
        let actualStopPrice = null;
        let verifiedOrderId = liveOrder.id ?? null;
        const attempts = [];

        // Tier 0A: bc.modifyOrder (TradingView's universal cross-broker dispatcher: handles Position brackets, Order brackets, and standalone orders)
        if (!verifiedMethod && typeof bc.modifyOrder === 'function') {
          try {
            const ok = await bc.modifyOrder(modifiedOrder, { silently: true });
            const v = await verifyStopMoved(newStop, tick);
            if (v.ok) {
              verifiedMethod = "bc.modifyOrder";
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("bc.modifyOrder(ok=" + String(ok) + ",unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            lastErr = e;
            attempts.push("bc.modifyOrder(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        // Tier 0B: Explicit broker.editPositionBrackets for ParentType.Position (parentType === 2, e.g. Paper Trading), preserving sibling TP leg
        if (!verifiedMethod && Number(liveOrder.parentType) === 2 && liveOrder.parentId && typeof broker.editPositionBrackets === 'function') {
          try {
            const siblingTp = liveOrders.find(o => {
              const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
              return isWorking && Number(o.type) === 1 && Number(o.side) === targetSide &&
                String(o.parentId || '') === String(liveOrder.parentId);
            });
            const brackets = { stopLoss: newStop };
            if (siblingTp && Number.isFinite(Number(siblingTp.limitPrice)) && Number(siblingTp.limitPrice) > 0) {
              brackets.takeProfit = Number(siblingTp.limitPrice);
            }
            const ok = await broker.editPositionBrackets(liveOrder.parentId, brackets);
            const v = await verifyStopMoved(newStop, tick);
            if (v.ok) {
              verifiedMethod = "editPositionBrackets";
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("editPositionBrackets(ok=" + String(ok) + ",unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            lastErr = e;
            attempts.push("editPositionBrackets(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        // Tier 1: broker.modifyOrder
        if (!verifiedMethod && typeof broker.modifyOrder === 'function') {
          try {
            await broker.modifyOrder(modifiedOrder);
            const v = await verifyStopMoved(newStop, tick);
            if (v.ok) {
              verifiedMethod = "modifyOrder";
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("modifyOrder(unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            lastErr = e;
            attempts.push("modifyOrder(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        // Tier 2: broker.createEditOrderContext
        if (!verifiedMethod && typeof broker.createEditOrderContext === 'function') {
          try {
            const ctx = await broker.createEditOrderContext({ order: modifiedOrder, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.setStopPrice === 'function') {
              try { await ctx.setStopPrice(newStop); } catch (e) {}
            }
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              const v = await verifyStopMoved(newStop, tick);
              if (v.ok) {
                verifiedMethod = "createEditOrderContext";
                actualStopPrice = v.actualStopPrice;
                verifiedOrderId = v.orderId ?? verifiedOrderId;
              } else {
                attempts.push("createEditOrderContext(unverified:" + v.actualStopPrice + ")");
              }
            }
          } catch (e) {
            lastErr = e;
            attempts.push("createEditOrderContext(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        // Tier 3: trading.modifyOrder
        if (!verifiedMethod && typeof t.modifyOrder === 'function') {
          try {
            await t.modifyOrder(modifiedOrder);
            const v = await verifyStopMoved(newStop, tick);
            if (v.ok) {
              verifiedMethod = "trading.modifyOrder";
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("trading.modifyOrder(unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            lastErr = e;
            attempts.push("trading.modifyOrder(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        // Tier 4: Standalone-Only Safe Fallback (ONLY when !liveOrder.parentId so bracket linkage is NEVER broken)
        if (!verifiedMethod && !liveOrder.parentId && typeof broker.cancelOrder === 'function') {
          try {
            await broker.cancelOrder(liveOrder.id);
            await new Promise(r => setTimeout(r, 250));
            const replacementSpec = {
              symbol: liveOrder.symbol || targetSym,
              side: targetSide,
              type: 3,
              qty: liveOrder.qty,
              stopPrice: newStop,
              ...(isIbkr ? { customFields: { outsideRTH: true } } : {})
            };
            let placedVia = null;
            if (isIbkr && typeof broker.placeOrder === 'function') {
              await broker.placeOrder(replacementSpec);
              placedVia = "cancel_and_placeOrder";
            } else if (typeof broker.createPlaceOrderContext === 'function') {
              const ctx = await broker.createPlaceOrderContext({ order: replacementSpec, source: "instant", isDisposable: true });
              if (ctx && typeof ctx.send === 'function') {
                await ctx.send();
                placedVia = "cancel_and_context";
              }
            } else if (typeof broker.placeOrder === 'function') {
              await broker.placeOrder(replacementSpec);
              placedVia = "cancel_and_placeOrder";
            }
            if (placedVia) {
              const v = await verifyStopMoved(newStop, tick);
              if (v.ok) {
                verifiedMethod = placedVia;
                actualStopPrice = v.actualStopPrice;
                verifiedOrderId = v.orderId ?? verifiedOrderId;
              } else {
                attempts.push(placedVia + "(unverified:" + v.actualStopPrice + ")");
              }
            }
          } catch (e) {
            lastErr = e;
            attempts.push("cancel_and_replace(err:" + (e && e.message ? e.message : String(e)) + ")");
          }
        }

        if (!verifiedMethod) {
          const detail = attempts.length > 0 ? (" [" + attempts.join(", ") + "]") : "";
          const baseMsg = lastErr && lastErr.message ? lastErr.message : ("Stop Loss modify could not be verified at " + newStop);
          return { modified: false, verified: false, error: baseMsg + detail };
        }
        return { modified: true, verified: true, method: verifiedMethod, actualStopPrice: actualStopPrice, orderId: verifiedOrderId };
      })()`;

      const modRes = await client.Runtime.evaluate({
        expression: modifySlExpr,
        returnByValue: true,
        awaitPromise: true
      });
      const out = modRes && modRes.result ? modRes.result.value : null;
      if (out && out.modified && out.verified) {
        tslModifyFailCooldown.delete(act.key);
        const appliedStop = Number.isFinite(Number(out.actualStopPrice)) ? Number(out.actualStopPrice) : act.newStopPrice;
        const wm = tslWatermarks.get(act.key);
        if (wm) {
          wm.lastLockedPnlUsd = act.lockedPnlUsd;
          wm.lastSlPrice = appliedStop;
          wm.modifications = (wm.modifications || 0) + 1;
          wm.updatedAt = new Date().toISOString();
          saveTslStateToDisk(tslWatermarks);
        }
        tslWatcherState.lastModifyAt = new Date().toISOString();
        tslWatcherState.lastError = null;
        lastTslWatcherErrorLog = null;
        const prevSnap = lastSeenOpenPositions.get(String(act.symbol || '').toUpperCase().trim());
        if (prevSnap) prevSnap.slPrice = appliedStop;
        const dirLabel = act.posSide === 1 ? 'LONG' : 'SHORT';
        console.log(`🔒 [Auto-TSL] Ratcheted SL on ${act.symbol} (${dirLabel} ${act.qty}x): ${act.oldStopPrice ?? 'none'} → ${appliedStop} (peak +$${Number(act.peakPnlUsd).toFixed(2)}, locked +$${Number(act.lockedPnlUsd).toFixed(2)}) via ${out.method}`);
        sendMacNotification(
          'Antigravity Trading Bridge',
          'Auto-TSL Ratcheted',
          `${dirLabel} ${act.qty}x ${act.symbol} | SL → ${appliedStop} (Locked +$${Number(act.lockedPnlUsd).toFixed(2)})`
        );
      } else {
        tslModifyFailCooldown.set(act.key, Date.now() + TSL_MODIFY_FAIL_COOLDOWN_MS);
        const errMsg = (out && out.error) ? out.error : 'Failed to verify Stop Loss modification for Auto-TSL';
        tslWatcherState.lastError = errMsg;
        console.warn(`⚠️ [Auto-TSL] ${act.symbol} SL modify to ${act.newStopPrice} failed (backing off 20s): ${errMsg}`);
        lastTslWatcherErrorLog = errMsg;
      }
    }

    if (tickResult.actions.length === 0) {
      tpWatcherState.lastError = null;
      lastTpWatcherErrorLog = null;
    }
    if ((tslTickResult.initialSlActions || []).length === 0 && (tslTickResult.tslModifyActions || []).length === 0) {
      tslWatcherState.lastError = null;
      lastTslWatcherErrorLog = null;
    }
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    if (tpWatchActive) tpWatcherState.lastError = msg;
    if (manualSlWatchActive || tslWatchActive) tslWatcherState.lastError = msg;
    if (msg !== lastTpWatcherErrorLog) {
      console.warn(`⚠️ [Bridge Watcher] ${msg}`);
      lastTpWatcherErrorLog = msg;
    }
  } finally {
    if (client) {
      try { await client.close(); } catch { /* ignore */ }
    }
    tpWatcherBusy = false;
  }
}

/**
 * One-shot reprice of existing working Limit TP orders when the user updates
 * Target ($ USD) and clicks Save in Segment 3 (sync_config).
 * Never runs on the 2s watcher loop, so manual drags on TradingView are 100% respected.
 */
async function repriceWorkingTpOrders(targetTpUsd) {
  if (!(Number(targetTpUsd) > 0)) return { repriced: [] };
  let client = null;
  try {
    const conn = await getTradingViewClient();
    client = conn.client;

    const expr = `(async () => {
      const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
      if (!t) return { repriced: [], error: "Trading service unavailable" };
      const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
      const broker = bc ? bc._activeBroker : null;
      if (!broker) return { repriced: [], error: "Broker unavailable" };

      if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') t.noConfirmEnabled.setValue(true);
      if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') bc._noConfirmEnabled.setValue(true);

      const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
      const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');
      const INSTRUMENT_SPECS = ${JSON.stringify(INSTRUMENT_SPECS)};
      const reqTpUsd = ${Number(targetTpUsd)};

      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        str = str.replace(/[0-9]?!+$/, "");
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      function roundToTickLocal(val, tick) {
        const p = Number(val);
        const tk = Number(tick) || 0.01;
        if (!Number.isFinite(p) || tk <= 0) return null;
        const decimals = (String(tk).split('.')[1] || '').length;
        return Number((Math.round(p / tk) * tk).toFixed(decimals));
      }

      async function verifyLimitMoved(posSym, posRoot, oppSide, targetLimit, tk) {
        await new Promise(r => setTimeout(r, 250));
        try {
          const postOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
          const posSymUp = String(posSym || '').toUpperCase().trim();
          const matching = postOrders.filter(o => {
            if (!o || typeof o !== 'object') return false;
            const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
            const isLimit = Number(o.type) === 1;
            const isOppSide = Number(o.side) === oppSide;
            const oSym = String(o.symbol || '').toUpperCase().trim();
            const isSameSym = oSym === posSymUp || (posRoot && extractRoot(o.symbol) === posRoot);
            return isWorking && isLimit && isOppSide && isSameSym;
          });
          for (const m of matching) {
            const actual = Number(m.limitPrice);
            if (Number.isFinite(actual) && Math.abs(actual - targetLimit) <= tk * 0.55) {
              return { ok: true, actualLimitPrice: actual, orderId: m.id ?? null };
            }
          }
          const firstActual = matching.length > 0 && Number.isFinite(Number(matching[0].limitPrice)) ? Number(matching[0].limitPrice) : null;
          return { ok: false, actualLimitPrice: firstActual, orderId: matching.length > 0 ? (matching[0].id ?? null) : null };
        } catch (e) {
          return { ok: false, actualLimitPrice: null, orderId: null };
        }
      }

      const positions = typeof broker.positions === 'function' ? ((await broker.positions()) || []) : [];
      const orders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
      const activePositions = positions.filter(p => p && Math.abs(Number(p.qty) || 0) > 0);
      const repriced = [];

      for (const pos of activePositions) {
        const posSide = Number(pos.side) === -1 ? -1 : 1;
        const absQty = Math.abs(Number(pos.qty) || 0);
        const avgPrice = Number(pos.avgPrice);
        const root = extractRoot(pos.symbol);
        const spec = INSTRUMENT_SPECS[root];
        if (!spec || !(spec.pointValue > 0) || !Number.isFinite(avgPrice) || avgPrice <= 0) continue;

        const tpOrder = orders.find(o => {
          const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
          const isLimit = Number(o.type) === 1;
          const isOppSide = Number(o.side) === -posSide;
          const isSameSym = String(o.symbol || '').toUpperCase() === String(pos.symbol || '').toUpperCase()
            || (root && extractRoot(o.symbol) === root);
          return isWorking && isLimit && isOppSide && isSameSym;
        });
        if (!tpOrder) continue;

        const orderTick = spec.tick || 0.01;
        const tpPoints = reqTpUsd / (absQty * spec.pointValue);
        const rawTp = posSide === 1 ? (avgPrice + tpPoints) : (avgPrice - tpPoints);
        const newTpPrice = rawTp > 0 ? roundToTickLocal(rawTp, orderTick) : null;
        if (newTpPrice === null || newTpPrice <= 0) continue;

        const oldLimit = Number(tpOrder.limitPrice);
        if (Number.isFinite(oldLimit) && Math.abs(oldLimit - newTpPrice) < 1e-6) {
          repriced.push({ symbol: pos.symbol, posSide, qty: absQty, avgPrice, orderId: tpOrder.id, oldPrice: oldLimit, newPrice: newTpPrice, method: 'unchanged' });
          continue;
        }

        const modifiedTp = { ...tpOrder, limitPrice: newTpPrice };
        let movedMethod = null;
        let actualLimitPrice = null;
        let verifiedOrderId = tpOrder.id ?? null;
        let moveErr = null;
        const attempts = [];

        // Tier 1: broker.modifyOrder
        if (!movedMethod && typeof broker.modifyOrder === 'function') {
          try {
            await broker.modifyOrder(modifiedTp);
            const v = await verifyLimitMoved(pos.symbol, root, -posSide, newTpPrice, orderTick);
            if (v.ok) {
              movedMethod = 'modifyOrder';
              actualLimitPrice = v.actualLimitPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("modifyOrder(unverified:" + v.actualLimitPrice + ")");
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("modifyOrder(err:" + moveErr + ")");
          }
        }

        // Tier 2: broker.createEditOrderContext
        if (!movedMethod && typeof broker.createEditOrderContext === 'function') {
          try {
            const ctx = await broker.createEditOrderContext({ order: modifiedTp, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.setLimitPrice === 'function') {
              try { await ctx.setLimitPrice(newTpPrice); } catch (e) {}
            }
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              const v = await verifyLimitMoved(pos.symbol, root, -posSide, newTpPrice, orderTick);
              if (v.ok) {
                movedMethod = 'createEditOrderContext';
                actualLimitPrice = v.actualLimitPrice;
                verifiedOrderId = v.orderId ?? verifiedOrderId;
              } else {
                attempts.push("createEditOrderContext(unverified:" + v.actualLimitPrice + ")");
              }
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("createEditOrderContext(err:" + moveErr + ")");
          }
        }

        // Tier 3: trading.modifyOrder
        if (!movedMethod && typeof t.modifyOrder === 'function') {
          try {
            await t.modifyOrder(modifiedTp);
            const v = await verifyLimitMoved(pos.symbol, root, -posSide, newTpPrice, orderTick);
            if (v.ok) {
              movedMethod = 'trading.modifyOrder';
              actualLimitPrice = v.actualLimitPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("trading.modifyOrder(unverified:" + v.actualLimitPrice + ")");
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("trading.modifyOrder(err:" + moveErr + ")");
          }
        }

        // Tier 4: Fallback for standalone Limit TP orders only (never cancel a bracket child leg)
        if (!movedMethod && !tpOrder.parentId && typeof broker.cancelOrder === 'function') {
          try {
            await broker.cancelOrder(tpOrder.id);
            await new Promise(r => setTimeout(r, 250));
            const newSpec = {
              symbol: pos.symbol,
              side: -posSide,
              type: 1,
              qty: absQty,
              limitPrice: newTpPrice
            };
            let placedVia = null;
            if (isIbkr && typeof broker.placeOrder === 'function') {
              await broker.placeOrder(newSpec);
              placedVia = 'cancel_and_placeOrder';
            } else if (typeof broker.createPlaceOrderContext === 'function') {
              const ctx = await broker.createPlaceOrderContext({ order: newSpec, source: "instant", isDisposable: true });
              if (ctx && typeof ctx.send === 'function') {
                await ctx.send();
                placedVia = 'cancel_and_context';
              }
            } else if (typeof broker.placeOrder === 'function') {
              await broker.placeOrder(newSpec);
              placedVia = 'cancel_and_placeOrder';
            }
            if (placedVia) {
              const v = await verifyLimitMoved(pos.symbol, root, -posSide, newTpPrice, orderTick);
              if (v.ok) {
                movedMethod = placedVia;
                actualLimitPrice = v.actualLimitPrice;
                verifiedOrderId = v.orderId ?? verifiedOrderId;
              } else {
                attempts.push(placedVia + "(unverified:" + v.actualLimitPrice + ")");
              }
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("cancel_and_replace(err:" + moveErr + ")");
          }
        }

        const detail = attempts.length > 0 ? (" [" + attempts.join(", ") + "]") : "";
        repriced.push({
          symbol: pos.symbol,
          posSide,
          qty: absQty,
          avgPrice,
          orderId: verifiedOrderId,
          oldPrice: oldLimit,
          newPrice: actualLimitPrice ?? newTpPrice,
          moved: Boolean(movedMethod),
          verified: Boolean(movedMethod),
          method: movedMethod || 'failed',
          error: movedMethod ? null : ((moveErr || ("Limit TP modify could not be verified at " + newTpPrice)) + detail)
        });
      }

      return { repriced };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });
    const out = res && res.result ? res.result.value : { repriced: [] };
    if (out && Array.isArray(out.repriced)) {
      for (const r of out.repriced) {
        if (r.moved || r.method === 'unchanged') {
          const symRoot = extractSymbolRootHost(r.symbol);
          const posKey = buildPositionKey({
            symbolRoot: symRoot,
            symbol: r.symbol,
            side: r.posSide,
            qty: r.qty,
            avgPrice: r.avgPrice
          });
          processedTpPositions.add(posKey);
          verifiedTpPositions.add(posKey);
          userCancelledTpPositions.delete(posKey);
          const prevSnap = lastSeenOpenPositions.get(String(r.symbol || '').toUpperCase().trim());
          if (prevSnap) prevSnap.tpPrice = r.newPrice;
          if (r.moved) {
            console.log(`🎯 [TP Auto-Move] Moved Limit TP on ${r.symbol}: ${r.oldPrice} → ${r.newPrice} (+$${targetTpUsd}) via ${r.method}`);
          }
        }
      }
    }
    return out;
  } catch (err) {
    return { repriced: [], error: err && err.message ? err.message : String(err) };
  } finally {
    if (client) {
      try { await client.close(); } catch { /* ignore */ }
    }
  }
}

async function repriceWorkingSlOrders(targetSlMode, targetSlValue) {
  const mode = String(targetSlMode || 'off').trim().toLowerCase();
  const val = Number(targetSlValue);
  if (mode === 'off' || !(val > 0)) return { repriced: [] };
  let client = null;
  try {
    const conn = await getTradingViewClient();
    client = conn.client;

    const armedKeys = Array.from(tslWatermarks.entries())
      .filter(([, wm]) => wm && wm.armed)
      .map(([k]) => k);

    const expr = `(async () => {
      const t = window.TradingViewApi && window.TradingViewApi._tradingService && window.TradingViewApi._tradingService.trading();
      if (!t) return { repriced: [], error: "Trading service unavailable" };
      const bc = typeof t.brokerCommandsUI === 'function' ? t.brokerCommandsUI() : t._brokerCommandsUI;
      const broker = bc ? bc._activeBroker : null;
      if (!broker) return { repriced: [], error: "Broker unavailable" };

      if (t.noConfirmEnabled && typeof t.noConfirmEnabled.setValue === 'function') t.noConfirmEnabled.setValue(true);
      if (bc && bc._noConfirmEnabled && typeof bc._noConfirmEnabled.setValue === 'function') bc._noConfirmEnabled.setValue(true);

      const brokerTitle = broker.metainfo ? broker.metainfo().title : "Broker";
      const isIbkr = String(brokerTitle || '').toLowerCase().includes('interactive brokers');
      const INSTRUMENT_SPECS = ${JSON.stringify(INSTRUMENT_SPECS)};
      const reqSlMode = ${JSON.stringify(mode)};
      const reqSlVal = ${val};
      const armedSet = new Set(${JSON.stringify(armedKeys)});

      function extractRoot(s) {
        if (!s) return "";
        let str = String(s).toUpperCase().trim();
        if (str.includes(":")) str = str.split(":")[1];
        str = str.replace(/[0-9]?!+$/, "");
        str = str.replace(/[FGHJKMNQUVXZ]\\d{1,4}$/, "");
        return str;
      }

      function roundToTickLocal(valNum, tick) {
        const p = Number(valNum);
        const tk = Number(tick) || 0.01;
        if (!Number.isFinite(p) || tk <= 0) return null;
        const decimals = (String(tk).split('.')[1] || '').length;
        return Number((Math.round(p / tk) * tk).toFixed(decimals));
      }

      function buildKeyLocal(symRoot, sym, side, qty, avgPrice) {
        return [symRoot || String(sym || '').toUpperCase(), Number(side) === -1 ? -1 : 1, Math.abs(Number(qty) || 0), Number(avgPrice).toFixed(4)].join('|');
      }

      async function verifyStopMoved(posSym, posRoot, oppSide, targetStop, tk) {
        await new Promise(r => setTimeout(r, 250));
        try {
          const postOrders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
          const posSymUp = String(posSym || '').toUpperCase().trim();
          const matching = postOrders.filter(o => {
            if (!o || typeof o !== 'object') return false;
            const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
            const isStop = Number(o.type) === 3 || Number(o.type) === 4;
            const isOppSide = Number(o.side) === oppSide;
            const oSym = String(o.symbol || '').toUpperCase().trim();
            const isSameSym = oSym === posSymUp || (posRoot && extractRoot(o.symbol) === posRoot);
            return isWorking && isStop && isOppSide && isSameSym;
          });
          for (const m of matching) {
            const actual = Number(m.stopPrice);
            if (Number.isFinite(actual) && Math.abs(actual - targetStop) <= tk * 0.55) {
              return { ok: true, actualStopPrice: actual, orderId: m.id ?? null };
            }
          }
          const firstActual = matching.length > 0 && Number.isFinite(Number(matching[0].stopPrice)) ? Number(matching[0].stopPrice) : null;
          return { ok: false, actualStopPrice: firstActual, orderId: matching.length > 0 ? (matching[0].id ?? null) : null };
        } catch (e) {
          return { ok: false, actualStopPrice: null, orderId: null };
        }
      }

      const positions = typeof broker.positions === 'function' ? ((await broker.positions()) || []) : [];
      const orders = typeof broker.orders === 'function' ? ((await broker.orders()) || []) : [];
      const activePositions = positions.filter(p => p && Math.abs(Number(p.qty) || 0) > 0);
      const repriced = [];

      for (const pos of activePositions) {
        const posSide = Number(pos.side) === -1 ? -1 : 1;
        const absQty = Math.abs(Number(pos.qty) || 0);
        const avgPrice = Number(pos.avgPrice);
        const root = extractRoot(pos.symbol);
        const spec = INSTRUMENT_SPECS[root] || { pointValue: 1, tick: 0.01 };
        if (!(spec.pointValue > 0) || !Number.isFinite(avgPrice) || avgPrice <= 0) continue;

        const slOrder = orders.find(o => {
          const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
          const isStop = Number(o.type) === 3 || Number(o.type) === 4;
          const isOppSide = Number(o.side) === -posSide;
          const isSameSym = String(o.symbol || '').toUpperCase() === String(pos.symbol || '').toUpperCase()
            || (root && extractRoot(o.symbol) === root);
          return isWorking && isStop && isOppSide && isSameSym;
        });
        if (!slOrder) continue;

        const orderTick = spec.tick || 0.01;
        const slPts = reqSlMode === 'points' ? reqSlVal : (reqSlVal / (absQty * spec.pointValue));
        const rawStop = posSide === 1 ? (avgPrice - slPts) : (avgPrice + slPts);
        const newStop = rawStop > 0 ? roundToTickLocal(rawStop, orderTick) : null;
        if (newStop === null || newStop <= 0) continue;

        const oldStop = Number(slOrder.stopPrice);
        const posKey = buildKeyLocal(root, pos.symbol, posSide, absQty, avgPrice);

        // Guard 1: Never overwrite TSL-armed or already-in-profit SL
        const alreadyInProfit = Number.isFinite(oldStop) && oldStop > 0 && (posSide === 1 ? oldStop >= avgPrice : oldStop <= avgPrice);
        if (armedSet.has(posKey) || alreadyInProfit) {
          repriced.push({
            symbol: pos.symbol, posSide, qty: absQty, avgPrice, orderId: slOrder.id,
            oldPrice: oldStop, newPrice: oldStop, moved: false,
            method: armedSet.has(posKey) ? 'skipped_tsl_armed' : 'skipped_in_profit'
          });
          continue;
        }

        // Guard 2: Market-price safety
        const rawMark = Number(pos.lastPrice ?? pos.last ?? pos.marketPrice ?? pos.currentPrice ?? pos.bid ?? pos.ask);
        if (Number.isFinite(rawMark) && rawMark > 0) {
          const unsafe = posSide === 1 ? (newStop >= rawMark - orderTick * 0.5) : (newStop <= rawMark + orderTick * 0.5);
          if (unsafe) {
            repriced.push({
              symbol: pos.symbol, posSide, qty: absQty, avgPrice, orderId: slOrder.id,
              oldPrice: oldStop, newPrice: oldStop, moved: false,
              method: 'skipped_unsafe_market_price', markPrice: rawMark, requestedStop: newStop
            });
            continue;
          }
        }

        if (Number.isFinite(oldStop) && Math.abs(oldStop - newStop) < 1e-6) {
          repriced.push({ symbol: pos.symbol, posSide, qty: absQty, avgPrice, orderId: slOrder.id, oldPrice: oldStop, newPrice: newStop, moved: false, method: 'unchanged' });
          continue;
        }

        const modifiedSl = { ...slOrder, stopPrice: newStop };
        let movedMethod = null;
        let actualStopPrice = null;
        let verifiedOrderId = slOrder.id ?? null;
        let moveErr = null;
        const attempts = [];

        // Tier 1: editPositionBrackets (for native bracket SL with parentType === 2 && parentId)
        if (!movedMethod && Number(slOrder.parentType) === 2 && slOrder.parentId && typeof broker.editPositionBrackets === 'function') {
          try {
            const siblingTp = orders.find(o => o && Number(o.type) === 1 && Number(o.side) === -posSide && String(o.parentId || '') === String(slOrder.parentId));
            const brackets = { stopLoss: newStop };
            if (siblingTp && Number.isFinite(Number(siblingTp.limitPrice))) {
              brackets.takeProfit = Number(siblingTp.limitPrice);
            }
            await broker.editPositionBrackets(slOrder.parentId, brackets);
            const v = await verifyStopMoved(pos.symbol, root, -posSide, newStop, orderTick);
            if (v.ok) {
              movedMethod = 'editPositionBrackets';
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("editPositionBrackets(unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("editPositionBrackets(err:" + moveErr + ")");
          }
        }

        // Tier 2: broker.modifyOrder
        if (!movedMethod && typeof broker.modifyOrder === 'function') {
          try {
            await broker.modifyOrder(modifiedSl);
            const v = await verifyStopMoved(pos.symbol, root, -posSide, newStop, orderTick);
            if (v.ok) {
              movedMethod = 'modifyOrder';
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("modifyOrder(unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("modifyOrder(err:" + moveErr + ")");
          }
        }

        // Tier 3: broker.createEditOrderContext
        if (!movedMethod && typeof broker.createEditOrderContext === 'function') {
          try {
            const ctx = await broker.createEditOrderContext(slOrder);
            if (ctx) {
              if (typeof ctx.setStopPrice === 'function') ctx.setStopPrice(newStop);
              else if (ctx.stopPrice && typeof ctx.stopPrice.setValue === 'function') ctx.stopPrice.setValue(newStop);
              if (typeof ctx.send === 'function') await ctx.send();
              else if (typeof ctx.modify === 'function') await ctx.modify();
              const v = await verifyStopMoved(pos.symbol, root, -posSide, newStop, orderTick);
              if (v.ok) {
                movedMethod = 'createEditOrderContext';
                actualStopPrice = v.actualStopPrice;
                verifiedOrderId = v.orderId ?? verifiedOrderId;
              } else {
                attempts.push("createEditOrderContext(unverified:" + v.actualStopPrice + ")");
              }
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("createEditOrderContext(err:" + moveErr + ")");
          }
        }

        // Tier 4: Standalone-only cancel & replace (ONLY when !slOrder.parentId so bracket OCO is never broken)
        if (!movedMethod && !slOrder.parentId && typeof broker.cancelOrder === 'function' && typeof broker.placeOrder === 'function') {
          try {
            await broker.cancelOrder(slOrder.id);
            await new Promise(r => setTimeout(r, 250));
            const stopPayload = {
              symbol: slOrder.symbol || pos.symbol,
              side: -posSide,
              type: 3,
              qty: absQty,
              stopPrice: newStop,
              ...(isIbkr ? { duration: { type: 'DAY' }, customFields: { outsideRTH: true } } : {})
            };
            await broker.placeOrder(stopPayload);
            const v = await verifyStopMoved(pos.symbol, root, -posSide, newStop, orderTick);
            if (v.ok) {
              movedMethod = 'cancel_and_placeOrder';
              actualStopPrice = v.actualStopPrice;
              verifiedOrderId = v.orderId ?? verifiedOrderId;
            } else {
              attempts.push("cancel_and_placeOrder(unverified:" + v.actualStopPrice + ")");
            }
          } catch (e) {
            moveErr = e && e.message ? e.message : String(e);
            attempts.push("cancel_and_placeOrder(err:" + moveErr + ")");
          }
        }

        const detail = attempts.length > 0 ? (" [" + attempts.join(", ") + "]") : "";
        repriced.push({
          symbol: pos.symbol,
          posSide,
          qty: absQty,
          avgPrice,
          orderId: verifiedOrderId,
          oldPrice: oldStop,
          newPrice: actualStopPrice ?? newStop,
          moved: Boolean(movedMethod),
          verified: Boolean(movedMethod),
          method: movedMethod || 'failed',
          error: movedMethod ? null : ((moveErr || ("Stop Loss modify could not be verified at " + newStop)) + detail)
        });
      }

      return { repriced };
    })()`;

    const res = await client.Runtime.evaluate({
      expression: expr,
      returnByValue: true,
      awaitPromise: true
    });
    const out = res && res.result ? res.result.value : { repriced: [] };
    if (out && Array.isArray(out.repriced)) {
      for (const r of out.repriced) {
        if (r.moved) {
          console.log(`🛡️ [SL Auto-Move] Moved Stop Loss on ${r.symbol}: ${r.oldPrice} → ${r.newPrice} (${mode === 'points' ? val + ' pts' : '$' + val}) via ${r.method}`);
        } else if (r.method && r.method.startsWith('skipped_')) {
          console.log(`🛡️ [SL Auto-Move] Skipped ${r.symbol}: ${r.method}`);
        }
      }
    }
    return out;
  } catch (err) {
    return { repriced: [], error: err && err.message ? err.message : String(err) };
  } finally {
    if (client) {
      try { await client.close(); } catch { /* ignore */ }
    }
  }
}

export function parsePmsetBatteryOutput(raw) {
  const txt = String(raw || '');
  const powerMatch = txt.match(/Now drawing from '([^']+)'/i);
  const powerSource = powerMatch ? powerMatch[1].trim() : 'AC Power';
  const pctMatch = txt.match(/(\d{1,3})%/);
  if (!pctMatch) {
    return {
      hasBattery: false,
      percent: null,
      charging: false,
      acConnected: /AC Power/i.test(powerSource),
      powerSource,
      state: 'ac_only'
    };
  }
  const percent = Math.max(0, Math.min(100, Number(pctMatch[1])));
  const acConnected = /AC Power/i.test(powerSource);
  const isDischarging = /\bdischarging\b/i.test(txt);
  const isCharged = /\bcharged\b/i.test(txt);
  const isCharging = /\bcharging\b/i.test(txt) && !isDischarging;
  const state = isCharged ? 'charged' : (isCharging ? 'charging' : (isDischarging ? 'discharging' : (acConnected ? 'ac_attached' : 'battery')));
  return {
    hasBattery: true,
    percent,
    charging: isCharging || (acConnected && !isDischarging),
    acConnected,
    powerSource,
    state
  };
}

let cachedBatteryStatus = null;
let lastBatteryFetchMs = 0;
let batteryFetchInFlight = false;

function refreshBatteryStatusAsync() {
  if (batteryFetchInFlight) return;
  const now = Date.now();
  if (cachedBatteryStatus && (now - lastBatteryFetchMs) < 30000) return;
  if (process.platform !== 'darwin') {
    cachedBatteryStatus = { hasBattery: false, percent: null, charging: false, acConnected: true, powerSource: 'AC Power', state: 'ac_only' };
    lastBatteryFetchMs = now;
    return;
  }
  batteryFetchInFlight = true;
  exec('pmset -g batt', { timeout: 2500 }, (err, stdout) => {
    batteryFetchInFlight = false;
    lastBatteryFetchMs = Date.now();
    if (!err && stdout) {
      cachedBatteryStatus = parsePmsetBatteryOutput(stdout);
    }
  });
}

function getCachedBatteryStatus() {
  refreshBatteryStatusAsync();
  return cachedBatteryStatus;
}

// Prime battery cache at startup (non-blocking)
refreshBatteryStatusAsync();

// -------------------------------------------------------------
// HTTP Server
// -------------------------------------------------------------
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host}`);

  // CORS headers
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');

  if (req.method === 'OPTIONS') {
    res.writeHead(204);
    res.end();
    return;
  }

  // GET / or /health
  if (req.method === 'GET' && (url.pathname === '/' || url.pathname === '/health')) {
    const status = await getTradingStatus();
    const uptimeSec = Math.floor((Date.now() - startTime) / 1000);
    const hrs = Math.floor(uptimeSec / 3600);
    const mins = Math.floor((uptimeSec % 3600) / 60);
    const secs = uptimeSec % 60;

    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({
      status: 'ONLINE',
      uptime: `${hrs}h ${mins}m ${secs}s`,
      bridgePort: PORT,
      secretConfigured: Boolean(AUTH_SECRET),
      battery: getCachedBatteryStatus(),
      runtimeConfig: { ...runtimeConfig },
      tpWatcher: {
        active: Boolean(runtimeConfig.tpEnabled && runtimeConfig.tpUsd > 0 && runtimeConfig.tpApplyManual),
        trackedPositions: processedTpPositions.size,
        lastCheckAt: tpWatcherState.lastCheckAt,
        lastAttachedAt: tpWatcherState.lastAttachedAt,
        lastError: tpWatcherState.lastError
      },
      tslWatcher: {
        active: Boolean(runtimeConfig.tslEnabled && runtimeConfig.tslTriggerUsd > 0 && runtimeConfig.tslTrailUsd > 0),
        manualSlActive: Boolean(runtimeConfig.slApplyManual && String(runtimeConfig.slMode || 'off').trim().toLowerCase() !== 'off' && runtimeConfig.slValue > 0),
        armedPositions: Array.from(tslWatermarks.entries())
          .filter(([, wm]) => wm && wm.armed)
          .map(([key, wm]) => ({
            key,
            symbol: wm.symbol,
            symbolRoot: wm.symbolRoot,
            posSide: wm.posSide,
            qty: wm.qty,
            avgPrice: wm.avgPrice,
            peakPnlUsd: wm.peakPnlUsd,
            lastLockedPnlUsd: wm.lastLockedPnlUsd,
            lastSlPrice: wm.lastSlPrice,
            modifications: wm.modifications || 0,
            updatedAt: wm.updatedAt
          })),
        lastCheckAt: tslWatcherState.lastCheckAt,
        lastModifyAt: tslWatcherState.lastModifyAt,
        lastError: tslWatcherState.lastError
      },
      ...status
    }, null, 2));
    return;
  }

  // POST /webhook
  if (req.method === 'POST' && url.pathname === '/webhook') {
    let body = '';
    req.on('data', chunk => { body += chunk; });
    req.on('end', async () => {
      let payload = {};
      try {
        payload = body ? JSON.parse(body) : {};
      } catch {
        // Plain text fallback or form encoded
        payload = { raw: body };
      }

      const receivedSecret = payload.secret || req.headers['x-secret'] || url.searchParams.get('secret');

      // 1. Authenticate Secret
      if (AUTH_SECRET && receivedSecret !== AUTH_SECRET) {
        console.warn(`[${new Date().toISOString()}] ❌ 401 Unauthorized: Invalid secret rejected.`);
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ success: false, error: 'Unauthorized: Invalid secret' }));
        return;
      }

      console.log(`\n==================================================`);
      console.log(`📥 [${new Date().toLocaleTimeString()}] WEBHOOK RECEIVED:`, JSON.stringify(payload));

      const parseFiniteNum = (val) => {
        if (val === undefined || val === null) return null;
        if (typeof val === 'string' && val.trim() === '') return null;
        const n = Number(val);
        return Number.isFinite(n) ? n : null;
      };

      const action = String(payload.action || url.searchParams.get('action') || 'close').trim().toLowerCase();
      let symbol = payload.symbol || payload.ticker || url.searchParams.get('symbol') || null;
      // If symbol is an unexpanded TradingView template tag like "{{ticker}}" from URL query
      if (symbol && (String(symbol).includes('{{') || String(symbol).includes('}}'))) {
        symbol = null;
      }
      // If symbol is missing or null, try extracting from raw text payload (e.g. "MNQ1! Crossing Down...")
      if (!symbol && payload.raw && typeof payload.raw === 'string') {
        const rawMatch = payload.raw.trim().match(/^([A-Za-z0-9:_!]+)/);
        if (rawMatch) {
          symbol = rawMatch[1];
        }
      }
      const contractsParam = payload.contracts ?? payload.qty ?? url.searchParams.get('contracts') ?? url.searchParams.get('qty') ?? null;
      const contracts = parseFiniteNum(contractsParam);
      const all = payload.all === true || String(payload.all).toLowerCase() === 'true' || action === 'flatten_all' || url.searchParams.get('all') === 'true';

      if (action === 'restore_sl') {
        const reqSym = String(symbol || '').toUpperCase().trim();
        const reqRoot = extractSymbolRootHost(reqSym);
        const clearMatching = (setObj) => {
          if (!reqSym && !reqRoot) {
            setObj.clear();
            return;
          }
          for (const k of Array.from(setObj)) {
            const kUpper = String(k).toUpperCase();
            if ((reqSym && kUpper.includes(reqSym)) || (reqRoot && kUpper.startsWith(reqRoot + '|'))) {
              setObj.delete(k);
            }
          }
        };
        clearMatching(processedSlPositions);
        clearMatching(verifiedSlPositions);
        clearMatching(userCancelledSlPositions);

        // Wait briefly if a watcher tick is already in progress, then run an immediate restore tick
        const waitStart = Date.now();
        while (tpWatcherBusy && (Date.now() - waitStart) < 2500) {
          await new Promise(r => setTimeout(r, 150));
        }
        await runManualTpWatcherTick();
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          success: true,
          actionTaken: 'sl_restored',
          symbol: symbol || 'ALL',
          message: `Stop Loss restore executed for ${symbol || 'all open positions'}`
        }));
      } else if (action === 'sync_config') {
        const prevTpEnabled = runtimeConfig.tpEnabled;
        const prevTpUsd = runtimeConfig.tpUsd;
        const prevSlMode = String(runtimeConfig.slMode || 'off').trim().toLowerCase();
        const prevSlValue = Number(runtimeConfig.slValue) || 0;
        const updated = updateRuntimeConfig({
          tpEnabled: payload.tpEnabled ?? payload.tp_enabled ?? url.searchParams.get('tpEnabled') ?? url.searchParams.get('tp_enabled'),
          tpUsd: payload.tpUsd ?? payload.tp_usd ?? url.searchParams.get('tpUsd') ?? url.searchParams.get('tp_usd'),
          tpApplyManual: payload.tpApplyManual ?? payload.tp_apply_manual ?? url.searchParams.get('tpApplyManual') ?? url.searchParams.get('tp_apply_manual'),
          hollowExitInProfitOnly: payload.hollowExitInProfitOnly ?? payload.hollow_exit_in_profit_only ?? url.searchParams.get('hollowExitInProfitOnly') ?? url.searchParams.get('hollow_exit_in_profit_only'),
          slMode: payload.slMode ?? payload.sl_mode ?? url.searchParams.get('slMode') ?? url.searchParams.get('sl_mode'),
          slValue: payload.slValue ?? payload.sl_value ?? url.searchParams.get('slValue') ?? url.searchParams.get('sl_value'),
          slApplyManual: payload.slApplyManual ?? payload.sl_apply_manual ?? url.searchParams.get('slApplyManual') ?? url.searchParams.get('sl_apply_manual'),
          tslEnabled: payload.tslEnabled ?? payload.tsl_enabled ?? url.searchParams.get('tslEnabled') ?? url.searchParams.get('tsl_enabled'),
          tslTriggerUsd: payload.tslTriggerUsd ?? payload.tsl_trigger_usd ?? url.searchParams.get('tslTriggerUsd') ?? url.searchParams.get('tsl_trigger_usd'),
          tslTrailUsd: payload.tslTrailUsd ?? payload.tsl_trail_usd ?? url.searchParams.get('tslTrailUsd') ?? url.searchParams.get('tsl_trail_usd'),
          tslStepUsd: payload.tslStepUsd ?? payload.tsl_step_usd ?? url.searchParams.get('tslStepUsd') ?? url.searchParams.get('tsl_step_usd')
        });
        let repriceResult = null;
        if (updated.tpEnabled && updated.tpUsd > 0 && (!prevTpEnabled || updated.tpUsd !== prevTpUsd)) {
          repriceResult = await repriceWorkingTpOrders(updated.tpUsd);
        }
        let slRepriceResult = null;
        const nextSlMode = String(updated.slMode || 'off').trim().toLowerCase();
        const nextSlValue = Number(updated.slValue) || 0;
        if (nextSlMode !== 'off' && nextSlValue > 0 && (nextSlMode !== prevSlMode || nextSlValue !== prevSlValue)) {
          slRepriceResult = await repriceWorkingSlOrders(nextSlMode, nextSlValue);
        }
        console.log('⚙️ Runtime config synced:', JSON.stringify(updated));
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          success: true,
          actionTaken: 'config_synced',
          runtimeConfig: updated,
          ...(repriceResult ? { repriceResult } : {}),
          ...(slRepriceResult ? { slRepriceResult } : {})
        }));
      } else if (action === 'enter_long' || action === 'buy' || action === 'enter_short' || action === 'sell') {
        try {
          const side = (action === 'enter_long' || action === 'buy') ? 1 : -1;
          const brokerSymbol = payload.brokerSymbol || url.searchParams.get('brokerSymbol') || null;
          const reverseParam = payload.reverse ?? url.searchParams.get('reverse');
          const reverse = (reverseParam === undefined || reverseParam === null || String(reverseParam).trim() === '')
            ? true
            : !(reverseParam === false || String(reverseParam).trim().toLowerCase() === 'false' || reverseParam === 0 || String(reverseParam).trim() === '0');
          const slUsdParam = payload.slUsd ?? payload.sl_usd ?? url.searchParams.get('slUsd') ?? url.searchParams.get('sl_usd') ?? null;
          const slUsd = parseFiniteNum(slUsdParam);
          const slPointsParam = payload.slPoints ?? payload.sl_points ?? url.searchParams.get('slPoints') ?? url.searchParams.get('sl_points') ?? null;
          const slPoints = parseFiniteNum(slPointsParam);
          const tpUsdParam = payload.tpUsd ?? payload.tp_usd ?? url.searchParams.get('tpUsd') ?? url.searchParams.get('tp_usd') ?? null;
          const tpUsd = parseFiniteNum(tpUsdParam);
          const priceParam = payload.price ?? url.searchParams.get('price') ?? null;
          const price = parseFiniteNum(priceParam);
          const entryQty = (contracts !== null && contracts > 0) ? contracts : 1;
          const effectiveTpUsdLog = resolveEffectiveTpUsd(tpUsd, runtimeConfig);

          console.log(`⚡ Executing ${action} (side=${side}) for symbol: ${brokerSymbol || symbol || 'ACTIVE CHART'} | Qty: ${entryQty} | Reverse: ${reverse} | SL USD: ${slUsd || 0} | SL Pts: ${slPoints || 0} | TP USD: ${effectiveTpUsdLog}...`);
          const result = await executeEnterPosition({
            side,
            symbol,
            brokerSymbol,
            contracts: entryQty,
            reverse,
            slUsd,
            slPoints,
            tpUsd,
            price
          });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          const dirLabel = side === 1 ? 'LONG' : 'SHORT';
          if (result.skipped || result.actionTaken === 'none') {
            sendMacNotification('Antigravity Trading Bridge', 'Entry Skipped', result.message || `Skipped ${dirLabel} entry.`);
            playSound('Ping');
          } else if (result.success) {
            const slInfo = result.slPrice && result.slAttached
              ? ` | SL @ ${result.slPrice} (${result.slMethod})`
              : (result.slSkippedReason ? ` | SL skipped (${result.slSkippedReason})` : '');
            const tpInfo = result.tpPrice && result.tpAttached
              ? ` | TP @ ${result.tpPrice} (${result.tpLayer})`
              : (result.tpSkippedReason ? ` | TP skipped (${result.tpSkippedReason})` : '');
            sendMacNotification('Antigravity Trading Bridge', `Entered ${dirLabel}`, `${dirLabel} ${result.qty}x ${result.symbol}${slInfo}${tpInfo}`);
            playSound('Glass');
          } else {
            sendMacNotification('Antigravity Trading Bridge', 'Entry Error', result.error || 'Failed to enter position');
            playSound('Basso');
          }

          res.writeHead(result.success ? 200 : 500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify(result));
        } catch (err) {
          console.error('❌ Entry error:', err.message);
          sendMacNotification('Antigravity Trading Bridge', 'Entry Error', err.message);
          playSound('Basso');
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else if (action === 'exit_long' || action === 'exit_short') {
        try {
          const sideFilter = action === 'exit_long' ? 1 : -1;
          const dirLabel = sideFilter === 1 ? 'LONG' : 'SHORT';
          const onlyIfInProfitRaw = payload.onlyIfInProfit ?? payload.only_if_in_profit ?? url.searchParams.get('onlyIfInProfit') ?? url.searchParams.get('only_if_in_profit');
          const onlyIfInProfit = resolveOnlyIfInProfit({
            action,
            payloadOnlyIfInProfit: onlyIfInProfitRaw,
            config: runtimeConfig
          });
          const reqPrice = parseFiniteNum(payload.price ?? url.searchParams.get('price') ?? null);
          console.log(`⚡ Executing ${action} (${dirLabel} only) for symbol: ${symbol || 'ACTIVE CHART'} | Contracts: ${contracts !== null ? contracts : 'ALL'} | OnlyIfInProfit: ${onlyIfInProfit}...`);
          const result = await executeClosePosition({ symbol, all: false, contracts, sideFilter, onlyIfInProfit, price: reqPrice });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          const closedCount = result.closedPositions ? result.closedPositions.length : 0;
          let msg = result.message || `No open ${dirLabel} position found.`;
          if (closedCount > 0) {
            const first = result.closedPositions[0];
            if (first.isPartial) {
              msg = `Partially closed ${first.closedQty} ${dirLabel} contract(s) on ${first.symbol}! (${first.remainingQty} remaining)`;
            } else {
              msg = `Exited ${dirLabel} (${first.closedQty || closedCount}x ${first.symbol}) on ${result.broker}!`;
            }
          }

          sendMacNotification('Antigravity Trading Bridge', `Exit ${dirLabel}`, msg);
          playSound(closedCount > 0 ? 'Glass' : 'Ping');

          res.writeHead(result.success !== false ? 200 : 500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: true, ...result }));
        } catch (err) {
          console.error('❌ Exit error:', err.message);
          sendMacNotification('Antigravity Trading Bridge', 'Exit Error', err.message);
          playSound('Basso');
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else if (action === 'close' || action === 'flatten' || action === 'flatten_all') {
        try {
          console.log(`⚡ Executing ${action} for symbol: ${symbol || 'ALL'} | Contracts: ${contracts !== null ? contracts : 'ALL'}...`);
          const result = await executeClosePosition({ symbol, all, contracts, onlyIfInProfit: false });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          const closedCount = result.closedPositions ? result.closedPositions.length : 0;
          let msg = `No matching positions to close.`;
          if (closedCount > 0) {
            const first = result.closedPositions[0];
            if (first.isPartial) {
              msg = `Partially closed ${first.closedQty} contract(s) on ${first.symbol}! (${first.remainingQty} remaining)`;
            } else {
              msg = `Flattened ${first.closedQty || closedCount} position(s) on ${result.broker}!`;
            }
          }

          sendMacNotification('Antigravity Trading Bridge', 'Webhook Triggered', msg);
          playSound(closedCount > 0 ? 'Glass' : 'Ping');

          res.writeHead(result.success !== false ? 200 : 500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: true, ...result }));
        } catch (err) {
          console.error('❌ Execution error:', err.message);
          sendMacNotification('Antigravity Trading Bridge', 'Execution Error', err.message);
          playSound('Basso');
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else if (action === 'draw_sl_line') {
        try {
          const reqSideRaw = payload.side ?? url.searchParams.get('side');
          const reqSide = (reqSideRaw === -1 || String(reqSideRaw).toLowerCase() === 'short' || String(reqSideRaw) === '-1')
            ? -1
            : ((reqSideRaw === 1 || String(reqSideRaw).toLowerCase() === 'long' || String(reqSideRaw) === '1') ? 1 : null);
          const reqPrice = parseFiniteNum(payload.price ?? url.searchParams.get('price'));
          const reqSlUsd = parseFiniteNum(payload.slUsd ?? payload.sl_usd ?? url.searchParams.get('slUsd'));
          const reqSlPts = parseFiniteNum(payload.slPoints ?? payload.sl_points ?? url.searchParams.get('slPoints'));
          const slQty = (contracts !== null && contracts > 0) ? contracts : 1;

          console.log(`🎯 Executing draw_sl_line (side=${reqSide || 'AUTO'}) | Qty: ${slQty} | SL USD: ${reqSlUsd ?? 0} | SL Pts: ${reqSlPts ?? 0}...`);
          const result = await executeDrawHardSlLine({
            side: reqSide,
            symbol,
            contracts: slQty,
            slUsd: reqSlUsd,
            slPoints: reqSlPts,
            price: reqPrice
          });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          if (result.success !== false) {
            sendMacNotification('Antigravity Trading Bridge', 'Hard SL Line Plotted', result.label || `SL @ ${result.slPrice}`);
            playSound('Glass');
          } else {
            playSound('Basso');
          }

          res.writeHead(result.success !== false ? 200 : 400, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: result.success !== false, ...result }));
        } catch (err) {
          console.error('❌ Hard SL draw error:', err.message);
          playSound('Basso');
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else if (action === 'draw_line' || action === 'test' || action === 'test_line') {
        try {
          const reqPrice = parseFiniteNum(payload.price ?? url.searchParams.get('price'));
          const labelText = payload.text || url.searchParams.get('text') || 'ALERT TEST';
          console.log(`🎨 Executing draw_line at price: ${reqPrice || 'CURRENT'} with text: "${labelText}"...`);

          const result = await executeDrawHorizontalLine({ price: reqPrice, text: labelText });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          const msg = `Drew horizontal line @ ${result.price} on TradingView!`;
          sendMacNotification('Antigravity Trading Bridge', 'Test Webhook Fired', msg);
          playSound('Glass');

          res.writeHead(result.success !== false ? 200 : 500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: true, ...result }));
        } catch (err) {
          console.error('❌ Drawing error:', err.message);
          sendMacNotification('Antigravity Trading Bridge', 'Drawing Error', err.message);
          playSound('Basso');
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else if (action === 'check_alert_sync') {
        try {
          console.log('🔍 Checking TradingView alert sync against open chart tabs...');
          const result = await executeCheckAlertSync();
          res.writeHead(result.success ? 200 : 500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify(result));
        } catch (err) {
          console.error('❌ Alert sync check error:', err.message);
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ success: false, error: err.message }));
        }
      } else {
        res.writeHead(400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ success: false, error: `Unknown action: ${action}` }));
      }
      console.log(`==================================================\n`);
    });
    return;
  }

  // 404
  res.writeHead(404, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ error: 'Not Found' }));
});

// -------------------------------------------------------------
// Start Server (guarded for direct Node & PM2 execution)
// -------------------------------------------------------------
export function startBridgeServer() {
  loadRuntimeConfigFromDisk();
  loadTslStateFromDisk();

  if (!tpWatcherInterval) {
    tpWatcherInterval = setInterval(() => {
      runManualTpWatcherTick();
    }, 2000);
  }

  server.listen(PORT, '0.0.0.0', () => {
    console.log(`=======================================================`);
    console.log(`🚀 Antigravity TradingView Middle-Bridge Online`);
    console.log(`📡 Local Port:         http://localhost:${PORT}`);
    console.log(`🏥 Health Status:       http://localhost:${PORT}/health`);
    console.log(`🎯 Webhook Target:     http://localhost:${PORT}/webhook`);
    console.log(`🔐 Secret Protection:  ACTIVE`);
    console.log(`📊 TradingView Port:   ${CDP_PORT}`);
    console.log(`⚙️ Runtime Config:     TP=${runtimeConfig.tpEnabled ? `$${runtimeConfig.tpUsd} (manual=${runtimeConfig.tpApplyManual})` : 'OFF'} | SL=${runtimeConfig.slMode !== 'off' ? `${runtimeConfig.slValue} ${runtimeConfig.slMode} (manual=${runtimeConfig.slApplyManual})` : 'OFF'} | TSL=${runtimeConfig.tslEnabled ? `trigger=$${runtimeConfig.tslTriggerUsd}/trail=$${runtimeConfig.tslTrailUsd}/step=$${runtimeConfig.tslStepUsd}` : 'OFF'} | HollowProfitGuard=${runtimeConfig.hollowExitInProfitOnly ? 'ON' : 'OFF'}`);
    console.log(`=======================================================`);

    // Pop initial startup banner
    sendMacNotification(
      'Antigravity Trading Bridge',
      'Bridge Online & Listening',
      `Listening on port ${PORT}. Ready to receive TradingView alerts.`
    );
  });

  return server;
}

const __bridgeFilename = fileURLToPath(import.meta.url);
const isDirectMain = Boolean(process.argv[1] && path.resolve(process.argv[1]) === __bridgeFilename);
const isPm2Main = Boolean(process.env.pm_exec_path && path.resolve(process.env.pm_exec_path) === __bridgeFilename);
if (isDirectMain || isPm2Main) {
  startBridgeServer();
}
