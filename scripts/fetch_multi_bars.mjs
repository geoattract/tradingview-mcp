import CDP from 'chrome-remote-interface';
import fs from 'node:fs';

const CDP_HOST = '127.0.0.1';
const CDP_PORT = 9222;
const TARGET_ID = 'CFFAAA28D377F0F2EE96CC3123C2CB4B'; // Tab 2 (avoids disturbing Tab 0 Replay)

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

async function fetchSymbol5m(client, symbol, targetTimestampSec, maxIter = 50) {
  console.log(`\n=== Switching to ${symbol} (5m) ===`);
  await evalInChart(client, `(async () => {
    const chart = window.TradingViewApi.activeChart();
    await chart.setSymbol(${JSON.stringify(symbol)});
    if (chart.resolution() !== '5') {
      await chart.setResolution('5');
    }
  })()`);
  await new Promise(r => setTimeout(r, 2500));

  let iter = 0;
  while (iter < maxIter) {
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

    if (iter % 5 === 0 || status.firstTime <= targetTimestampSec) {
      console.log(`  [${symbol} iter ${iter}] bars=${status.count}, first=${status.firstTime ? new Date(status.firstTime * 1000).toISOString().slice(0, 16) : 'none'}, last=${status.lastTime ? new Date(status.lastTime * 1000).toISOString().slice(0, 16) : 'none'}`);
    }

    if (status.count > 0 && status.firstTime <= targetTimestampSec) break;
    if (!status.avail && !status.loading && status.count > 0) break;

    await evalInChart(client, `(() => {
      window.TradingViewApi.activeChart()._chartWidget.model().mainSeries().requestMoreData(1500);
    })()`);
    await new Promise(r => setTimeout(r, 700));
    iter++;
  }

  const allBars = await evalInChart(client, `(() => {
    const ms = window.TradingViewApi.activeChart()._chartWidget.model().mainSeries();
    const bars = ms.data().bars();
    if (bars._items) return bars._items.map(x => x.value);
    if (typeof bars.items === 'function') return bars.items().map(x => x.value);
    const out = [];
    if (typeof bars.each === 'function') bars.each((_, item) => { out.push(item.value); return false; });
    return out;
  })()`);

  console.log(`  -> Exported ${allBars.length} bars for ${symbol}`);
  return allBars;
}

async function main() {
  const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: TARGET_ID });
  await client.Runtime.enable();

  const orig = await evalInChart(client, `(() => {
    const c = window.TradingViewApi.activeChart();
    return { symbol: c.symbol(), res: c.resolution() };
  })()`);
  console.log('Original Tab 2:', orig);

  const targetTime = Math.floor(new Date('2026-10-01T00:00:00Z').getTime() / 1000);
  const targets = [
    { key: 'mnq', symbol: 'CME_MINI:MNQ1!' },
    { key: 'mgc', symbol: 'COMEX_MINI:MGC1!' },
    { key: 'rklb', symbol: 'NASDAQ:RKLB' },
    { key: 'goog', symbol: 'NASDAQ:GOOG' },
    { key: 'nvda', symbol: 'NASDAQ:NVDA' },
  ];

  const dataset = {};
  try {
    for (const t of targets) {
      dataset[t.key] = await fetchSymbol5m(client, t.symbol, targetTime, 45);
    }
    fs.writeFileSync('reports/bars_multi_5m_oct_nov26.json', JSON.stringify(dataset));
    console.log('\nSaved reports/bars_multi_5m_oct_nov26.json');
  } finally {
    await evalInChart(client, `(async () => {
      const c = window.TradingViewApi.activeChart();
      await c.setSymbol(${JSON.stringify(orig.symbol)});
      if (c.resolution() !== ${JSON.stringify(orig.res)}) await c.setResolution(${JSON.stringify(orig.res)});
    })()`);
    await client.close();
  }
}

main().catch(err => {
  console.error('Fatal:', err);
  process.exit(1);
});
