import { api } from './api-client.mjs';
import { state } from './state.mjs';

/** History supplies the current definition's candidates in creation order, newest first. */
export function latestLaunchFailures(requests) {
  const seen = new Set();
  const failures = new Map();
  for (const request of requests) {
    const { agentId, action, status, outcome, explanation } = request || {};
    if (!agentId || (action !== 'start' && action !== 'restart') || seen.has(agentId)) continue;
    seen.add(agentId);
    // A refused START stays off the row: a message asks for one too, and a hold refuses it as intended.
    if (status === 'refused' && action === 'restart') failures.set(agentId, `Restart refused. ${explanation || outcome}`);
    if (status === 'failed' && typeof outcome === 'string' && outcome.trim()) failures.set(agentId, explanation || outcome);
  }
  return failures;
}

export async function loadLaunchFailures() {
  // An unreadable response cannot confirm a previously shown failure is still the latest.
  try {
    const result = await api('/agent-lifecycle-requests/history/spawns?view=latest-launches');
    if (!Array.isArray(result?.requests)) throw new Error('Launch history returned no list');
    state.launchFailures = latestLaunchFailures(result.requests);
  } catch (error) {
    state.launchFailures = new Map();
    throw error;
  }
}
