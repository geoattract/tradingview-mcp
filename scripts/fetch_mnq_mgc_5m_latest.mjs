import CDP from 'chrome-remote-interface';
import fs from 'node:fs';

const CDP_HOST = '127.0.0.1';
const CDP_PORT = 9222;

async function evalInChart(client, expr) {
  const res = await client.Runtime.evaluate({
    expression: expr,
    returnByValue: true,
    awaitPromise: true,
  });
  if (res.exceptionDetails) {
    throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text);
  }
  return res.result?.value;
}

async function fetchSymbolFromTab(tab, label, outPath, targetIso) {
  const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: tab.id });
  await client.Runtime.enable();
  try {
    const info = await evalInChart(client, `(() => {
      if (!window.TradingViewApi) return null;
      const ch = window.TradingViewApi.activeChart();
      return { symbol: ch.symbol(), res: ch.resolution() };
    })()`);
    console.log(`[${label}] Tab ${tab.id.slice(0, 8)}: ${info.symbol} (${info.res})`);

    const needResRestore = info.res !== '5';
    if (needResRestore) {
      await evalInChart(client, `(async () => {
        await window.TradingViewApi.activeChart().setResolution('5');
      })()`);
      await new Promise(r => setTimeout(r, 2000));
    }

    const targetTime = Math.floor(new Date(targetIso).getTime() / 1000);
    let lastCount = 0;
    let stagnant = 0;

    for (let iter = 0; iter < 25; iter++) {
      const status = await evalInChart(client, `(() => {
        const ms = window.TradingViewApi.activeChart()._chartWidget.model().mainSeries();
        const bars = ms.data().bars();
        const count = bars.size();
        const first = count > 0 ? bars.first() : null;
        const last = count > 0 ? bars.last() : null;
        return {
          count,
          firstTime: first ? first.value[0] : 0,
          lastTime: last ? last.value[0] : 0,
          avail: ms.requestMoreDataAvailable(),
          loading: ms.isLoading(),
        };
      })()`);

      if (iter % 5 === 0 || status.firstTime <= targetTime) {
        console.log(`  [${label} iter ${iter}] bars=${status.count}, first=${status.firstTime ? new Date(status.firstTime * 1000).toISOString().slice(0, 16) : 'none'}, last=${status.lastTime ? new Date(status.lastTime * 1000).toISOString().slice(0, 16) : 'none'}`);
      }

      if (status.count > 0 && status.firstTime <= targetTime) break;
      if (!status.avail && !status.loading && status.count > 0) break;

      if (status.count === lastCount) {
        stagnant++;
        if (stagnant >= 4) break;
      } else {
        stagnant = 0;
        lastCount = status.count;
      }

      await evalInChart(client, `(() => {
        window.TradingViewApi.activeChart()._chartWidget.model().mainSeries().requestMoreData(1500);
      })()`);
      await new Promise(r => setTimeout(r, 600));
    }

    const freshBars = await evalInChart(client, `(() => {
      const ms = window.TradingViewApi.activeChart()._chartWidget.model().mainSeries();
      const bars = ms.data().bars();
      if (bars._items) return bars._items.map(x => x.value);
      if (typeof bars.items === 'function') return bars.items().map(x => x.value);
      const out = [];
      if (typeof bars.each === 'function') bars.each((_, item) => { out.push(item.value); return false; });
      return out;
    })()`);

    console.log(`[${label}] Fetched ${freshBars.length} fresh 5m bars.`);

    const byTime = new Map();
    if (fs.existsSync(outPath)) {
      const prev = JSON.parse(fs.readFileSync(outPath, 'utf8'));
      if (Array.isArray(prev)) {
        for (const b of prev) byTime.set(b[0], b);
      }
    }
    for (const b of freshBars) byTime.set(b[0], b);

    const merged = Array.from(byTime.values()).sort((a, b) => a[0] - b[0]);
    fs.writeFileSync(outPath, JSON.stringify(merged));
    console.log(`[${label}] Saved ${merged.length} merged 5m bars to ${outPath}`);
    console.log(`[${label}] Range: ${new Date(merged[0][0] * 1000).toISOString()} -> ${new Date(merged[merged.length - 1][0] * 1000).toISOString()}`);

    if (needResRestore) {
      await evalInChart(client, `(async () => {
        await window.TradingViewApi.activeChart().setResolution(${JSON.stringify(info.res)});
      })()`);
    }
  } finally {
    await client.close();
  }
}

async function main() {
  const targets = await CDP.List({ host: CDP_HOST, port: CDP_PORT });
  const chartTabs = targets.filter(t => t.type === 'page' && t.url && t.url.includes('tradingview.com/chart/'));
  if (!chartTabs.length) throw new Error('No TradingView chart tabs found on 9222');

  let mnqTab = null;
  let mgcTab = null;

  for (const tab of chartTabs) {
    const c = await CDP({ host: CDP_HOST, port: CDP_PORT, target: tab.id });
    await c.Runtime.enable();
    try {
      const info = await evalInChart(c, `(() => {
        if (!window.TradingViewApi) return null;
        const ch = window.TradingViewApi.activeChart();
        return { symbol: ch.symbol(), res: ch.resolution() };
      })()`);
      if (info) {
        console.log(`Found tab ${tab.id.slice(0, 8)}: ${info.symbol} (${info.res})`);
        if (info.symbol.includes('MNQ') && !mnqTab) mnqTab = tab;
        if (info.symbol.includes('MGC') && !mgcTab) mgcTab = tab;
      }
    } catch {}
    await c.close();
  }

  if (!mnqTab) throw new Error('MNQ tab not found');
  if (!mgcTab) throw new Error('MGC tab not found');

  await fetchSymbolFromTab(mnqTab, 'MNQ1!', 'reports/bars_mnq_5m_oct_dec26.json', '2026-10-25T00:00:00Z');
  await fetchSymbolFromTab(mgcTab, 'MGC1!', 'reports/bars_mgc_5m_oct_dec26.json', '2026-10-25T00:00:00Z');
}

main().catch(err => {
  console.error('Fatal:', err);
  process.exit(1);
});
