import json
import runpy
from pathlib import Path

mean = runpy.run_path(str(Path(__file__).with_name("mean.py")))["mean"]
checks = []
for values, expected in [([1, 2], 1.5), ([7], 7), ([-3, 1], -1), ([0, 0], 0)]:
    actual = mean(values)
    checks.append({"values": values, "expected": expected, "actual": actual, "ok": actual == expected})
try:
    mean([])
except Exception as exc:
    empty = type(exc).__name__
else:
    empty = "no exception"
checks.append({"values": [], "expected": "ValueError", "actual": empty, "ok": empty == "ValueError"})
print(json.dumps({"count": len(checks), "passed": sum(case["ok"] for case in checks), "checks": checks}))
raise SystemExit(0 if all(case["ok"] for case in checks) else 1)
