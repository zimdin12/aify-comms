"""setup.sh creates the client folders that docker-compose.yml mounts, so Docker does not create them as root."""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from service.tests._launchers import bash

ROOT = Path(__file__).resolve().parents[2]
#: Taken from the compose file, so a folder mounted later has to be handled in setup.sh too.
MOUNTS = re.findall(r"\$\{(\w+_CONFIG_DIR):-~/(\.\w+)\}", (ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


@pytest.fixture
def setup_run(tmp_path):
    checkout, home = tmp_path / "checkout", tmp_path / "home"
    (checkout / "config").mkdir(parents=True)
    home.mkdir()
    for name in ("setup.sh", ".env.example", "config/service.example.json", "docker-compose.override.yml.example"):
        shutil.copyfile(ROOT / name, checkout / name)

    def run(env_file="", **shell):
        if env_file:
            (checkout / ".env").write_text(env_file, encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.endswith("_CONFIG_DIR")}
        env |= {"HOME": home.as_posix(), **shell}
        subprocess.run([bash(), "setup.sh"], cwd=checkout, env=env, check=True, capture_output=True)
        return sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.glob("*/*") if path.is_dir())
    return run


def test_every_mounted_folder_exists_after_setup(setup_run):
    assert len(MOUNTS) == 3
    assert setup_run() == ["checkout/config", *sorted(f"home/{folder}" for _, folder in MOUNTS)]


def test_a_folder_named_in_env_or_in_the_shell_is_created_instead(setup_run, tmp_path):
    made = setup_run('CLAUDE_CONFIG_DIR=~/claude-here  # a note\nCODEX_CONFIG_DIR="~/from-env"\n',
                     CODEX_CONFIG_DIR=(tmp_path / "home" / "from-shell").as_posix())
    assert made == ["checkout/config", "home/.hermes", "home/claude-here", "home/from-shell"]


def test_setup_changes_no_file_mode():
    listed = subprocess.run(["git", "ls-files", "-s", "scripts/*.sh"], cwd=ROOT, check=True, capture_output=True,
                            text=True).stdout.splitlines()
    assert listed and all(line.startswith("100755 ") for line in listed)
    assert "chmod" not in (ROOT / "setup.sh").read_text(encoding="utf-8")
