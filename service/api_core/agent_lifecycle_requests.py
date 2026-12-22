"""Service-owned lifecycle intent. All writes run in the caller's transaction.

Claim redelivery is receipt recovery, never permission to repeat a host effect.
Claimed custody drift keeps the reservation until the original host reports.
"""
import json
import re
from fastapi import HTTPException
from service.api_core.operator_authz import LifecycleProof, lifecycle_actor
from service.api_core.definition_snapshot import fence_refusal, is_counter
from service.api_core import definition_requests as definitions
from service.api_core.lifecycle_answers import explanation, tell_askers, tell_later
from service.api_core.lifecycle_claim_capabilities import record_claim, supports_automatic_start
from service.api_core.lifecycle_launch import settle_unstarted
from service.api_core.restart_continuations import capture_interrupted_claim, settle_restart_result
from service.api_core.restart_claim_notice import settle_interrupted_claim
from service.api_core.agent_remove import remove_agent
from service.lifecycle_models import (
    ACTION_ADDED_IN, ACTIONS, AUTOMATIC_START_INTENT, LAUNCHING_ACTIONS, OPEN_SQL, OPEN_STATUSES, TERMINAL,
    UNDECLARED_HOST_ACTIONS,
)


REQUEST_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


def lifecycle_record(row):
    record = {key: row[column] for key, column in {
        'id':'id', 'agentId':'agent_id', 'machineId':'machine_id', 'storeId':'store_id',
        'expectedIncarnation':'expected_incarnation', 'expectedRevision':'expected_revision',
        'expectedLifetime':'expected_lifetime', 'action':'action', 'requestedBy':'requested_by',
        'status':'status', 'outcome':'outcome', 'resultLifetime':'result_lifetime',
        'resultIncarnation':'result_incarnation', 'resultRevision':'result_revision',
        'createdAt':'created_at', 'claimedAt':'claimed_at', 'finishedAt':'finished_at'
    }.items()} | {'freshContext': bool(row['fresh_context'])}
    if row['start_intent']:
        record['startIntent'] = row['start_intent']
    return explained(record)


def explained(record):
    """The receipt, with a plain `explanation` where its outcome is a code that needs one."""
    said = explanation(record['status'], record['outcome'])
    return record | {'explanation': said} if said else record


async def lifecycle_request_by_id(db, request_id):
    row = await (await db.execute('SELECT * FROM agent_lifecycle_requests WHERE id=?', (request_id,))).fetchone()
    return lifecycle_record(row) if row else None


async def lifecycle_requests_for(db, agent_id):
    rows = await (await db.execute('SELECT * FROM agent_lifecycle_requests WHERE agent_id=? ORDER BY created_at DESC,id DESC', (agent_id,))).fetchall()
    return [lifecycle_record(row) for row in rows]


async def lifecycle_spawn_history(db, *, latest_launches=False):
    """Project the existing fleet receipts without intent, brief or launch configuration."""
    if latest_launches:
        # Keep one candidate per action in the current definition. The dashboard picks the latest
        # across actions, including a success or a pending attempt that supersedes a failure.
        actions = tuple(action for action in LAUNCHING_ACTIONS if action != 'spawn')
        slots = ','.join('?' for _ in actions)
        candidates = f'''SELECT l.*, ROW_NUMBER() OVER (
            PARTITION BY l.agent_id, l.action ORDER BY l.created_at DESC, l.id DESC) AS seq
            FROM agent_lifecycle_requests l JOIN agent_definitions d
            ON (d.agent_id, d.machine_id, d.store_id, d.incarnation) =
               (l.agent_id, l.machine_id, l.store_id, l.expected_incarnation)
            WHERE l.action IN ({slots})'''
    else:
        actions = ('spawn',)
        candidates = 'SELECT *, 1 AS seq FROM agent_lifecycle_requests WHERE action = ?'
    rows = await (await db.execute(f'''
        SELECT id, agent_id AS agentId, machine_id AS machineId, action, status, outcome,
               created_at AS createdAt, finished_at AS finishedAt
        FROM ({candidates}) WHERE seq = 1
        ORDER BY created_at DESC, id DESC
    ''', actions)).fetchall()
    return [explained(dict(row)) for row in rows]


async def open_request_owes_an_answer(db, request_id, asker):
    """(receipt, whether `asker` will be told how it ends). A request settled meanwhile answers as settled. The
    caller holds the write transaction, so it cannot settle between the reading and the promise."""
    record = await lifecycle_request_by_id(db, request_id)
    owed = bool(record and record['status'] in OPEN_STATUSES and await tell_later(db, record, asker))
    return record, owed


async def admit_lifecycle(db, agent_id, body, proof, now, *, brief=''):
    if not isinstance(proof, LifecycleProof):
        raise HTTPException(403, 'lifecycle proof required')
    if proof.actor != lifecycle_actor(body):
        raise HTTPException(403, 'lifecycle proof does not match caller actor')
    if 'startIntent' in body:
        raise HTTPException(422, 'startIntent is reserved for automatic dispatch')
    request_id = body.get('requestId')
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise HTTPException(422, 'requestId: 1 to 128 ASCII letters, digits, dot, underscore or hyphen; first character must be alphanumeric')
    old = await (await db.execute('SELECT * FROM agent_lifecycle_requests WHERE id=?', (request_id,))).fetchone()
    held = await (await db.execute('SELECT * FROM agent_definitions WHERE agent_id=?', (agent_id,))).fetchone()
    if not old and not held:
        # Before the body's other fields: an agent nobody defines is the answer whatever was asked.
        raise HTTPException(404, 'agent has no owning definition')
    if body.get('action') not in ACTIONS:
        raise HTTPException(422, 'action: one of ' + ', '.join(ACTIONS))
    if 'expectedLifetime' not in body or (body['expectedLifetime'] is not None and
            (not isinstance(body['expectedLifetime'], str) or not body['expectedLifetime'])):
        raise HTTPException(422, 'expectedLifetime: explicitly name a lifetime string or null')
    if 'freshContext' in body and not isinstance(body['freshContext'], bool):
        raise HTTPException(422, 'freshContext: a boolean')
    if 'expectedRevision' in body and not is_counter(body['expectedRevision']):
        raise HTTPException(422, 'expectedRevision: a definition revision counter')
    intent = json.dumps({'agentId':agent_id, 'action':body['action'], 'requestedBy':proof.actor,
        'expectedLifetime':body['expectedLifetime'], 'expectedRevision':body.get('expectedRevision'),
        'freshContext':body.get('freshContext', False)}, sort_keys=True)
    if old:
        if old['intent'] != intent:
            raise HTTPException(409, 'requestId already records a different intent')
        return lifecycle_record(old)
    if body.get('expectedRevision', held['revision']) != held['revision']:
        raise HTTPException(409, 'definition revision moved')
    await queue_lifecycle(db, request_id, held, action=body['action'], actor=proof.actor,
                          expected_lifetime=body['expectedLifetime'], fresh_context=body.get('freshContext', False),
                          intent=intent, now=now, brief=brief)
    return await lifecycle_request_by_id(db, request_id)


async def queue_lifecycle(db, request_id, held, *, action, actor, expected_lifetime, fresh_context, intent, now,
                          brief='', start_intent=''):
    """Insert one request for the definition `held`, after its caller has judged who may ask. 409 while the
    agent has another one open."""
    if start_intent and not _automatic_cold_start(start_intent, action, expected_lifetime):
        raise ValueError('automatic intent requires a cold lifecycle start')
    waiting = await (await db.execute("SELECT id FROM agent_lifecycle_requests WHERE agent_id=? AND status IN " + OPEN_SQL, (held['agent_id'],))).fetchone()
    if waiting:
        open_id = waiting['id']
        if not isinstance(open_id, str) or not REQUEST_ID.fullmatch(open_id):
            raise HTTPException(409, 'agent has an open lifecycle request with an invalid id; ask its owner to inspect the receipt')
        raise HTTPException(409, {'code': 'OPEN_REQUEST', 'openRequestId': open_id,
                                  'message': f'agent has an open lifecycle request {open_id}'})
    await db.execute('INSERT INTO agent_lifecycle_requests (id,agent_id,machine_id,store_id,expected_incarnation,expected_revision,expected_lifetime,action,requested_by,fresh_context,intent,brief,start_intent,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (request_id,held['agent_id'],held['machine_id'],held['store_id'],held['incarnation'],held['revision'],expected_lifetime,action,actor,fresh_context,intent,brief,start_intent,now))


def host_actions(declared):
    """The actions a claiming host runs: the list it declared, or, when it declared none (absent or null), the actions
    every claiming aify-env has run. A declaration of any other shape is refused (422) before anything is handed out:
    falling back would grant it actions it never declared (review of 3bfd62a8)."""
    if declared is None:
        return frozenset(UNDECLARED_HOST_ACTIONS)
    if isinstance(declared, list) and all(isinstance(action, str) for action in declared):
        return frozenset(declared)
    raise HTTPException(422, 'actions: a list of the lifecycle action names this host runs, or absent')


def unrunnable_outcome(action):
    return (f"its host's aify-env does not run `{action}`; "
            f'{ACTION_ADDED_IN.get(action, "a newer aify-env")} does, after the operator next restarts aify-env')


def _automatic_cold_start(intent, action, expected_lifetime):
    return intent == AUTOMATIC_START_INTENT and action == 'start' and expected_lifetime is None


async def claim_lifecycle_requests(db, environment, bridge_id, machine_id, now, declared_actions=None,
                                   declared_capabilities=None):
    why = fence_refusal(environment, bridge_id, machine_id)
    if why:
        raise HTTPException(409, f'lifecycle claim refused: {why}')
    runs = host_actions(declared_actions)
    runs_automatic = supports_automatic_start(declared_capabilities)
    await record_claim(db, environment, declared_capabilities)
    store = await (await db.execute('SELECT store_id FROM definition_stores WHERE machine_id=?', (machine_id,))).fetchone()
    rows = await (await db.execute("SELECT * FROM agent_lifecycle_requests WHERE machine_id=? AND status IN " + OPEN_SQL + " ORDER BY created_at,id", (machine_id,))).fetchall()
    found = []
    for row in rows:
        # Unsupported does not mean refused. Leave pending and claimed custody unchanged until
        # a host that understands automatic intent claims or reclaims the original receipt.
        if row['start_intent'] and not (runs_automatic and _automatic_cold_start(
                row['start_intent'], row['action'], row['expected_lifetime'])):
            continue
        held = await (await db.execute('SELECT * FROM agent_definitions WHERE agent_id=?', (row['agent_id'],))).fetchone()
        why = definitions._undeliverable(row, held, store['store_id'] if store else '')
        if not why and (held['incarnation'], held['revision']) != (row['expected_incarnation'],row['expected_revision']):
            why = 'definition incarnation or revision moved'
        # NEVER HANDED A REQUEST IT CANNOT RUN: refused here with the reason, so it costs only itself.
        if not why and row['action'] not in runs:
            why = unrunnable_outcome(row['action'])
        if why:
            if row['status']=='pending':
                await db.execute("UPDATE agent_lifecycle_requests SET status='refused',outcome=?,finished_at=? WHERE id=?", (why,now,row['id']))
                await tell_askers(db, await lifecycle_request_by_id(db, row['id']), row['askers'])
            continue
        await db.execute("UPDATE agent_lifecycle_requests SET status='claimed',claimed_at=CASE WHEN claimed_at='' THEN ? ELSE claimed_at END WHERE id=?", (now,row['id']))
        if row['status'] == 'pending' and row['action'] == 'restart':
            await capture_interrupted_claim(db, row['id'], environment['id'])
        found.append(await lifecycle_request_by_id(db,row['id']))
    return found


async def report_lifecycle_result(db, environment, request_id, body, now):
    why = fence_refusal(environment, body.get('bridgeId',''), body.get('machineId',''))
    if why:
        raise HTTPException(409, f'lifecycle report refused: {why}')
    if body.get('status') not in TERMINAL or not isinstance(body.get('outcome'),str) or not isinstance(body.get('finishedAt'),str) or not body['finishedAt'] or 'resultLifetime' not in body or (body['resultLifetime'] is not None and not isinstance(body['resultLifetime'],str)):
        raise HTTPException(422, 'status, outcome, resultLifetime and finishedAt: explicit terminal result required')
    row = await (await db.execute('SELECT * FROM agent_lifecycle_requests WHERE id=?',(request_id,))).fetchone()
    if not row:
        raise HTTPException(404, 'no lifecycle request')
    if row['machine_id'] != body['machineId']:
        raise HTTPException(409, 'lifecycle request belongs to another machine')
    counters = (None, None)
    if row['action'] == 'delete' and body['status'] == 'done':
        # The host's removal receipt: the definition's last incarnation and revision, as it removed them.
        counters = (body.get('resultIncarnation'), body.get('resultRevision'))
        if not all(is_counter(value) for value in counters):
            raise HTTPException(422, 'a done delete reports resultIncarnation and resultRevision from its removal')
    result = (body['status'],body['outcome'],body['resultLifetime'],body['finishedAt'],*counters)
    if row['status'] in TERMINAL:
        original = tuple(row[key] for key in ('status','outcome','result_lifetime','finished_at','result_incarnation','result_revision'))
        if original != result:
            raise HTTPException(409,'terminal lifecycle result is immutable')
        return lifecycle_record(row)
    if row['status']!='claimed':
        raise HTTPException(409,'lifecycle request was never claimed')
    await db.execute('UPDATE agent_lifecycle_requests SET status=?,outcome=?,result_lifetime=?,finished_at=?,result_incarnation=?,result_revision=? WHERE id=?', (*result,request_id))
    await settle_unstarted(db, request_id, body, now)
    if row['action'] == 'restart':
        await settle_restart_result(db, request_id, now)
        await settle_interrupted_claim(db, request_id, environment['id'], now)
    settled = await lifecycle_request_by_id(db, request_id)
    await tell_askers(db, settled, row['askers'])
    return settled


async def finish_lifecycle_removal(db, request):
    """The service's consequence of a done delete: remove the agent behind the definition-removal fence.
    The host verified the worker's death before it removed the file, so no stop is signalled here; a
    repeated report re-runs it harmlessly. Owns its commits, so it runs after the report's commit."""
    fenced = {'agentId': request['agentId'], 'machineId': request['machineId'],
              'storeId': request['storeId'], 'expectedIncarnation': request['expectedIncarnation']}
    _, why = await remove_agent(db, request['agentId'], actor=request['requestedBy'], reason='definition_removed',
                                refusal=lambda conn: definitions.removal_refusal(conn, fenced), stop_worker=False)
    return why
