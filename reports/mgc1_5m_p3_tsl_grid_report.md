# MGC1! 5m, Preset 3 (Asia Core) Mode A: TSL grid sweep, 1x MGC, Hard SL $150

- Period: 2026-10-05 -> 2026-12-19 (15,123 bars, 519 trades per run), commission $4.18 RT.
- Grid: 205 combos (Trigger 50-300, Trail 40-200 with Trail <= Trigger, Step 10-60). Script: `scripts/backtest_mgc_tsl_grid.py`. Raw: `reports/mgc1_5m_p3_tsl_grid_oct_dec19.json`.
- Baseline (Hard SL $150, no TSL, flip exit): **+$2,963**, PF 1.10, MDD $3,801. Oct -$2,689 / Nov +$4,809 / Dec +$842.

## Top by net
| Trigger/Trail/Step | Net $ | PF | WR% | MDD $ | Oct | Nov | Dec | Neighbour avg $ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 125/50/60 | 3,605 | 1.13 | 45.7 | 2,305 | -1,484 | +3,137 | +1,952 | 2,389 |
| 125/100/25 | 3,472 | 1.13 | 46.6 | 3,395 | -2,288 | +2,794 | +2,966 | 1,787 |
| 125/50/25 | 3,221 | 1.12 | 45.7 | 2,339 | -1,494 | +3,170 | +1,546 | 2,360 |
| 150/40/25 | 3,183 | 1.11 | 41.4 | 2,306 | -1,324 | +2,657 | +1,850 | 2,495 |
| 150/100/25 | 3,082 | 1.11 | 43.2 | 3,514 | -2,388 | +2,470 | +3,000 | 1,828 |
| 125/40/15 | 3,019 | 1.11 | 44.7 | 2,263 | -1,518 | +2,739 | +1,797 | 2,750 |

## Most stable plateau (best neighbour-average): Trigger 125-150, Trail 40-50, Step 15-25
## Best return per drawdown: 125/50/60 (1.56), 100/40/15 (1.51)
## No combo was profitable in all three months or in both halves of the sample.
