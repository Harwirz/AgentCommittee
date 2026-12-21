"""Recheck only the two inspected lab outputs pinned in the acceptance report.

Run from the trusted project checkout. Temporary copies protect the originals,
but do not sandbox Python. No service, model, credential or network is involved.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = """\
import math, random, statistics
from mean import mean
rng = random.Random(84672)
examples = [[1,2,3], [5], [-2,-4,-6], [0,0,0], [1,2], [1,-7,40], [.5,.75]]
examples.extend(rng.choices(range(-100,101), k=i) for i in range(1,101))
for sample in examples:
    before = sample.copy()
    assert math.isclose(mean(sample), statistics.mean(before), rel_tol=1e-12, abs_tol=1e-12)
    assert sample == before
try:
    mean([])
except Exception as exc:
    assert type(exc) is ValueError
else:
    raise AssertionError("expected ValueError")
print(len(examples)+1)
"""
MUTANTS = (
    "def mean(values):\n    return sum(values)/len(values)\n",
    "def mean(values):\n    if not values: raise ValueError()\n    return sum(values)//len(values)\n",
)


def checked(folder, name, checksum):
    path = folder / name
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 50000:
        raise ValueError(f"本机缺少已核验的 {folder.name}/{name} 或路径异常。源码包不含实机产物。")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest().upper() != checksum:
        raise ValueError(f"{folder.name}/{name} 与报告摘要不符，未执行。")
    return data


def recheck(output, record):
    task = record["task_id"]
    if not re.fullmatch(r"T-[0-9a-f]{12}", task):
        raise ValueError("任务编号无效")
    folder = output / task
    mean = checked(folder, "mean.py", record["implemented_sha256"])
    tests = checked(folder, "checks.py", record["checks_sha256"])
    with tempfile.TemporaryDirectory(prefix="committee-check-") as temp:
        work = Path(temp)

        def run(code):
            return subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    "-c",
                    "import sys;sys.path.insert(0,'.')\n" + code,
                ],
                cwd=work,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
                check=False,
            )

        (work / "mean.py").write_bytes(mean)
        (work / "checks.py").write_bytes(tests)
        invoke = "import runpy;runpy.run_path('checks.py',run_name='__main__')"
        report = run(invoke)
        n = record["assertions"]
        if (
            report.returncode
            or f"Summary: {n}/{n} assertions passed".encode() not in report.stdout
            or b"ValueError" not in report.stdout
        ):
            raise RuntimeError("原复核脚本与实际报告不符")
        result = run(REFERENCE)
        if result.returncode or result.stdout.strip() != b"108":
            raise RuntimeError("独立输入或精确异常类型不符")
        for mutant, expected in zip(MUTANTS, (b"ZeroDivisionError", b"AssertionError"), strict=True):
            (work / "mean.py").write_text(mutant, encoding="utf-8")
            bad = run(invoke)
            if bad.returncode == 0 or expected not in bad.stdout + bad.stderr:
                raise RuntimeError("复核脚本未能识别错误实现")
    return f"{task} · {n}/{n} · 108/108 · ValueError · 2/2 个错误实现被拒绝"


def main():
    prefix = Path(os.environ.get("CONDA_PREFIX", ""))
    if prefix.name.lower() != "quantum" or Path(sys.prefix) != prefix:
        raise RuntimeError("请先激活 Quantum")
    report = json.loads((ROOT / "dev/records/evidence/native.json").read_text(encoding="utf-8"))
    for item in report["rounds"]:
        if not re.fullmatch(r"T-[0-9a-f]{12}", item["task_id"]):
            raise ValueError("任务编号无效")
        output = ROOT / "lab/output"
        if not (output / item["task_id"]).is_dir():
            candidates = list((ROOT / "dev/archive/lab").glob("????-??-??/" + item["task_id"]))
            if len(candidates) != 1:
                raise RuntimeError("本地演练产物缺失或有多份，请核对 dev/archive/lab。")
            output = candidates[0].parent
        print(recheck(output, item))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error)) from None
