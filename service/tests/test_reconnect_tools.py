"""A returning HTTP channel asks for one guarded write, never a command of its own choosing."""

import pytest

from service.tests import test_an_agent_compacts_itself_when_its_turn_ends as guarded


class TestReconnect:
    def test_return_during_turn_then_ready_and_replayed(self, host):
        assert host.reconnect()['ok']
        assert not host._controls()
        host._report_life(host.life)
        assert host._guarded() == [('/mcp reconnect all\r', guarded.GUARD, 'worker')]
        [control] = host._claimed()
        host._report(control['id'], 'refused', 'not-idle', edge=1).raise_for_status()
        assert not host._claim()
        host._frame(2)
        [retry] = host._claimed()
        assert retry['body']['text'] == '/mcp reconnect all\r'
        host._report(retry['id'], 'completed').raise_for_status()
        assert host.reconnect()['ok']
        assert not host._claim()
        assert host._request() is None

    def test_already_idle_needs_no_new_edge(self, host):
        host._report_life(host.life)
        assert host.reconnect()['ok']
        assert host._claim() == ['/mcp reconnect all\r']

    def test_stale_identity_is_not_a_console_target(self, host):
        host._report_life(host.life)
        for fields in ({'terminalId': 'other'}, {'lifetime': 'other'}):
            assert not host.reconnect(**fields)['ok']
        assert not host._controls()

    def test_reconnect_already_claimed_excludes_immediate_compaction(self, host):
        host._report_life(host.life)
        assert host.reconnect()['ok']
        assert host._claim() == ['/mcp reconnect all\r']
        refused = host._ask(caller='dashboard')
        assert refused.status_code == 409
        assert 'A guarded MCP reconnect is pending. Retry compaction after it finishes.' in refused.text
        assert not host._claim()

    def test_pending_compaction_is_not_a_reconnect(self, host):
        assert host._ask().json()['deferred']
        assert host.reconnect()['retry']
        host._report_life(host.life)
        assert host._claim() == ['/compact\r']


@pytest.fixture
def host():
    case = guarded.AgentCompactsItselfWhenItsTurnEnds()
    case.setUpClass()
    try:
        case.setUp()
        try:
            def reconnect(**fields):
                result = case.client.post('/api/v1/agents/worker/mcp/reconnect', json={
                    'terminalId': case.term, 'lifetime': case.life, 'requestId': 'one-outage', **fields,
                })
                assert result.status_code == 200, result.text
                return result.json()
            case.reconnect = reconnect
            yield case
        finally:
            case.tearDown()
    finally:
        case.tearDownClass()
