// What the service turned away for one agent since it started, in the drawer that opens on it (#75).
//
// Read when the drawer opens and never polled, like the processes beside it. The service names each path in words
// (`says`) and lists only those that can name an agent, so nothing here decides what a count means. EVERY PATH SHOWS,
// 0 INCLUDED, beside the time the counting began: a 0 just after a restart must not read as "never".

import { state } from './state.mjs';
import { esc, relTimeHtml } from './util.js';
import { paintIfChanged } from './drawer-paint.mjs';

/** The container the drawer leaves for this section, so both sides name it once. */
export const AGENT_REFUSALS_ID = 'agent-drawer-refusals';

/** PURE. The section for a `/refusals?agentId=` answer. A failed read says so: no counts is not "none". */
export function renderAgentRefusals(answer, error = '') {
  if (error || !Array.isArray(answer?.paths)) {
    return `<p class="subtle">Could not read what was turned away: ${esc(error || 'the service gave no counts')}</p>`;
  }
  const lines = answer.paths.map(({ says, total, reasons }) => {
    const why = Object.entries(reasons).map(([reason, number]) => `${reason} ${number}`).join(', ');
    return `<li>${esc(says)}: ${Number(total)}${why ? ` <span class="subtle">(${esc(why)})</span>` : ''}</li>`;
  });
  const age = relTimeHtml(answer.since);
  return `<p class="subtle">Since the service started${age ? `, ${age} ago` : ''}.</p><ul>${lines.join('')}</ul>`;
}

/** Fill the section for one agent. Never throws, and writes nothing once the drawer has moved to another agent. */
export async function loadAgentRefusals(agentId, { api, byId }) {
  const host = byId(AGENT_REFUSALS_ID);
  if (!host) return;
  const paint = (html) => { if (state.inspector?.agentId === agentId) paintIfChanged(host, html); };
  try {
    paint(renderAgentRefusals(await api(`/refusals?agentId=${encodeURIComponent(agentId)}`)));
  } catch (error) {
    paint(renderAgentRefusals(null, String(error?.message || error)));
  }
}
