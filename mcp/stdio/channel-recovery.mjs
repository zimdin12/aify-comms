// A channel survives failed HTTP tool discovery. Observe recovery on its existing poll,
// without blocking message claims or sending a launch credential to a fallback host.
import { randomUUID } from 'node:crypto';
import { isTransientHttpError } from './aify-service-endpoint.mjs';

export class ChannelRecovery {
  #episode = null;
  #running = false;
  #unregistered = false;

  constructor({ url, keyFor, agentId, terminalId, lifetime, managed, notify, timeoutMs }) {
    Object.assign(this, { url, keyFor, agentId, terminalId, lifetime, managed, notify, timeoutMs });
  }

  lost(error, registration = false) {
    if (!this.agentId || !this.url || error?.status || !isTransientHttpError(error)) return;
    this.#episode ??= randomUUID();
    if (registration) this.#unregistered = true;
  }

  async #post(path, body) {
    const headers = { 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
    const key = this.keyFor(this.url);
    if (key) headers['X-API-Key'] = key;
    const reply = await fetch(this.url + path, { method: 'POST', headers, redirect: 'manual',
      signal: AbortSignal.timeout(this.timeoutMs), body: JSON.stringify(body) });
    if (reply.status === 410) return { ok: false };
    return reply.ok ? reply.json() : null;
  }

  async tick(bound, residency) {
    if (!this.#episode || this.#running || residency.ended !== null) return;
    this.#running = true;
    try {
      if (this.#unregistered && !bound) {
        this.#unregistered = false;
        residency.track(residency.register().catch(() => {}));
        return;
      }
      if (bound !== this.agentId) return;
      const answer = await this.#post('/mcp/http', { jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} });
      if (residency.ended !== null || !answer?.result?.tools?.some(t => t.name === 'comms_send')) return;
      if (!this.managed) {
        this.#episode = null;
        await this.notify('Comms is reachable again. If its tools are missing, run /mcp reconnect all at the prompt.',
          { event_type: 'recovery' });
        return;
      }
      if (!this.lifetime || !this.terminalId) return;
      const reply = await this.#post(`/api/v1/agents/${encodeURIComponent(bound)}/mcp/reconnect`, {
        terminalId: this.terminalId, lifetime: this.lifetime, requestId: this.#episode,
      });
      if (reply && !reply.retry) this.#episode = null;
    } catch {
      // A lost response retries the same id; the service keeps the decision even after writing.
    } finally {
      this.#running = false;
    }
  }
}
