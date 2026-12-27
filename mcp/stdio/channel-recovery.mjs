// Observe recovery on the existing channel poll without blocking message claims
// or sending a launch credential to a fallback host.
import { randomUUID } from 'node:crypto';
import { isTransientHttpError } from './aify-service-endpoint.mjs';

const REFUSED = Symbol('refused');

export class ChannelRecovery {
  #episode = null;
  #running = false;

  constructor({ url, keyFor, agentId, terminalId, lifetime, managed, notify, timeoutMs }) {
    Object.assign(this, { url, keyFor, agentId, terminalId, lifetime, managed, notify, timeoutMs });
  }

  lost(error, registration = false) {
    if (!this.agentId || !this.url || error?.status || !isTransientHttpError(error)) return;
    this.#episode ??= { id: randomUUID(), confirmed: false, ready: false, register: false };
    this.#episode.ready = false;
    if (registration) {
      this.#episode.register = true;
      this.#episode.confirmed = true;
    }
  }

  async #post(path, body) {
    const headers = { 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
    const key = this.keyFor(this.url);
    if (key) headers['X-API-Key'] = key;
    try {
      const reply = await fetch(this.url + path, { method: 'POST', headers, redirect: 'manual',
        signal: AbortSignal.timeout(this.timeoutMs), body: JSON.stringify(body) });
      if (reply.ok) return await reply.json();
      return reply.status >= 500 ? null : REFUSED;
    } catch {
      return null; // A lost response retries the same id, even after the host wrote the command.
    }
  }

  async tick(bound, residency) {
    const episode = this.#episode;
    if (!episode || this.#running || residency.ended !== null) return;
    if (!bound && episode.register) {
      episode.register = false;
      residency.track(residency.register().catch(() => {}));
      return;
    }
    if (bound !== this.agentId) return;
    this.#running = true;
    try {
      if (!episode.ready) {
        const answer = await this.#post('/mcp/http', { jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} });
        const tools = answer?.result?.tools;
        if (answer !== REFUSED && !(Array.isArray(tools) && tools.some(t => t?.name === 'comms_send'))) {
          episode.confirmed = true;
          return;
        }
        // A slow poll followed by healthy tools is not an outage.
        if (answer === REFUSED || !episode.confirmed) {
          this.#episode = null;
          return;
        }
        episode.ready = true;
      }
      if (residency.ended !== null) return;
      if (!this.managed) {
        this.#episode = null;
        await this.notify('Comms is reachable again. If its tools are missing, run /mcp reconnect all at the prompt.',
          { event_type: 'recovery' });
        return;
      }
      if (!this.lifetime || !this.terminalId) {
        this.#episode = null;
        return;
      }
      const reply = await this.#post(`/api/v1/agents/${encodeURIComponent(bound)}/mcp/reconnect`, {
        terminalId: this.terminalId, lifetime: this.lifetime, requestId: episode.id,
      });
      if (reply === REFUSED || (reply && !reply.retry)) this.#episode = null;
    } catch (error) {
      console.error('[aify-channel] recovery failed:', error?.name);
    } finally {
      this.#running = false;
    }
  }
}
