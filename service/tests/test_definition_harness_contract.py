"""The service uses the pinned Env export even when no Env checkout is present."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from service.api_core import vocabulary
from service.runtimes import adapter_for, base as runtime_base
from service.api_core.definition_schema import HARNESSES
from service.tests.test_agent_definition_push import ENV_REPOS


CONTRACT = vocabulary.CONTRACT_PATH.with_name("harness-facts-v1.json")


class DefinitionHarnessContract(unittest.TestCase):
    def test_the_adapter_reads_mode_support_from_the_projection(self):
        pi = adapter_for('pi')
        self.assertEqual((pi.supports_managed, pi.supports_resident), (True, False))
        # A re-vendored producer can change either field without editing an adapter.
        changed = {'pi': SimpleNamespace(managed=False, resident=True)}
        with patch.object(runtime_base, 'ENV_RUNTIME_MODES', changed, create=True):
            self.assertEqual((pi.supports_managed, pi.supports_resident), (False, True))

    def test_pinned_export_drives_definition_admission_and_both_maps(self):
        raw = CONTRACT.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), vocabulary._HARNESS_FACTS_SHA256)
        export = json.loads(raw)
        self.assertEqual(export["schemaVersion"], 1)
        self.assertIs(export["harnesses"]["pi"]["definition"], False)
        admitted = {name: fact["runtime"] for name, fact in export["harnesses"].items()
                    if fact["definition"] is True}
        self.assertEqual(admitted["claude"], "claude-code")
        self.assertEqual(vocabulary.HARNESS_RUNTIME, admitted)
        self.assertEqual(vocabulary.RUNTIME_HARNESS, {runtime: name for name, runtime in admitted.items()})
        self.assertEqual(HARNESSES, tuple(admitted))
        self.assertNotIn("pi", HARNESSES)
        self.assertIn("pi", vocabulary.CANONICAL_RUNTIMES)
        self.assertEqual(vocabulary.RUNTIME_ALIASES["omp"], "pi")

    def assert_producer_modes_agree(self, export):
        producer = {row['runtime']: (row['managed'], row['resident']) for row in export['harnesses'].values()}
        local = vocabulary.ENV_RUNTIME_MODES
        producer_only = sorted(producer.keys() - local.keys())
        service_only = sorted(local.keys() - producer.keys())
        changed = sorted(name for name in producer.keys() & local.keys() if producer[name] != local[name])
        self.assertEqual((producer_only, service_only, changed), ([], [], []),
                         f'Env harness mode drift: missing in Comms={producer_only}; '
                         f'stale in Comms={service_only}; changed in Env={changed}')

    def test_vendored_export_matches_the_env_checkout(self):
        relative = Path("lib") / CONTRACT.name
        configured = os.environ.get("AIFY_ENV_REPO")
        if configured:
            export = Path(configured) / relative
            self.assertTrue(export.is_file(), f'no harness facts export at configured {export}')
        else:
            export = next((repo / relative for repo in ENV_REPOS if (repo / relative).is_file()), None)
            if export is None:
                self.skipTest("no aify-env checkout with the harness facts export; set AIFY_ENV_REPO")
        raw = export.read_bytes()
        self.assert_producer_modes_agree(json.loads(raw))
        self.assertEqual(raw, CONTRACT.read_bytes(),
                         "env's harness facts moved; re-vendor and update _HARNESS_FACTS_SHA256")

    def test_mode_drift_gate_detects_producer_addition_and_deletion(self):
        export = json.loads(CONTRACT.read_bytes())
        self.assert_producer_modes_agree(export)
        rows = export['harnesses']
        rows['fixture'] = {**rows['pi'], 'runtime': 'fixture-runtime'}
        with self.assertRaisesRegex(AssertionError, r"missing in Comms=\['fixture-runtime'\]"):
            self.assert_producer_modes_agree(export)
        del rows['fixture']
        del rows['pi']
        with self.assertRaisesRegex(AssertionError, r"stale in Comms=\['pi'\]"):
            self.assert_producer_modes_agree(export)

    def test_startup_refuses_absent_and_changed_bytes(self):
        with TemporaryDirectory() as temp:
            service = Path(temp) / "service"
            api_core, contracts = service / "api_core", service / "contracts"
            api_core.mkdir(parents=True)
            contracts.mkdir()
            module = api_core / "vocabulary.py"
            shutil.copyfile(vocabulary.__file__, module)
            shutil.copyfile(vocabulary.CONTRACT_PATH, contracts / vocabulary.CONTRACT_PATH.name)
            target = contracts / CONTRACT.name

            def load():
                return subprocess.run([sys.executable, "-I", str(module)], capture_output=True,
                                      text=True, timeout=30, cwd=temp)

            missing = load()
            self.assertNotEqual(missing.returncode, 0, missing.stderr)
            self.assertIn("cannot read Env harness facts", missing.stderr)

            pristine = CONTRACT.read_bytes()
            target.write_bytes(pristine)
            accepted = load()
            self.assertEqual(accepted.returncode, 0, accepted.stderr)

            target.write_bytes(pristine + b"\n")
            changed = load()
            self.assertNotEqual(changed.returncode, 0, changed.stderr)
            self.assertIn("Env harness facts SHA-256 mismatch", changed.stderr)

    def test_rehashed_export_still_requires_supported_schema_and_unambiguous_projection(self):
        good = {"runtime": "claude-code", "definition": True, "managed": True, "resident": True}
        cases = (
            ({"schemaVersion": True, "harnesses": {"claude": good}}, "unsupported schema"),
            ({"schemaVersion": 2, "harnesses": {"claude": good}}, "unsupported schema"),
            ({"schemaVersion": 1, "harnesses": []}, "invalid harness table"),
            ({"schemaVersion": 1, "harnesses": {"claude": {**good, "definition": 1}}}, "invalid harness row"),
            ({"schemaVersion": 1, "harnesses": {"claude": {**good, "runtime": ""}}}, "invalid harness row"),
            ({"schemaVersion": 1, "harnesses": {"claude": {**good, "managed": "true"}}}, "invalid harness row"),
            ({"schemaVersion": 1, "harnesses": {"claude": {**good, "resident": None}}}, "invalid harness row"),
            ({"schemaVersion": 1, "harnesses": {"claude": good, "alias": {**good, "definition": False}}}, "duplicate runtime"),
            ({"schemaVersion": 1, "harnesses": {"claude": {**good, "definition": False}}}, "no definition runtimes"),
        )
        with TemporaryDirectory() as temp:
            path = Path(temp) / CONTRACT.name
            raw = json.dumps({"schemaVersion": 1, "harnesses": {
                "other": {**good, "runtime": "other-runtime", "resident": False},
                "claude": {**good, "definition": False},
            }}).encode("utf-8")
            path.write_bytes(raw)
            admitted, modes = vocabulary._load_harness_facts(path, hashlib.sha256(raw).hexdigest())
            self.assertEqual(admitted, {"other": "other-runtime"})
            self.assertEqual(modes, {"other-runtime": (True, False), "claude-code": (True, True)})
            for data, reason in cases:
                with self.subTest(reason=reason):
                    raw = json.dumps(data).encode("utf-8")
                    path.write_bytes(raw)
                    with self.assertRaisesRegex(RuntimeError, reason):
                        vocabulary._load_harness_facts(path, hashlib.sha256(raw).hexdigest())
