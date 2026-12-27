"""One temporary folder per test run, removed when the run ends.

Tests make folders with `tempfile.mkdtemp` and start shells, installers and Node programs that make their own. Each
call would need its own cleanup, and one that is forgotten, or never reached because a run was stopped, stays in the
system's temporary folder for good. So the run gets one folder, every process it starts inherits it, and the run
removes it. The bridge suite does the same (mcp/stdio/tests/run-all.mjs).
"""
import gc
import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest

PREFIX = "aify-comms-pytest-"
STALE_AFTER_SECONDS = 60 * 60
_run_folder: Path | None = None


def _remove_stale(parent: Path) -> None:
    """Folders of runs that were stopped before they could remove their own. A failure here never fails a run."""
    for folder in parent.glob(f"{PREFIX}*"):
        try:
            if folder.stat().st_mtime < time.time() - STALE_AFTER_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


def _remove(folder: Path) -> list[str]:
    """Remove `folder`; the names of what could not be removed. Windows keeps a file while a process has it open."""
    gc.collect()  # a run without workers may still hold a database that a test dropped without closing
    for pause in (0, 0.5, 1, 2):
        time.sleep(pause)
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return []
    return sorted(entry.name for entry in folder.iterdir()) or [folder.name]


def pytest_configure(config):
    global _run_folder
    if hasattr(config, "workerinput"):
        return  # an xdist worker inherits the folder of the run that started it
    system = Path(tempfile.gettempdir())
    _remove_stale(system)
    # pytest keeps `tmp_path` folders of the last three runs for inspection and prunes them itself: they stay outside.
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(system))
    _run_folder = Path(tempfile.mkdtemp(prefix=PREFIX))
    for name in ("TMPDIR", "TEMP", "TMP"):  # which one is read depends on the platform and the program
        os.environ[name] = str(_run_folder)
    tempfile.tempdir = None  # read the variables again


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session):
    result = yield
    if _run_folder is not None:
        left = _remove(_run_folder)
        if left:
            session.config.get_terminal_writer().line(f"\nThe run could not remove from {_run_folder}: {', '.join(left)}", red=True)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    return result


def pytest_unconfigure():
    if _run_folder is not None:
        shutil.rmtree(_run_folder, ignore_errors=True)  # a run that ended before its session did
