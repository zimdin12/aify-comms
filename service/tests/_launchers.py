r"""Render install.sh's launchers ONCE per (client, flags), for the whole pytest session.

WHY. Twelve test files each render launchers, each with a private copy of the same two helpers, and
each paying a full `bash install.sh --emit-wrappers` run per test. Measured 2026-08-29 on this host:
one render is 8.5--10s, and the slowest 25 tests in a 609s python suite were almost all renders --
`test_no_client_renders_a_literal_placeholder` alone was 42.5s for four of them.

The render is a FIXTURE, not the subject. What each of those tests asserts is a different property of
one artifact, so rendering it 60 times proves the same thing 59 extra times. `--emit-wrappers` is
deterministic given the same arguments: it writes the launchers and EXITS before npm, MCP
registration, hook install or any environment mutation.

The cache holds immutable bytes and modes, never a shared directory or home. The bridge suite
once shared a directory and picked up a stub installed by an earlier test. Text readers use
render(); tests needing an existing file can materialize it in their own directory.

Keyed by the FULL argument list, so `--with-hook` and `--delegate-spawns` are different
artifacts and never answer for each other.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO / "install.sh"

#: Reachable by nothing. A render pointed at the operator's real 8800 would bake a live endpoint into
#: launchers a test then runs, and this suite runs on a box with a working fleet.
NOWHERE_URL = "http://127.0.0.2:1"

@dataclass(frozen=True)
class RenderedFile:
    content: bytes
    mode: int

    def text(self) -> str:
        return self.content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


_CACHE: dict[tuple[str, ...], Mapping[str, RenderedFile]] = {}


def bash() -> str:
    """The RESOLVED bash, never the bare name.

    On Windows the bare word finds System32's WSL bash first, which cannot open a C: path at all and
    exits 127 on every form. aify-env shipped this same shadowing bug and could not launch anything.
    """
    found = shutil.which("bash")
    if not found:
        pytest.skip("bash not on PATH")
    return found


#: Written by the stand-in `hermes` whenever the installer runs it. A render must leave it absent.
HERMES_RAN = "hermes-ran.log"


def _render_env(home: Path) -> dict[str, str]:
    """Keep tool discovery, but never read registry, credentials, startup hooks or Hermes from the host.

    Hermes is the one client the renderer would otherwise RUN: install.sh asks `hermes config path`
    for its install root and its config root, and a real Hermes given a fresh home bootstraps that home
    and fetches its plugin catalog. Both roots are given here as fixture folders, which install.sh reads
    first, and the only `hermes` it can find is a stand-in that records being run and fails.
    """
    system = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT"}
    env = {key: value for key, value in os.environ.items() if key.upper() in system}
    sentinel_bin = home / "sentinel-bin"
    for folder in (home / "hermes-home", home / "hermes-install", sentinel_bin):
        folder.mkdir(parents=True, exist_ok=True)
    stand_in = sentinel_bin / "hermes"
    stand_in.write_text(f'#!/bin/sh\necho "$*" >> "{(home / HERMES_RAN).as_posix()}"\nexit 97\n',
                        encoding="utf-8", newline="\n")
    stand_in.chmod(0o755)
    env.update(
        HOME=home.as_posix(), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
        TMPDIR=home.as_posix(), TMP=str(home), TEMP=str(home),
        AIFY_SERVICE_REGISTRY=(home / "services.json").as_posix(),
        HERMES_HOME=(home / "hermes-home").as_posix(),
        AIFY_HERMES_INSTALL_ROOT=(home / "hermes-install").as_posix(),
        AIFY_HERMES_COMMAND=stand_in.as_posix(),
        PATH=os.pathsep.join([str(sentinel_bin), env.get("PATH", "")]),
    )
    return env


def seed_render_registry(registry: Path, url: str = NOWHERE_URL, env: dict[str, str] | None = None,
                         *, repo: Path = REPO) -> dict[str, str]:
    """Use the real service writer, including its owned Claude channel declaration."""
    if env is None:
        env = _render_env(registry.parent / "render-home")
    bridge = repo / "mcp" / "stdio"
    subprocess.run(
        ["node", str(bridge / "register-service-cli.mjs"), str(registry), url, bridge.as_posix()],
        env={**env, "CREDENTIAL_REF": ""}, capture_output=True, text=True, check=True,
    )
    return {**env, "AIFY_SERVICE_REGISTRY": registry.as_posix()}


def render_into(client: str, out: Path, home: Path, *extra: str, url: str = NOWHERE_URL) -> None:
    """Run the real renderer against an owned home and output directory."""
    env = _render_env(home)
    if client == "claude":
        env = seed_render_registry(home / "services.json", url, env)
    result = subprocess.run(
        [bash(), INSTALL_SH.as_posix(), "--client", client, url, *extra,
         "--emit-wrappers", out.as_posix()],
        capture_output=True, text=True, cwd=REPO, env=env,
    )
    ran = home / HERMES_RAN
    assert not ran.exists(), f"{client}: the render ran hermes: {ran.read_text(encoding='utf-8')}"
    assert result.returncode == 0 and (out / f"{client}-aify").is_file(), (
        f"{client}: nothing rendered (exit {result.returncode})\n{result.stdout}{result.stderr}"
    )


def rendered_files(client: str, *extra: str, url: str = NOWHERE_URL) -> Mapping[str, RenderedFile]:
    """Every emitted file, including strict variants and aliases, with its original bytes and mode."""
    key = (client, url, *extra)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    with tempfile.TemporaryDirectory(prefix="aify-render-") as scratch:
        root = Path(scratch)
        out = root / "out"
        out.mkdir()
        render_into(client, out, root / "home", *extra, url=url)
        files = {
            path.name: RenderedFile(path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
            for path in sorted(out.iterdir()) if path.is_file()
        }
    frozen = MappingProxyType(files)
    _CACHE[key] = frozen
    return frozen


def render(client: str, *extra: str, url: str = NOWHERE_URL) -> Mapping[str, str]:
    """Return the immutable text view used by the launcher assertions."""
    return MappingProxyType({name: file.text() for name, file in rendered_files(client, *extra, url=url).items()})


def launcher(client: str, *extra: str, name: str | None = None, url: str = NOWHERE_URL) -> str:
    """One rendered launcher's text. `name` defaults to the client's own launcher."""
    return render(client, *extra, url=url)[name or f"{client}-aify"]


def emittable_clients() -> list[str]:
    """The clients `--emit-wrappers` can render, read out of install.sh's own template mapping.

    DERIVED, never listed. A hand-kept list left hermes and pi ungoverned by the placeholder scan for
    as long as it existed, and an unguarded population reports green exactly like a guarded one.
    """
    names = sorted(set(
        line.split("-aify.sh.in")[0].rsplit('"', 1)[-1].rsplit("/", 1)[-1]
        for line in INSTALL_SH.read_text(encoding="utf-8").splitlines()
        if "-aify.sh.in" in line
    ))
    names = [n for n in names if n.isalpha()]
    assert names, "no wrapper templates named in install.sh; a caller would render nothing"
    return names
