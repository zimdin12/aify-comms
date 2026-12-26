"""Committed run progress and silence move the cache without a roster read or sweep."""
import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from service import change_feed, clock, db, env_status, main, status_push, usage_cache
from service.api_core import agent_state_mirror, status_entry, status_refresh
from service.change_feed import CHANGE_FEED
from service.config import ServiceConfig
from service.reconcilers import status_cache
from service.routers import usage as usage_routes
from service.tests.env_records import record

AGENT = 'run-target'
PEER = 'untouched-peer'
SOURCE = 'status-test-pool'
START = 1_798_000_000


class Clock:
    epoch = START

    def stamp(self, offset=0):
        return datetime.fromtimestamp(self.epoch + offset, timezone.utc).strftime(clock.ISO_SECONDS)

    def install(self, patch):
        real_datetime = datetime

        class TestDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime.fromtimestamp(self.epoch, tz)

        patch.setattr(clock, 'now', self.stamp)
        patch.setattr(clock, 'wall_epoch', lambda: self.epoch, raising=False)
        patch.setattr(agent_state_mirror, 'clock', self.stamp)
        patch.setattr(usage_routes, '_now', self.stamp)
        patch.setattr(usage_cache, 'datetime', TestDatetime)
        patch.setattr(env_status, 'datetime', TestDatetime)

    async def advance(self, seconds):
        self.epoch += seconds
        # Advance the actual event loop's timer queue, not the feed's flush handler.
        self.offset += seconds
        await settle()

    def bind_loop(self, patch):
        loop = asyncio.get_running_loop()
        base = loop.time
        self.offset = 0
        patch.setattr(loop, 'time', lambda: base() + self.offset)


class Socket:
    def __init__(self):
        self.tables = []
        self.words = []

    async def accept(self):
        pass

    async def send_text(self, text):
        frame = json.loads(text)
        if frame['event'] == 'data_changed':
            self.tables.append(frame['data']['tables'])
            self.words.append((frame['data']['tables'], (cached() or {}).get('status')))


async def settle():
    """Pass timers already due and join the feed's own read and broadcast, including follow-up batches."""
    loop = asyncio.get_running_loop()
    while True:
        if task := CHANGE_FEED._flush_task:
            await task
        timer = CHANGE_FEED._flush_handle
        now = loop.time()
        due = CHANGE_FEED._batch_at
        if due is not None:
            assert timer and not timer.cancelled(), 'pending feed batch lost its timer'
            assert due <= now + max(change_feed.COALESCE_S, change_feed.LIVENESS_COALESCE_S), 'batch on another clock'
        checkpoint = loop.create_future()
        loop.call_at(due if due is not None else now, checkpoint.set_result, None)
        await checkpoint
        if CHANGE_FEED._flush_task is None and CHANGE_FEED._batch_at is None:
            return
        assert CHANGE_FEED._flush_handle is not timer or timer is None, 'scheduled feed timer did not run'


def cached(agent=AGENT):
    return status_cache._live_state_get(agent)


@asynccontextmanager
async def service(tmp_path, patch):
    time = Clock()
    time.install(patch)
    time.bind_loop(patch)
    patch.setenv('AIFY_NTFY_URL', '')
    patch.setattr(main, 'get_config', lambda: ServiceConfig(data_dir=str(tmp_path), mcp_enabled=False))
    patch.setattr(change_feed, 'COALESCE_S', 0.01)
    patch.setattr(change_feed, 'LIVENESS_COALESCE_S', 0.02)
    patch.setattr(db, '_db_path', tmp_path / 'unused.db')
    patch.setattr(status_cache, '_LIVE_STATE_CACHE', {})
    patch.setattr(usage_cache, '_USAGE_CACHE', {})
    patch.setattr(agent_state_mirror, 'mirror', agent_state_mirror.Mirror())
    announced = []
    original_announce = CHANGE_FEED.agent_status_moved

    def announce(agent_id):
        announced.append((agent_id, cached(agent_id)['status']))
        original_announce(agent_id)

    patch.setattr(CHANGE_FEED, 'agent_status_moved', announce)
    app = main.create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:8800') as client:
            async with await db.get_db() as conn:
                await conn.executemany(
                    'INSERT INTO agents (id, name, role, machine_id, runtime_config, registered_at, last_seen) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    [(agent, agent, 'coder', 'fixture-host', json.dumps({'usageSource': source}), time.stamp(), time.stamp())
                     for agent, source in [(AGENT, SOURCE), (PEER, 'other-pool')]],
                )
                await conn.execute(
                    'INSERT INTO dispatch_runs (id, from_agent, target_agent, status, requested_at) VALUES (?, ?, ?, ?, ?)',
                    ('run-1', 'sender', AGENT, 'claimed', time.stamp()),
                )
                await conn.commit()
            yield SimpleNamespace(client=client, manager=app.state.ws_manager, announced=announced, time=time)


async def publish(site, publication=1, every_ms=10_000):
    response = await site.client.post('/api/v1/agent-state', json={
        'kind': 'snapshot', 'machineId': 'fixture-host', 'instance': 'fixture-env', 'generation': 1,
        'incarnationId': 'fixture-boot', 'publication': publication, 'inputs': {'operatorStop': 'not-tracked'},
        'complete': True, 'removed': [], 'reportEveryMs': every_ms, 'agents': [record(AGENT), record(PEER)],
    })
    assert response.status_code == 204, response.text
    await settle()
    assert cached()['status'] == cached(PEER)['status'] == 'online', 'control: publication primed two online words'


def test_a_committed_run_reaches_the_cache_and_socket(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site)
            socket = Socket()
            await site.manager.connect(socket, wants_changes=True)
            peer = cached(PEER)
            response = await site.client.patch('/api/v1/dispatch/runs/run-1', json={'status': 'running'})
            assert response.status_code == 200, response.text
            await settle()
            assert any('dispatch_runs' in tables for tables in socket.tables), 'control: pooled commit reached the feed'
            assert cached()['status'] == 'working', 'the committed run must change the cached word without a read'
            assert site.announced == [(AGENT, 'working')]
            assert ['agents', 'dispatch_runs'] in socket.tables, 'table notification escaped before the derived change'
            assert cached(PEER) is peer, 'commit refreshed an unrelated agent'
    asyncio.run(run())


def test_rollback_cannot_spend_a_dirty_id_on_the_next_commit(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site)
            async with await db.get_db() as conn:
                await conn.execute("UPDATE dispatch_runs SET status='running' WHERE id='run-1'")
                await status_cache.invalidate_agent_live_state(conn, AGENT)
                await settle()
                assert cached()['status'] == 'online'
                assert site.announced == []
                await conn.rollback()
                after_rollback = cached()
                await conn.execute("UPDATE agents SET description='unrelated' WHERE id=?", (PEER,))
                await conn.commit()
            await settle()
            assert cached() is after_rollback, 'rollback intent escaped with the next durable write'
            assert site.announced == []
    asyncio.run(run())


def test_an_unrelated_run_edit_does_not_announce_a_status_change(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site)
            socket = Socket()
            await site.manager.connect(socket, wants_changes=True)
            before = cached()
            response = await site.client.patch('/api/v1/dispatch/runs/run-1', json={'summary': 'metadata only'})
            assert response.status_code == 200, response.text
            await settle()
            assert cached() is not before, 'control: the route dirtied the word and the feed evaluated it'
            assert cached()['status'] == 'online'
            assert site.announced == [], 'a same-word recompute announced a derived status change'
            assert socket.tables == [['dispatch_runs']], 'metadata still invalidates its own table'
    asyncio.run(run())


async def expect_status_push(site, socket, expected, failure):
    await settle()
    assert any('agents' in tables for tables in socket.tables), 'control: the write reached the ordinary table feed'
    assert cached()['status'] == expected, failure
    assert site.announced == [(AGENT, expected)], 'the derived word was not announced exactly once'
    assert any('agents' in tables and word == expected for tables, word in socket.words), 'the feed ran before recompute'


def test_a_committed_usage_source_change_refreshes_its_agent(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            limited_source = 'limited-other-pool'
            response = await site.client.post('/api/v1/usage', json={
                'source_id': limited_source, 'five_hour': {'used_pct': 100, 'resets_at': site.time.stamp(10)},
            })
            assert response.status_code == 200, response.text
            await publish(site)
            peer = cached(PEER)
            socket = Socket()
            await site.manager.connect(socket, wants_changes=True)
            response = await site.client.patch(f'/api/v1/agents/{AGENT}/usage-source', json={'usageSource': limited_source})
            assert response.status_code == 200 and response.json()['usageSource'] == limited_source, response.text
            await expect_status_push(site, socket, 'blocked', 'committed usage source did not change the cached word')
            assert cached(PEER) is peer
    asyncio.run(run())


def test_a_committed_environment_assignment_refreshes_its_agent(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            env_id = 'linux:other-host:default'
            async with await db.get_db() as conn:
                await conn.execute(
                    'INSERT INTO environments (id, machine_id, os, cwd_roots, runtimes, registered_at, last_seen) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (env_id, 'linux:other-host', 'linux', '["/work"]', '[{"runtime":"codex"}]',
                     site.time.stamp(), site.time.stamp()),
                )
                await conn.commit()
            await publish(site)
            peer = cached(PEER)
            socket = Socket()
            await site.manager.connect(socket, wants_changes=True)
            response = await site.client.post(f'/api/v1/agents/{AGENT}/environment', json={
                'environmentId': env_id, 'runtime': 'codex', 'workspace': '/work/project',
            })
            assert response.status_code == 200 and response.json()['environmentId'] == env_id, response.text
            await expect_status_push(site, socket, 'unknown', 'committed assignment did not change the cached word')
            assert cached(PEER) is peer
    asyncio.run(run())


def test_silence_uses_three_announced_intervals_without_subscribers(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site, every_ms=1_200)
            assert site.manager.change_subscribers() == []
            await site.time.advance(3)
            assert cached()['status'] == 'online', 'a fractional deadline must not be rounded down'
            await site.time.advance(1)
            assert cached()['status'] == 'unknown', 'silence crossed three intervals with no read or subscriber'
            assert sorted(site.announced) == sorted([(AGENT, 'unknown'), (PEER, 'unknown')])
    asyncio.run(run())


@pytest.mark.parametrize('renew', [False, True], ids=['sweep', 'new-publication'])
def test_a_failed_refresh_does_not_hide_peer_expiry(tmp_path, monkeypatch, renew):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            # The sweep and cache imported the wall clock by name.
            for module in (status_refresh, status_entry, status_cache):
                monkeypatch.setattr(module, '_now', site.time.stamp)
            await publish(site, every_ms=1_000)
            refresh = status_push._refresh_agent_live_state
            failures = []

            async def fail_target(db, agent_id, **kwargs):
                if agent_id == AGENT:
                    failures.append(agent_id)
                    raise sqlite3.OperationalError('unreadable agent')
                return await refresh(db, agent_id, **kwargs)

            with monkeypatch.context() as fault:
                fault.setattr(status_push, '_refresh_agent_live_state', fail_target)
                await site.time.advance(3)
                assert failures == [AGENT]
                assert cached(PEER)['status'] == 'unknown', 'healthy peer missed its own deadline'
                assert site.announced == [(PEER, 'unknown')]
                await site.time.advance(6)
                assert failures == [AGENT], 'failed refresh spun without new input'

            if renew:
                await publish(site, publication=2, every_ms=30_000)
            # The sweep also runs when renewal leaves the status unchanged.
            # Observe its completion, not a notification that must not arrive.
            reconcile = main._run_dispatch_reconcile_once
            swept = asyncio.get_running_loop().create_future()

            async def observed_sweep():
                try:
                    result = await reconcile()
                except Exception as error:
                    swept.set_exception(error)
                    raise
                swept.set_result(result)
                return result

            monkeypatch.setattr(main, '_run_dispatch_reconcile_once', observed_sweep)
            await site.time.advance(52)  # First periodic sweep, before the renewed deadline.
            await swept
            await settle()
            expected = 'online' if renew else 'unknown'
            assert cached()['status'] == cached(PEER)['status'] == expected
            assert site.announced.count((AGENT, 'unknown')) == (0 if renew else 1)
    asyncio.run(run())


def test_renewal_replaces_the_old_deadline(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site, every_ms=1_000)
            await site.time.advance(2)
            old_timer = CHANGE_FEED._flush_handle
            await publish(site, publication=2, every_ms=1_000)
            renewed = cached()
            replacement_timer = CHANGE_FEED._flush_handle
            await site.time.advance(1)
            assert cached() is renewed, 'the cancelled deadline still re-derived the renewed word'
            await site.time.advance(2)
            assert cached()['status'] == 'unknown', 'the replacement deadline did not run'
            assert site.announced.count((AGENT, 'unknown')) == 1
            assert old_timer.cancelled(), 'renewal left the old timer live'
            assert old_timer is not replacement_timer and not replacement_timer.cancelled()
            assert CHANGE_FEED._status_deadlines.next_at is None, 'expiry left a second deadline live'
    asyncio.run(run())


def test_a_new_usage_reading_arms_its_reset_without_subscribers(tmp_path, monkeypatch):
    async def run():
        async with service(tmp_path, monkeypatch) as site:
            await publish(site)
            assert site.manager.change_subscribers() == []
            peer = cached(PEER)
            response = await site.client.post('/api/v1/usage', json={
                'source_id': SOURCE, 'updated_at': site.time.stamp(),
                'five_hour': {'used_pct': 100, 'resets_at': site.time.stamp(4)},
            })
            assert response.status_code == 200, response.text
            await settle()
            assert cached()['status'] == 'blocked', 'the accepted usage reading must re-derive its cached consumer'
            assert cached(PEER) is peer, 'the usage reading touched an agent in another pool'
            await site.time.advance(3)
            assert cached()['status'] == 'blocked'
            await site.time.advance(1)
            assert cached()['status'] == 'online', 'the known reset passed with no read or subscriber'
            assert site.announced == [(AGENT, 'blocked'), (AGENT, 'online')]
    asyncio.run(run())
