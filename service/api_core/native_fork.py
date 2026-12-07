"""Resolve one source from Comms records; the launcher checks the actual transcript."""
from uuid import UUID

from fastapi import HTTPException
from service.api_core.serialization import _json_loads_or
from service.api_core.session_currentness import superseding_session
from service.runtimes import adapter_for

FORK_MODE = 'managed-fork'


def supports_native_fork(runtime):
    try:
        return adapter_for(runtime).supports_native_fork
    except ValueError:
        return False


def default_profile(profile, env):
    return profile == '' and isinstance(env, dict) and not any(k.upper() in {'CLAUDE_CONFIG_DIR', 'HOME', 'USERPROFILE'} for k in env)


def bind_source(agent, session):
    if not agent or not session or session['agent_id'] != agent['id'] or session['runtime'] != agent['runtime']:
        raise HTTPException(409, 'native fork source session has moved or is unrecorded')
    if not supports_native_fork(session['runtime']):
        raise HTTPException(422, 'this runtime does not support native fork')
    handle = agent['session_handle'] or ''
    try:
        valid = str(UUID(handle)) == handle.lower()
    except (ValueError, AttributeError):
        valid = False
    if (not valid or handle != session['session_handle'] or not session['workspace'] or not agent['machine_id']
            or agent['machine_id'] != session['host_machine']):
        raise HTTPException(409, 'native fork needs a current source handle, machine and workspace')
    if not default_profile(session['profile'], _json_loads_or(session['env_vars'], None)):
        raise HTTPException(409, 'native fork requires a recorded default-profile source')
    return {'agentId': agent['id'], 'sessionId': session['id'], 'sourceHandle': handle, 'runtime': session['runtime'],
            'machineId': agent['machine_id'], 'environmentId': session['environment_id'], 'workspace': session['workspace']}


async def fork_source(db, agent_id, session_id=None):
    current = await superseding_session(db, '', agent_id)
    if not current or (session_id is not None and current != session_id):
        raise HTTPException(409, 'native fork source session is missing or superseded')
    agent = await (await db.execute('SELECT * FROM agents WHERE id=?', (agent_id,))).fetchone()
    session = await (await db.execute('SELECT s.*, e.machine_id AS host_machine, p.profile, p.env_vars FROM agent_sessions s '
        'JOIN environments e ON e.id=s.environment_id LEFT JOIN spawn_specs p ON p.id=s.spawn_spec_id AND p.agent_id=s.agent_id '
        'AND p.environment_id=s.environment_id AND p.runtime=s.runtime AND p.workspace=s.workspace WHERE s.id=?', (current,))).fetchone()
    return bind_source(agent, session)


async def fork_target(db, request, runtime):
    source = await fork_source(db, request.forkFrom, request.forkFromSessionId)
    if (runtime != source['runtime'] or request.environmentId not in ('', source['environmentId'])
            or request.workspace not in (None, '', source['workspace'])):
        raise HTTPException(409, 'native fork requires the same source runtime, environment and workspace')
    if not default_profile(request.profile or '', request.envVars or {}):
        raise HTTPException(409, 'native fork requires the default profile for its destination')
    return source
