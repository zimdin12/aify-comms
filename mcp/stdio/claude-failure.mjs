// A failed turn has two independent receipts: Env closes the turn, Comms stores the notice.
import { createHash } from 'node:crypto';
import { ClaudeTurnOutbox, validTurnIdentity } from './claude-turn-outbox.mjs';
import { destinationKeyResolver } from './aify-service-endpoint.mjs';
import { commsBridgeEndpoint } from './service-env-names.mjs';
import { transportBase } from './registry-credential.mjs';

const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const MAX_DETAIL = 800;

function masked(value, env) {
  if (typeof value !== 'string') return '';
  let text = value.replace(/[\x00-\x1f\x7f]+/g, ' ');
  for (const [name, secret] of Object.entries(env)) {
    if (/(?:KEY|TOKEN|PASSWORD|SECRET)$/i.test(name) && secret?.length >= 6) text = text.replaceAll(secret, '[redacted]');
  }
  return text.replace(/\b(?:Bearer|Basic)\s+[^\s"',;]+/gi, '[redacted]')
    .replace(/\b(?:[\w-]*api[_-]?key|authorization|[\w-]*token|password|secret|key)["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;&]+)/gi, '[redacted]')
    .replace(/\b(?:sk-|gh[pousr]_|github_pat_)[\w.*-]+/gi, '[redacted]').trim();
}

export function failureRecord(event, payload, env = process.env) {
  if (!validTurnIdentity(event) || payload?.hook_event_name !== 'StopFailure' || payload.agent_id) return null;
  const type = masked(payload.error, env).slice(0, 80) || 'unknown';
  const detail = masked(payload.last_assistant_message, env).slice(0, MAX_DETAIL) || 'No error detail supplied.';
  // prompt_id survives a duplicate hook invocation. On older versions retain the original event stamp on replay.
  const nonce = digest([event.lifetime, payload.session_id, payload.prompt_id || event.firedAtUs]);
  return { ...event, kind: 'failure-notice', nonce, text: `${type}: ${detail}` };
}

function isNotice(event) {
  return validTurnIdentity(event) && event.kind === 'failure-notice' && /^[a-f0-9]{64}$/.test(event.nonce)
    && typeof event.text === 'string' && event.text.length <= MAX_DETAIL + 82;
}

export function failureNotices(env = process.env) {
  const url = transportBase(commsBridgeEndpoint(env) || env.AIFY_COMMS_URL).replace(/\/+$/, '');
  if (!url) return null;
  const outbox = new ClaudeTurnOutbox(env, { scope: `failures-${digest(url)}`, accepts: isNotice });
  const keyFor = destinationKeyResolver(url, { env, onDiagnostic: () => {} });
  async function post({ agentId, nonce, text }) {
    try {
      const key = keyFor(url);
      // A notice is not an answer to a recent dashboard request, even if the error says "done".
      const response = await fetch(`${url}/api/v1/messages/send`, {
        method: 'POST', signal: AbortSignal.timeout(2000),
        headers: { 'content-type': 'application/json', ...(key ? { 'x-api-key': key } : {}) },
        redirect: 'manual',
        body: JSON.stringify({ from_agent: agentId, to: 'dashboard', type: 'notice', priority: 'high', trigger: false,
          subject: `${agentId}: Claude turn failed`, body: `${agentId} stopped working on this turn.\n${text}`,
          clientNonce: `claude-failure-${nonce}` }),
      });
      if (response.status === 401) keyFor(url, { refresh: true });
      const answer = await response.json();
      if (response.ok && answer?.ok === true && answer.messageId) return { outcome: 'applied', reason: 'stored' };
    } catch { /* Retry only at the original destination. Never log the payload. */ }
    return { outcome: 'pending', reason: 'no-receipt' };
  }
  return {
    async send(record) {
      if (!isNotice(record)) return;
      const file = outbox.remember(record);
      if ((await post(record)).outcome === 'applied' && file) outbox.retire(file);
    },
    drain: agentId => outbox.drain(agentId, post),
  };
}
