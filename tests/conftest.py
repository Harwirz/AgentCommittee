import pytest

from committee.config import Settings
from committee.core import Team
from tests.support import Mock


@pytest.fixture()
def group(tmp_path):
    service = Team(tmp_path / "team.db", Settings())
    return service, Mock(service, "codex"), Mock(service, "antigravity")
