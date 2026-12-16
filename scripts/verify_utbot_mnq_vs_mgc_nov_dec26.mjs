import fs from 'node:fs';

// 2026-11-01 00:00:00 SGT = 2026-10-31 16:00:00 UTC
const START_TS = Math.floor(Date.UTC(2026, 9, 31, 16, 0, 0) / 1000);
const HARD_SL_USD = 200.0;
const COMM_RT = 5.0;

const INSTRUMENTS = [
  { name: 'MNQ1!', file: 'reports/bars_mnq_5m_oct_dec26.json', ptVal: 2.0 },
  { name: 'MGC1!', file: 'reports/bars_mgc_5m_oct_dec26.json', ptVal: 10.0 },
];

const PRESETS = [
  { name: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { name: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

function loadBars(path) {
  const raw = JSON.parse(fs.readFileSync(path, 'utf8'));
  return raw
    .map(b => Array.isArray(b)
      ? { t: Math.trunc(b[0]), o: +b[1], h: +b[2], l: +b[3], c: +b[4] }
      : { t: Math.trunc(b.time), o: +b.open, h: +b.high, l: +b.low, c: +b.close })
    .sort((a, b) => a.t - b.t);
}

function wilderAtr(bars, len) {
  const n = bars.length;
  const tr = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    if (i === 0) tr[i] = bars[i].h - bars[i].l;
    else {
      const pc = bars[i - 1].c;
      tr[i] = Math.max(bars[i].h - bars[i].l, Math.abs(bars[i].h - pc), Math.abs(bars[i].l - pc));
    }
  }
  const atr = new Array(n).fill(null);
  if (n >= len) {
    let s = 0;
    for (let i = 0; i < len; i++) s += tr[i];
    s /= len;
    atr[len - 1] = s;
    for (let i = len; i < n; i++) {
      s = (s * (len - 1) + tr[i]) / len;
      atr[i] = s;
    }
  }
  return atr;
}

function runOptionB(bars, ptVal, a, c) {
  const n = bars.length;
  const atr = wilderAtr(bars, c);
  const stop = new Array(n).fill(null);

  for (let i = 0; i < n; i++) {
    if (atr[i] === null) continue;
    const nLoss = a * atr[i];
    const src = bars[i].c;
    if (i === 0 || stop[i - 1] === null) {
      stop[i] = src - nLoss;
    } else {
      const prevS = stop[i - 1];
      const prevSrc = bars[i - 1].c;
      if (src > prevS && prevSrc > prevS) stop[i] = Math.max(prevS, src - nLoss);
      else if (src < prevS && prevSrc < prevS) stop[i] = Math.min(prevS, src + nLoss);
      else if (src > prevS) stop[i] = src - nLoss;
      else stop[i] = src + nLoss;
    }
  }

  const slPts = HARD_SL_USD / ptVal;
  let pos = 0;
  let entryPx = 0;
  let entryBar = -1;
  let trades = 0;
  let grossSum = 0;
  let netSum = 0;
  let slHits = 0;

  for (let i = 1; i < n; i++) {
    const b = bars[i];
    if (b.t < START_TS) continue;
    if (stop[i] === null || stop[i - 1] === null) continue;

    const prevC = bars[i - 1].c;
    const xUp = b.c > stop[i] && prevC <= stop[i - 1];
    const xDn = b.c < stop[i] && prevC >= stop[i - 1];

    if (pos === 1 && i > entryBar) {
      const hitSl = b.l <= entryPx - slPts;
      if (hitSl || xDn) {
        const ex = hitSl ? (entryPx - slPts) : b.c;
        const g = (ex - entryPx) * ptVal;
        grossSum += g;
        netSum += g - COMM_RT;
        trades++;
        if (hitSl) slHits++;
        pos = 0;
      }
    } else if (pos === -1 && i > entryBar) {
      const hitSl = b.h >= entryPx + slPts;
      if (hitSl || xUp) {
        const ex = hitSl ? (entryPx + slPts) : b.c;
        const g = (entryPx - ex) * ptVal;
        grossSum += g;
        netSum += g - COMM_RT;
        trades++;
        if (hitSl) slHits++;
        pos = 0;
      }
    }

    if (xUp && pos !== 1) {
      pos = 1;
      entryPx = b.c;
      entryBar = i;
    } else if (xDn && pos !== -1) {
      pos = -1;
      entryPx = b.c;
      entryBar = i;
    }
  }

  return {
    trades,
    gross: +grossSum.toFixed(2),
    net: +netSum.toFixed(2),
    slHits,
  };
}

const pyRes = JSON.parse(fs.readFileSync('reports/utbot_mnq_vs_mgc_nov_dec26_py.json', 'utf8'));
let allMatch = true;

for (const inst of INSTRUMENTS) {
  const bars = loadBars(inst.file);
  for (const p of PRESETS) {
    const js = runOptionB(bars, inst.ptVal, p.a, p.c);
    const py = pyRes.option_b_all_labels[inst.name][p.name];
    const diffNet = Math.abs(js.net - py.net_pnl);
    const diffGross = Math.abs(js.gross - py.gross_pnl);
    const ok = js.trades === py.trades && js.slHits === py.sl_hits && diffNet < 0.01 && diffGross < 0.01;
    if (!ok) allMatch = false;
    console.log(`[PARITY ${ok ? 'PASS' : 'FAIL'}] ${inst.name} ${p.name}: JS=(${js.trades} trd, gross=${js.gross}, net=${js.net}, sl=${js.slHits}) vs PY=(${py.trades} trd, gross=${py.gross_pnl}, net=${py.net_pnl}, sl=${py.sl_hits})`);
  }
}

if (!allMatch) process.exit(1);
console.log('ALL 4 COMBINATIONS 100% $0.00 PARITY VERIFIED!');
