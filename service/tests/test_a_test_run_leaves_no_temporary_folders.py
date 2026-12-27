"""A pytest run leaves no folder in the system's temporary folder (`conftest.py` at the repository's root).

Each case runs that conftest over a small suite of its own, in a temporary folder made for the case.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEAKS = """
import subprocess, sys, tempfile

def test_passes():
    tempfile.mkdtemp(prefix="aify-own-")

def test_fails():
    tempfile.mkdtemp(prefix="aify-failed-")
    assert False

def test_a_program_it_starts():
    subprocess.run([sys.executable, "-c", "import tempfile; tempfile.mkdtemp(prefix='aify-child-')"], check=True)
"""
HOLDS = """
import shutil, tempfile

def test_keeps_its_folder():
    tempfile.mkdtemp(prefix="aify-held-")
    shutil.rmtree = lambda *args, **kwargs: None  # as when Windows refuses because the folder is in use
"""


def _run(tmp_path: Path, test_file: str, *args: str, with_conftest: bool = True):
    suite, temp = tmp_path / "suite", tmp_path / "temp"
    suite.mkdir()
    temp.mkdir()
    (suite / "test_small.py").write_text(test_file, encoding="utf-8")
    (suite / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    if with_conftest:
        shutil.copy(ROOT / "conftest.py", suite)
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", *args], cwd=suite, env=env, capture_output=True, text=True)
    return done, sorted(entry.name for entry in temp.iterdir() if entry.name.startswith("aify-"))


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["one process", "two workers"])
def test_nothing_is_left_when_tests_pass_fail_or_start_programs(tmp_path, workers):
    done, left = _run(tmp_path, LEAKS, *workers)
    assert "1 failed, 2 passed" in done.stdout, done.stdout + done.stderr
    assert left == []


def test_without_the_conftest_the_same_suite_leaves_three_folders(tmp_path):
    _, left = _run(tmp_path, LEAKS, with_conftest=False)
    assert [name.rsplit("-", 1)[0] for name in left] == ["aify-child", "aify-failed", "aify-own"]


def test_what_could_not_be_removed_is_named_and_fails_the_run(tmp_path):
    done, left = _run(tmp_path, HOLDS)
    assert "1 passed" in done.stdout and done.returncode == 1, done.stdout + done.stderr
    assert "could not remove from" in done.stdout and "aify-held-" in done.stdout
    assert len(left) == 1 and left[0].startswith("aify-comms-pytest-")
