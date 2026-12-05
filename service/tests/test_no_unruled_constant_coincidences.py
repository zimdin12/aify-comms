"""Two modules holding the SAME set under DIFFERENT names is a ruling waiting to be made.

`test_no_forked_declarations.py` catches a fork by NAME. This gate keys on VALUE instead, which finds
two things that one cannot: a fork under DIFFERENT names, where nothing about `_TERMINAL_END_STATUSES`
in one file suggests going to look for `_SESSION_DELETE_ALLOWED_STATUSES` in another; and a fork in a
module outside that gate's POPULATION, which is `service/api_core/*.py` versus the control plane.

BOTH SHOWED UP ON THE FIRST RUN, which is the evidence a synthetic probe cannot give. The by-name miss
was real: `_NATIVE_MANAGED_RUNTIMES` is declared in `service/api_core/runtime.py` AND in
`service/db.py` — same name, same members — and was invisible because `db.py` is not in the other
gate's population. Its comment claimed it was "kept in sync with ... service/routers/api_v2.py", a file
that has declared nothing since v0.5.4.

The class is not hypothetical. v0.5.4 removed three constants from the control plane that nothing read,
two of them undetected value-forks: `_TERMINAL_DEAD_STATUSES` was character-identical to
`api_core/terminal_status._TERMINAL_END_STATUSES`, and `TERMINAL_DEAD_STATUSES` was a THIRD variant
differing by `exited` versus `completed`. Those were dead, so nothing broke — but a live third variant
is exactly finding N7, where two managed-worker sweeps disagreed about `degraded`.

COINCIDENCE IS NOT IDENTITY, AND THIS GATE DOES NOT SAY MERGE. This repo has already ruled the other
way once, in `service/routers/sessions.py`: `SESSION_CLEAN_HISTORY_STATUSES` is "deliberately NOT the
same set as `_SESSION_DELETE_ALLOWED_STATUSES`, and the difference is load-bearing" —
"safe to eventually delete" is not "not worth showing". Collapsing sets because they happen to match
today is how that regression happened. So a group here needs a RULING, not a merge: either these are
one concept and should have one owner, or they are different questions with the same answer today and
must be free to diverge.

WHAT IS NOT REPORTED: a group inside a single module (that is the by-name gate's job), and anything
already ruled below. A new group fails until someone decides which kind it is.
"""

from __future__ import annotations

import ast
import os
import subprocess
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent

#: The known coincidences: {value: (exact holders, ruling)}. A group listed here has been looked at;
#: a group not listed here has not.
#:
#: THE HOLDERS ARE PART OF THE RULING, and that is not decoration. The first version keyed only on the
#: value, and a probe adding a FOURTH holder of an already-ruled set passed silently — the exemption
#: covered the value forever, for any number of future declarations. A ruling is a judgement about
#: specific places, so it expires the moment the places change: a new holder has not been ruled on and
#: must fail until someone extends the entry.
RULINGS = {
    frozenset({"codex", "pi", "opencode", "hermes"}): ({
        "service/api_core/runtime.py:_NATIVE_MANAGED_RUNTIMES",
        "service/db.py:_NATIVE_MANAGED_RUNTIMES",
    }, (
        "ONE CONCEPT, TWO COPIES, AND THE SECOND CANNOT BECOME AN IMPORT.\n"
        "  api_core/runtime._NATIVE_MANAGED_RUNTIMES — the owner.\n"
        "  db._NATIVE_MANAGED_RUNTIMES — same name, same members, declared as a tuple.\n"
        "`service/db.py` sits BELOW api_core (three api_core modules import it; it imports none), so\n"
        "importing the owner would invert the layering and close a package-level cycle. There is a\n"
        "THIRD copy in `mcp/stdio/dispatch-execution.js`, which cannot import a Python name at all.\n"
        "Governed by content comparison in `test_native_managed_runtimes_parity.py` — the response a\n"
        "duplication finding earns is an agreement test, not a merge."
    )),
}

#: Sets this small carry no information — `{0, 1}` or `{'a'}` coinciding says nothing about design.
MIN_ELEMENTS = 3


def _product_sources(repo: Path):
    # The index, not the directory contents, defines the product. npm installs Python files too.
    names = subprocess.check_output(["git", "ls-files", "--cached", "-z", "--", "service", "mcp"], cwd=repo)
    for name in names.split(b"\0"):
        path = Path(os.fsdecode(name))
        if path.suffix == ".py" and "__pycache__" not in path.parts and "tests" not in path.parts:
            yield repo / path


def _literal(node: ast.AST):
    """The node's value if it is a plain collection literal, else None."""
    if not isinstance(node, (ast.Set, ast.Tuple, ast.List)):
        return None
    try:
        value = ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None
    if not all(isinstance(v, (str, int, float, bool)) for v in value):
        return None
    return frozenset(value)


def constant_groups(repo: Path = REPO) -> dict[frozenset, list[tuple[str, str, int]]]:
    """{value: [(module, name, line)]} for every top-level collection constant."""
    groups: dict[frozenset, list[tuple[str, str, int]]] = defaultdict(list)
    for path in _product_sources(repo):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:  # pragma: no cover - another test's failure
            continue
        relative = path.relative_to(repo).as_posix()
        for node in tree.body:
            # BOTH binding forms. Walking `ast.Assign` alone missed `X: frozenset[str] = {...}`, and
            # the annotated form is not rare here — twelve module-level collection constants use it,
            # including most of the process-global caches. A forked constant written that way was
            # invisible to a gate whose entire subject is finding forked constants. Adding it
            # surfaced ZERO new groups, so this is preventive rather than a backlog: it costs nothing
            # today and stops the next annotated declaration from hiding.
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value_node = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
                targets = [node.target.id]
                value_node = node.value
            else:
                continue
            value = _literal(value_node)
            if value is None or len(value) < MIN_ELEMENTS:
                continue
            for name in targets:
                groups[value].append((relative, name, node.lineno))
    return groups


def holders(places: list[tuple[str, str, int]]) -> set[str]:
    """`module:NAME` per declaration — the identity a ruling is made about."""
    return {f"{module}:{name}" for module, name, _ in places}


def unruled(repo: Path = REPO) -> list[tuple[frozenset, list[tuple[str, str, int]]]]:
    """Cross-module value groups that no ruling covers, INCLUDING ones whose holders have changed."""
    out = []
    for value, places in constant_groups(repo).items():
        if len({module for module, _, _ in places}) < 2:
            continue
        ruled = RULINGS.get(value)
        if ruled and holders(places) == ruled[0]:
            continue
        out.append((value, places))
    return out


class NoUnruledConstantCoincidencesTests(unittest.TestCase):
    def test_every_cross_module_value_match_has_a_ruling(self):
        offenders = unruled()
        self.assertEqual(
            [], offenders,
            "these constants hold the SAME value in different modules under different names. That is "
            "either one concept with two owners, or two concepts that agree today and must be free to "
            "diverge — decide which, and record it in RULINGS:\n  "
            + "\n  ".join(
                f"{sorted(v)}\n      " + "\n      ".join(f"{m}:{l} {n}" for m, n, l in places)
                for v, places in offenders
            ),
        )

    def test_the_scan_finds_a_plausible_number_of_constants(self):
        """Anti-vacuity: a detector that parsed nothing would report no coincidences forever.

        The floor is set BELOW the measured count (19 groups across 15 modules when this was written),
        not at it — a floor pinned to the exact reading fails on the next honest constant added or
        removed, and a gate that cries wolf gets its number raised rather than read. What it has to
        catch is a scan that collapsed to nothing, which is the way this fails silently.
        """
        groups = constant_groups()
        self.assertGreater(len(groups), 10, f"only {len(groups)} collection constants found")
        modules = {m for places in groups.values() for m, _, _ in places}
        self.assertGreater(len(modules), 8, "the scan should span many modules")

    def test_the_recorded_coincidence_is_STILL_a_coincidence(self):
        """A stale ruling is worse than none: it silently exempts a group that no longer exists.

        If a ruled group ever stops matching — which the status sets are explicitly allowed to do — the
        ruling has served its purpose and should be deleted rather than left exempting nothing.
        """
        groups = constant_groups()
        for value in RULINGS:
            places = groups.get(value, [])
            self.assertGreaterEqual(
                len({m for m, _, _ in places}), 2,
                f"the ruling for {sorted(value)} exempts a group that no longer spans two modules; "
                "delete the entry",
            )

    def test_every_ruling_names_the_holders_it_actually_covers(self):
        """The recorded holders must BE the live ones, or the entry is ruling on something else."""
        groups = constant_groups()
        for value, (recorded, _reason) in RULINGS.items():
            self.assertEqual(
                recorded, holders(groups.get(value, [])),
                f"the ruling for {sorted(value)} names holders that are not the live ones",
            )

    def test_a_NEW_holder_of_an_already_ruled_value_is_still_reported(self):
        """The hole the first version had: an exemption keyed only on the value never expires.

        A ruling is a judgement about specific declarations. A fourth file joining a ruled group has
        not been judged, and inheriting the exemption is how an allowlist quietly stops meaning
        anything. Asserted on the predicate directly — a probe file would have to be added to the tree
        and removed again, and a mutation that shares a process with its own assertion is how this
        suite has produced a false PASS before.
        """
        value, (recorded, _reason) = next(iter(RULINGS.items()))
        joined = [(h.split(":")[0], h.split(":")[1], 1) for h in recorded]
        joined.append(("service/some_new_module.py", "_COPIED_STATUSES", 1))
        self.assertNotEqual(recorded, holders(joined), "a new holder must change the holder set")

    def test_tracked_coincidences_are_reported_but_installed_dependencies_are_not(self):
        value = frozenset({"first", "second", "third"})
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo)

            git("init", "--quiet", "--template=")
            (repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
            declarations = {
                "service/first.py": "FIRST = {'first', 'second', 'third'}\n",
                "mcp/second.py": "SECOND = {'third', 'second', 'first'}\n",
                "mcp/stdio/node_modules/dependency/third.py": "THIRD = {'first', 'third', 'second'}\n",
            }
            for name, body in declarations.items():
                file = repo / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(body, encoding="utf-8")
            git("add", "--", "service/first.py")
            self.assertEqual([], unruled(repo), "installed and untracked copies must not count")
            git("add", "--", "mcp/second.py")
            self.assertEqual(
                [(value, [("mcp/second.py", "SECOND", 1), ("service/first.py", "FIRST", 1)])],
                unruled(repo),
            )

    def test_the_detector_reports_a_SYNTHETIC_coincidence(self):
        """Scanning a clean tree can never prove the rule fires. A broken detector looks identical."""
        first = ast.parse("A = {'x', 'y', 'z'}\n")
        second = ast.parse("B = {'z', 'y', 'x'}\n")
        values = [
            _literal(n.value) for tree in (first, second) for n in tree.body
            if isinstance(n, ast.Assign)
        ]
        self.assertEqual(2, len(values))
        self.assertEqual(values[0], values[1], "order must not affect the grouping")
        self.assertIsNone(_literal(ast.parse("C = compute()\n").body[0].value),
                          "a computed value is not a literal and must not be grouped")

    def test_an_ANNOTATED_declaration_is_collected(self):
        """The blind spot this gate had, proved on a fixture because production has no annotated
        COLLISION to demonstrate it — adding the form surfaced zero new groups, so a clean-tree run
        cannot tell a fixed detector from the broken one.

        The annotated form is not exotic here: twelve module-level collection constants use it,
        including most of the process-global caches. A fork written that way was invisible to the one
        gate whose subject is finding forks.
        """
        annotated = ast.parse("A: frozenset[str] = {'x', 'y', 'z'}\n").body[0]
        plain = ast.parse("B = {'x', 'y', 'z'}\n").body[0]
        self.assertIsInstance(annotated, ast.AnnAssign)
        self.assertEqual(_literal(annotated.value), _literal(plain.value))

        # A bare annotation with no value binds nothing and must not be collected as an empty set.
        declaration_only = ast.parse("C: frozenset[str]\n").body[0]
        self.assertIsInstance(declaration_only, ast.AnnAssign)
        self.assertIsNone(declaration_only.value)

    def test_including_annotated_declarations_did_not_change_the_reported_groups(self):
        """Recorded as a fact, not an assumption: the widening is preventive. If a future annotated
        constant DOES collide, this gate reports it and the group needs a ruling like any other —
        which is the intended behaviour, not a regression in this test."""
        reported = {
            value for value, places in constant_groups().items() if len(holders(places)) > 1
        }
        # 2 -> 1 on 2026-09-25, when the four ended-status sets became one set under four names.
        self.assertEqual(
            len(reported), 1,
            "the cross-module group count moved; the one group was already present before annotated "
            "declarations were collected, so a change here is a real new coincidence",
        )

    def test_small_sets_are_not_reported(self):
        """`{0, 1}` coinciding says nothing, and reporting it would train people to ignore this."""
        tiny = _literal(ast.parse("A = {'a', 'b'}\n").body[0].value)
        self.assertIsNotNone(tiny)
        self.assertLess(len(tiny), MIN_ELEMENTS, "the floor must exclude a two-element set")


if __name__ == "__main__":
    unittest.main()
