"""Shared base TestCase for the FastAPI/TestClient regression suites.

P0 of the 2026-06-02 test-consolidation plan. The historical pattern —
repeated verbatim across ~25 ``unittest.TestCase`` files — rebuilds, in
``setUp`` for EVERY test:

    1. ``asyncio.run(init_db(db_path))``           (handled by conftest copy)
    2. ``FastAPI()`` + ``include_router(...)``      (~30ms route compilation)
    3. ``TestClient(app)``

``include_router`` route compilation is the single largest fixed cost
(~30ms/test). This base hoists the app + router + TestClient build to
``setUpClass`` so it runs ONCE per TestCase class, while keeping a fresh DB
file and fresh per-test app.state (ws manager + data_dir) so isolation is
preserved exactly. The router reads ws_manager / config off
``request.app.state`` at request time, so re-pointing them per test on the
shared app is equivalent to building a new app per test.

This is a drop-in: a subclass keeps its existing test bodies unchanged and
uses ``self.client`` / ``self.ws`` / ``self._db_path`` exactly as before.
"""
import asyncio
import atexit
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

# Temp-dir hygiene (2026-08-04). These templates live for the whole pytest process, which is
# correct — but nothing removed them at the end, so every test run left a directory behind
# forever. Found live: 4,391 `aify-*` directories in %TEMP% going back to 2026-05-26, of which
# ~1,010 were these two prefixes. mkdtemp with no matching cleanup is a leak even when the
# lifetime is legitimately the whole process; atexit is where "whole process" ends.


from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.db import init_db
from service.routers.api_v2 import router


# --- schema template cache (mirrors conftest.py for the unittest runner) ---
# ``python -m unittest`` does NOT load conftest.py's pytest fixtures, so under
# the unittest runner every test paid the full ``init_db`` schema build
# (~24ms × hundreds of tests). Build the schema ONCE per process into a
# template file and ``shutil.copy`` it per test. The copy is byte-for-byte the
# output of the real ``init_db`` (WAL checkpointed on the ``async with`` close),
# so there is zero behavior change and per-test isolation is preserved.
_SCHEMA_TEMPLATE: Path = None


def _schema_template() -> Path:
    global _SCHEMA_TEMPLATE
    if _SCHEMA_TEMPLATE is not None and _SCHEMA_TEMPLATE.exists():
        return _SCHEMA_TEMPLATE
    tmpdir = tempfile.mkdtemp(prefix="aify-base-schema-template-")
    # Removed when this pytest process exits — see the note at the top of this file.
    atexit.register(shutil.rmtree, tmpdir, True)
    template = Path(tmpdir) / "schema-template.db"
    # ``init_db`` may have been monkeypatched (e.g. by conftest's own fast
    # copy) — reach for the genuine implementation if one was stashed.
    import service.db as _db
    real = getattr(_db, "_real_init_db", None) or init_db
    asyncio.run(real(template))
    for sidecar in (template.with_name(template.name + "-wal"),
                    template.with_name(template.name + "-shm")):
        if sidecar.exists():  # pragma: no cover - defensive
            raise RuntimeError(
                f"schema template left a {sidecar.name} sidecar; template "
                "copy would be incomplete. init_db must checkpoint on close."
            )
    _SCHEMA_TEMPLATE = template
    return template


def _fast_init_db(db_path: Path) -> None:
    """Materialize a fresh per-test DB from the cached schema template.

    Keeps ``service.db._db_path`` in sync with ``init_db``'s global-path
    contract so request handlers resolve the right file.
    """
    import service.db as _db
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(_schema_template(), target)
    _db._db_path = target


class DummyWS:
    """Records broadcasts / notifications; matches the per-file _DummyWS."""

    def __init__(self):
        self.broadcasts = []
        self.notifications = []

    async def broadcast(self, *args, **kwargs):
        self.broadcasts.append((args, kwargs))
        return None

    async def notify_agent(self, *args, **kwargs):
        self.notifications.append((args, kwargs))
        return None


class FastApiTestCase(unittest.TestCase):
    """Base for suites that build a FastAPI app + TestClient + init_db.

    Subclass knobs:
      DB_NAME        — filename for the per-test sqlite db (default generic).
    """

    DB_NAME = "aify-test.db"

    # ---- one-time per class: the expensive route compilation ----
    @classmethod
    def setUpClass(cls):
        cls._app = FastAPI()
        cls._app.state.testing = True
        cls._app.include_router(router, prefix="/api/v1")
        cls._client = TestClient(cls._app)

    @classmethod
    def tearDownClass(cls):
        cls._client.close()

    # ---- per test: fresh DB + fresh app.state, cheap ----
    def setUp(self):
        # The live-status cache is a PROCESS-GLOBAL dict (2026-06-18: status moved out of the
        # DB into memory). Clear it per test so cross-test state never leaks.
        from service.reconcilers.status_cache import _LIVE_STATE_CACHE
        from service.api_core.settings import _invalidate_settings_cache
        _LIVE_STATE_CACHE.clear()
        # THE THIRD PROCESS-GLOBAL, and it was the one nobody reset (2026-08-26). The terminal
        # output write queue batches through `call_later`, so a flush scheduled by one test has not
        # run when its database is thrown away -- and the pending chunks plus the seq floor then
        # land in the NEXT test's fresh file. Measured: a terminal seeded with `output=''` read back
        # nine exit markers and `outputSeq: 11` that its own test never wrote.
        from service.terminal_write_queue import discard_terminal_output_writes_for_tests
        discard_terminal_output_writes_for_tests()
        # THE FOURTH: aify-env's records in the operational view's mirror (0.9.8 switch). Every reader asks the view
        # now, so a record one test published must not make an agent known in the next test's fresh database.
        from service.tests.env_records import reset_mirror
        reset_mirror()
        # The production process has one database, but this unittest base points
        # the shared app at a fresh SQLite file for every test.  Do not let a
        # previous test's settings bleed into this file.
        _invalidate_settings_cache()
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / self.DB_NAME
        _fast_init_db(self._db_path)

        self.ws = DummyWS()
        # Re-point shared app.state at THIS test's collaborators. The router
        # reads these at request time, so per-test reset == per-test app.
        self._app.state.ws_manager = self.ws
        self._app.state.config = SimpleNamespace(data_dir=self._tmpdir.name)
        self.client = self._client

    def tearDown(self):
        self._tmpdir.cleanup()

