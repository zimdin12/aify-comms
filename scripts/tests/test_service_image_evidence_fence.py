"""The service Dockerfile's explicit COPY inputs leave retained history in the checkout.

This checks tracked build-context paths selected by COPY before .dockerignore, not a built image.
If the recipe stops using literal local COPY sources, update the inventory check with it.
"""

from pathlib import Path, PurePosixPath
import re
import subprocess

REPO = Path(__file__).resolve().parents[2]
FENCED = ("docs/evidence/", "docs/archive/")


def _copy_inventory(recipe: str, paths: set[str]) -> set[str]:
    sources = set()
    for match in re.finditer(r"^[ \t]*(COPY|ADD)\b([^\n]*)", recipe, re.I | re.M):
        command, operands = match.groups()
        words = operands.split()
        assert command.upper() == "COPY" and len(words) >= 2, match.group()
        for word in words[:-1]:
            source = PurePosixPath(word)
            assert re.fullmatch(r"[\w./-]+", word) and not word.startswith("-"), match.group()
            assert not source.is_absolute() and ".." not in source.parts, match.group()
            sources.add(source.as_posix())
    return {path for path in paths if any(src == "." or path == src or path.startswith(src + "/") for src in sources)}


def test_service_copies_runtime_but_not_tracked_evidence_or_archive():
    paths = set(subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO).decode().split("\0")) - {""}
    for prefix in FENCED:
        assert any(path.startswith(prefix) for path in paths), f"the checkout must retain {prefix}"
    recipe = (REPO / "Dockerfile").read_text(encoding="utf-8")
    copied = _copy_inventory(recipe, paths)
    assert {"service/main.py", "mcp/sse_server.py"} <= copied, "the inventory must see runtime inputs"
    assert not {p for p in copied if p.startswith(FENCED)}, "Dockerfile selects evidence or archive files"


def test_copy_inventory_would_find_a_broadened_copy():
    paths = {"service/main.py", "docs/evidence/trace.tsv", "docs/archive/receipt.json"}
    assert _copy_inventory("COPY service/ ./service/\n", paths) == {"service/main.py"}
    assert _copy_inventory("COPY docs/ ./docs/\n", paths) == paths - {"service/main.py"}
    assert _copy_inventory("COPY . .\n", paths) == paths
