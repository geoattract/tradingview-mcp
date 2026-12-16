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

async function main() {
  const targets = await CDP.List({ host: CDP_HOST, port: CDP_PORT });
  const chartTabs = targets.filter(t => t.type === 'page' && t.url && t.url.includes('tradingview.com/chart/'));

  let mgcTab = null;
  for (const tab of chartTabs) {
    const c = await CDP({ host: CDP_HOST, port: CDP_PORT, target: tab.id });
    await c.Runtime.enable();
    try {
      const sym = await evalInChart(c, `window.TradingViewApi ? window.TradingViewApi.activeChart().symbol() : ''`);
      if (sym.includes('MGC')) {
        mgcTab = { tab, client: c, sym };
        break;
      }
    } catch {}
    await c.close();
  }
  if (!mgcTab) throw new Error('MGC1! tab not found');

  const { client } = mgcTab;
  try {
    // Get UT Bot inputs + visible range + all loaded bars
    const data = await evalInChart(client, `(() => {
      const ch = window.TradingViewApi.activeChart();
      const model = ch._chartWidget.model();
      const ms = model.mainSeries();
      const barsObj = ms.data().bars();
      let bars = [];
      if (barsObj._items) bars = barsObj._items.map(x => x.value);
      else if (typeof barsObj.items === 'function') bars = barsObj.items().map(x => x.value);

      const studies = ch.getAllStudies();
      let utInputs = null;
      for (const s of studies) {
        if (s.name.includes('UT Bot')) {
          const st = ch.getStudyById(s.id);
          utInputs = st.getInputValues();
        }
      }
      const vis = ch.getVisibleRange();
      return { symbol: ch.symbol(), res: ch.resolution(), vis, utInputs, barsCount: bars.length, bars };
    })()`);

    console.log(`Symbol: ${data.symbol} (${data.res}), loaded bars: ${data.barsCount}`);
    console.log(`Visible range: ${new Date(data.vis.from * 1000).toISOString()} -> ${new Date(data.vis.to * 1000).toISOString()}`);
    console.log(`UT Bot inputs:`, JSON.stringify(data.utInputs?.slice(0, 12)));

    // Merge with reports/bars_mgc_5m_oct_dec26.json for full warmup
    const byTime = new Map();
    if (fs.existsSync('reports/bars_mgc_5m_oct_dec26.json')) {
      const prev = JSON.parse(fs.readFileSync('reports/bars_mgc_5m_oct_dec26.json', 'utf8'));
      for (const b of prev) byTime.set(b[0], b);
    }
    for (const b of data.bars) byTime.set(b[0], b);
    const merged = Array.from(byTime.values()).sort((a, b) => a[0] - b[0]);
    fs.writeFileSync('reports/bars_mgc_5m_oct_dec26.json', JSON.stringify(merged));
    console.log(`Merged MGC1! bars: ${merged.length} (${new Date(merged[0][0] * 1000).toISOString()} -> ${new Date(merged[merged.length - 1][0] * 1000).toISOString()})`);
  } finally {
    await client.close();
  }
}

main().catch(err => {
  console.error('Fatal:', err);
  process.exit(1);
});
