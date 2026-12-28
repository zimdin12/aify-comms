// Agent and session lifecycle actions: the buttons that change what an agent IS or stop what it is
// doing. Mode switch, edit, continue/compact, remove, stop-worker, delete-session, the sticky-identity
// resolution, and the session controls (single and bulk).
//
// Every one of these has an effect on a live process, and none of them was reachable by a test while
// they lived in app.js. The riskiest are the two that end running work — `stopAgentWorker` and
// `requestSessionControl('stop')` — and the two that are irreversible — `removeAgent` and
// `deleteSessionById`. Their confirmations are behaviour, not decoration, and are asserted as such.
//
// The nine injected names are app.js's render orchestrator and its neighbours; each reaches `refresh`,
// so importing any would pull the whole render web in here. Init is explicit, like realtime-socket.mjs
// and run-inspector.mjs.

import { openAgentDrawer } from './agent-drawer.mjs';
import { api, apiResponse } from './api-client.mjs';
import { definitionPatch, readDefinitionForm } from './definition-edit.mjs';
import { requestedInAifyEnv } from './definition-request-note.mjs';
import { briefIsStale, loadHandoffBrief } from './handoff-brief.mjs';
import { sessionAgentId, sessionEnvironmentId, sessionId, sessionRuntime } from './record-fields.mjs';
import { renderSessionRail, selectedSessionIds } from './session-rail.mjs';
import { state } from './state.mjs';
import { byId, toast, uiConfirm, uiPrompt } from './ui.js';

let chatController = { close() {}, render() {} };
let closeInspector = () => {};
let markConversationRead = async () => {};
let refresh = async () => {};
let refreshSoon = () => {};
let renderSessionWorkspace = () => {};
let setPage = () => {};

/** Supply the app.js-side dependencies. Throws on a partial bag rather than accepting no-ops. */
export function initAgentSessionActions(deps) {
  const REQUIRED = ['chatController', 'closeInspector', 'markConversationRead', 'refresh',
    'refreshSoon', 'renderSessionWorkspace', 'setPage'];
  const missing = REQUIRED.filter((k) => deps == null || deps[k] == null);
  if (missing.length) throw new TypeError(`initAgentSessionActions requires ${missing.join(', ')}`);
  ({ chatController, closeInspector, markConversationRead, refresh, refreshSoon,
    renderSessionWorkspace, setPage } = deps);
}


export async function switchAgentSessionMode(agentId, targetMode, { force = false } = {}) {
  if (!agentId || !targetMode) return null;
  const path = `/agents/${encodeURIComponent(agentId)}/session-mode`;
  let res;
  try {
    res = await apiResponse(path, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: targetMode, force, requestedBy: 'dashboard' }),
    });
  } catch (err) {
    toast(`Mode switch failed: ${err?.message || err}`, 'error');
    return null;
  }
  let body = null;
  try { body = await res.json(); } catch {}
  if (!res.ok) {
    // I10: an active run blocks the switch (409). Offer to force it, matching the old dashboard.
    // ONLY A CONFLICT FORCE CAN SOLVE is offered force (action audit, cosmetic): the active-run refusal says
    // "pass force=true"; a pending definition request or any other 409 is not lifted by it.
    const detail = body?.detail || body?.error || 'An active run is blocking the switch.';
    if (res.status === 409 && !force && /force=true/.test(String(detail))) {
      // Forcing stops the run in flight, so it is destructive: Cancel is focused and Enter is not yes.
      if (await uiConfirm(`${detail}\n\nForce the switch to ${targetMode} anyway?`, { tone: 'danger' })) {
        return switchAgentSessionMode(agentId, targetMode, { force: true });
      }
      return null;
    }
    toast(`Mode switch failed: ${body?.detail || body?.error || res.status}`, 'error');
    return null;
  }
  const requested = requestedInAifyEnv(body, agentId);
  if (requested) {
    const next = body?.request?.patch?.mode || targetMode;
    const launch = next === 'managed' ? 'After it stops, Start launches managed.' : 'Launch the next resident session in its terminal.';
    toast(`${requested}. This changes its definition. A running session keeps its current mode until it stops. ${launch}`, 'ok');
    refreshSoon();
    return body;
  }
  const updatedMode = String(body?.mode || targetMode);
  const existingAgent = state.agents.find((agent) => String(agent.id || '') === String(agentId));
  if (existingAgent && body?.agent) Object.assign(existingAgent, body.agent);
  else if (existingAgent) existingAgent.sessionMode = updatedMode;
  // The AGENT carries the optimistic paint. A loop here used to also set `session.sessionMode` on
  // every row of that agent, and nothing reads it: the drawer and the directory read
  // `agent.sessionMode || session.mode`, the console reads `agent?.sessionMode || session?.ownerMode`,
  // and /sessions emits no `sessionMode` at all. Writing `session.mode` instead would be wrong
  // rather than better -- that field holds 'managed-warm', a different vocabulary from 'managed'.
  renderSessionRail();
  renderSessionWorkspace();
  chatController.render();
  const said = modeSwitchMessage(agentId, body, updatedMode);
  toast(said.text, said.tone);
  refreshSoon();
  return body;
}

/**
 * What a mode switch answer means. `changed: false` is no switch at all, and the service's warning and
 * takeover command were dropped while every answer read "Switched" (2026-10-14 audit, D9).
 */
export function modeSwitchMessage(agentId, body, mode) {
  if (body?.changed === false) return { text: `${agentId} is already ${mode}; nothing changed`, tone: 'info' };
  const parts = [`Switched ${agentId} to ${mode}`];
  if (body?.warning) parts.push(String(body.warning));
  if (body?.resumeCommand) parts.push(`Take over with: ${body.resumeCommand}`);
  // THE SWITCH LANDED BUT ITS SIDE EFFECT FAILED (action audit #11): the service reports that in sideEffects.error.
  const sideEffectError = String(body?.sideEffects?.error || '').trim();
  if (sideEffectError) parts.push(`But: ${sideEffectError}`);
  return { text: parts.join('. '), tone: body?.warning || sideEffectError ? 'warn' : 'ok' };
}

/** What a rename answer owes the operator: its note when a live session kept the old id (action audit #11), else "". */
export function renameNote(answer) {
  return answer?.hadLiveBridge ? String(answer.note || '').trim() : '';
}

/** What happened to a requested session handle the service did not simply take; "" when it was taken. */
export function sessionHandleNote(answer) {
  const kept = String(answer?.sessionHandle || '');
  if (answer?.state === 'session-collision') {
    return `Session handle not changed: ${answer.pendingSessionId || 'it'} belongs to ${answer.collisionWith || 'another agent'}${kept ? `; still ${kept}` : ''}`;
  }
  if (answer?.state === 'session-changed') {
    return `Session handle waiting for confirmation (Details); still ${kept || 'the current one'}`;
  }
  return '';
}

export async function submitAgentEdit(agentId) {
  const agent = state.agents.find((a) => a.id === agentId) || {};
  const newId = byId('edit-agent-id')?.value.trim() || agentId;
  const desc = byId('edit-agent-desc')?.value ?? '';
  const handle = byId('edit-agent-handle')?.value.trim() ?? '';
  const willRename = !!(newId && newId !== agentId) && agent.definition?.state !== 'defined';
  // Confirm the rename UP FRONT — confirming after the other edits already fired left those
  // writes applied with no toast/refresh when the operator cancelled the rename prompt.
  if (willRename && !await uiConfirm(`Rename "${agentId}" → "${newId}"? Chats/sessions/records move to the new id.`)) return;
  // EACH STEP COMMITS ON ITS OWN. A later failure does not undo an earlier one, so a failure says what
  // already landed and the screen is refreshed to show it (review of 0.9.5, D8). Nothing is rolled back.
  const applied = [];
  let step = 'description';
  let handleNote = '';
  // QUEUED IS NOT SAVED: a defined agent's change is a request its host applies when it syncs, and the
  // failure toast must say so rather than list it as saved (review of 0.9.5, D8 residual).
  let requested = '';
  let renamed = '';
  try {
    // A DEFINED AGENT'S FIELDS ARE ITS DEFINITION'S, asked FIRST as ONE request: a refusal (another change still
    // waiting) leaves nothing saved, and its id is not renamed (definition-edit.mjs).
    const defined = agent.definition?.state === 'defined';
    if (defined) {
      step = 'definition';
      const patch = definitionPatch(agent, readDefinitionForm(byId));
      if (Object.keys(patch).length) {
        requested = requestedInAifyEnv(await api(`/agent-definitions/${encodeURIComponent(agentId)}/requests`,
          { method: 'POST', body: JSON.stringify({ patch, requestedBy: 'dashboard' }) }), agentId);
      }
    }
    step = 'description';
    if (desc !== (agent.description || '')) {
      await api(`/agents/${encodeURIComponent(agentId)}/description`, { method: 'PATCH', body: JSON.stringify({ description: desc }) });
      applied.push('description');
    }
    // A handle the service did not adopt is said, beside whatever else was saved (2026-10-14 audit, D8).
    step = 'session handle';
    if (handle !== String(agent.sessionHandle || '')) {
      const changed = await api(`/agents/${encodeURIComponent(agentId)}/session-handle`, { method: 'PATCH', body: JSON.stringify({ sessionHandle: handle }) });
      handleNote = sessionHandleNote(changed);
      if (!handleNote) applied.push('session handle');
    }
    if (!defined) {
      step = 'environment';
      const envId = byId('edit-agent-env')?.value.trim() || '';
      const runtime = byId('edit-agent-runtime')?.value.trim() || '';
      const workspace = byId('edit-agent-workspace')?.value.trim() || '';
      // The form preselects the CURRENT environment, runtime and workspace, so posting whenever one is
      // selected re-assigned the agent on every Save (2026-10-14 audit, D3). Only a change is a request.
      const currentEnv = String(agent.runtimeState?.environmentId || agent.runtimeConfig?.environmentId || '');
      const assignmentChanged = envId !== currentEnv
        || runtime !== String(agent.runtime || 'generic')
        || workspace !== String(agent.cwd || '');
      if (envId && assignmentChanged) {
        const body = { environmentId: envId };
        if (runtime) body.runtime = runtime;
        if (workspace) body.workspace = workspace;
        requested = requestedInAifyEnv(
          await api(`/agents/${encodeURIComponent(agentId)}/environment`, { method: 'POST', body: JSON.stringify(body) }), agentId);
        if (!requested) applied.push('environment');
      }
      step = 'rename';
      if (willRename) {
        renamed = renameNote(await api(`/agents/${encodeURIComponent(agentId)}/rename`, { method: 'POST', body: JSON.stringify({ newAgentId: newId }) }));
      }
    }
    step = 'refresh after saving';
    toast([requested || 'Agent updated', handleNote, renamed].filter(Boolean).join('. '), handleNote || renamed ? 'warn' : 'ok');
    closeInspector();
    await refresh();
  } catch (err) {
    const landed = applied.length ? ` Already saved: ${applied.join(', ')}.` : '';
    toast(`Edit stopped at the ${step}: ${err?.message || err}.${landed}${requested ? ` ${requested}.` : ''}${handleNote ? ` ${handleNote}.` : ''}`, 'error');
    await refresh();
  }
}

// Sticky session identity (governance): resolve a `session-changed` agent by
// confirming the new (pending) id or keeping the pinned handle. Both endpoints
// clear the pending id and exit the session-changed state.
export async function resolveAgentSession(agentId, mode) {
  const path = mode === 'confirm' ? 'session/confirm' : 'session/keep';
  const label = mode === 'confirm' ? 'Confirm new session id' : 'Keep pinned handle';
  try {
    const res = await api(`/agents/${encodeURIComponent(agentId)}/${path}`, { method: 'POST', body: JSON.stringify({ requestedBy: 'dashboard' }) });
    // `keep` surfaces the runtime resume command so the operator can re-attach the
    // agent onto the pinned id. Show it in a prompt-style dialog for easy copy.
    if (mode === 'keep' && res && res.resumeCommand) {
      await uiPrompt('Re-attach the agent to its pinned session with this command:', { defaultValue: res.resumeCommand, confirmLabel: 'Done' });
    } else {
      toast(`${label}: done`, 'ok');
    }
    await refresh();
    openAgentDrawer(agentId);
  } catch (err) { toast(`${label} failed: ${err?.message || err}`, 'error'); }
}

// NATIVE COMPACTION: the service types the runtime's own command into the agent's live console, or
// refuses and says why (resident, no verified command, no TUI, a prompt on screen). An agent in a turn
// gets it when that turn ends. Nothing here decides that, so the dashboard and `comms_compact` cannot
// disagree. Success means QUEUED or waiting, never compacted.
async function submitNativeCompact(agentId, sid) {
  if (!agentId) return;
  let res;
  try {
    res = await api(`/agents/${encodeURIComponent(agentId)}/compact/native`, {
      method: 'POST',
      body: JSON.stringify({ from: 'dashboard', sessionId: sid }),
    });
  } catch (err) { toast(`Native compact failed: ${err?.message || err}`, 'error'); return; }
  if (!res?.ok) { toast(`Native compact refused: ${res?.message || 'no reason given'}`, 'error'); return; }
  toast(res.deferred
    ? `${agentId} is busy: ${res.command} is typed when its turn ends. You get a message if it is dropped.`
    : `Queued ${res.command} to ${agentId}'s console; its console shows whether it compacted`, 'ok');
  closeInspector();
  refreshSoon();
}

export async function submitContinue(sid, splitIdentity) {
  const target = state.sessions.find((s) => String(sessionId(s)) === String(sid));
  if (!target) { toast('Session not found', 'error'); return; }
  const v = (id) => byId(id)?.value?.trim() || '';
  const sourceAgent = sessionAgentId(target) || '';
  if (!splitIdentity && v('cont-mode') === 'native') { await submitNativeCompact(sourceAgent, sid); return; }
  const newAgentId = splitIdentity ? v('cont-agent-id') : (v('cont-agent-id') || sourceAgent);
  if (!newAgentId) { toast('Agent ID is required', 'error'); return; }
  const nativeFork = splitIdentity && v('cont-mode') === 'fork';
  if (nativeFork && target.supportsNativeFork !== true) { toast('Native fork is not supported for this runtime', 'error'); return; }
  // SAY WHICH FIELD IS MISSING, HERE, rather than posting a value the server has to reject.
  // These two fell back to `sessionEnvironmentId`/`sessionRuntime`, which used to answer the display
  // sentinels 'unassigned' and 'runtime' — so a session with no binding posted
  // `environmentId: "unassigned"` and the operator was told `Environment "unassigned" not found`,
  // naming an environment that has never existed anywhere. Empty is now empty, and the form says so.
  const environmentId = (!nativeFork && v('cont-env')) || sessionEnvironmentId(target);
  if (!environmentId) { toast('Environment is required — this session has no binding, so type one', 'error'); return; }
  const runtime = (!nativeFork && v('cont-runtime')) || sessionRuntime(target);
  if (!runtime) { toast('Runtime is required — this session does not name one, so type one', 'error'); return; }
  try {
    // AN EMPTY PACKET IS FETCHED, NOT SENT. The form fills it once the brief arrives; a submit that beats
    // that fetch, or a failed one, must not start a fresh session with no first message at all.
    // A brief filled in for another count than the form now names is fetched again for this one.
    const fresh = !v('cont-packet') || briefIsStale(byId('cont-packet'), v('cont-recent'));
    const packet = nativeFork ? v('cont-fork-brief') : fresh ? (await loadHandoffBrief(sourceAgent, sid, v('cont-recent'))).text : v('cont-packet');
    await api('/spawn-requests', {
      method: 'POST',
      body: JSON.stringify({
        createdBy: 'dashboard', environmentId,
        agentId: newAgentId, role: v('cont-role') || 'coder', runtime,
        workspace: (!nativeFork && v('cont-workspace')) || target.workspace || target.cwd, initialMessage: packet,
        subject: splitIdentity ? `Continue as from ${sourceAgent}` : `Handoff compact from ${sourceAgent}`,
        ...(nativeFork ? { mode: 'managed-fork', forkFrom: sourceAgent, forkFromSessionId: sid } : {
          mode: 'managed-warm', resumePolicy: 'fresh_context',
          metadata: { continuedFromSessionId: sid, continuedFromAgentId: sourceAgent, compactMode: 'handoff', sameAgentId: newAgentId === sourceAgent, splitIdentity },
        }),
      }),
    });
    toast(splitIdentity ? `Continue-as queued for ${newAgentId}` : `Compact queued for ${newAgentId}`, 'ok');
    closeInspector();
    refreshSoon();
    setPage('environments');
  } catch (err) { toast(`Continue failed: ${err?.message || err}`, 'error'); }
}

export async function removeAgent(agentId) {
  if (!agentId) return;
  if (!await uiConfirm(`Remove agent "${agentId}"? Its running worker is stopped and the agent is removed; one an aify-env host defines is removed through that host.`, { tone: 'danger' })) return;
  try {
    const answer = await api(`/agents/${encodeURIComponent(agentId)}`, { method: 'DELETE' });
    const viaHost = requestedInAifyEnv(answer, agentId);
    // ok:false with HTTP 200 means nothing was deleted, usually because it was already gone (0.9.8 audit).
    if (!viaHost && answer?.ok === false) toast(`Nothing removed: ${agentId} was not found. It may already be gone.`, 'warn');
    else toast(viaHost || `Removed ${agentId}`, 'ok');
    closeInspector();
    refreshSoon();
  } catch (err) { toast(`Remove failed: ${err?.message || err}`, 'error'); }
}

// Confirm before requesting a worker stop: it can interrupt live work.
// Stop leaves the agent startable and keeps identity, history and the resume handle.
export async function stopAgentWorker(agentId) {
  if (!agentId) return;
  if (!await uiConfirm(
    `Stop ${agentId}'s live worker?\n\n`
    + 'Any turn it is running is lost. Its identity, history and resume handle are kept, '
    + 'so you can start it again.', { tone: 'danger' })) return;
  try {
    const answer = await api(`/agents/${encodeURIComponent(agentId)}/stop-worker`, {
      method: 'POST',
      body: JSON.stringify({ requestedBy: 'dashboard' }),
    });
    // REQUESTED, NOT DONE (action audit #8): the answer is the stop's acceptance; its terminal's own report says when
    // the worker ended, and the status below follows that.
    toast(requestedInAifyEnv(answer, agentId) || `Stop requested for ${agentId}'s worker; its status shows once it has stopped`, 'ok');
    // AWAIT the refresh before re-rendering (review 2026-07-26). Rendering straight after the POST
    // painted the drawer from the PRE-stop `state.agents`, so it still showed the old status and a
    // live "Stop worker" button for a worker that was already gone. Pull fresh state first, then
    // re-render, so the drawer reflects the real post-stop status.
    try { await refresh(); } catch { /* keep the drawer usable even if that poll failed */ }
    openAgentDrawer(agentId);
  } catch (err) { toast(`Stop failed: ${err?.message || err}`, 'error'); }
}

export async function deleteSessionById(sid) {
  if (!sid) return;
  // NAMES WHICH ONE: the drawer and the rail both reach this, and "this session" is not an answer.
  const owner = sessionAgentId(state.sessions.find((s) => sessionId(s) === String(sid)) || {});
  if (!await uiConfirm(`Delete the session record ${sid}${owner ? ` (agent ${owner})` : ''}?`, { tone: 'danger' })) return;
  try {
    await api(`/sessions/${encodeURIComponent(sid)}`, { method: 'DELETE' });
    toast('Session deleted', 'ok');
    closeInspector();
    refreshSoon();
  } catch (err) { toast(`Delete failed: ${err?.message || err}`, 'error'); }
}

export async function requestSessionControl(sessionId, action, confirmAction = true, refreshAfter = true) {
  const labels = {
    stop: 'stop this session',
    restart: 'restart this agent from its definition (it resumes its saved session when it has one)',
    recreate: 'RESET this session with a fresh context (the current native session is discarded)',
  };
  if (!sessionId || !action) return;
  // Stop and reset end live work, so they ask in the destructive tone; a restart keeps its backing.
  const destructive = action === 'stop' || action === 'recreate';
  if (confirmAction && !await uiConfirm(`Really ${labels[action] || action}?`, { tone: destructive ? 'danger' : '' })) return;
  try {
    const answer = await api(`/sessions/${encodeURIComponent(sessionId)}/control`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        from_agent: 'dashboard',
        // NO `body`. It is not a note -- the route stores it as the spawn request's
        // `initial_message`, and `_hand_settled_spawn_to_dispatch` turns a non-empty one into a
        // real `type=request` MESSAGE plus a dispatch run addressed to the agent that just came
        // up. So a receipt reading "Session restart requested from Dashboard Next." arrived at
        // the freshly-restarted agent as an instruction owing a reply, and the agent did the
        // obvious thing: it called comms_restart on itself.
        //
        // MEASURED on the operator's fleet: all 21 self-issued spawn requests are preceded, 45
        // to 75 seconds earlier, by exactly one of these -- a dashboard `Restart <agent>`
        // message of type=request. That is the whole of "agents exited even though I never
        // stopped them": the operator restarted one agent and the loop kept going.
        //
        // The service is not wrong. `initial_message` is for a BRIEF -- work the new worker is
        // being started to do -- and the message it becomes exists so the agent's inbox is not
        // empty and it has an id to thread a reply to. A control has no brief; sending one was
        // the mistake. `comms_restart` on the bridge side already sends no body.
      }),
    });
    const queued = requestedInAifyEnv(answer, answer?.agentId || sessionId);
    if (queued) toast(queued, 'ok');
    if (refreshAfter) await refresh();
  // NAMES THE SESSION. This handler is the only one that ever runs -- it swallows, so the bulk
  // caller's own catch below can never fire, and the message that named the failing id lived
  // there. Over one session the operator knows which; over twenty they had no way to tell.
  } catch (err) { toast(`Session ${sessionId} ${action} failed: ${err?.message || err}`, 'error'); }
}

export async function requestBulkSessionControl(action) {
  const ids = selectedSessionIds();
  if (!ids.length || !action) return;
  // THE BUTTON'S WORD: the toolbar says Reset for `recreate` (session-rail.mjs), and asking to
  // "recreate" named an action the operator never saw. Only a restart keeps its backing.
  const verb = { recreate: 'Reset', stop: 'Stop', restart: 'Restart', delete: 'Delete' }[action] || action;
  if (!await uiConfirm(`${verb} ${ids.length} selected session${ids.length === 1 ? '' : 's'}?`, { tone: action === 'restart' ? '' : 'danger' })) return;
  for (const id of ids) {
    if (action === 'delete') {
      try { await api(`/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' }); } catch (err) { toast(`Delete ${id} failed: ${err?.message || err}`, 'error'); }
    } else {
      // Isolation comes from requestSessionControl swallowing its own error, not from this catch:
// it cannot throw, so the loop continues either way and the catch below never runs. Kept as
// defence in depth for the day that changes; the failing id is named by the callee now.
      // (and skip the trailing clear()/refresh()).
      try { await requestSessionControl(id, action, false, false); } catch (_) { /* the callee reported it, and names the session */ }
    }
  }
  state.selectedSessionIds.clear();
  await refresh();
}

// Deep-link to the Chat page for a given agent (used by "Message in Chat" + message threads).
export function openAgentChat(agentId) {
  if (!agentId || agentId === 'dashboard') { setPage('chat'); return; }
  setPage('chat');
  // "Message in Chat" must land on the messenger, not follow a stale open analytics panel.
  state.chat.analytics = { agent: '', data: null };
  chatController.open(`dm:${agentId}`);
  // The Messenger controller owns visibility-scoped automatic receipts.
  byId('chat-composer-body')?.focus();
}
