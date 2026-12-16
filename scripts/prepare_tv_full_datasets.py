import json
import os
from datetime import datetime, timezone, timedelta

BASE = "/Users/melvin/.gemini/antigravity/brain/040a188e-9ee3-4768-ba8c-8112c1477930/.system_generated/steps"
OUT_DIR = "/Users/melvin/Documents/IDE-VS Code/tradingview-mcp/reports"
os.makedirs(OUT_DIR, exist_ok=True)

SGT = timezone(timedelta(hours=8))
OCT1_SGT_TS = int(datetime(2026, 10, 1, 0, 0, 0, tzinfo=SGT).timestamp())
print(f"OCT 1 00:00 +08:00 = {OCT1_SGT_TS} ({datetime.fromtimestamp(OCT1_SGT_TS, tz=timezone.utc)})")

DATASETS = [
    ("MNQ1", "5m", 236),
    ("MNQ1", "15m", 242),
    ("MNQ1", "30m", 248),
    ("MGC1", "5m", 229),
    ("MGC1", "15m", 220),
    ("MGC1", "30m", 214),
]

for sym, tf, step in DATASETS:
    with open(f"{BASE}/{step}/output.txt") as f:
        raw = json.load(f)
    res = raw["result"]
    bars = [
        {
            "time": b[0],
            "open": b[1],
            "high": b[2],
            "low": b[3],
            "close": b[4],
            "volume": b[5],
        }
        for b in res["bars"]
    ]
    t0_sgt = datetime.fromtimestamp(bars[0]["time"], tz=SGT).strftime("%Y-%m-%d %H:%M")
    t1_sgt = datetime.fromtimestamp(bars[-1]["time"], tz=SGT).strftime("%Y-%m-%d %H:%M")
    in_window = [b for b in bars if b["time"] >= OCT1_SGT_TS]
    w0_sgt = datetime.fromtimestamp(in_window[0]["time"], tz=SGT).strftime("%Y-%m-%d %H:%M")

    out_path = f"{OUT_DIR}/tv_full_{sym}_{tf}.json"
    with open(out_path, "w") as f:
        json.dump(
            {
                "symbol": sym,
                "timeframe": tf,
                "oct1_sgt_ts": OCT1_SGT_TS,
                "total_bars": len(bars),
                "bars_from_oct1": len(in_window),
                "bars": bars,
            },
            f,
        )

    print(
        f"{sym} {tf}: total_bars={len(bars)} ({t0_sgt}..{t1_sgt} +08:00), "
        f"from_oct1={len(in_window)} (starts {w0_sgt} +08:00)"
    )
