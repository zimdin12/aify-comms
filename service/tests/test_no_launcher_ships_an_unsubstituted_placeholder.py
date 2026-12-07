"""No launcher this installer renders carries a literal `@@TOKEN@@`.

A placeholder the renderer does not know survives into the installed launcher as literal text, and
install.sh still exits 0 and `bash -n` still passes -- it is valid shell, just wrong. `@@MCP_TRANSPORT@@`
did exactly this: the templates gained a transport branch, aify-wrapper's installer substituted it,
aify-comms' did not, and every launcher rendered here compared the literal string `@@MCP_TRANSPORT@@`
to "sse". False, so it took the stdio arm and worked by accident, for a value nobody had chosen.

THE HOLE WAS THE SCOPE, not the absence of a check. A claude-only version of this test caught it,
because claude happened to be the template that changed. Hermes and pi had no such test at all, so the
same mistake in either would have rendered literally with nothing to notice -- the same shape as the
1000-line gate reading `service/**` only, where an unguarded population reports green exactly like a
guarded one.

Rendering uses `--emit-wrappers`, which exits before npm, MCP registration and any environment
mutation, so this runs on a machine with a live fleet without touching it.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from service.tests._launchers import (
    INSTALL_SH as INSTALL, NOWHERE_URL, REPO as ROOT, bash as _bash,
    emittable_clients, render, render_into, rendered_files,
)

# Every client install.sh can render is DERIVED in `_launchers`, not listed here, so a new one
# cannot arrive ungoverned the way hermes and pi did. The render is cached for the session there
# too: this file's four-client scan was 42.5 seconds of the suite, all of it install.sh.
PLACEHOLDER = re.compile(r"@@[A-Z0-9_]+@@")


def test_the_template_scan_finds_every_client():
    """Positive control. A regex that found two names would silently halve this test's coverage."""
    clients = emittable_clients()
    assert {"claude", "codex", "hermes", "pi"} <= set(clients), clients


def test_the_placeholder_pattern_can_actually_match_one():
    """Negative control: the detector must be able to say PRESENT, or its absences mean nothing."""
    assert PLACEHOLDER.findall('if [ "@@MCP_TRANSPORT@@" = "sse" ]') == ["@@MCP_TRANSPORT@@"]
    assert PLACEHOLDER.findall('if [ "stdio" = "sse" ]') == []


def _leftover(files: dict[str, str]) -> dict[str, list[str]]:
    """Which rendered files kept a placeholder, and which one. Named, because the remedy differs
    per parameter and a bare boolean sends the reader back to render it themselves."""
    return {
        name: sorted(set(PLACEHOLDER.findall(text)))
        for name, text in files.items() if PLACEHOLDER.search(text)
    }


def test_no_client_renders_a_literal_placeholder():
    offences = {}
    for client in emittable_clients():
        leftover = _leftover(render(client))
        if leftover:
            offences[client] = leftover
    assert not offences, (
        f"launchers rendered with literal placeholders: {offences}. A template parameter reached "
        "a rendered launcher as a literal. That is how @@MCP_TRANSPORT@@ forced every launcher "
        "onto the stdio arm for a value nobody chose, and how @@SERVICE_NAME@@ later made the "
        "rendered MCP config name a server called `@@SERVICE_NAME@@` and hung "
        "claude-wrapper-behaviour.test.js at 200 seconds. Substitute it in "
        "render_wrapper_template, or ask why aify-wrapper added a parameter this repo does not "
        "fill."
    )


def test_help_runs_clean_and_says_nothing_on_stderr():
    """`bash -n` parses; it does not run. Stray text above `set -euo pipefail` is valid shell that
    executes as a command, so a documentation line pasted into the file header becomes a
    "command not found" on every invocation -- and because it lands before `set -e`, the script
    carries on and exits 0. That is what happened while adding --mcp-transport to the usage text:
    the anchor matched the commented copy in the header instead of the usage function, `bash -n`
    passed, and `--help` still printed usage. The only visible difference was on stderr.
    """
    result = subprocess.run(
        [_bash(), INSTALL.as_posix(), "--help"], capture_output=True, text=True, cwd=ROOT
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.strip() == "", f"--help wrote to stderr: {result.stderr!r}"
    assert "--client" in result.stdout, "--help printed no usage"


# Kept here with the placeholder scan so xdist loadfile reuses the same immutable first renders.
LAUNCHERS = {
    "claude": ["claude-aify"],
    "codex": ["codex-aify"],
    "hermes": ["hermes-aify"],
    "pi": ["pi-aify", "omp-aify"],
}
REPLACEMENT_URL = "http://127.0.0.2:2"


class AReinstallReplacesEveryLauncher(unittest.TestCase):
    """Bash reads a running launcher from its current file offset after the runtime exits.

    The installer used to rewrite Claude, Codex and Pi launchers in place. Seven claude-aify
    launchers were running on 2026-09-15 when a reinstall would have put different text at their
    offsets. Only Hermes staged and renamed its launcher. The in-place control proves the inode
    check can also report the same file, rather than always reporting a replacement.
    """

    def setUp(self):
        self.bash = _bash()
        if not (ROOT / "mcp/stdio/node_modules/aify-wrapper/wrappers").is_dir():
            self.skipTest("aify-wrapper package not installed - run 'npm install' in mcp/stdio")
        self.tmp = Path(tempfile.mkdtemp(prefix="aify-reinstall-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _seed_launchers(self, client, names):
        snapshot = rendered_files(client)
        folder = self.tmp / client
        folder.mkdir()
        paths = [folder / name for name in names]
        for path in paths:
            file = snapshot[path.name]
            with path.open("xb") as output:
                output.write(file.content)
            path.chmod(file.mode)
            self.assertEqual(path.read_bytes(), file.content, f"{path.name}: seed bytes changed")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), file.mode, f"{path.name}: seed mode changed")
            self.assertIn(NOWHERE_URL, file.text(), f"{path.name}: seed does not carry the first endpoint")
        return paths

    def _bash_reader(self, path: Path, readers: ExitStack) -> subprocess.Popen:
        """Hold the Bash file descriptor after reading one line, as a running launcher does."""
        script = 'exec 3<"$1"; IFS= read -r _ <&3; echo held; IFS= read -r _; cat <&3'
        reader = readers.enter_context(subprocess.Popen(
            [self.bash, "-c", script, "reader", path.as_posix()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        ))
        readers.callback(reader.kill)
        self.assertEqual(reader.stdout.readline(), b"held\n", f"control: the reader opened {path.name}")
        return reader

    def test_a_second_render_puts_a_new_file_at_every_launcher_path(self):
        """A replacement must not rewrite the inode a running launcher still reads."""
        for client, names in LAUNCHERS.items():
            with self.subTest(client=client):
                paths = self._seed_launchers(client, names)
                before = {path.name: (path.stat(), path.read_text(encoding="utf-8")) for path in paths}
                with ExitStack() as readers:
                    held = [self._bash_reader(path, readers) for path in paths]
                    render_into(client, self.tmp / client, self.tmp / f"{client}-home", url=REPLACEMENT_URL)
                    for path, reader in zip(paths, held, strict=True):
                        old_stat, old_text = before[path.name]
                        new_stat = path.stat()
                        self.assertNotEqual(new_stat.st_ino, old_stat.st_ino, f"{path.name} was rewritten in place")
                        self.assertIn(REPLACEMENT_URL, path.read_text(encoding="utf-8"), f"control: {path.name} was not re-rendered")
                        # Keep the bound so a stuck handoff reaches the cleanup that kills the reader.
                        rest, _ = reader.communicate(b"go\n", timeout=60)
                        self.assertEqual(rest.decode("utf-8"), old_text.split("\n", 1)[1], f"a running reader of {path.name} read on into the new text")
                        self.assertTrue(os.access(path, os.X_OK) or os.name == "nt", f"{path.name} lost its execute bit")
                        self.assertEqual(stat.S_IMODE(new_stat.st_mode), stat.S_IMODE(old_stat.st_mode), f"{path.name} changed mode")
                leftovers = [path.name for path in (self.tmp / client).iterdir() if ".render." in path.name or ".tmp." in path.name]
                self.assertEqual(leftovers, [], "a staged file was left beside the launchers")

    def test_control_a_file_rewritten_in_place_keeps_its_identity(self):
        path = self.tmp / "in-place"
        path.write_text("one\n", encoding="utf-8")
        before = path.stat().st_ino
        with open(path, "r+", encoding="utf-8") as handle:
            handle.write("two\n")
        self.assertEqual(path.stat().st_ino, before)
        self.assertNotEqual(before, 0, "this filesystem reports no file identity, so the check above proves nothing")
