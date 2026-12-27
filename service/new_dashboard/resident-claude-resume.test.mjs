import assert from 'node:assert/strict';
import { test } from 'node:test';
import { continueCliInfo } from './cli-resume.mjs';

for (const sessionMode of ['resident', 'managed']) test(`a ${sessionMode} Claude drawer never falls back to a historical session`, () => {
  const agent = { id: 'reader', runtime: 'claude-code', sessionMode };
  const old = { sessionHandle: 'history', status: 'stopped' };
  assert.equal(continueCliInfo(agent, old).command, '');
  agent.sessionHandle = 'resumed';
  assert.equal(continueCliInfo(agent, old).command, 'claude-aify --aify-agent reader --resume resumed');
});
