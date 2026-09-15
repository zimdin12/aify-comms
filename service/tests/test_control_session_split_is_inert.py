"""The `control_session` split, re-proved against the real code on every run.

Same shape and the same reasoning as `test_send_message_split_is_inert.py`: proving a split once at
refactor time proves the commit, while running the round trip in the suite proves it STAYS true. If
someone later edits the extracted helper or the call site and the two drift, the round trip stops
closing.

THE SUBSTITUTION, declared rather than left to be noticed: the helper deliberately lives in another
module (`service/api_core/agent_sessions.py`), because leaving it in `sessions.py` would not have
reduced that file, which was the point. The extract-method gate needs the caller and the helper in
one tree to inline one into the other, so the two sources are CONCATENATED for the proof. That is
sound — concatenation changes no body and the gate re-parses the result — but it is not the
single-file comparison the analytics precedent makes.

WHAT THIS DOES NOT DO: it proves the extraction is inert. It does not prove the helper landed in a
sensible module, and it says nothing about whether `control_session` is correct — the session-control
tests own that.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from service.tests.extract_method import assert_extractions_preserve_behaviour

REPO = Path(__file__).resolve().parent.parent.parent
# `control_session` moved to `routers/session_control.py` in v0.5.4. A round-trip proof names the module holding
# the CALLER, so a relocation must touch it — see the one-line pin below.
CALLER = REPO / "service" / "routers" / "session_control.py"
AGENT_SESSIONS = REPO / "service" / "api_core" / "agent_sessions.py"
#: Its own module, and the reason is the import graph rather than taste — see its docstring: putting it
#: beside `_has_claimable_spawn_request` would have closed a cycle through `dispatch_start.py`.
SESSION_RESTART = REPO / "service" / "api_core" / "session_restart.py"
FIXTURE = Path(__file__).resolve().parent / "data" / "control_session_before_split.py"

SOURCE_FUNCTION = "control_session"
#: EVERY extraction, inlined back TOGETHER against the ONE true original — not a chain of per-slice
#: fixtures. See the analytics precedent for why: a fixture per extraction is a second copy of a
#: function that is still being edited, and a stale one proves the wrong thing while staying green.
EXTRACTIONS = ["_settle_agent_for_session_control", "_prepare_restart_spawn"]

#: Where each helper is expected to be declared. Asserted per helper rather than as a set, and over
#: every module below, so a helper that moves to a third file cannot pass by being invisible.
OWNERS = {
    "_settle_agent_for_session_control": AGENT_SESSIONS,
    "_prepare_restart_spawn": SESSION_RESTART,
}

MODULES = (CALLER, AGENT_SESSIONS, SESSION_RESTART)


def _combined_split_source() -> str:
    """The caller and every extracted helper in one tree, for the inline-back comparison."""
    return "\n\n".join(p.read_text(encoding="utf-8") for p in MODULES)


#: DECLARED EDIT SINCE THE SPLIT (2026-08-18). A pending spawn that has made no progress for the
#: whole window no longer blocks a restart — the project-s-manager deadlock, where the spawn a 409 named
#: was never going to produce a worker and the restart it refused was the documented remedy.
#: Written down with BOTH texts rather than re-capturing the fixture, which would erase the
#: baseline and leave this gate proving only that the split is inert against today's code.
EDITED_SINCE = [
    #: DECLARED EDIT SINCE THE SPLIT (2026-09-15). A launch says whether it may replace a live instance
    #: of its agent (`service/api_core/start_intent.py`), so a restart or recreate records REPLACE on the request it queues.
    ('                    warnings=coldstart_warnings,\n                    start_intent=REPLACE,\n',
     '                    warnings=coldstart_warnings,\n'),
    ('resume_policy, status, session_handle, created_at, updated_at, start_intent\n                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
     'resume_policy, status, session_handle, created_at, updated_at\n                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'),
    ('                        request_session_handle,\n                        now,\n                        now,\n                        REPLACE,\n',
     '                        request_session_handle,\n                        now,\n                        now,\n'),
    #: DECLARED EDIT SINCE THE SPLIT (2026-09-09). The caller's PRECONDITION, and the write
    #: reservation that makes it atomic with the writes it authorises. Added after review traced a
    #: race -- aify-env reads which agents have no live session, then restarts the one it chose --
    #: and then reproduced the SAME race surviving inside the route, because the guard's SELECT ran
    #: outside any transaction. `was` is empty because this code is NEW rather than changed.
    (
        '        # ── THE CALLER\'S PRECONDITION, ASKED WHERE THE STATE IS.\n        #\n        # aify-env\'s "start available agent" reads which agents have no live session and then\n        # restarts the one it chose. Those are two round trips, and a worker starting in between\n        # turned a start into a STOP of somebody\'s live terminal. Review traced it and asked for\n        # conditional semantics at the authority rather than a third client-side reading -- which\n        # is right: every check the caller makes is separated from the act by a network hop, and\n        # only the thing performing the act can ask and act on one set of rows.\n        #\n        # BEFORE THE DISPATCH INTERRUPT BELOW -- but the ORDER is tidiness, not the guarantee,\n        # and saying so keeps a later reader from defending the wrong thing. This route has one\n        # commit, at the end, so a refusal raised anywhere before it discards every write of the\n        # request: a refused restart cannot interrupt anybody in either order. Established by\n        # mutation -- moving this check after the interrupt left a test of that ordering green.\n        if req.only_if_no_live_session:\n            # RESERVE THE WRITER BEFORE THE READ THAT DECIDES THIS REQUEST.\n            #\n            # `get_db` returns a plain connection with `isolation_level=\'\'`, so a SELECT starts\n            # no transaction and the first version of this guard ran with `in_transaction=False`.\n            # Review reproduced the consequence against this route: another connection committed\n            # `session=running` AFTER the guard read and BEFORE the first write, and the restart\n            # queued a stop for the terminal that had just come live. A check that is not atomic\n            # with the act it authorises is a check with a window in it.\n            #\n            # `BEGIN IMMEDIATE` takes the RESERVED lock at once rather than on the first write,\n            # so nothing can commit between this read and the writes that depend on it. The\n            # commit at the end releases it; every failure path closes the connection in the\n            # `finally` below, which discards the transaction -- and each request owns its own\n            # connection, so an open one can neither outlive the request nor reach another.\n            await db.execute("BEGIN IMMEDIATE")\n            live = await _live_session_for(db, agent_id)\n            if live:\n                raise HTTPException(\n                    409,\n                    f\'Agent "{agent_id}" has a live session "{live["id"]}" ({live["status"]}), \'\n                    "so this conditional restart was refused. It was requested on the belief that "\n                    "nothing was running; something is.",\n                )\n\n',
        "",
    ),
    (
        '            pending_spawn = await pending_cursor.fetchone()\n            if pending_spawn and _spawn_request_is_abandoned(pending_spawn):\n                # ABANDONED, so it does not get to block the remedy. Reported by project-s-manager\n                # 2026-08-18 as a deadlock, with the timeline: a spawn stuck `queued` for ~30\n                # minutes, surviving an operator bridge+wrapper restart, while `comms_restart` —\n                # the exact action the backstop\'s own message prescribes — refused BECAUSE that\n                # spawn was pending. No worker, so the spawn stayed queued; spawn pending, so the\n                # restart 409\'d. From inside a session there was no way out.\n                #\n                # The guard is right to exist: two concurrent spawns for one agent is worse than a\n                # slow one. It was simply fail-safe in ONE direction, protecting against\n                # double-spawn at the cost of making a stuck spawn permanent.\n                #\n                # A TTL rather than a `force` flag, which was the other option offered. A flag needs\n                # a caller to know the situation and choose correctly under pressure, and can be\n                # passed by habit; a TTL needs nobody to know anything, and cannot be misused. The\n                # window is generous — a spawn that is genuinely progressing updates its row, so\n                # only one that has not moved AT ALL for the whole window is superseded here.\n                await db.execute(\n                    "UPDATE spawn_requests SET status = \'cancelled\', error = ?, finished_at = ? WHERE id = ?",\n                    (\n                        f"superseded by a {action} after {ABANDONED_SPAWN_SECONDS}s with no progress "\n                        f"— the spawn never produced a worker and was blocking the documented remedy",\n                        now,\n                        pending_spawn["id"],\n                    ),\n                )\n                pending_spawn = None\n            if pending_spawn:\n                raise HTTPException(\n                    409,\n                    f\'Agent "{agent_id}" already has pending spawn request "{pending_spawn["id"]}" ({pending_spawn["status"]}). \'\n                    f\'If it never produces a worker it is superseded automatically after \'\n                    f\'{ABANDONED_SPAWN_SECONDS}s with no progress; retry then.\',\n                )',
        '            pending_spawn = await pending_cursor.fetchone()\n            if pending_spawn:\n                raise HTTPException(\n                    409,\n                    f\'Agent "{agent_id}" already has pending spawn request "{pending_spawn["id"]}" ({pending_spawn["status"]}).\',\n                )',
    ),
]


class ControlSessionSplitIsInertTests(unittest.TestCase):
    def test_the_extraction_inlines_back_to_the_original(self):
        fixture_src = FIXTURE.read_text(encoding="utf-8")
        original = next(
            n for n in ast.parse(fixture_src).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == SOURCE_FUNCTION
        )
        assert_extractions_preserve_behaviour(
            ast.get_source_segment(fixture_src, original), _combined_split_source(), EXTRACTIONS, EDITED_SINCE)

    def test_the_source_function_is_still_where_this_proof_looks(self):
        """`CALLER` is a location pin, and a relocation is what breaks it.

        Added when `control_session` moved out of `sessions.py` in v0.5.4. The round trip already fails then —
        it cannot find the caller to inline into — but it fails as a gate-internal error about a
        missing definition, alongside unrelated-looking failures in the same file. That reads like
        the SPLIT broke. This says the true thing in one line instead.
        """
        declared = {
            n.name for n in ast.parse(CALLER.read_text(encoding="utf-8")).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn(
            SOURCE_FUNCTION, declared,
            f"{SOURCE_FUNCTION} is not declared in {CALLER.name}. If it was relocated, repoint "
            "CALLER at its new module — this proof names the file holding the caller, so a move "
            "must touch it.",
        )

    def test_the_fixture_is_the_function_it_claims_to_be(self):
        """A fixture that stopped containing the function would make the test above vacuous."""
        names = {
            n.name for n in ast.parse(FIXTURE.read_text(encoding="utf-8")).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn(SOURCE_FUNCTION, names)

    def test_the_fixture_was_not_captured_with_a_mangled_decode(self):
        """`subprocess.run(text=True)` decodes with the Windows locale and mangles every dash.

        That produced a round-trip failure pointing at an untouched block once already in this repo.
        The captured comments contain em dashes, so their absence means the fixture is corrupt rather
        than merely different — and a corrupt fixture makes the comparison above compare the wrong
        thing while looking like a real failure.
        """
        text = FIXTURE.read_text(encoding="utf-8")
        self.assertNotIn("�", text, "fixture contains U+FFFD replacement characters")
        # A HARDCODED THRESHOLD WAS THE WRONG SHAPE and failed on capture: I copied ">5" from the
        # send_message proof, and this function simply has fewer em dashes. The signal is not "many"
        # — it is "as many as the source has", since a locale-mangled decode turns EVERY one into a
        # replacement character. So the live source is asked, which also keeps the check honest if
        # the dashes are ever edited away.
        live = CALLER.read_text(encoding="utf-8")
        expected = ast.get_source_segment(live, next(
            n for n in ast.parse(live).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == SOURCE_FUNCTION
        )) or ""
        if expected.count("—"):
            self.assertGreater(text.count("—"), 0, "fixture looks locale-mangled, not utf-8")

    def test_the_helper_is_not_still_inline(self):
        """If the split were reverted, the round trip would pass by having nothing to inline."""
        declared = {
            n.name for n in ast.parse(CALLER.read_text(encoding="utf-8")).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for helper in EXTRACTIONS:
            self.assertNotIn(helper, declared, f"{helper} is back in sessions.py; this proof is vacuous")

    def test_exactly_one_module_declares_EACH_helper(self):
        self.assertEqual(sorted(OWNERS), sorted(EXTRACTIONS), "every extraction needs a declared owner")
        for helper, owner in OWNERS.items():
            owners = [
                path for path in MODULES
                if any(
                    isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == helper
                    for n in ast.parse(path.read_text(encoding="utf-8")).body
                )
            ]
            self.assertEqual([owner], owners, f"{helper} must be declared exactly once, in {owner.name}")

    def test_the_leaf_does_not_import_upward(self):
        """An api_core leaf reaching into a router — or the control plane — is the cycle to prevent."""
        for leaf in (AGENT_SESSIONS, SESSION_RESTART):
            for node in ast.walk(ast.parse(leaf.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith("service.routers")
                        or node.module == "service.control_plane",
                        f"{leaf.name} imports upward from {node.module}",
                    )

    def test_session_restart_does_not_close_a_cycle_through_dispatch_start(self):
        """The reason this helper got its own module, asserted rather than left in a docstring.

        `dispatch_start.py` imports `spawn_request_state.py`, and this helper calls into BOTH. Putting
        it beside `_has_claimable_spawn_request` — where it reads most naturally — would have made
        `spawn_request_state` import `dispatch_start`, closing the loop. The check is that nothing this
        helper's home is imported BY reaches back into it.
        """
        dispatch_start = REPO / "service" / "api_core" / "dispatch_start.py"
        spawn_state = REPO / "service" / "api_core" / "spawn_request_state.py"
        for upstream in (dispatch_start, spawn_state):
            imported = {
                node.module for node in ast.walk(ast.parse(upstream.read_text(encoding="utf-8")))
                if isinstance(node, ast.ImportFrom) and node.module
            }
            self.assertNotIn(
                "service.api_core.session_restart", imported,
                f"{upstream.name} imports session_restart, which is the cycle this module exists to avoid",
            )

    def test_the_fixture_is_tracked(self):
        self.assertTrue(FIXTURE.exists())
        self.assertGreater(len(FIXTURE.read_text(encoding="utf-8")), 1000)


if __name__ == "__main__":
    unittest.main()
