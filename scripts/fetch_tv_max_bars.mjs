import CDP from 'chrome-remote-interface';
import fs from 'node:fs';

const CDP_HOST = '127.0.0.1';
const CDP_PORT = 9222;
const TARGET_TAB_ID = '075AABFC5B9C1D1C88C5C325164BADE1';

const JOBS = [
  { label: 'MGC1', symbol: 'COMEX_MINI:MGC1!', tf: '5', out: 'reports/tv_max_MGC1_5m.json' },
  { label: 'MGC1', symbol: 'COMEX_MINI:MGC1!', tf: '15', out: 'reports/tv_max_MGC1_15m.json' },
  { label: 'MGC1', symbol: 'COMEX_MINI:MGC1!', tf: '30', out: 'reports/tv_max_MGC1_30m.json' },
  { label: 'MNQ1', symbol: 'CME_MINI:MNQ1!', tf: '5', out: 'reports/tv_max_MNQ1_5m.json' },
  { label: 'MNQ1', symbol: 'CME_MINI:MNQ1!', tf: '15', out: 'reports/tv_max_MNQ1_15m.json' },
  { label: 'MNQ1', symbol: 'CME_MINI:MNQ1!', tf: '30', out: 'reports/tv_max_MNQ1_30m.json' },
];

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

async function waitForLoaded(client) {
  for (let i = 0; i < 30; i++) {
    const state = await evalInChart(client, `(() => {
      const ch = window.TradingViewApi.activeChart();
      const ms = ch._chartWidget.model().mainSeries();
      return { loading: ms.isLoading(), count: ms.data().bars().size() };
    })()`);
    if (!state.loading && state.count > 0) return state.count;
    await new Promise((r) => setTimeout(r, 300));
  }
  return 0;
}

async function main() {
  const client = await CDP({ host: CDP_HOST, port: CDP_PORT, target: TARGET_TAB_ID });
  await client.Runtime.enable();

  const orig = await evalInChart(client, `(() => {
    const ch = window.TradingViewApi.activeChart();
    return { symbol: ch.symbol(), res: ch.resolution() };
  })()`);
  console.log(`Connected. Original chart: ${orig.symbol} (${orig.res}m)`);

  try {
    for (const job of JOBS) {
      await evalInChart(client, `(async () => {
        const ch = window.TradingViewApi.activeChart();
        if (ch.symbol() !== ${JSON.stringify(job.symbol)}) {
          await ch.setSymbol(${JSON.stringify(job.symbol)});
        }
        if (ch.resolution() !== ${JSON.stringify(job.tf)}) {
          await ch.setResolution(${JSON.stringify(job.tf)});
        }
      })()`);
      await new Promise((r) => setTimeout(r, 1200));
      await waitForLoaded(client);

      let lastCount = 0;
      let stagnant = 0;
      for (let iter = 0; iter < 60; iter++) {
        const status = await evalInChart(client, `(() => {
          const ms = window.TradingViewApi.activeChart()._chartWidget.model().mainSeries();
          const bars = ms.data().bars();
          const count = bars.size();
          return {
            count,
            avail: ms.requestMoreDataAvailable(),
            loading: ms.isLoading(),
          };
        })()`);

        if (!status.avail && !status.loading && status.count > 0) break;
        if (status.count === lastCount) {
          stagnant++;
          if (stagnant >= 6) break;
        } else {
          stagnant = 0;
          lastCount = status.count;
        }

        await evalInChart(client, `(() => {
          window.TradingViewApi.activeChart()._chartWidget.model().mainSeries().requestMoreData(5000);
        })()`);
        await new Promise((r) => setTimeout(r, 500));
      }

      const rawBars = await evalInChart(client, `(() => {
        const ms = window.TradingViewApi.activeChart()._chartWidget.model().mainSeries();
        const bars = ms.data().bars();
        if (bars._items) return bars._items.map(x => x.value);
        if (typeof bars.items === 'function') return bars.items().map(x => x.value);
        const out = [];
        if (typeof bars.each === 'function') bars.each((_, item) => { out.push(item.value); return false; });
        return out;
      })()`);

      const bars = rawBars.map((b) => ({
        time: b[0],
        open: b[1],
        high: b[2],
        low: b[3],
        close: b[4],
        volume: b[5],
      }));

      const t0 = new Date(bars[0].time * 1000).toISOString();
      const t1 = new Date(bars[bars.length - 1].time * 1000).toISOString();
      fs.writeFileSync(
        job.out,
        JSON.stringify({
          symbol: job.label,
          tv_symbol: job.symbol,
          timeframe: `${job.tf}m`,
          total_bars: bars.length,
          first_bar_utc: t0,
          last_bar_utc: t1,
          bars,
        })
      );
      console.log(`${job.label} ${job.tf}m: ${bars.length} bars (${t0} -> ${t1}) -> ${job.out}`);
    }
  } finally {
    await evalInChart(client, `(async () => {
      const ch = window.TradingViewApi.activeChart();
      await ch.setSymbol(${JSON.stringify(orig.symbol)});
      await ch.setResolution(${JSON.stringify(orig.res)});
    })()`);
    await client.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
