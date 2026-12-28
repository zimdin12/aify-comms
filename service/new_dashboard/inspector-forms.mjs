// The inspector's FORM and DETAIL panels: editing an agent, continuing a session, reading one message.
//
// Distinct from `agent-drawer.mjs`, which owns the agent OVERVIEW and the selection sync that keeps it
// pointed at the right agent. These three are what the same drawer shows INSTEAD of that overview when the
// operator asks for something specific, and two of them hold operator input.
//
// That shared property is why they belong together rather than scattered: a panel holding half-typed input
// has the same hazard as the settings form and the spawn dropdowns — the ~15s poll re-renders, and
// rebuilding underneath the operator destroys what they were writing. Keeping them in one module makes that
// class of bug visible in one place instead of three.
//
// The continue form's handoff packet is the service's brief (`handoff-brief.mjs`), fetched once the form
// is open; it replaced `buildHandoffPacket`, which pasted message bodies from the dashboard's own cache.
//
// Extracted from app.js in v0.5.4 as a measured closure needing only sibling leaf modules, imported
// downward. It became possible once `state` and `byId` had owners; before that every panel in app.js read
// at least one name app.js itself declared, which a module extracted from app.js cannot import back.


import { messageId, sessionAgentId, sessionEnvironmentId, sessionId, sessionRuntime } from './record-fields.mjs';
import { api } from './api-client.mjs';
import { loadAgentRequests } from './agent-requests.mjs';
import { definitionFieldset } from './definition-edit.mjs';
import { fillHandoffBrief } from './handoff-brief.mjs';
import { findLoadedMessage } from './message-store.mjs';
import { state, inspectorOpening } from './state.mjs';
import { renderStatusChip, resolveStatus, spawnClaim } from './status.js';
import { byId, toast } from './ui.js';
import { esc, relTime } from './util.js';

export function openAgentEditForm(agentId) {
  const agent = state.agents.find((a) => a.id === agentId) || { id: agentId };
  const currentEnv = String((agent.runtimeState && agent.runtimeState.environmentId) || (agent.runtimeConfig && agent.runtimeConfig.environmentId) || '');
  const currentRuntime = String(agent.runtime || 'generic');
  // An agent an aify-env defines runs only on that host's machine, and the service refuses any other
  // (operator, 2026-10-19: offer only that machine; a move is remove there, define here).
  const owner = agent.definition && agent.definition.ownerMachineId;
  const onlineEnvs = state.environments.filter((env) => resolveStatus(env.status).kind === 'online'
    && (!owner || env.machineId === owner));
  const envOptions = ['<option value="">— keep current —</option>']
    .concat(onlineEnvs.map((env) => {
      const id = String(env.id || '');
      // NAMED, NOT REMOVED. Moving an agent to a host where nothing claims leaves it unable to
      // start, and `online` is aify-env describing the machine rather than offering to run it --
      // the same conflation that cost a day on 2026-09-02. Dropping the option would hide the
      // reason and refuse a host whose claimer the operator is about to start.
      const note = spawnClaim(env).canSpawn ? '' : ' — cannot spawn';
      return `<option value="${esc(id)}"${id === currentEnv ? ' selected' : ''}>${esc(env.label || id)}${note}</option>`;
    })).join('');
  const runtimeOptions = [...new Set(['generic', 'claude-code', 'codex', 'hermes', 'pi', 'opencode', currentRuntime])]
    .map((rt) => `<option value="${esc(rt)}"${rt === currentRuntime ? ' selected' : ''}>${esc(rt)}</option>`).join('');
  // A DEFINED agent's id is not renamed and its fields are its definition's (definition-edit.mjs).
  const defined = agent.definition?.state === 'defined';
  const idField = defined
    ? `<label class="settings-label">Agent ID<input id="edit-agent-id" type="text" value="${esc(agentId)}" readonly title="An agent its host defines keeps its id; its display name is below."></label>`
    : `<label class="settings-label">Agent ID (rename)<input id="edit-agent-id" type="text" value="${esc(agentId)}"></label>`;
  const assignment = defined ? definitionFieldset(agent, state.environments) : `<fieldset class="agent-edit-env">
        <legend>Re-assign environment</legend>
        <label class="settings-label">Environment<select id="edit-agent-env">${envOptions}</select></label>
        <label class="settings-label">Runtime<select id="edit-agent-runtime">${runtimeOptions}</select></label>
        <label class="settings-label">Workspace (optional)<input id="edit-agent-workspace" type="text" value="${esc(agent.cwd || '')}" placeholder="Leave blank for the environment default root"></label>
        <p class="subtle">Only takes effect when an environment is chosen above. The environment must be online and advertise the selected runtime.</p>
      </fieldset>`;
  byId('inspector-content').innerHTML = `
    <div class="agent-drawer continue-form">
      <div class="agent-drawer-head"><strong>Edit ${esc(agentId)}</strong></div>
      ${idField}
      <label class="settings-label">Description<input id="edit-agent-desc" type="text" value="${esc(agent.description || '')}" placeholder="Short role/description"></label>
      <label class="settings-label">Native session handle<input id="edit-agent-handle" type="text" value="${esc(agent.sessionHandle || '')}" placeholder="Claude/Codex/Pi session id — blank clears"></label>
      ${assignment}
      <div class="agent-drawer-actions"><button class="primary" data-agent-edit-submit="${esc(agentId)}">Save changes</button></div>
    </div>`;
  state.inspector = inspectorOpening('agent-edit', { runId: '' });
  byId('inspector')?.classList.add('open');
  byId('inspector')?.classList.remove('run-inspector-sheet');
}
export function openMessageDetail(msgId) {
  const m = findLoadedMessage(msgId);
  if (!m) {
    // A REFRESH of this same drawer keeps what is on screen: the message only left the loaded window.
    if (state.inspector?.kind === 'message' && String(state.inspector.messageId) === String(msgId)) return;
    toast('Message not found in the loaded set', 'warn');
    return;
  }
  const row = (label, value) => `<dt>${esc(label)}</dt><dd>${value}</dd>`;
  byId('inspector-content').innerHTML = `
    <div class="agent-drawer">
      <div class="agent-drawer-head"><strong>Message ${esc(String(messageId(m)).slice(0, 12))}</strong></div>
      <dl class="chat-kv agent-drawer-kv">
        ${row('From', esc(m.from || 'unknown'))}
        ${row('To', esc(m.to || m.target || '—'))}
        ${row('Type', esc(m.type || 'info'))}
        ${row('Priority', esc(m.priority || 'normal'))}
        ${row('Read', m.read === false ? 'unread' : 'read')}
        ${row('When', esc(relTime(m.timestamp || m.createdAt)) + ' ago')}
      </dl>
      ${m.subject ? `<h4 class="an-h">${esc(m.subject)}</h4>` : ''}
      <p class="chat-msg-body">${esc(m.body || m.preview || '')}</p>
    </div>`;
  state.inspector = inspectorOpening('message', { runId: '', messageId: msgId });
  byId('inspector')?.classList.add('open');
  byId('inspector')?.classList.remove('run-inspector-sheet');
}
export function openContinueForm(sid, splitIdentity) {
  const target = state.sessions.find((s) => String(sessionId(s)) === String(sid));
  if (!target) { toast('Session not found', 'warn'); return; }
  const agentId = sessionAgentId(target) || '';
  const canFork = splitIdentity && target.supportsNativeFork === true && target.sessionHandle;
  const modes = splitIdentity ? '' : `
      <label class="settings-label">How<select id="cont-mode">
        <option value="native" selected>Native: the runtime's own compact command, in its live console</option>
        <option value="handoff">Handoff: a fresh session, briefed below</option>
      </select></label>
      <p class="subtle">Native keeps the session; a busy agent gets it when its turn ends. A handoff starts a fresh one, which knows only its brief.</p>`;
  byId('inspector-content').innerHTML = `
    <div class="agent-drawer continue-form">
      <div class="agent-drawer-head"><strong>${splitIdentity ? 'Continue as new agent' : 'Compact session'}</strong></div>
      <p class="subtle">${splitIdentity ? 'Start a new agent from this session.' : 'Compacts the agent, keeping the same agent ID.'}</p>${modes}
      ${canFork ? `<label class="settings-label">How<select id="cont-mode"><option value="handoff">Handoff</option>
        <option value="fork">Native fork</option></select></label>
        <p class="subtle">Native fork uses the source environment, runtime and workspace. Live parents are not yet qualified.</p>
        <label class="settings-label">Native fork brief (optional)<input id="cont-fork-brief" type="text"></label>` : ''}
      <fieldset class="agent-edit-env" id="cont-handoff"${splitIdentity ? '' : ' disabled'}>
        <legend>Handoff</legend>
        <label class="settings-label">Agent ID<input id="cont-agent-id" type="text" value="${esc(splitIdentity ? '' : agentId)}" placeholder="${esc(agentId)}"></label>
        <label class="settings-label">Role<input id="cont-role" type="text" value="${esc(target.role || 'coder')}"></label>
        <label class="settings-label">Environment<input id="cont-env" type="text" value="${esc(sessionEnvironmentId(target) || '')}"></label>
        <label class="settings-label">Runtime<input id="cont-runtime" type="text" value="${esc(sessionRuntime(target) || '')}"></label>
        <label class="settings-label">Workspace<input id="cont-workspace" type="text" value="${esc(target.workspace || target.cwd || '')}"></label>
        <label class="settings-label">Recent messages it is told to read<input id="cont-recent" type="number" min="0" value=""></label>
        <label class="settings-label">Handoff packet<textarea id="cont-packet" rows="8" placeholder="Loading the handoff brief…"></textarea></label>
        <button class="ghost" data-continue-brief="${esc(sid)}">Rebuild packet</button>
      </fieldset>
      <div class="agent-drawer-actions">
        <button class="primary" data-continue-submit="${esc(sid)}" data-split="${splitIdentity ? '1' : '0'}">${splitIdentity ? 'Continue as' : 'Compact'}</button>
      </div>
    </div>`;
  state.inspector = inspectorOpening('continue', { runId: '', sessionId: String(sid) });
  byId('inspector')?.classList.add('open');
  byId('inspector')?.classList.remove('run-inspector-sheet');
  if (!splitIdentity) {
    byId('cont-mode')?.addEventListener?.('change', event => { byId('cont-handoff').disabled = event.target.value !== 'handoff'; });
  }
  if (canFork) {
    byId('cont-mode')?.addEventListener?.('change', event => {
      for (const id of ['cont-env', 'cont-runtime', 'cont-workspace', 'cont-recent', 'cont-packet']) byId(id).disabled = event.target.value === 'fork';
    });
  }
  return fillHandoffBrief(sid);
}

// The compaction/spawn HISTORY panel — the fourth thing the same drawer shows on request, and the only
// one that fetches. Extracted from app.js in v0.5.4, joining the owner of the other inspector panels
// rather than starting a parallel module for one more of them.

/**
 * What a spawn record says about where the agent came from.
 *
 * THE METADATA IS NESTED AND THIS PANEL READ IT FLAT. `_spawn_request_to_dict` emits no `metadata`
 * key at all -- the spec's metadata arrives as `spawnSpec.metadata`. So `const m = r.metadata || {}`
 * was ALWAYS `{}`, and everything it drove was dead: the mode label fell through to "Spawn" for every
 * record, both lineage rows were never rendered, and the filter's `continuedFromAgentId` arm could
 * never match. Measured against the live service on 2026-08-26 over 200 spawn records: top-level
 * `metadata` on 0 of them, `spawnSpec.metadata` on 149, `compactMode` on 82, and the three
 * continue-as keys on 10 each. The panel is subtitled "Compact/continue lineage from spawn records"
 * and could not show lineage for any of the 92 records that had it.
 *
 * BOTH LINEAGE VOCABULARIES, because the panel claims both. A continue-as record carries
 * `continuedFrom*`; a compaction carries `compactedFrom*` (72 of the 200), which nothing here read
 * even by the right path. Reading only the first would relabel those 82 records correctly and still
 * show them with no origin.
 *
 * `r.metadata` is still consulted as a fallback: it costs one `??` and means a future serialiser that
 * DOES flatten the field needs no change here.
 */
/** The service's own maximum page for `/spawn-requests`, so one agent's history is one request. */
const HISTORY_LIMIT = 500;

export function spawnRecordLineage(record = {}) {
  const meta = (record.spawnSpec && record.spawnSpec.metadata) || record.metadata || {};
  const mode = meta.splitIdentity
    ? 'Continue-as'
    : meta.compactMode === 'handoff' ? 'Compact' : 'Spawn';
  // WHO ASKED. `createdBy` is serialised onto every spawn request and nothing rendered it, which left
  // the panel unable to answer the one question an operator brings to it: I did not start this, so who
  // did? MEASURED on the live database, the answer is usually the agent itself -- of the six spawn
  // requests on 2026-08-26 for the three long-running hermes agents, three were `dashboard` (the
  // operator) and three named the agent being spawned, about fifty seconds later. An agent re-spawning
  // itself and an operator restarting it look identical in this panel, and send you to opposite places.
  const requestedBy = String(record.createdBy || record.created_by || '').trim();
  const subject = String(record.agentId || record.agent_id || '').trim();
  return {
    mode,
    requestedBy,
    // Called out rather than left for the reader to compare two ids, because that comparison is the
    // whole finding and it is easy to skim past.
    selfRequested: Boolean(requestedBy) && requestedBy === subject,
    fromAgentId: meta.continuedFromAgentId || meta.compactedFromAgentId || '',
    fromSessionId: meta.continuedFromSessionId || meta.compactedFromSessionId || '',
  };
}

/** The history drawer's frame around whatever it currently says. */
function historyFrame(agentId, inner) {
  return `<div class="agent-drawer"><div class="agent-drawer-head"><strong>History · ${esc(agentId)}</strong></div>${inner}</div>`;
}

/**
 * Open (or refresh) an agent's compact/continue history.
 *
 * OPERATOR-REPORTED 2026-09-25: the drawer showed "Loading…" and never finished. Every dashboard
 * refresh re-runs the open drawer's opener, and this one BLANKED itself first and then fetched a page of
 * every agent's spawn records to filter here -- so with agents active it was back at "Loading…" before
 * the answer arrived. Three rules now, the same ones the run inspector needs:
 *
 *   * a refresh of the drawer already showing this agent keeps what is on screen until the answer lands;
 *   * `state.inspector.loading` is set while the fetch is in flight, which the refresh guard reads, so a
 *     refresh never starts a second one on top of it;
 *   * an answer that arrives after the operator opened something else is dropped, not painted over it.
 *
 * And it asks the service for THIS agent's records (`agentId`), because the unfiltered listing is the
 * newest 100 rows and an agent spawned before them read as having no history at all.
 */
export async function openCompactionHistory(agentId) {
  // An error on screen counts as showing too: a refresh keeps it until an answer replaces it.
  const showing = state.inspector?.kind === 'history' && state.inspector.agentId === agentId
    && (state.inspector.loaded || state.inspector.error);
  if (!showing) byId('inspector-content').innerHTML = historyFrame(agentId, '<p class="subtle">Loading…</p>');
  byId('inspector')?.classList.add('open');
  byId('inspector')?.classList.remove('run-inspector-sheet');
  state.inspector = inspectorOpening('history', { runId: '', agentId, loading: true, ...(showing ? {} : { loaded: false, error: '' }) });
  const stillShowing = () => state.inspector?.kind === 'history' && state.inspector.agentId === agentId;
  let rows = [];
  let truncated = false;
  // Its requests to its host and their outcomes, beside the spawn lineage. The loader never throws: it names a list
  // it could not read.
  const requests = loadAgentRequests(agentId);
  try {
    const res = await api(`/spawn-requests?agentId=${encodeURIComponent(agentId)}&limit=${HISTORY_LIMIT}`);
    const reqs = res.spawnRequests || res.requests || res || [];
    truncated = Boolean(res && res.truncated);
    rows = (Array.isArray(reqs) ? reqs : []).filter((r) => {
      // An agent's history is the records it CAME FROM as well as the ones that produced it. The
      // service already filters by both; this keeps an older service's unfiltered answer honest.
      const { fromAgentId } = spawnRecordLineage(r);
      return fromAgentId === agentId || r.agentId === agentId || r.agent_id === agentId;
    }).sort((a, b) => String(b.createdAt || b.created_at || '').localeCompare(String(a.createdAt || a.created_at || '')));
  } catch (err) {
    if (!stillShowing()) return;
    state.inspector.loading = false;
    state.inspector.error = String(err?.message || err);
    const requestsHtml = await requests;
    if (!stillShowing()) return;
    byId('inspector-content').innerHTML = historyFrame(agentId, `<p class="subtle">Could not load spawn records: ${esc(String(err?.message || err))}</p>${requestsHtml}`);
    return;
  }
  const requestsHtml = await requests;
  if (!stillShowing()) return;
  state.inspector.loading = false;
  state.inspector.loaded = true;
  state.inspector.error = '';
  const body = rows.length ? rows.map((r) => {
    const { mode, fromAgentId, fromSessionId, requestedBy, selfRequested } = spawnRecordLineage(r);
    return `<div class="history-row">
      <div class="history-head"><strong>${esc(mode)}</strong>${renderStatusChip(r.status || 'queued', { label: r.status || 'queued', why: `Spawn request ${r.status || 'queued'}.` })}</div>
      <dl class="agent-drawer-kv">
        <dt>When</dt><dd>${esc(relTime(r.createdAt || r.created_at))} ago</dd>
        <dt>New agent</dt><dd>${esc(r.agentId || r.agent_id || '—')}</dd>
        <dt>Requested by</dt><dd>${esc(requestedBy || 'not recorded')}${selfRequested ? ' <span class="subtle">(itself)</span>' : ''}</dd>
        ${fromAgentId ? `<dt>From agent</dt><dd>${esc(fromAgentId)}</dd>` : ''}
        ${fromSessionId ? `<dt>From session</dt><dd class="clip">${esc(fromSessionId)}</dd>` : ''}
        ${r.subject ? `<dt>Subject</dt><dd class="clip">${esc(r.subject)}</dd>` : ''}
      </dl></div>`;
  }).join('') : '<div class="empty-state"><span class="empty-icon">🕮</span><strong>No history</strong><p>No compaction or continuation records found for this agent.</p></div>';
  const more = truncated ? `<p class="subtle">Showing the newest ${HISTORY_LIMIT} records; older ones exist.</p>` : '';
  byId('inspector-content').innerHTML = historyFrame(agentId, `${requestsHtml}<div class="agent-drawer-subhead">Compact/continue lineage</div>${body}${more}`);
}
