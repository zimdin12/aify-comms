// E1 reuses the real host starter without accidentally starting the baseline source or losing client-home selection.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { StagingHost } from '../../../scripts/staging/host.mjs';
import { runDoctors } from '../../../scripts/staging/scenarios/e4.mjs';

const noBeat = { id: 'bridge-current', ok: false, code: 'skipped', skipped: true,
  detail: 'no bridge is beating right now, so none can be running old code' };
for (const [label, installOnly, row, excluded, extra] of [
  ['E1 with no beating bridge', true, noBeat, true],
  ['E1 with no beating bridge and stale skills', true, noBeat, true, { id: 'skills-installed', ok: false, code: 'stale' }],
  ['shared work loop with no beating bridge', false, noBeat, false],
  ['E1 with service unavailable', true, { ...noBeat, code: 'unknown-all', skipped: false }, false],
  ['E1 with stale bridge', true, { ...noBeat, code: 'stale', skipped: false }, false],
  ['E1 with a different skip reason', true, { ...noBeat, detail: 'another skip reason' }, false],
  ['E1 with inconsistent skip status', true, { ...noBeat, skipped: false }, false],
  ['E1 with a different row', true, { ...noBeat, id: 'skills-installed' }, false],
]) {
  test(`${label} keeps the raw strict result`, () => {
    const checks = new Map(), saved = new Map();
    const rows = [{ id: 'bridge-installed', ok: true }, row, ...(extra ? [extra] : [])];
    const session = {
      layout: { fixtureKey: 'synthetic' },
      command(args) {
        assert.ok(args.includes('--strict'));
        return args.some(arg => arg.endsWith('/doctor.js'))
          ? { status: 1, out: JSON.stringify({ checks: rows }) }
          : { status: 0, out: JSON.stringify({ checks: [{ id: 'code-current', state: 'passed' }] }) };
      },
      save(name, value) { saved.set(name, value); },
      check(id, ok) { checks.set(id, ok); },
    };
    runDoctors(session, { name: 'fixture' }, [], { installOnly });
    assert.equal(checks.get('env_doctor_applicable'), true);
    assert.deepEqual(JSON.parse(saved.get('comms-doctor-output.json').out).checks, rows);
    assert.equal(saved.get('comms-doctor-output.json').status, 1);
    const { notRun, failures } = saved.get('doctor-summary.json')[0];
    assert.deepEqual(notRun.map(({ reason, ...row }) => row), excluded ? [row] : []);
    assert.deepEqual(failures, [...(excluded ? [] : [row]), ...(extra ? [extra] : [])]);
    assert.equal(checks.get('comms_doctor_applicable'), excluded && !extra);
  });
}

test('definition commands retain the independently installed client environment', () => {
  const commands = [];
  const session = { layout: { runId: 'fixture' }, requireCommand(args) { commands.push(args); return ''; }, save() {} };
  const host = new StagingHost(session, {});
  host.readDefinitions = () => [];
  const environment = ['PATH=/work/independent/.local/bin:/usr/local/bin:/usr/bin:/bin', 'CODEX_HOME=/work/independent/.codex'];
  host.defineFleet('candidate', environment);
  assert.equal(commands.length, 3);
  for (const args of commands) {
    for (const pair of environment) assert.ok(args.some((arg, index) => arg === '-e' && args[index + 1] === pair), `actual definition omitted ${pair}`);
    assert.ok(args.includes('/src/candidate/env/bin/aify-env.mjs'));
  }
});

for (const phase of ['baseline', 'candidate']) test(`host starter preserves the ${phase} source and explicit client environment`, async () => {
  const commands = [];
  let started = '';
  const session = {
    layout: { project: 'owned-e1-fixture', fixtureKey: 'synthetic' },
    requireCommand(args) {
      commands.push(args);
      if (args.includes('-d')) started = args.at(-1);
      return args.includes('ps') ? `44 S ${started}` : '';
    },
    check(id, ok) { assert.equal(ok, true, id); },
    save() {},
  };
  const stack = { async request() { return { status: 200, body: '{"environments":[]}' }; } };
  const host = new StagingHost(session, stack);
  let calls = 0;
  host.localHealth = () => ++calls === 1 ? { status: 1, out: 'ECONNREFUSED' }
    : { status: 0, out: JSON.stringify({ status: 'healthy', pid: 44, build: 'fixture', codeOnDisk: 'fixture' }) };
  await host.startBaseline(phase, phase === 'candidate' ? ['CODEX_HOME=/work/independent/.codex'] : []);
  assert.ok(started.includes(`/src/${phase}/env/bin/aify-env.mjs`), 'requested source must be the source actually started');
  if (phase === 'candidate') assert.ok(commands.some(args => args.includes('CODEX_HOME=/work/independent/.codex')), 'the actual start must retain the independent Codex home');
});
