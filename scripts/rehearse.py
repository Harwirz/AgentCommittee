"""Read-only inventory imported into a temporary, offline service with no dispatchers."""

import json
import os
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from committee import launcher
from committee.clients import board_setup
from committee.config import Settings
from committee.lines import Lines
from committee.storage.layout import Layout
from committee.storage.upgrade import Upgrade, inventory, readonly


def rehearse(source, root, settings):
    layout = Layout(root / "AgentCommittee" / settings.project_id)
    upgrade = Upgrade(layout, settings)
    original = Counter()
    for _, path in inventory(source):
        with closing(readonly(path)) as db:
            original.update(dict(db.execute("SELECT state,COUNT(*) FROM delivery GROUP BY state")))
    counts = upgrade.install(rehearsal_source=source)
    recovered = Lines(upgrade.open())
    restored = Counter()
    for team in recovered.teams:
        with team.store.transaction(write=False) as db:
            restored.update(dict(db.execute("SELECT state,COUNT(*) FROM delivery GROUP BY state")))
    for name in board_setup.projects(layout.legacy):
        if board_setup.ready(layout.legacy, name):
            counts["prepared_projects"] = counts.get("prepared_projects", 0) + 1
    assert original.total() == restored.total()
    assert len(recovered.state()["lines"]) == counts["active"] + counts["history"]
    assert len(Lines(upgrade.open()).state()["lines"]) == len(recovered.state()["lines"])
    return dict(counts=counts, before=dict(original), after_restart=dict(restored))


def main():
    if (
        not __debug__
        or sys.platform != "win32"
        or Path(os.environ.get("CONDA_PREFIX", "")).name.lower() != "quantum"
    ):
        raise RuntimeError("请在 Windows 的 Quantum 环境运行。")
    settings = Settings()
    source = launcher.data_dir(settings)
    if Layout(source).active or not (source / "team.sqlite3").is_file():
        raise RuntimeError("本机无待升级旧库。")
    with tempfile.TemporaryDirectory(prefix="committee-rehearsal-") as folder:
        report = rehearse(source, Path(folder).resolve(), settings)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
