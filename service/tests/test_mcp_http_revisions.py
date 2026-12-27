"""Both protocol revisions reach the same tools. Rejected calls never reach the REST writer."""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

from service.sse import send_tools
from service.tests.test_exact_auth_path_compatibility import KEY, LOOPBACK, api_app
from service.tests.test_mcp_http_names_its_caller_by_header import ACCEPT, _load_transport

VERSION = '2026-07-28'
LEGACY = '2025-11-25'
PREFIX = 'io.modelcontextprotocol/'
PV = PREFIX + 'protocolVersion'
CAPS = PREFIX + 'clientCapabilities'
META = {PV: VERSION, CAPS: {}}
VERSION_HEADER = 'mcp-protocol-version'


@asynccontextmanager
async def mounted(keyed=False):
    app = api_app(KEY) if keyed else FastAPI()
    transport = _load_transport()
    async with transport.setup_mcp_server(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOOPBACK) as client:
            yield client


def request(method='tools/call', *, version=VERSION, meta=META, caller='reader', rpc='2.0'):
    headers = {'accept': ACCEPT, 'content-type': 'application/json', 'mcp-method': method}
    if version is not None:
        headers[VERSION_HEADER] = version
    if caller:
        headers['x-aify-agent-id'] = caller
    params = {} if meta is None else {'_meta': meta}
    if method == 'initialize':
        params.update(protocolVersion=VERSION, capabilities={}, clientInfo={'name': 'fixture', 'version': '1'})
    if method == 'tools/call':
        headers['mcp-name'] = 'comms_send'
        params.update(name='comms_send', arguments={'to': 'dashboard', 'type': 'info', 'subject': 's', 'body': 'b'})
    return {'headers': headers, 'json': {'jsonrpc': rpc, 'method': method, 'id': 42, 'params': params}}


def test_discovery_and_legacy_handshake_list_identical_tools():
    async def run():
        async with mounted() as client:
            async def accepted(method, **opts):
                reply = await client.post('/mcp/http', **request(method, **opts))
                assert reply.status_code == 200 and 'result' in reply.json(), reply.text[:250]
                return reply.json()['result']
            for version in (None, LEGACY, VERSION, '2099-01-01'):
                answer = await accepted('initialize', version=version, meta=None)
                assert answer['protocolVersion'] == LEGACY
            discovered = await accepted('server/discover')
            assert VERSION in discovered['supportedVersions']
            assert 'tools' in discovered['capabilities']
            old = await accepted('tools/list', version=None, meta=None)
            modern = await accepted('tools/list')
            assert len(modern['tools']) >= 30
            assert modern['tools'] == old['tools'] == (await accepted('tools/list'))['tools']
    asyncio.run(run())


def test_neither_revision_announces_change_notices_the_service_never_sends():
    async def run():
        async with mounted() as client:
            for method, opts in (('server/discover', {}), ('initialize', {'version': None, 'meta': None})):
                announced = (await client.post('/mcp/http', **request(method, **opts))).json()['result']['capabilities']
                assert 'tools' in announced
                assert not [(kind, flag) for kind, flags in announced.items() for flag, on in flags.items() if on], method
            listen = request('subscriptions/listen')
            listen['json']['params']['notifications'] = {'toolsListChanged': True}
            async with asyncio.timeout(10):
                refused = await client.post('/mcp/http', **listen)
            assert refused.json()['error']['code'] == -32601, refused.text[:300]
    asyncio.run(run())


def test_only_authenticated_callers_write_and_each_keeps_its_identity():
    seen = []

    async def store(method, path, body):
        assert (method, path) == ('POST', '/messages/send')
        seen.append(body['from_agent'])
        await asyncio.sleep(0)
        return {'ok': True, 'recipients': ['dashboard'], 'messageId': body['from_agent']}

    async def run():
        async with mounted(keyed=True) as client:
            async def call(caller, key, **options):
                payload = request(caller=caller, **options)
                if key:
                    payload['headers']['x-api-key'] = key
                return await client.post('/mcp/http', **payload)
            for key in ('', 'incorrect'):
                assert (await call('reader', key)).status_code == 401
            missing = await call('', KEY)
            assert missing.json()['result']['isError']
            assert 'x-aify-agent-id' in missing.text.lower()
            assert seen == []
            replies = await asyncio.gather(call('first', KEY), call('second', KEY),
                                           call('third', KEY, version=LEGACY, meta=None))
            assert sorted(seen) == ['first', 'second', 'third']
            for who, reply in zip(('first', 'second', 'third'), replies):
                assert f'Sent ({who})' in reply.json()['result']['content'][0]['text']
    with patch.object(send_tools, 'call', store):
        asyncio.run(run())


@pytest.mark.parametrize('options,override,code', [
    ({'version': None}, {}, -32020), ({'version': LEGACY}, {}, -32020),
    ({}, {'mcp-method': 'tools/list'}, -32020), ({}, {'mcp-name': 'comms_clear'}, -32020),
    ({'rpc': '1.0'}, {}, -32600), ({'rpc': '1.0', 'meta': None, 'version': None}, {}, -32600),
    ({'version': '2099-01-01', 'meta': {PV: '2099-01-01', CAPS: {}}}, {}, -32022),
    *[({'version': version, 'meta': {field: value}}, {}, -32602)
      for version in (None, LEGACY) for field, value in (
          (PV, VERSION), (CAPS, {}), (PREFIX + 'clientInfo', {}), (PREFIX + 'logLevel', 'warning'))],
])
def test_invalid_request_never_dispatches(options, override, code):
    async def run():
        async with mounted() as client:
            payload = request(**options)
            payload['headers'].update(override)
            answer = await client.post('/mcp/http', **payload)
            writer.assert_not_called()
            assert answer.status_code == 400, answer.text[:300]
            assert answer.json()['error']['code'] == code
            assert answer.json()['id'] == 42
    with patch.object(send_tools, 'call') as writer:
        asyncio.run(run())


def test_limit_counts_streamed_wire_bytes_before_dispatch():
    async def run():
        async with mounted() as client:
            payload = request()
            msg = json.dumps(payload['json']).encode().ljust(4 * 1024 * 1024)

            async def chunks():
                yield msg
                yield b' '

            answer = await client.post('/mcp/http', headers=payload['headers'], content=chunks())
            assert 'content-length' not in answer.request.headers
            writer.assert_not_called()
            assert answer.status_code == 413
            control = await client.post('/mcp/http', headers=payload['headers'], content=msg)
            assert control.status_code == 200 and not control.json()['result'].get('isError')
            writer.assert_awaited_once()
    with patch.object(send_tools, 'call', return_value={'ok': True, 'messageId': 'stored'}) as writer:
        asyncio.run(run())
