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
import { exec } from 'node:child_process';
import CDP from 'chrome-remote-interface';

// -------------------------------------------------------------
// Configuration
// -------------------------------------------------------------
const PORT = Number(process.env.BRIDGE_PORT) || 3000;
const AUTH_SECRET = process.env.BRIDGE_SECRET || 'melvin_trading_secure';
const CDP_HOST = process.env.TV_CDP_HOST || '127.0.0.1';
const CDP_PORT = Number(process.env.TV_CDP_PORT) || 9222;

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
  const cleanTitle = String(title || '').replace(/"/g, '\\"');
  const cleanSub = String(subtitle || '').replace(/"/g, '\\"');
  const cleanMsg = String(message || '').replace(/"/g, '\\"');
  const script = `display notification "${cleanMsg}" with title "${cleanTitle}" subtitle "${cleanSub}" sound name "Glass"`;
  exec(`osascript -e '${script}'`, (err) => {
    if (err) console.error('Notification error:', err.message);
  });
}

function playSound(sound = 'Glass') {
  exec(`afplay /System/Library/Sounds/${sound}.aiff`, () => {});
}

// -------------------------------------------------------------
// TradingView CDP Interaction Helpers
// -------------------------------------------------------------
function extractSymbolRootHost(s) {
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
 */
async function executeEnterPosition({
  side,
  symbol = null,
  brokerSymbol = null,
  contracts = 1,
  reverse = true,
  slUsd = null,
  slPoints = null,
  price = null
}) {
  const { client } = await getTradingViewClient(brokerSymbol || symbol);
  const hostTargetRoot = extractSymbolRootHost(brokerSymbol || symbol);
  const cachedFrontSym = !brokerSymbol ? getCachedFrontContract(hostTargetRoot) : '';

  try {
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

      const side = ${Number(side) === -1 ? -1 : 1};
      const qty = ${Math.max(1, Number(contracts) || 1)};
      const allowReverse = ${Boolean(reverse)};
      const reqSlUsd = ${slUsd !== null && !isNaN(Number(slUsd)) ? Number(slUsd) : 0};
      const reqSlPoints = ${slPoints !== null && !isNaN(Number(slPoints)) ? Number(slPoints) : 0};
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
          const tick = spec ? spec.tick : 0.01;
          const decimals = (String(tick).split('.')[1] || '').length;
          stopPrice = Number((Math.round(rawStop / tick) * tick).toFixed(decimals));
        }
      }

      // 3-step universal order placement helper
      async function placeBrokerOrder(specObj) {
        let lastErr = null;
        if (typeof broker.createPlaceOrderContext === 'function') {
          try {
            const ctx = await broker.createPlaceOrderContext({ order: specObj, source: "instant", isDisposable: true });
            if (ctx && typeof ctx.send === 'function') {
              await ctx.send();
              return { placed: true, method: "createPlaceOrderContext" };
            }
          } catch (e) { lastErr = e; }
        }
        if (typeof broker.placeOrder === 'function') {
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

      // 4. Layer 1: Place Market Entry Order (with native bracket stopLoss if requested)
      const orderSpec = {
        symbol: execSymbol,
        type: 2, // 2 = Market
        side: side,
        qty: qty,
        ...(stopPrice !== null ? { stopLoss: stopPrice } : {})
      };

      const entryRes = await placeBrokerOrder(orderSpec);
      if (!entryRes.placed) {
        return {
          success: false,
          broker: brokerTitle,
          symbol: execSymbol,
          error: "Failed to transmit entry order: " + (entryRes.error || "unknown error")
        };
      }

      await autoClickEntryConfirm();

      // 5. Layer 2: Verify Hard Stop Loss & fallback to standalone Stop order if bracket wasn't attached
      let slAttached = false;
      let slMethod = "none";

      if (stopPrice !== null) {
        await new Promise(r => setTimeout(r, 500));
        let hasWorkingStop = false;
        try {
          if (typeof broker.orders === 'function') {
            const orders = await broker.orders();
            hasWorkingStop = (orders || []).some(o => {
              const isWorking = o.status === 6 || o.status === 3 || String(o.status || '').toLowerCase() === 'working';
              const isStop = o.type === 3 || o.type === 4 || (o.stopPrice !== undefined && o.stopPrice !== null && Number(o.stopPrice) > 0);
              const isOppSide = Number(o.side) === -side;
              const isSameRoot = !execRoot || extractRoot(o.symbol) === execRoot;
              return isWorking && isStop && isOppSide && isSameRoot;
            });
          }
        } catch (e) {
          hasWorkingStop = false;
        }

        if (hasWorkingStop) {
          slAttached = true;
          slMethod = "bracket";
        } else {
          const slOrderSpec = {
            symbol: execSymbol,
            type: 3, // 3 = Stop
            side: -side,
            qty: qty,
            stopPrice: stopPrice
          };
          const slRes = await placeBrokerOrder(slOrderSpec);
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

      // Read back actual broker fill avgPrice so D1 records exact live fill instead of candle close
      let fillPrice = null;
      if (stopPrice === null) {
        await new Promise(r => setTimeout(r, 250));
      }
      try {
        const postPositions = await broker.positions();
        const filledPos = (postPositions || []).find(p =>
          Math.abs(p.qty || 0) > 0 &&
          Number(p.side) === side &&
          (!execRoot || extractRoot(p.symbol) === execRoot)
        );
        if (filledPos && Number.isFinite(Number(filledPos.avgPrice)) && Number(filledPos.avgPrice) > 0) {
          fillPrice = Number(filledPos.avgPrice);
        }
      } catch (e) {}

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
        slPrice: stopPrice,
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
    return out;
  } finally {
    try { await client.close(); } catch { /* ignore */ }
  }
}

/**
 * Execute close position inside TradingView page context
 * Supports full flatten, partial contracts close, and direction-aware close (sideFilter: 1 for Long, -1 for Short)
 */
async function executeClosePosition({ symbol = null, all = false, contracts = null, sideFilter = null }) {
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

      const closed = [];
      for (const pos of toClose) {
        const currentQty = Math.abs(pos.qty || 1);
        const shouldPartial = !closeAll && requestedQty !== null && requestedQty > 0 && requestedQty < currentQty;
        const qtyToClose = shouldPartial ? requestedQty : currentQty;

        // Capture live exit price BEFORE closing
        const candidatePrices = [pos.last, pos.marketPrice, pos.currentPrice, liveExitPrice];
        let posExitPrice = null;
        for (const cp of candidatePrices) {
          if (cp !== undefined && cp !== null && Number.isFinite(Number(cp)) && Number(cp) > 0) {
            posExitPrice = Number(cp);
            break;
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
          exitPrice: posExitPrice || null
        });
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
        closedPositions: closed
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

        let chartRoot = "";
        let chartLastPrice = null;
        try {
          const api = window.TradingViewApi && window.TradingViewApi._activeChartWidgetWV && window.TradingViewApi._activeChartWidgetWV.value();
          if (api) {
            chartRoot = extractRoot(api.symbol() || "");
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
          // Prefer broker.executions() (Trade history tab — works across IBKR, Tradovate, Paper Trading with exact fill price & timestamp)
          if (typeof broker.executions === 'function') {
            try {
              const execs = await broker.executions();
              if (Array.isArray(execs) && execs.length > 0) {
                rawHistory = execs.map(ex => ({
                  id: ex.id ?? null,
                  symbol: ex.symbol ?? null,
                  side: ex.side ?? null,
                  type: ex.type ?? null,
                  qty: ex.qty ?? null,
                  avgPrice: ex.avgPrice ?? ex.price ?? null,
                  stopPrice: ex.stopPrice ?? null,
                  status: ex.status ?? 2,
                  updateTime: ex.time ?? ex.updateTime ?? ex.executionTime ?? null,
                  source: 'execution'
                }));
              }
            } catch (e) {}
          }
          // Fallback to broker.ordersHistory() if executions() returned empty
          if (rawHistory.length === 0 && typeof broker.ordersHistory === 'function') {
            try {
              const hist = await broker.ordersHistory();
              if (Array.isArray(hist)) rawHistory = hist;
            } catch (e) {}
          }
          if (rawHistory.length === 0 && allOrders.length > 0) {
            rawHistory = allOrders;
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
            const directPl = p.unrealizedPl ?? p.pl ?? null;
            const rawMark = Number(p.last ?? p.marketPrice ?? p.currentPrice);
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
      return res.result.value || { tvConnected: true, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [] };
    } finally {
      try { await client.close(); } catch { /* ignore */ }
    }
  } catch (err) {
    return { tvConnected: false, brokerConnected: false, openPositionsCount: 0, positions: [], workingOrdersCount: 0, orders: [], recentClosedOrders: [], error: err.message };
  }
}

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

      if (action === 'enter_long' || action === 'buy' || action === 'enter_short' || action === 'sell') {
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
          const priceParam = payload.price ?? url.searchParams.get('price') ?? null;
          const price = parseFiniteNum(priceParam);
          const entryQty = (contracts !== null && contracts > 0) ? contracts : 1;

          console.log(`⚡ Executing ${action} (side=${side}) for symbol: ${brokerSymbol || symbol || 'ACTIVE CHART'} | Qty: ${entryQty} | Reverse: ${reverse} | SL USD: ${slUsd || 0} | SL Pts: ${slPoints || 0}...`);
          const result = await executeEnterPosition({
            side,
            symbol,
            brokerSymbol,
            contracts: entryQty,
            reverse,
            slUsd,
            slPoints,
            price
          });
          console.log('✅ Result:', JSON.stringify(result, null, 2));

          const dirLabel = side === 1 ? 'LONG' : 'SHORT';
          if (result.skipped || result.actionTaken === 'none') {
            sendMacNotification('Antigravity Trading Bridge', 'Entry Skipped', result.message || `Skipped ${dirLabel} entry.`);
            playSound('Ping');
          } else if (result.success) {
            const slInfo = result.slPrice ? ` | SL @ ${result.slPrice} (${result.slMethod})` : '';
            sendMacNotification('Antigravity Trading Bridge', `Entered ${dirLabel}`, `${dirLabel} ${result.qty}x ${result.symbol}${slInfo}`);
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
          console.log(`⚡ Executing ${action} (${dirLabel} only) for symbol: ${symbol || 'ACTIVE CHART'} | Contracts: ${contracts !== null ? contracts : 'ALL'}...`);
          const result = await executeClosePosition({ symbol, all: false, contracts, sideFilter });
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
          const result = await executeClosePosition({ symbol, all, contracts });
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
// Start Server
// -------------------------------------------------------------
server.listen(PORT, '0.0.0.0', () => {
  console.log(`=======================================================`);
  console.log(`🚀 Antigravity TradingView Middle-Bridge Online`);
  console.log(`📡 Local Port:         http://localhost:${PORT}`);
  console.log(`🏥 Health Status:       http://localhost:${PORT}/health`);
  console.log(`🎯 Webhook Target:     http://localhost:${PORT}/webhook`);
  console.log(`🔐 Secret Protection:  ACTIVE`);
  console.log(`📊 TradingView Port:   ${CDP_PORT}`);
  console.log(`=======================================================`);

  // Pop initial startup banner
  sendMacNotification(
    'Antigravity Trading Bridge',
    'Bridge Online & Listening',
    `Listening on port ${PORT}. Ready to receive TradingView alerts.`
  );
});
