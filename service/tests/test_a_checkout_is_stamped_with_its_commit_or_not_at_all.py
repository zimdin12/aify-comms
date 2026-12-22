"""`scripts/stamp.sh` names the commit of a checkout, or fails and leaves the stamp alone.

It wrote `unknown` and ended with 0 when git answered nothing, and the build went on (#109). That happened in a good
checkout: a shell with MSYS_NO_PATHCONV handed git a `/c/...` path that Windows programs cannot read.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from service.tests._launchers import bash

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/stamp.sh"


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "service").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts/stamp.sh")
    (tmp_path / "VERSION").write_text("9.9.9\n", encoding="utf-8")
    return tmp_path


def _git(folder, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=folder, check=True,
                          capture_output=True, text=True).stdout.strip()


def _stamp(folder, **env):
    clean = {key: value for key, value in os.environ.items() if key not in ("GIT_SHA", "GIT_BRANCH")}
    done = subprocess.run([bash(), (folder / "scripts/stamp.sh").as_posix()], capture_output=True, text=True, env={**clean, **env})
    file = folder / "service" / "_build_stamp.json"
    return done, json.loads(file.read_text(encoding="utf-8")) if file.exists() else None


def test_a_shell_that_converts_no_paths_still_stamps_the_commit(folder):
    _git(folder, "init", "-q")
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "c")
    done, stamp = _stamp(folder, MSYS_NO_PATHCONV="1", MSYS2_ARG_CONV_EXCL="*")
    assert done.returncode == 0, done.stderr
    assert stamp["sha"] == _git(folder, "rev-parse", "HEAD")


def test_a_checkout_without_a_commit_fails_and_keeps_the_stamp_it_had(folder):
    _git(folder, "init", "-q")
    (folder / "service" / "_build_stamp.json").write_text('{"sha": "before"}', encoding="utf-8")
    done, stamp = _stamp(folder)
    assert done.returncode != 0
    assert "git names no commit" in done.stderr
    assert stamp == {"sha": "before"}


def test_a_copy_without_git_is_stamped_unknown(folder):
    done, stamp = _stamp(folder, GIT_CEILING_DIRECTORIES=folder.parent.as_posix())
    assert done.returncode == 0, done.stderr
    assert stamp["sha"] == "unknown"
