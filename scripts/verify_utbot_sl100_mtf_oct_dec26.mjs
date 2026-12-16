import fs from 'node:fs';

const START_TS = Math.floor(Date.UTC(2026, 9, 9, 16, 0, 0) / 1000); // 2026-10-10 00:00:00 SGT
const CUTOFF_TS = Math.floor(Date.UTC(2026, 11, 15, 14, 0, 0) / 1000); // 2026-12-15 22:00:00 SGT
const HARD_SL_USD = 100.0;
const COMM_RT = 5.0;

const INSTRUMENTS = [
  { name: 'MGC1!', file: 'reports/bars_mgc_5m_oct_dec26.json', ptVal: 10.0 },
  { name: 'MNQ1!', file: 'reports/bars_mnq_5m_oct_dec26.json', ptVal: 2.0 },
];
const TIMEFRAMES = [
  { label: '5m', sec: 300 },
  { label: '15m', sec: 900 },
  { label: '30m', sec: 1800 },
];
const PRESETS = [
  { name: 'Preset 1 (a=1.7, c=14)', a: 1.7, c: 14 },
  { name: 'Preset 2 (a=2.0, c=14)', a: 2.0, c: 14 },
];

function load5m(path) {
  const raw = JSON.parse(fs.readFileSync(path, 'utf8'));
  let bars = raw
    .map(b => Array.isArray(b)
      ? { t: Math.trunc(b[0]), o: +b[1], h: +b[2], l: +b[3], c: +b[4] }
      : { t: Math.trunc(b.time), o: +b.open, h: +b.high, l: +b.low, c: +b.close })
    .sort((a, b) => a.t - b.t);
  if (bars.length && bars[bars.length - 1].t >= CUTOFF_TS) bars = bars.slice(0, -1);
  return bars;
}

function resample(bars5m, sec) {
  if (sec === 300) return bars5m;
  const map = new Map();
  for (const b of bars5m) {
    const k = Math.floor(b.t / sec) * sec;
    if (!map.has(k)) map.set(k, { t: k, o: b.o, h: b.h, l: b.l, c: b.c });
    else {
      const r = map.get(k);
      if (b.h > r.h) r.h = b.h;
      if (b.l < r.l) r.l = b.l;
      r.c = b.c;
    }
  }
  return Array.from(map.values());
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

function runBT(bars, ptVal, a, c) {
  const n = bars.length;
  const atr = wilderAtr(bars, c);
  const stop = new Array(n).fill(null);
  for (let i = 0; i < n; i++) {
    if (atr[i] === null) continue;
    const nl = a * atr[i];
    const src = bars[i].c;
    if (i === 0 || stop[i - 1] === null) stop[i] = src - nl;
    else {
      const ps = stop[i - 1], pc = bars[i - 1].c;
      if (src > ps && pc > ps) stop[i] = Math.max(ps, src - nl);
      else if (src < ps && pc < ps) stop[i] = Math.min(ps, src + nl);
      else if (src > ps) stop[i] = src - nl;
      else stop[i] = src + nl;
    }
  }

  const slPts = HARD_SL_USD / ptVal;
  let pos = 0, entryPx = 0, entryBar = -1;
  let trades = 0, gross = 0, net = 0, slHits = 0;

  for (let i = 1; i < n; i++) {
    const b = bars[i];
    if (b.t < START_TS) continue;
    if (stop[i] === null || stop[i - 1] === null) continue;
    const pc = bars[i - 1].c;
    const xUp = b.c > stop[i] && pc <= stop[i - 1];
    const xDn = b.c < stop[i] && pc >= stop[i - 1];

    if (pos === 1 && i > entryBar) {
      const hitSl = b.l <= entryPx - slPts;
      if (hitSl || xDn) {
        const ex = hitSl ? entryPx - slPts : b.c;
        const g = (ex - entryPx) * ptVal;
        gross += g; net += g - COMM_RT; trades++;
        if (hitSl) slHits++;
        pos = 0;
      }
    } else if (pos === -1 && i > entryBar) {
      const hitSl = b.h >= entryPx + slPts;
      if (hitSl || xUp) {
        const ex = hitSl ? entryPx + slPts : b.c;
        const g = (entryPx - ex) * ptVal;
        gross += g; net += g - COMM_RT; trades++;
        if (hitSl) slHits++;
        pos = 0;
      }
    }

    if (xUp && pos !== 1) { pos = 1; entryPx = b.c; entryBar = i; }
    else if (xDn && pos !== -1) { pos = -1; entryPx = b.c; entryBar = i; }
  }
  return { trades, gross: +gross.toFixed(2), net: +net.toFixed(2), slHits };
}

const py = JSON.parse(fs.readFileSync('reports/utbot_sl100_mtf_oct_dec26.json', 'utf8'));
let okAll = true;
for (const inst of INSTRUMENTS) {
  const b5 = load5m(inst.file);
  for (const tf of TIMEFRAMES) {
    const btf = resample(b5, tf.sec);
    for (const p of PRESETS) {
      const j = runBT(btf, inst.ptVal, p.a, p.c);
      const r = py.results[inst.name][tf.label][p.name];
      const ok = j.trades === r.trades && j.slHits === r.sl_hits && Math.abs(j.net - r.net_pnl) < 0.01 && Math.abs(j.gross - r.gross_pnl) < 0.01;
      if (!ok) okAll = false;
      console.log(`[PARITY ${ok ? 'PASS' : 'FAIL'}] ${inst.name} ${tf.label} ${p.name}: JS=(${j.trades}, ${j.net}, sl=${j.slHits}) vs PY=(${r.trades}, ${r.net_pnl}, sl=${r.sl_hits})`);
    }
  }
}
if (!okAll) process.exit(1);
console.log('ALL 12 COMBINATIONS 100% $0.00 PARITY VERIFIED!');
