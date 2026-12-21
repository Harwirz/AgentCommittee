"""Verify the preserved historical inventory and refresh its local navigation page."""

import csv
from collections import defaultdict
from pathlib import Path

from dev.tools.paths import ARCHIVE, local, quantum
from dev.tools.release import digest

CATEGORIES = {
    "releases": "旧发行包与校验文件",
    "reports": "阶段测试与打包日志",
    "verification": "各版本复验工作区",
    "lab": "两轮原生演练产物",
    "screenshots": "界面截图",
    "experiments": "收件队列实验",
    "reference": "外部参考代码快照",
    "builds": "原构建目录",
    "caches": "原测试、构建和解释器缓存",
}


def refresh(folder=ARCHIVE):
    manifest = local(folder / "inventory.csv", folder)
    counts = defaultdict(list)
    seen = set()
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            name = Path(row["Archive"])
            path = local(folder / name, folder)
            if name in seen or name.parts[0] not in CATEGORIES:
                raise ValueError(f"重复或未知分类 {name}")
            if path.stat().st_size != int(row["Bytes"]) or digest(path) != row["SHA256"].lower():
                raise ValueError(f"归档文件与迁移清单不符 {name}")
            seen.add(name)
            counts[name.parts[0]].append((row["Modified"][:10], int(row["Bytes"])))
    lines = [
        "# Agent Committee 本机历史档案",
        "",
        "仅供追溯，不是发布目录。不要上传本目录、运行来路未核对的历史程序或把旧程序接入现有数据。",
        "",
        "## 历次发行",
        "",
        "日期按旧文件实际归档分组。重打包或补写文件可能与 Git 提交日期不同。",
        "",
        "| 日期 | 版本 | 文件 |",
        "| --- | --- | --- |",
    ]
    releases = folder / "releases"
    for day in sorted(releases.glob("????-??-??"), reverse=True):
        for version in sorted(
            day.glob("v*"), key=lambda p: tuple(map(int, p.name[1:].split("."))), reverse=True
        ):
            rel = version.relative_to(folder).as_posix()
            # An extracted Windows runtime contains its own base_library.zip.
            assets = [item for item in version.iterdir() if item.is_file()]
            zips = [p for p in assets if p.suffix == ".zip"]
            wheels = [p for p in assets if p.suffix == ".whl"]
            checks = [p for p in assets if p.suffix == ".sha256" or p.name == "SHA256SUMS.txt"]
            lines.append(
                f"| {day.name} | [{version.name}]({rel}/) | {len(zips)} ZIP · {len(wheels)} wheel · {len(checks)} 份校验 |"
            )
    lines.extend(
        [
            "",
            "## 首次整理的原始文件",
            "",
            f"[原始清单](inventory.csv) 记录 {len(seen):,} 个文件的旧位置、归档路径、字节数、带时区的最后修改时间和 SHA-256。后续归档的整版产品沿用自己的校验文件。",
            "",
            "| 归属 | 文件修改日期 | 文件数 | 大小 |",
            "| --- | --- | ---: | ---: |",
        ]
    )
    for category, label in CATEGORIES.items():
        group = counts.get(category)
        if group:
            dates, sizes = zip(*group, strict=True)
            lines.append(
                f"| [{label}]({category}/) | {min(dates)} 至 {max(dates)} | {len(group):,} | {sum(sizes) / 2**20:.2f} MiB |"
            )
    lines += ["", f"清单 SHA-256　`{digest(manifest)}`", ""]
    local(folder / "README.md", folder).write_text("\n".join(lines), encoding="utf8", newline="\n")
    print("Verified initial archive", len(seen), "files", digest(manifest))


if __name__ == "__main__":
    quantum()
    refresh()
