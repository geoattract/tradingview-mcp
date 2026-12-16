import json
import os
from datetime import datetime, timezone

BASE = "/Users/melvin/.gemini/antigravity/brain/040a188e-9ee3-4768-ba8c-8112c1477930/.system_generated/steps"
OUT_DIR = "/Users/melvin/Documents/IDE-VS Code/tradingview-mcp/reports"
os.makedirs(OUT_DIR, exist_ok=True)

DATASETS = [
    ("MNQ1", "5m", 54, 55),
    ("MNQ1", "15m", 62, 63),
    ("MNQ1", "30m", 67, 68),
    ("MGC1", "5m", 134, 135),
    ("MGC1", "15m", 129, 130),
    ("MGC1", "30m", 139, 140),
]

for sym, tf, ohlcv_step, lbl_step in DATASETS:
    with open(f"{BASE}/{ohlcv_step}/output.txt") as f:
        ohlcv = json.load(f)
    with open(f"{BASE}/{lbl_step}/output.txt") as f:
        lbl = json.load(f)

    bars = ohlcv["bars"]
    labels = lbl["studies"][0]["labels"] if lbl.get("studies") else []
    xs = [l["x"] for l in labels]
    t0 = datetime.fromtimestamp(bars[0]["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    t1 = datetime.fromtimestamp(bars[-1]["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

    out_path = f"{OUT_DIR}/tv_{sym}_{tf}.json"
    with open(out_path, "w") as f:
        json.dump(
            {
                "symbol": sym,
                "timeframe": tf,
                "bar_count": len(bars),
                "total_available": ohlcv.get("total_available"),
                "bars": bars,
                "labels": labels,
            },
            f,
            indent=2,
        )

    print(
        f"{sym} {tf}: bars={len(bars)} (avail={ohlcv.get('total_available')}), "
        f"range={t0}..{t1} UTC, labels={len(labels)} (total={lbl['studies'][0]['total_labels']}), "
        f"x_range={min(xs) if xs else None}..{max(xs) if xs else None}"
    )
