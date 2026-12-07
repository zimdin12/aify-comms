import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { LAUNCH_ENV_NAMES, ownedCommsLaunch, commsBridgeEndpoint } from '../service-env-names.mjs';

import { holdsResidentDuties } from '../resident-duties.mjs';

import { writeCredential } from './_owned-credential-store.mjs';

const legacy = 'http://127.0.0.1:49101';
const owned = { AIFY_LAUNCH_SERVICE: 'aify-comms', AIFY_LAUNCH_ENDPOINT: 'http://127.0.0.1:49102', AIFY_LAUNCH_MCP_TRANSPORT: 'http' };
const system = Object.fromEntries(Object.entries(process.env).filter(([k]) => /^(path|systemroot|windir|comspec|username|userdomain)$/i.test(k)));
const cases = [
  ['old launcher', {}, legacy],
  ['owned launcher', { ...owned, AIFY_SERVER_URL: '' }, owned.AIFY_LAUNCH_ENDPOINT],
  ['explicit per-server override', owned, legacy],
  ['foreign launcher', { ...owned, AIFY_LAUNCH_SERVICE: 'another-service', AIFY_SERVER_URL: '' }, ''],
  ['partial tuple', { ...owned, AIFY_LAUNCH_MCP_TRANSPORT: '', AIFY_SERVER_URL: '' }, ''],
  ['invalid endpoint', { ...owned, AIFY_LAUNCH_ENDPOINT: 'file:///local', AIFY_SERVER_URL: '' }, ''],
];
test('only a complete owned tuple supplies transport and endpoint', () => {
  const [service, endpoint, transport] = LAUNCH_ENV_NAMES;
  assert.deepEqual(ownedCommsLaunch(owned), { endpoint: owned[endpoint], transport: 'http' });
  assert.equal(holdsResidentDuties(owned), true);
  assert.equal(holdsResidentDuties({ ...owned, AIFY_BRIDGE_DISABLED: '1' }), false);
  assert.equal(holdsResidentDuties({ ...owned, [transport]: 'stdio', AIFY_COMMS_MCP: 'http' }), false);
  for (const invalid of [{ [service]: 'other' }, { [endpoint]: '' }, { [transport]: '' }, { [endpoint]: 'https://fixture.invalid:99999' }]) {
    const env = { ...owned, ...invalid };
    assert.equal(commsBridgeEndpoint(env), '', 'a foreign or incomplete tuple supplied an endpoint');
    assert.equal(holdsResidentDuties(env), false, 'a foreign or incomplete tuple supplied transport');
    assert.equal(holdsResidentDuties({ ...env, AIFY_COMMS_MCP: 'HTTP ' }), true, 'legacy fallback lost');
  }
});

for (const [name, launch, expected] of cases) {
  test(`HTTP readers select the destination for ${name}`, () => {
    const home = mkdtempSync(join(tmpdir(), 'owned-launch-'));
    try {
      const child = spawnSync(process.execPath, ['--input-type=module', '-e', `
        import { SERVER_URL } from './aify-service-endpoint.mjs';
        import { AIFY_SERVER_URL } from './aify-http.mjs';
        console.log(JSON.stringify([SERVER_URL, AIFY_SERVER_URL]));
      `], { cwd: new URL('../', import.meta.url), encoding: 'utf8', env: { ...system, HOME: home, USERPROFILE: home,
        AIFY_SERVER_URL: legacy, ...launch } });
      assert.equal(child.status, 0, child.stderr);
      assert.deepEqual(JSON.parse(child.stdout), [expected, expected]);
    } finally { rmSync(home, { recursive: true, force: true }); }
  });
}

test('a launch-selected endpoint only receives the stored key for that destination', () => {
  const home = mkdtempSync(join(tmpdir(), 'owned-launch-key-'));
  try {
    writeCredential(home, 'fixture.key', 'fixture-stored-key\n');
    writeFileSync(join(home, '.aify', 'services.json'), JSON.stringify({
      services: { 'aify-comms': { endpoint: legacy, credentialRef: 'fixture.key' } },
    }));
    const child = spawnSync(process.execPath, ['--input-type=module', '-e', `
      import { API_KEY, SERVER_URL, keyForUrl } from './aify-service-endpoint.mjs';
      console.log(JSON.stringify([SERVER_URL, API_KEY, keyForUrl(SERVER_URL)]));
    `], { cwd: new URL('../', import.meta.url), encoding: 'utf8', env: { ...system, HOME: home, USERPROFILE: home,
      ...owned, AIFY_LAUNCH_ENDPOINT: legacy } });
    assert.equal(child.status, 0, child.stderr);
    assert.deepEqual(JSON.parse(child.stdout), [legacy, 'fixture-stored-key', 'fixture-stored-key'], child.stderr);
    const different = spawnSync(process.execPath, ['--input-type=module', '-e', `
      import { API_KEY, SERVER_URL } from './aify-service-endpoint.mjs';
      console.log(JSON.stringify([SERVER_URL, API_KEY]));
    `], { cwd: new URL('../', import.meta.url), encoding: 'utf8', env: { ...system, HOME: home, USERPROFILE: home, ...owned } });
    assert.equal(different.status, 0, different.stderr);
    assert.deepEqual(JSON.parse(different.stdout), [owned.AIFY_LAUNCH_ENDPOINT, '']);
  } finally { rmSync(home, { recursive: true, force: true }); }
});
