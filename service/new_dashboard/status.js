// Render agent states from the shared contract; keep run/contract states and legacy aliases here.
import { esc, relTime } from './util.js';
import { runTargetAgent, sessionAgentId, sessionEnvironmentId, sessionId, sessionRuntime } from './record-fields.mjs';
import agentStatuses from './agent-status-data.mjs';

export const AGENT_STATUSES = Object.keys(agentStatuses);
export const NON_LIVE_AGENT_STATUSES = AGENT_STATUSES.filter((s) => !agentStatuses[s].live);
export const LIVE_AGENT_STATUSES = AGENT_STATUSES.filter((s) => agentStatuses[s].live);
// Keep the legacy cache's active alias for the summary tile.
export const ACTIVE_AGENT_STATUSES = [...AGENT_STATUSES.filter((s) => agentStatuses[s].workerPresent), 'active'];
export const AGENT_STATUS_MEANINGS = Object.fromEntries(AGENT_STATUSES.map((s) => [s, agentStatuses[s].help]));

export const sentence = (text) => (/[.!?]$/.test(String(text).trimEnd()) ? String(text).trimEnd() : `${String(text).trimEnd()}.`);

// Blocked prompts have no note. A failure or quota limit carries its own explanation.
export function blockedBadge(agent) {
  if (!String(agent?.status || '').startsWith('blocked')) return '';
  if (agent.statusNote) return `<span class="chat-await-badge" title="${esc(agent.statusNote)}">blocked</span>`;
  return '<span class="chat-await-badge" title="Agent is blocked on an interactive prompt — open its Console">⌛ input</span>';
}

export const STATUS_KINDS = {
  active: { label: 'online', dotKind: 'online', tone: 'ok', inputEnabled: true },
  idle: { label: 'online', dotKind: 'online', tone: 'ok', inputEnabled: true },
  recovering: { label: 'recovering', dotKind: 'working', tone: 'warn', inputEnabled: false },
  ready: { label: 'online', dotKind: 'online', tone: 'ok', inputEnabled: true },
  stale: { label: 'offline', dotKind: 'offline', tone: 'muted', inputEnabled: false },
  queued: { label: 'queued', dotKind: 'queued', tone: 'muted', inputEnabled: false },
  claimed: { label: 'claimed', dotKind: 'working', tone: 'warn', inputEnabled: false },
  running: { label: 'running', dotKind: 'working', tone: 'warn', inputEnabled: false },
  completed: { label: 'completed', dotKind: 'ok', tone: 'ok', inputEnabled: true },
  delivered: { label: 'delivered', dotKind: 'ok', tone: 'ok', inputEnabled: true },
  failed: { label: 'failed', dotKind: 'bad', tone: 'bad', inputEnabled: true },
  cancelled: { label: 'cancelled', dotKind: 'bad', tone: 'bad', inputEnabled: true },
  lost: { label: 'lost', dotKind: 'bad', tone: 'bad', inputEnabled: false },
  unreachable: { label: 'unreachable', dotKind: 'bad', tone: 'bad', inputEnabled: false },
  // Contract states (_contract_state) — so the work-loop chips show a meaningful dot, not grey.
  sent: { label: 'sent', dotKind: 'queued', tone: 'muted', inputEnabled: false },
  seen: { label: 'seen', dotKind: 'working', tone: 'warn', inputEnabled: false },
  missing_reply: { label: 'missing reply', dotKind: 'blocked', tone: 'bad', inputEnabled: false },
  answered: { label: 'answered', dotKind: 'ok', tone: 'ok', inputEnabled: true },
  closed: { label: 'closed', dotKind: 'ok', tone: 'ok', inputEnabled: true },
  overdue: { label: 'overdue', dotKind: 'blocked', tone: 'bad', inputEnabled: false },
  unknown: { label: 'unknown', dotKind: 'unknown', tone: 'muted', inputEnabled: false },
  ...Object.fromEntries(Object.entries(agentStatuses).map(([word, { label, dotKind, tone, inputEnabled }]) =>
    [word, { label, dotKind, tone, inputEnabled }])),
};

/** The Chat rail's status filter chips, one per agent status. `syncChatChips` sets which are pressed. */
export function statusChipsHtml() {
  return AGENT_STATUSES.map((status) => {
    const { label } = STATUS_KINDS[status];
    return `<button type="button" class="chat-chip status dot s-${status}" data-chat-status="${status}" title="${esc(`${label} — ${AGENT_STATUS_MEANINGS[status]}`)}" aria-label="Filter: ${esc(label)}"></button>`;
  }).join('');
}

/** The Help page's status legend, one row per agent status in its dot colour. */
export function statusLegendHtml() {
  return AGENT_STATUSES.map((status) => {
    const { label, dotKind } = STATUS_KINDS[status];
    return `<li><span class="status-dot ${dotKind}"></span><strong>${esc(label)}</strong> — ${esc(AGENT_STATUS_MEANINGS[status])}.</li>`;
  }).join('');
}

// Resolve a raw status into { kind, label, dotKind, tone, inputEnabled, badges }. An unknown
// raw value falls back to the `unknown` kind (never throws). Context may override the label
// and attach badge strings.
export function resolveStatus(rawStatus, context = {}) {
  const raw = String(rawStatus || '').trim().toLowerCase();
  const base = STATUS_KINDS[raw] || STATUS_KINDS.unknown;
  const label = context.label || base.label;
  const badges = Array.isArray(context.badges) ? context.badges.filter(Boolean) : [];
  return { ...base, kind: STATUS_KINDS[raw] ? raw : 'unknown', label, badges };
}

// Inline status chip with a "why" tooltip trigger (the popover handler lives in app.js).
export function renderStatusChip(rawStatus, context = {}) {
  return renderResolvedStatusChip(resolveStatus(rawStatus, context), context.why);
}

/** Share the chip and tooltip markup without sharing the caller's status vocabulary. */
export function renderResolvedStatusChip(status, reason) {
  const badges = status.badges?.length ? ` <small>${esc(status.badges.join(' · '))}</small>` : '';
  const why = reason || `${status.label} status`;
  return `<span class="status-chip ${esc(status.tone)} status-why-trigger" role="button" tabindex="0" title="${esc(why)}" data-status-why="${esc(why)}" data-tone="${esc(status.tone)}" data-status-kind="${esc(status.kind)}"><span class="status-dot ${esc(status.dotKind)}"></span>${esc(status.label)}${badges}</span>`;
}

// WHY a thing is in the state its chip shows — the tooltip body `renderStatusChip` renders beside the
// label. It lives here because it is the same subject as the chip: `resolveStatus` decides WHAT the status
// is, this explains it, and splitting the two across modules is how a chip ends up saying one thing and its
// explanation another. Pure: it reads records through the field readers and returns text.
export function statusWhyContext(kind, item = {}, rawStatus = item.status || 'unknown', context = {}) {
  const base = resolveStatus(rawStatus, context);
  const parts = [];
  if (kind === 'session') {
    parts.push(`Session ${sessionAgentId(item) || sessionId(item) || 'unknown'} is ${base.label}.`);
    if (sessionEnvironmentId(item)) parts.push(`Environment: ${sessionEnvironmentId(item)}.`);
    if (sessionRuntime(item)) parts.push(`Runtime: ${sessionRuntime(item)}.`);
    if (item.workspace || item.cwd) parts.push(`Workspace: ${item.workspace || item.cwd}.`);
  } else if (kind === 'run') {
    parts.push(`Run ${item.id || 'unknown'} is ${base.label}.`);
    if (runTargetAgent(item)) parts.push(`Target: ${runTargetAgent(item)}.`);
    if (item.requestedAt) parts.push(`Requested ${relTime(item.requestedAt)} ago.`);
    if (item.startedAt) parts.push(`Started ${relTime(item.startedAt)} ago.`);
    const reason = item.error || blockerText(item.blockedByActiveRun) || waitingText(item.waitingReason);
    if (reason) parts.push(sentence(`Reason: ${reason}`));
  } else if (kind === 'contract') {
    parts.push(`Work Loop item ${item.subject || item.id || 'unknown'} is ${base.label}.`);
    if (item.targetAgentId) parts.push(`Target: ${item.targetAgentId}.`);
    if (item.lastReminderAt) parts.push(`Last reminder ${relTime(item.lastReminderAt)} ago.`);
    if (item.overdue) parts.push('It is overdue.');
  } else if (kind === 'agent') {
    parts.push(`Agent ${item.id || 'unknown'} is ${base.label}.`);
    if (item.runtime) parts.push(`Runtime: ${item.runtime}.`);
    if (item.statusNote) parts.push(sentence(`Note: ${item.statusNote}`));
    if (item.lastSeen || item.last_seen) parts.push(`Last seen ${relTime(item.lastSeen || item.last_seen)} ago.`);
  } else if (kind === 'environment') {
    parts.push(`Environment ${item.label || item.id || 'unknown'} is ${base.label}.`);
    if (item.bridgeId || item.bridge_id) parts.push(`Bridge: ${item.bridgeId || item.bridge_id}.`);
    if (item.lastSeen || item.last_seen) parts.push(`Last heartbeat ${relTime(item.lastSeen || item.last_seen)} ago.`);
  } else {
    parts.push(`${kind || 'Item'} is ${base.label}.`);
  }
  return { ...context, label: context.label || base.label, why: parts.filter(Boolean).join(' ') };
}
// The service sends the blocking run as a record ({runId, status, subject, ...}); stringifying it showed
// "[object Object]" (2026-10-14 audit, D5). A plain string, from an older service, is shown as it is.
function blockerText(blocker) {
  if (!blocker) return '';
  if (typeof blocker !== 'object') return String(blocker).trim();
  const id = String(blocker.runId || '').trim();
  const status = String(blocker.status || '').trim();
  return id ? `waiting behind run ${id}${status ? ` (${status})` : ''}` : '';
}
// Why a queued run is not starting yet, when the service knows (for example, its host's aify-env predates the
// start the run is waiting on). The service sends it only while that holds; anything but a string is ignored.
function waitingText(reason) {
  return typeof reason === 'string' ? reason.trim() : '';
}

// NO HOST DEFINES IT, so the service refuses every start, restart and reset (definition_start.undefined_refusal,
// D8). The buttons were offered anyway and answered 409 (2026-10-14 audit, D7). Only an empty state means
// undefined: a record from a service without the field is left to the service to judge.
export function undefinedStartRefusal(agent) {
  if (!agent || agent.definitionState !== '') return '';
  return `no host defines ${agent.id || 'this agent'}; define it on its host (aify-env agents import --write), then start it`;
}


export function runStatusContext(run) {
  const blockerReason = String(blockerText(run?.blockedByActiveRun) || run?.blockedBy || run?.error
    || waitingText(run?.waitingReason) || '').trim();
  return {
    label: run?.status || 'unknown',
    blockerReason,
    badges: blockerReason && resolveStatus(run?.status).kind === 'blocked' ? ['blocked'] : [],
  };
}

/**
 * Can a spawn actually be CLAIMED on this environment, and what to say when it cannot.
 *
 * READ, NOT DERIVED. The service sends `spawnClaim` on every environment row, computed by the same
 * rule `/spawn` refuses on. The doctor and the `comms_envs` MCP tool each grew their OWN copy of
 * that rule and each got it wrong once, in the same direction -- so this page reads the answer
 * rather than becoming the fourth copy.
 *
 * THE DEFECT IT CLOSES, measured 2026-09-02: this page offered "Spawn here…" and preselected a host
 * on `status === online`, which is aify-env ADVERTISING the machine. Claiming is a separate
 * capability. A row read `online, lastSeen 17:26:41Z` while nothing had claimed for a day, and every
 * spawn from that form would have been refused with the page showing no sign of it.
 *
 * FAILS OPEN ON `absent`, deliberately: the service resolves an unstamped row against
 * `bridge_instances`, which no listing queries, so a page cannot know. Every row registered before
 * that field existed is this shape, and greying out their Spawn button would take the feature away
 * from environments that work. `undefined` -- an older service -- is the same case.
 */
export function spawnClaim(env) {
  const claim = env && env.spawnClaim;
  const state = String((claim && claim.state) || 'absent');
  if (state === 'fresh') return { canSpawn: true, why: '' };
  if (state === 'stale') return { canSpawn: false, why: 'no claimer has spoken here recently' };
  if (state === 'invalid') return { canSpawn: false, why: 'unreadable claimer timestamp on this row' };
  return { canSpawn: true, why: '', unproven: true };
}
