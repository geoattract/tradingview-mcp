import CDP from 'chrome-remote-interface';
import fs from 'node:fs';

const CDP_HOST = '127.0.0.1';
const CDP_PORT = 9222;

async function getChartClient() {
  const listResp = await fetch(`http://${CDP_HOST}:${CDP_PORT}/json/list`);
  const targets = await listResp.json();
  const chartTarget = targets.find(t => t.type === 'page' && /tradingview\.com\/chart/i.test(t.url))
    || targets.find(t => t.type === 'page' && /tradingview/i.test(t.url));

  if (!chartTarget) {
    throw new Error('TradingView chart page not found.');
  }

  const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: chartTarget.id });
  await client.Runtime.enable();
  return { client, chartTarget };
}

async function evalInChart(client, expr) {
  const res = await client.Runtime.evaluate({
    expression: expr,
    returnByValue: true,
    awaitPromise: true
  });
  if (res.exceptionDetails) {
    throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text);
  }
  return res.result?.value;
}

async function fetchBarsForResolution(resolution, targetTimestampSec, maxWaitIterations = 40) {
  const { client } = await getChartClient();

  console.log(`Setting chart resolution to ${resolution}...`);
  await evalInChart(client, `(async () => {
    const chart = window.TradingViewApi.activeChart();
    if (chart.resolution() !== "${resolution}") {
      await chart.setResolution("${resolution}");
    }
  })()`);

  // Wait 1.5s for resolution switch
  await new Promise(r => setTimeout(r, 1500));

  console.log(`Beginning historical backfill down to ${new Date(targetTimestampSec * 1000).toISOString()}...`);
  
  let iterations = 0;
  while (iterations < maxWaitIterations) {
    const status = await evalInChart(client, `(() => {
      const cw = window.TradingViewApi.activeChart()._chartWidget;
      const ms = cw.model().mainSeries();
      const bars = ms.data().bars();
      const count = bars.size();
      const first = count > 0 ? bars.first() : null;
      const last = count > 0 ? bars.last() : null;
      return {
        count,
        firstTime: first ? first.value[0] : 0,
        lastTime: last ? last.value[0] : 0,
        avail: ms.requestMoreDataAvailable(),
        loading: ms.isLoading()
      };
    })()`);

    console.log(`[Iter ${iterations}] Count: ${status.count}, First: ${new Date(status.firstTime * 1000).toISOString()}, Avail: ${status.avail}, Loading: ${status.loading}`);

    if (status.firstTime <= targetTimestampSec) {
      console.log(`Target timestamp reached! (${new Date(status.firstTime * 1000).toISOString()} <= ${new Date(targetTimestampSec * 1000).toISOString()})`);
      break;
    }

    if (!status.avail && !status.loading) {
      console.log(`No more data available from TradingView backend for this resolution.`);
      break;
    }

    // Request more bars
    await evalInChart(client, `(() => {
      const cw = window.TradingViewApi.activeChart()._chartWidget;
      const ms = cw.model().mainSeries();
      ms.requestMoreData(1000);
    })()`);

    await new Promise(r => setTimeout(r, 800));
    iterations++;
  }

  // Extract all bars
  console.log(`Exporting all bars from chart memory...`);
  const allBars = await evalInChart(client, `(() => {
    const cw = window.TradingViewApi.activeChart()._chartWidget;
    const ms = cw.model().mainSeries();
    const bars = ms.data().bars();
    const result = [];
    const it = bars.iterator();
    while (it.hasNext()) {
      const item = it.next();
      // value is [time, open, high, low, close, volume]
      result.push(item.value);
    }
    return result;
  })()`);

  console.log(`Extracted ${allBars.length} bars for resolution ${resolution}.`);
  return allBars;
}

async function main() {
  const targetTime = Math.floor(new Date('2026-10-01T00:00:00Z').getTime() / 1000);
  
  // 1. Fetch 5m
  console.log('=== FETCHING 5M BARS ===');
  const bars5m = await fetchBarsForResolution('5', targetTime, 50);
  fs.writeFileSync('reports/bars_mnq_5m.json', JSON.stringify(bars5m));
  console.log(`Saved reports/bars_mnq_5m.json (${bars5m.length} bars)`);

  // 2. Fetch 2m
  console.log('\n=== FETCHING 2M BARS ===');
  const bars2m = await fetchBarsForResolution('2', targetTime, 60);
  fs.writeFileSync('reports/bars_mnq_2m.json', JSON.stringify(bars2m));
  console.log(`Saved reports/bars_mnq_2m.json (${bars2m.length} bars)`);
}

main().catch(err => {
  console.error('Fatal error:', err);
  process.exit(1);
});
