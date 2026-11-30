"""The customer package's validation harness must remain offline-only."""

import pytest

from validation import harness


@pytest.mark.parametrize("command", ["seed", "run", "notebook-run", "preflight-run", "teardown"])
def test_mutating_workspace_commands_are_removed(command, capsys):
    with pytest.raises(SystemExit) as exited:
        harness.main([command])
    assert exited.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
