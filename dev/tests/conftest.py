import pytest

from committee.config import Settings
from committee.core import Team
from dev.tests.support import Mock


@pytest.fixture(autouse=True)
def isolated_data_root(tmp_path, monkeypatch):
    """Never let temporary clients infer the layout from the user's installed service."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


@pytest.fixture()
def group(tmp_path):
    service = Team(tmp_path / "team.db", Settings())
    return service, Mock(service, "codex"), Mock(service, "antigravity")
