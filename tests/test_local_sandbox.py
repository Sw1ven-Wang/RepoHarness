import sys

import pytest

from RepoHarness.sandbox import Sandbox
from RepoHarness.storage import Store


@pytest.mark.parametrize("alias", ["python", "python3", "pytest"])
async def test_local_python_commands_use_runtime_without_path(tmp_path, monkeypatch, alias):
    sandbox = Sandbox(Store(tmp_path / "state"), "local")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("PATH", "")
    if alias == "pytest":
        args = ["--version"]
        expected = f"pytest {pytest.__version__}"
    else:
        args = ["-c", "import sys; print(sys.executable)"]
        expected = sys.executable

    result = await sandbox.run("local-test", workspace, [alias, *args])
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == expected
