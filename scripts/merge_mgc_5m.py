import json
from datetime import datetime, timezone, timedelta

SGT = timezone(timedelta(hours=8))

def norm(b):
    if isinstance(b, dict):
        return [int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume", 0))]
    return [int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5] if len(b) > 5 else 0)]

by_t = {}
for fn in ["reports/bars_mgc_5m_oct_dec26.json", "reports/tv_max_MGC1_5m.json"]:
    d = json.load(open(fn))
    arr = d if isinstance(d, list) else (d.get("bars") or d.get("data") or [])
    for b in arr:
        v = norm(b)
        by_t[v[0]] = v

fresh_raw = json.load(open("/Users/melvin/.gemini/antigravity/brain/5e05fccf-c9ef-4159-bc27-65ecf07c2726/.system_generated/steps/1350/output.txt"))
fresh = json.loads(fresh_raw["result"])
print("Fresh from TV: total_loaded=", fresh["n"], "filtered=", fresh["filtered"])
for b in fresh["bars"]:
    v = norm(b)
    by_t[v[0]] = v

merged = [by_t[t] for t in sorted(by_t.keys())]
out_path = "reports/mgc1_5m_oct_dec19_2026.json"
json.dump({"symbol": "COMEX_MINI:MGC1!", "resolution": "5", "count": len(merged), "bars": merged}, open(out_path, "w"))
fmt = lambda t: datetime.fromtimestamp(t, tz=SGT).strftime("%Y-%m-%d %H:%M SGT")
print(f"Merged saved -> {out_path}: n={len(merged)} | {fmt(merged[0][0])} -> {fmt(merged[-1][0])}")

gaps = []
for i in range(1, len(merged)):
    dt = merged[i][0] - merged[i - 1][0]
    if dt > 7200:
        d0 = datetime.fromtimestamp(merged[i - 1][0], tz=SGT)
        if d0.weekday() < 4 or dt > 172800:
            gaps.append((fmt(merged[i - 1][0]), fmt(merged[i][0]), round(dt / 3600, 1)))
print(f"Non-weekend gaps >2h: {len(gaps)}")
for g in gaps[:10]:
    print("  gap:", g)
