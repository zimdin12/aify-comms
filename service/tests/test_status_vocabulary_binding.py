"""Exercise the shared agent-status contract and the dashboard's shipped data."""

import json
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from scripts.generate_agent_status import MODULE, module_bytes
from service.api_core.agent_state_ingest import _STATES
from service.api_core.agent_state_mirror import candidate_word
from service.new_dashboard_app import app
from service.status_vocabulary import (
    AGENT_STATUS_CONTRACT_PATH, ENV_TO_AGENT_STATUS, NON_LIVE_AGENT_STATUSES,
    VALID_STATUSES, WORKER_AT_REST_STATUSES,
)

DASHBOARD = Path(__file__).resolve().parents[1] / "new_dashboard"


class StatusVocabularyBindingTests(unittest.TestCase):
    def setUp(self):
        self.contract = json.loads(AGENT_STATUS_CONTRACT_PATH.read_bytes())

    def test_no_service_status_or_mapping_target_lives_outside_the_contract(self):
        words = self.contract["statuses"]
        self.assertEqual(tuple(words), VALID_STATUSES)
        self.assertEqual(tuple(w for w, row in words.items() if not row["live"]), NON_LIVE_AGENT_STATUSES)
        self.assertEqual(tuple(w for w, row in words.items() if row["atRest"]), WORKER_AT_REST_STATUSES)
        targets = {target for target in ENV_TO_AGENT_STATUS.values() if target is not None}
        self.assertEqual(targets - words.keys(), set(), "Env mapping emits an undeclared Comms status")

    def test_no_status_in_the_contract_is_left_without_an_env_mapping(self):
        targets = {candidate_word(state) for state in self.contract["envToComms"]}
        self.assertEqual(self.contract["statuses"].keys() - targets, set(), "contract status has no Env mapping")

    def test_env_projection_preserves_compatibility_and_withholds_unknown(self):
        self.assertEqual(candidate_word("idle"), "online")
        self.assertEqual(candidate_word("online"), "online")
        self.assertEqual(candidate_word("working"), "working")
        for state in ("unknown", "future-state", None, []):
            with self.subTest(state=state):
                self.assertIsNone(candidate_word(state))
        self.assertNotIn("unknown", VALID_STATUSES)

    def test_ingest_uses_env_wire_words_not_legacy_view_aliases(self):
        self.assertEqual(_STATES, frozenset(self.contract["envToComms"]))
        self.assertNotIn("online", _STATES)
        self.assertIn("idle", _STATES)
        self.assertIn("unknown", _STATES)

    def test_dashboard_serves_the_generated_module(self):
        module = TestClient(app).get("/assets/agent-status-data.mjs")
        self.assertEqual(module.status_code, 200)
        self.assertEqual(module.content, module_bytes(), "run python scripts/generate_agent_status.py")
        self.assertEqual(module.content, MODULE.read_bytes())

    def test_the_old_hand_copies_are_gone(self):
        """Guard the consolidation itself, across EVERY dashboard module.

        The copies were removed; this fails if one is reintroduced by a future edit that "just needs
        the list here too". That is how both copies got there the first time.

        SCOPE WIDENED in v0.5.4. This scanned exactly ("app.js", "chat.js") — the two files the copies
        historically lived in. The decomposition has since created ~25 client modules, and a literal
        re-declared in any of them would have passed unnoticed: the guard kept passing while covering a
        shrinking share of its own subject. Second gate in two slices with that shape, after
        inspector-refresh.test.mjs. After moving code, check whether a gate's SCOPE was defined by where
        that code used to live.

        Discovery rather than a longer tuple, for the reason test_new_dashboard_app.py already records:
        a hardcoded list needs editing once per extraction, forever, and passes silently the one time
        someone forgets. FIXTURES ARE EXCLUDED deliberately — fixtures/app.before-*.js is a
        pre-extraction snapshot that still contains these very copies, so scanning it would fail the
        guard on a file that ships to nobody.
        """
        sources = [
            path
            for path in sorted(DASHBOARD.rglob("*.js")) + sorted(DASHBOARD.rglob("*.mjs"))
            if "fixtures" not in path.parts
            and not path.name.endswith((".test.js", ".test.mjs"))
            # status.js is the OWNER. Its AGENT_STATUSES literal legitimately begins with these four, so
            # the widened scan flagged it on the first run — the guard means "no module OTHER than the
            # owner may re-declare the list", and that exclusion was implicit while the scan named only
            # app.js and chat.js. Made explicit now that the scan is by discovery.
            and path.name != "status.js"
        ]
        self.assertGreater(len(sources), 10, "the module scan found almost nothing — has the layout moved?")
        for path in sources:
            self.assertNotRegex(
                path.read_text(encoding="utf-8"),
                r"\[\s*'working',\s*'online',\s*'available',\s*'blocked'",
                f"{path.name} re-declares the live status list — import LIVE_AGENT_STATUSES from status.js instead",
            )

    def test_the_hand_copy_detector_actually_detects(self):
        """Anti-vacuity: a widened scan that matches nothing is worse than the narrow one it replaced.

        Without this, a regex broken by a future formatting change would report every module clean.
        """
        import re as _re

        pattern = r"\[\s*'working',\s*'online',\s*'available',\s*'blocked'"
        self.assertRegex("const LIVE = ['working', 'online', 'available', 'blocked'];", pattern)
        self.assertRegex("new Set(['working','online','available','blocked'])", pattern,
                         "spacing must not let a copy through")
        self.assertNotRegex("const X = ['working', 'offline'];", pattern,
                            "a different list must not be mistaken for the live one")


if __name__ == "__main__":
    unittest.main()
