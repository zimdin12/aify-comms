"""Validate the HTTP envelope before the SDK chooses a revision from the header alone."""

import json

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

MAX_BODY = 4 * 1024 * 1024
_VERSION = b'mcp-protocol-version'
_PREFIX = 'io.modelcontextprotocol/'
_MODERN = {_PREFIX + field for field in ('protocolVersion', 'clientCapabilities', 'clientInfo', 'logLevel')}


def _check(message, headers, handshake_versions):
    if not isinstance(message, dict):
        message = {}
    request_id = message.get('id')
    if type(request_id) not in (int, str):
        request_id = None

    def reject(code, reason):
        return JSONResponse({'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': reason}}, 400)

    if message.get('jsonrpc') != '2.0':
        return reject(-32600, 'jsonrpc must be "2.0"')
    params = message.get('params')
    meta = params.get('_meta') if isinstance(params, dict) else None
    modern = isinstance(meta, dict) and not _MODERN.isdisjoint(meta)
    if message.get('method') == 'initialize' and not modern:
        return [(key, value) for key, value in headers if key != _VERSION]
    versions = [value.decode('latin-1') for key, value in headers if key == _VERSION]
    if len(versions) > 1:
        return reject(-32020, 'Multiple MCP-Protocol-Version headers')
    if modern:
        version = meta.get(_PREFIX + 'protocolVersion')
        if not isinstance(version, str) or not isinstance(meta.get(_PREFIX + 'clientCapabilities'), dict):
            return reject(-32602, 'Expected protocolVersion and clientCapabilities in params._meta')
        if not versions or versions[0] != version or version in handshake_versions:
            return reject(-32020, 'MCP-Protocol-Version does not match the request')
    return headers


class ProtocolGuard:
    def __init__(self, app, handshake_versions):
        self.app = app
        self.handshake_versions = handshake_versions

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        body = bytearray()
        try:
            async for chunk in Request(scope, receive).stream():
                if len(body) + len(chunk) > MAX_BODY:
                    return await Response('MCP request exceeds 4 MiB', 413)(scope, receive, send)
                body.extend(chunk)
        except ClientDisconnect:
            return
        try:
            message = json.loads(body)
        except (ValueError, RecursionError):
            return await JSONResponse({'jsonrpc': '2.0', 'id': None,
                                       'error': {'code': -32700, 'message': 'Invalid JSON'}}, 400)(scope, receive, send)
        checked = _check(message, scope['headers'], self.handshake_versions)
        if isinstance(checked, Response):
            return await checked(scope, receive, send)

        # Give the validated body to the SDK once, then let it observe disconnects normally.
        pending = bytes(body)
        del body, message

        async def replay():
            nonlocal pending
            if pending is None:
                return await receive()
            data, pending = pending, None
            return {'type': 'http.request', 'body': data, 'more_body': False}

        await self.app({**scope, 'headers': checked}, replay, send)
