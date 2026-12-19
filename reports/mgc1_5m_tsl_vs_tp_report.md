# MGC1! 5m Backtest: Approach A vs B vs A+B vs C (Oct 5 – Dec 19, 2026)

- **Dataset:** `reports/mgc1_5m_oct_dec19_2026.json` (`15,123` bars, `2026-10-05 06:00 SGT` → `2026-12-19 05:55 SGT`, ~11 trading weeks, 0 missing weekday bars; 10 weekend gaps only).
- **Contract / Fees:** `2x MGC` (`$20/pt`, tick `0.1`), IBKR commission `$2.09/side/contract` = **`$8.36 RT` for `2x`** (verified from live IBKR trade history).
- **Volatility:** MGC1! 5m Wilder `ATR(14)` avg = **`4.99 pts`** (`$100` on `2x MGC`), min `1.54`, max `19.43`.
- **Execution model:** Conservative intrabar order (existing resting SL/TSL checked *before* TP and *before* trailing ratchet on the same bar). Strictly enters after bar close.
- **Scripts:** `scripts/backtest_mgc_tsl_vs_tp.py`, `scripts/backtest_mgc_300sl_check.py`.
- **Raw results:** `reports/mgc1_5m_tsl_vs_tp_results.json`, `reports/mgc1_5m_tsl_vs_tp_300sl_results.json`.

---

## Key Finding #1: Your `$150` Hard SL Is Too Tight for `2x MGC` (7.5 pts = `1.5× ATR`)

At `SL = $150` on `2x MGC`, **every single variant across both Preset 3 and Preset 1 (Mode A & Mode C) is net negative**:
- `P3_AsiaCore Mode A` (`$150` SL): **Gross `-$2,898`**, Comm `-$4,339`, **Net `-$7,237`** (`PF 0.86`, `27.4%` WR).
- Switching the **same exact signal** to **`1x MGC` with `$150` SL** (equivalent to **`2x MGC` with `$300` SL = `15 pts` = `3.0× ATR`**) flips it profitable:
  - `P3_AsiaCore Mode A` (`$300` SL, pure flip): **Gross `+$10,264`**, Comm `-$4,339`, **Net `+$5,925`** (`PF 1.10`, `36.6%` WR, `R:R 1.90:1`).

---

## Key Finding #2: `$50` Hard TP / `$150` SL (`0.33R`) Is the Worst Option

Even with a `69.2%–72.3%` win rate, `0.33R` collapses under losses + IBKR fees:
- `P3_AsiaCore Mode A`: **`$50 TP / $150 SL`** → `69.2%` WR, **`-$10,177` net** (`PF 0.60`, `MDD $10,261`).
- `P3_AsiaCore Mode A` (scaled 2×): **`$100 TP / $300 SL`** → `68.0%` WR, **`-$5,359` net** (`PF 0.86`, `MDD $6,536`).
- `P1_Fast Mode A`: **`$50 TP / $150 SL`** → `72.3%` WR, **`-$11,437` net** (`PF 0.71`).

---

## Key Finding #3: Approach A vs B vs A+B vs C (`P3_AsiaCore Mode A`, `2x MGC`, **`$300` SL = `3.0× ATR`**)

*(Divide all `$` figures by 2 for `1x MGC` with `$150` Hard SL.)*

| Strategy | N | WR% | Net `$` | PF | R:R | MDD `$` | Asia `$` | Lon `$` | NY/ETH `$` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **A2: TSL `$300 / $200 / $50`** *(Winner)* | 519 | 43.2% | **`+$6,163`** | **1.11** | 1.46 | `$7,027` | **`+$5,903`** | `-$603` | `+$864` |
| **Baseline (`$300` SL, Pure Flip)** | 519 | 36.6% | **`+$5,925`** | 1.10 | **1.90** | `$7,601` | `+$4,399` | `-$249` | `+$1,776` |
| **B2: Hard TP `$300 / $300` SL (`1:1`)** | 519 | 43.5% | **`+$5,037`** | 1.09 | 1.41 | **`$4,346`** | `+$4,385` | `-$2,129` | **`+$2,782`** |
| **C3: `1x $150` TP + `1x` BE (Flip)** | 519 | 43.5% | `+$4,592` | 1.08 | 1.40 | `$5,460` | `+$4,226` | `-$1,120` | `+$1,487` |
| **C4: `1x $200` TP + `1x` BE (Flip)** | 519 | 38.9% | `+$4,188` | 1.07 | 1.68 | `$6,921` | `+$4,338` | `-$2,322` | `+$2,173` |
| **C2: `1x $150` TP + `1x` BE + TSL** | 519 | 43.5% | `+$3,415` | 1.06 | 1.37 | `$5,651` | `+$4,391` | `-$1,373` | `+$398` |
| **B3: Hard TP `$400 / $300` SL** | 519 | 38.9% | `+$3,323` | 1.06 | 1.66 | `$6,731` | `+$4,871` | `-$4,447` | `+$2,900` |
| **AB1: TSL `$300/$200` + `$400` TP cap** | 519 | 43.4% | `+$3,207` | 1.06 | 1.38 | `$6,040` | `+$4,341` | `-$3,251` | `+$2,118` |
| **AB2: `ADX<20:$200TP | >=20:TSL`** | 519 | 47.6% | `+$755` | 1.01 | 1.12 | `$4,573` | `+$4,683` | `-$573` | `-$3,355` |
| **Stress: `$100 TP / $300 SL` (`0.33R`)** | 519 | 68.0% | **`-$5,359`** | 0.86 | 0.40 | `$6,536` | `+$379` | `-$2,633` | `-$3,105` |

*(For `P1_Fast Mode A`, all variants remained negative even at `$300` SL because `947` trades incur `$7,917` in IBKR commissions alone — `+$5,708` gross vs `-$2,209` net on Baseline.)*

---

## Key Finding #4: Mode A (Confirmed) Beats Mode C (Early △/▽) Everywhere

At `$150` SL (`2x MGC`, `P3_AsiaCore`):
- **Mode A** (`519` trades): `-$7,237` Baseline · `-$3,423` with A3 TSL.
- **Mode C** (`571` trades): `-$13,200` Baseline · `-$8,732` with A3 TSL.
Mode C fires ~10% more trades and gets stopped out noticeably more often during whipsaws.

---

## Takeaways & Recommendation

1. **Build Approach A (Pure Stepped TSL — our existing v1.0 plan) first.**
   - **Highest net profit (`+$6,163`) and Profit Factor (`1.11`)**, beating Baseline, Hard TP, A+B, and Approach C.
   - Raises win rate from `36.6%` → `43.2%` while cutting max drawdown (`$7,601` → `$7,027`).
2. **Do NOT use Approach A+B (`ADX < 20` Hard TP switch) or small Hard TP (`$50 / $150 SL`).**
   - `AB2` collapsed profit from `+$6,163` down to `+$755` because `ADX` lags right before breakouts, capping the exact big runners that pay for the chop losses.
   - `$50 TP / $150 SL` lost **`-$10,177`** even with a **`69.2%`** win rate.
3. **Approach C (`1x` Hard TP + `1x` BE Runner) is viable as a v1.1 comfort option — NOT a profit upgrade.**
   - `C3` (`1x $150 TP + 1x BE`, flip) made **`+$4,592`** (`MDD $5,460`, **28% lower DD** than Baseline) — smoother equity curve, slightly lower total profit than pure TSL (`+$6,163`).
   - Adding a tight `TSL` *on top* of `C3` (`C2`) actually reduced profit to `+$3,415`.
4. **Fix MGC sizing & session filter before worrying about Hard TP:**
   - **Cut MGC size from `2x` → `1x`** (or raise Hard SL to **`$300`** on `2x`) so your SL sits at **`~3× ATR(14)`** instead of `1.5× ATR(14)`.
   - Notice **London (`14:30–21:00 SGT`)** was negative on **every single variant** of `P3_AsiaCore` (`-$249` to `-$4,447`), while **Asia (`08:00–14:30 SGT`)** produced **`+$4,399` to `+$5,903`**. That matches `Preset 3`'s name (*Asia Core*).
   - Stick with **Mode A** (confirmed `Any Buy/Sell`) over **Mode C** (`Early △/▽`) on MGC 5m.
