# cRSI [V8] 5-Minute Backtest: MNQ1! vs. MGC1!

**Date:** 21 November 2026  
**Period:** 01 October 2026 – 20 November 2026 (`10,188` 5-minute bars each)  
**Trading Window:** 09:00 SGT – 24:00 SGT (`01:00 – 16:00 UTC`), flat at midnight SGT  
**Strategy Rules (1 Contract, Bar Close):**
* **Entry:** `cRSI [V8]` Primary Hook Arrow (`▲` for Long, `▼` for Short) using Adaptive Volatility Bands (`ub / db`) + Near-Miss Buffer (`2.0` pts, `Strict`: Candle Rejection AND Volume $\ge 1.2\times$).
* **Exit:** Opposite **Purple `cRSI` / Yellow `EMA 5` Signal Line Cross** (`Cross Down` exits Long, `Cross Up` exits Short), or opposite arrow / midnight session close.

---

## 1. Side-by-Side P&L Comparison Table (1 Contract)

| Metric | **MNQ1! 5m (V8 + Near-Miss)** | **MNQ1! 5m (Exact Arrows Only)** | **MGC1! 5m (V8 + Near-Miss)** | **MGC1! 5m (Exact Arrows Only)** |
| :--- | :---: | :---: | :---: | :---: |
| **Point Value** | \$2.00 / pt | \$2.00 / pt | \$10.00 / pt | \$10.00 / pt |
| **Total Trades** | 386 *(18 Near-Miss)* | 371 | 407 *(17 Near-Miss)* | 390 |
| **Wins / Losses** | 165 W / 221 L | 162 W / 209 L | 164 W / 240 L | 159 W / 228 L |
| **Win Rate** | 42.7% | **43.7%** | 40.3% | 40.8% |
| **Avg Win / Avg Loss** | +63.1 / -46.4 pts | +62.9 / -46.0 pts | +8.5 / -6.2 pts | +8.4 / -6.2 pts |
| **Long P&L (pts)** | -35.0 pts *(192 trades)* | **+122.8 pts** *(181 trades)* | -262.5 pts *(218 trades)* | -236.4 pts *(207 trades)* |
| **Short P&L (pts)** | **+210.0 pts** *(194 trades)* | **+462.8 pts** *(190 trades)* | **+171.8 pts** *(189 trades)* | **+160.5 pts** *(183 trades)* |
| **Net Points** | **+175.0 pts** | **+585.5 pts** | -90.7 pts | -75.9 pts |
| **Net P&L (\$)** | **+\$350** | **+\$1,171** | -\$907 | -\$759 |
| **Profit Factor** | **1.02** | **1.06** | 0.94 | 0.95 |
| **Max Drawdown** | 1,458.5 pts (\$2,917) | 1,327.0 pts (\$2,654) | 267.5 pts (\$2,675) | 266.1 pts (\$2,661) |

---

## 2. Key Takeaways

1. **Huge Upgrade on `MNQ1! 5m`**:
   * Exiting on the **Opposite Purple/Yellow Cross (`EMA 5`)** turned `MNQ1! 5m` from **-\$2,535** (opposite-arrow exit) into **+\$350** (with Near-Miss) and **+\$1,171** (Exact Arrows Only) — a **+\$3,700 improvement per contract**!
   * Avg Win (`+63.1 pts`) is **1.36x larger** than Avg Loss (`-46.4 pts`), so even at ~43% win rate the system stays profitable.
2. **Why `MGC1! 5m` Lagged (Counter-Trend Longs)**:
   * On Gold (`MGC1!`), **Shorts made +171.8 pts (+\$1,718)**, while buying counter-trend Long dips during Gold's Oct–Nov selloff lost **-262.5 pts (-\$2,625)**.
   * Filtering entries with your higher-timeframe trend (e.g., Supertrend / Ichimoku Cloud bias) avoids taking counter-trend Longs in a Gold downtrend.
3. **Near-Miss Buffer Impact**:
   * On both `MNQ1!` and `MGC1!`, the 17–18 extra Near-Miss entries slightly dragged net P&L compared to Exact Band-Touch Arrows only (e.g. `MNQ1!`: +\$350 vs +\$1,171). Keeping **`Enable Near-Miss Band Buffer`** as an optional toggle lets you turn it OFF for stricter automated rules or ON for discretionary visual alerts.
