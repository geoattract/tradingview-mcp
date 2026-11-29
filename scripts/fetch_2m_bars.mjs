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

async function fetchSymbol(client, symbol, resolution, targetTimestampSec, maxIter = 35) {
  console.log(`\n=== Switching to ${symbol} (${resolution}m) ===`);
  await evalInChart(client, `(async () => {
    const chart = window.TradingViewApi.activeChart();
    await chart.setSymbol(${JSON.stringify(symbol)});
    if (chart.resolution() !== ${JSON.stringify(resolution)}) {
      await chart.setResolution(${JSON.stringify(resolution)});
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
      console.log(`  [${symbol} ${resolution}m iter ${iter}] bars=${status.count}, first=${status.firstTime ? new Date(status.firstTime * 1000).toISOString().slice(0, 16) : 'none'}, last=${status.lastTime ? new Date(status.lastTime * 1000).toISOString().slice(0, 16) : 'none'}`);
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

  console.log(`  -> Exported ${allBars.length} bars for ${symbol} (${resolution}m)`);
  return allBars;
}

async function main() {
  const list = await CDP.List({ host: CDP_HOST, port: CDP_PORT });
  const chartTargets = list.filter(t => t.type === 'page' && t.url && t.url.includes('tradingview.com/chart'));
  if (chartTargets.length === 0) throw new Error('No TradingView chart tabs found');
  // Pick a background chart tab (not the first/active MNQ replay tab) if available
  const target = chartTargets.find(t => !t.title.includes('MNQ')) || chartTargets[chartTargets.length - 1];
  console.log('Using background tab:', target.title, target.id);

  const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: target.id });
  await client.Runtime.enable();

  const orig = await evalInChart(client, `(() => {
    const c = window.TradingViewApi.activeChart();
    return { symbol: c.symbol(), res: c.resolution() };
  })()`);
  console.log('Original tab state:', orig);

  const targetTime = Math.floor(new Date('2026-10-15T00:00:00Z').getTime() / 1000);
  const dataset = {};
  try {
    dataset.mnq_2m = await fetchSymbol(client, 'CME_MINI:MNQ1!', '2', targetTime, 30);
    dataset.mgc_2m = await fetchSymbol(client, 'COMEX_MINI:MGC1!', '2', targetTime, 30);
    fs.writeFileSync('reports/bars_mnq_mgc_2m.json', JSON.stringify(dataset));
    console.log('\nSaved reports/bars_mnq_mgc_2m.json');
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
