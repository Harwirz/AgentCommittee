"""Create one private practice workspace from the tracked template. Never replace an existing lab."""

from dev.tools.paths import ROOT, local, quantum
from dev.tools.release import FILES, inputs


def prepare(root=ROOT):
    destination = local(root / "lab", root)
    template = inputs([pattern for pattern in FILES if pattern.startswith("dev/lab/")])
    if not template:
        raise RuntimeError("缺少联调模板。")
    destination.mkdir(exist_ok=False)
    for name, data in template.items():
        path = local(destination / name.removeprefix("dev/lab/"), destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
    print("Created private lab", destination)


if __name__ == "__main__":
    quantum()
    try:
        prepare()
    except FileExistsError:
        raise SystemExit("已存在 lab，保留原文件和客户端设置。") from None
