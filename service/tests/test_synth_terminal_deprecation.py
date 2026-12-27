"""A synth terminal_session row stands in for a PTY only where the worker has none: a wrapper-backed runtime's
wrapper PTY IS the terminal, and a second row beside it is a duplicate console."""
import pytest

from service.routers.agents.shared import _synth_terminal_should_be_created


@pytest.mark.parametrize("runtime, created", [("codex", False), ("hermes", False), ("pi", True), ("opencode", True)])
def test_only_a_runtime_without_a_wrapper_pty_gets_a_synth_terminal(runtime, created):
    assert _synth_terminal_should_be_created(runtime) is created
