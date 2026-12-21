"""Exercise the Windows helper only against a known fixture under a temporary directory."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows launchers")


@pytest.mark.parametrize("cold", [False, True])
def test_lab_runner_does_not_depend_on_a_conda_shell_function(tmp_path, cold):
    shell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
    assert shell and Path(sys.prefix).name.lower() == "quantum"
    root = tmp_path / "演示 项目"
    name = "T-abcdef012345"
    sample = root / "output" / name
    sample.mkdir(parents=True)
    runner = shutil.copyfile(Path(__file__).parents[2] / "dev/lab" / "Check.ps1", root / "Check.ps1")
    (sample / "mean.py").write_text(
        "def mean(values): return sum(values) / len(values)\n", encoding="utf-8"
    )
    (sample / "checks.py").write_text(
        "import sys,os\nfrom pathlib import Path\nfrom mean import mean\n"
        "assert Path(sys.prefix)==Path(os.environ['CONDA_PREFIX'])\n"
        "assert Path(sys.prefix).name.lower()=='quantum'\n"
        "assert mean([1,2])==1.5 and __debug__\nprint('quantum-fixture-ok')\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    if cold:
        # No Conda shell function, executable on PATH, or activated environment.
        # Leave only the trusted Conda installation locator for other machines.
        for field in ("CONDA_PREFIX", "CONDA_DEFAULT_ENV", "CONDA_EXE", "CONDA_SHLVL"):
            env.pop(field, None)
        env["PATH"] = os.pathsep.join(
            [os.environ["SYSTEMROOT"], os.path.join(os.environ["SYSTEMROOT"], "System32")]
        )
        (root / "conda.py").write_text(
            "raise RuntimeError('workspace conda must not be imported')\n", encoding="ascii"
        )
        assert not shutil.which("conda.exe", path=env["PATH"])
    env["PYTHONOPTIMIZE"] = "1"
    cmd = [shell, "-NoProfile", "-NonInteractive", "-File", str(runner), "-TaskId"]

    def invoke(identifier):
        return subprocess.run(
            [*cmd, identifier],
            cwd=root,
            env=env,
            timeout=45,
            capture_output=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    result = invoke(name)
    assert result.returncode == 0 and b"quantum-fixture-ok" in result.stdout
    assert not (sample / "__pycache__").exists()
    invalid = invoke("../" + name)
    assert invalid.returncode != 0 and b"quantum-fixture-ok" not in invalid.stdout
