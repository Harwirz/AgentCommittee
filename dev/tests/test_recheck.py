"""Exercise proof replay only on temporary, synthetic code."""

import hashlib

import pytest

from dev.exercises.demo import FIXED
from dev.tools import recheck


def fixture(tmp_path):
    item = {"task_id": "T-000011112222", "assertions": 2}
    folder = tmp_path / item["task_id"]
    folder.mkdir()
    pairs = [
        ("mean.py", "implemented_sha256", FIXED),
        (
            "checks.py",
            "checks_sha256",
            """from mean import mean
assert mean([1, 2]) == 1.5
try:
    mean([])
except Exception as exc:
    print(type(exc).__name__)
    assert type(exc) is ValueError
else:
    raise AssertionError()
print("Summary: 2/2 assertions passed")
""",
        ),
    ]
    for filename, key, code in pairs:
        data = code.encode()
        (folder / filename).write_bytes(data)
        item[key] = hashlib.sha256(data).hexdigest().upper()
    return folder, item


def test_replay_uses_copies_and_rejects_weak_assertions(tmp_path):
    folder, item = fixture(tmp_path)
    assert "108/108" in recheck.recheck(tmp_path, item)
    assert (folder / "mean.py").read_bytes() == FIXED.encode()
    tests = folder / "checks.py"
    weak = tests.read_bytes().replace(b"type(exc) is ValueError", b"isinstance(exc,Exception)")
    tests.write_bytes(weak)
    item["checks_sha256"] = hashlib.sha256(weak).hexdigest().upper()
    with pytest.raises(RuntimeError, match="错误实现"):
        recheck.recheck(tmp_path, item)


def test_replay_refuses_unknown_files_before_starting_python(tmp_path, monkeypatch):
    folder, item = fixture(tmp_path)
    monkeypatch.setattr(recheck.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected execution"))
    (folder / "checks.py").write_bytes(b"changed")
    with pytest.raises(ValueError, match="摘要不符"):
        recheck.recheck(tmp_path, item)
    with pytest.raises(ValueError, match="编号无效"):
        recheck.recheck(tmp_path, {**item, "task_id": "../out"})
