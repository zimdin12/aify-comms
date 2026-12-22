"""HTTP lifecycle queue. The service accepts intent; only the host executes."""
from typing import Literal

from fastapi import HTTPException, Request
from service import longpoll
from service.api_core import agent_lifecycle_requests as core
from service.api_core.lifecycle_answers import answer_text
from service.api_core.claim_emptiness import request_list_is_empty
from service.api_core.operator_authz import require_lifecycle
from service.api_core.routing import domain_router
from service.clock import now
from service.db import get_db
from service.lifecycle_models import (
    OPEN_STATUSES, LifecycleAnswerRequest, LifecycleSubmit, LifecycleClaim, LifecycleClaimRequest, LifecycleResult,
    LifecycleAttachment,
)
from service.api_core import lifecycle_launch
from service.routers.definition_requests import _environment, _proven_host

router = domain_router()

#: How long an asker waits for its request to settle, before it is told the request is still open.
ANSWER_WAIT_MS = 10_000


@router.post('/agents/{agent_id}/lifecycle-requests')
async def submit_lifecycle(agent_id: str, submitted: LifecycleSubmit, request: Request):
    body = submitted.model_dump(exclude_unset=True)
    proof = require_lifecycle(body, request)
    db = await get_db()
    try:
        await db.execute('BEGIN IMMEDIATE')
        queued = await core.admit_lifecycle(db, agent_id, body, proof, now())
        await db.commit()
        return {'ok': True, 'request': queued}
    finally:
        await db.close()


@router.get('/agents/{agent_id}/lifecycle-requests')
async def list_lifecycle(agent_id: str):
    db = await get_db()
    try:
        return {'ok': True, 'requests': await core.lifecycle_requests_for(db, agent_id)}
    finally:
        await db.close()


@router.get('/agent-lifecycle-requests/history/spawns')
async def list_lifecycle_spawn_history(view: Literal['spawns', 'latest-launches'] = 'spawns'):
    db = await get_db()
    try:
        return {'ok': True, 'requests': await core.lifecycle_spawn_history(db, latest_launches=view == 'latest-launches')}
    finally:
        await db.close()


@router.get('/agent-lifecycle-requests/{request_id}')
async def read_lifecycle(request_id: str):
    db = await get_db()
    try:
        found = await core.lifecycle_request_by_id(db, request_id)
        if found is None:
            raise HTTPException(404, 'no lifecycle request')
        return {'ok': True, 'request': found}
    finally:
        await db.close()


@router.post('/agent-lifecycle-requests/{request_id}/answer')
async def answer_lifecycle(request_id: str, asked_by: LifecycleAnswerRequest, request: Request):
    """How a request ended, waiting up to ANSWER_WAIT_MS for its host. Still open after that, a later refusal or
    failure is sent to the asker as one message. An agent asking about itself never waits for its own end."""
    asker = asked_by.asker.strip()

    async def attempt():
        return await read_lifecycle(request_id)

    held = await attempt()
    itself = held['request']['agentId'] == asker
    if not itself:
        # WOKEN BY THE COMMIT that settles it, as a host's claim is; the connection is closed while it waits.
        held = await longpoll.longpoll(ANSWER_WAIT_MS, attempt, lambda found: found['request']['status'] in OPEN_STATUSES,
                                       scope='lifecycle-request', fallback_s=longpoll.MAX_WAIT_S, request=request)
    record, will_tell = held['request'], False
    if record['status'] in OPEN_STATUSES:
        db = await get_db()
        try:
            await db.execute('BEGIN IMMEDIATE')
            record, will_tell = await core.open_request_owes_an_answer(db, request_id, asker)
            await db.commit()
        finally:
            await db.close()
    return {'ok': True, 'request': record, 'willTell': will_tell,
            'text': answer_text(record, will_tell=will_tell, itself=itself)}


@router.post('/environments/{environment_id:path}/lifecycle-requests/claim')
async def claim_lifecycle(environment_id: str, claimed_by: LifecycleClaimRequest, request: Request):
    body = claimed_by.model_dump(exclude_unset=True)

    async def attempt():
        # THE WHOLE CLAIM, EVERY ATTEMPT: its own connection and write transaction, closed before any wait, and the
        # host proof, the bridge fence and the declared actions and capabilities judged again.
        db = await get_db()
        try:
            await db.execute('BEGIN IMMEDIATE')
            environment = await _environment(db, environment_id)
            await _proven_host(db, environment, body.get('machineId',''), request)
            found = await core.claim_lifecycle_requests(db, environment, body.get('bridgeId',''), body.get('machineId',''),
                                                        now(), body.get('actions'), body.get('capabilities'))
            await db.commit()
            return {'ok': True, 'requests': found}
        finally:
            await db.close()

    # WOKEN BY THE COMMIT of any write to the queue (change_feed.CLAIM_SCOPES), never by a timer: no fallback re-check.
    # No `lock_result`: write contention answers as it always has. Treated as empty, it would wait past work already
    # committed, for a wake that came before the attempt.
    return await longpoll.longpoll(claimed_by.waitMs, attempt, request_list_is_empty, scope="lifecycle-request",
                                   fallback_s=longpoll.MAX_WAIT_S, request=request)


async def _launch_operation(environment_id, request_id, submitted, request, operation, key):
    body = submitted.model_dump(exclude_unset=True)
    db = await get_db()
    try:
        await db.execute('BEGIN IMMEDIATE')
        environment = await _environment(db, environment_id)
        await _proven_host(db, environment, body.get('machineId', ''), request)
        result = await operation(db, environment, request_id, body, now())
        await db.commit()
        return {'ok': True, key: result}
    except BaseException:
        await db.rollback()
        raise
    finally:
        await db.close()


@router.post('/environments/{environment_id:path}/lifecycle-requests/{request_id}/launch')
async def prepare_lifecycle_launch(environment_id: str, request_id: str, body: LifecycleClaim, request: Request):
    return await _launch_operation(environment_id, request_id, body, request, lifecycle_launch.prepare_launch, 'launch')


@router.post('/environments/{environment_id:path}/lifecycle-requests/{request_id}/attachment')
async def attach_lifecycle_terminal(environment_id: str, request_id: str, body: LifecycleAttachment, request: Request):
    return await _launch_operation(environment_id, request_id, body, request, lifecycle_launch.attach, 'attachment')


@router.post('/environments/{environment_id:path}/lifecycle-requests/{request_id}/result')
async def report_lifecycle(environment_id: str, request_id: str, result: LifecycleResult, request: Request):
    body = result.model_dump(exclude_unset=True)
    db = await get_db()
    try:
        await db.execute('BEGIN IMMEDIATE')
        environment = await _environment(db, environment_id)
        await _proven_host(db, environment, body.get('machineId',''), request)
        reported = await core.report_lifecycle_result(db, environment, request_id, body, now())
        await db.commit()
        if reported['action'] == 'delete' and reported['status'] == 'done':
            # Reported back so a host can see a removal the service declined, e.g. a redefined id.
            return {'ok': True, 'request': reported, 'removal': await core.finish_lifecycle_removal(db, reported)}
        return {'ok': True, 'request': reported}
    finally:
        await db.close()
