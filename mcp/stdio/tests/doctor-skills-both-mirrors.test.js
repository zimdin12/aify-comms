import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { readInstalledSkillPlacements } from 'aify-env/client/installed-skills';
import { installedSkillsVerdict } from '../doctor-skills-check.mjs';
import { StandaloneSkillReceipts } from '../standalone-skill-receipts.mjs';

const envExports = createRequire(import.meta.url).resolve('aify-env/client/installed-skills');
const { SkillPlacer } = await import(new URL('../install-skills.mjs', pathToFileURL(envExports)));
const repo = fileURLToPath(new URL('../../../', import.meta.url));
const doctor = fileURLToPath(new URL('../doctor.js', import.meta.url));
const writer = path.join(repo, 'scripts', 'install-skill-tree.mjs');
const revision = 'a'.repeat(40);
const fixtureEnv = Object.fromEntries(Object.entries(process.env)
  .filter(([name]) => /^(path|systemroot|windir|comspec|pathext)$/i.test(name)));

function fixture(t) {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'comms-doctor-skills-')));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const home = path.join(root, 'home');
  const env = { ...fixtureEnv, HOME: home, USERPROFILE: home, XDG_CONFIG_HOME: home,
    XDG_STATE_HOME: home, APPDATA: home, LOCALAPPDATA: home, AIFY_COMMS_URL: 'http://127.0.0.1:1' };
  fs.mkdirSync(home);
  const skillRoot = c => path.join(repo, c === 'claude' ? '.claude' : '.agents', 'skills');
  function standalone(client, dest = path.join(home, `.${client}`, 'skills')) {
    const result = spawnSync(process.execPath, [writer, skillRoot(client), dest, home, client, revision], { env, encoding: 'utf8' });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return dest;
  }
  function guided(client, dest, service = 'aify-comms') {
    const directory = '.agents/skills';
    const assets = { service, packageDir: repo, directory,
      source: { artifact: 'comms-skills', revision, approval: 'b'.repeat(64) } };
    new SkillPlacer({ home }).place(assets, client, { root: dest });
    const placements = readInstalledSkillPlacements({ home });
    assert.ok(placements.some(row => row.service === service && row.client === client && path.dirname(row.destination) === dest));
  }
  function inspect(id = 'skills-installed') {
    // Run the real CLI and intercept every fetch. Only this fixture home and local Git are needed.
    const noFetch = 'data:text/javascript,' + encodeURIComponent('globalThis.fetch = async () => { throw new Error("fixture has no service"); };');
    const result = spawnSync(process.execPath, ['--import', noFetch, doctor, '--repo', repo, '--json', '--strict'], {
      cwd: root, env, encoding: 'utf8', timeout: 20_000,
    });
    assert.ifError(result.error);
    assert.ok(result.stdout, result.stderr);
    const report = JSON.parse(result.stdout);
    const row = report.checks.find(item => item.id === id);
    assert.ok(row, `doctor omitted the ${id} row`);
    assert.notEqual(row.skipped, true);
    if (!row.ok) {
      assert.equal(result.status, 1, `a failing ${id} row must fail --strict`);
      assert.ok(row.fix);
    }
    return row;
  }
  return { home, root, standalone, guided, inspect, guidedFile: path.join(home, '.aify', 'installed-skills.json'),
    standaloneFile: c => path.join(home, '.aify-comms', 'standalone-skill-placements', `${c}.json`) };
}

test('bridge-installed names runtime byte drift under the same installed marker', t => {
  const f = fixture(t);
  const source = path.join(repo, 'mcp', 'stdio');
  const native = path.join(f.home, '.aify-comms');
  const installed = path.join(native, 'mcp', 'stdio');
  fs.cpSync(source, installed, { recursive: true, filter: file =>
    !['node_modules', 'tests'].includes(path.relative(source, file).split(path.sep)[0]) });
  for (const dir of ['node_modules', 'tests']) {
    fs.mkdirSync(path.join(installed, dir));
    fs.writeFileSync(path.join(installed, dir, 'installed-only.js'), 'excluded');
  }
  const sha = spawnSync('git', ['rev-parse', 'HEAD'], { cwd: repo, encoding: 'utf8' });
  assert.equal(sha.status, 0, sha.stderr);
  const marker = path.join(native, '.aify-version');
  const stamp = `sha=${sha.stdout.trim()}\n`;
  fs.writeFileSync(marker, stamp);
  const initial = f.inspect('bridge-installed');
  assert.equal(initial.ok, true, initial.detail);
  const script = path.join(installed, 'claude-channel-plugin.mjs');
  fs.appendFileSync(script, '\n// fixture drift\n');
  const drift = f.inspect('bridge-installed');
  assert.equal(drift.ok, false, 'installed bytes changed under the same marker');
  assert.match(drift.detail, /claude-channel-plugin\.mjs/);
  assert.doesNotMatch(drift.detail, /installed-only\.js/);
  assert.equal(fs.readFileSync(marker, 'utf8'), stamp);
  fs.copyFileSync(path.join(source, 'claude-channel-plugin.mjs'), script);
  assert.equal(f.inspect('bridge-installed').ok, true, 'restoring the bytes clears the finding');
});

test('standalone Claude is current and incidental .codex does not enter the skills check', t => {
  const f = fixture(t);
  f.standalone('claude');
  fs.mkdirSync(path.join(f.home, '.codex'));
  const row = f.inspect();
  assert.equal(row.ok, true, row.detail);
  assert.doesNotMatch(row.detail, /\.codex/);
});

test('standalone Claude then Codex are both judged, including a stale third skill', t => {
  const f = fixture(t);
  const claude = f.standalone('claude');
  const codex = f.standalone('codex');
  fs.appendFileSync(path.join(codex, 'aify-comms-install', 'SKILL.md'), '\nchanged');
  const row = f.inspect();
  assert.equal(row.code, 'stale');
  assert.ok(row.detail.includes(claude));
  assert.ok(row.detail.includes(codex));
  assert.match(row.detail, /aify-comms-install\/SKILL\.md/);
});

test('guided placements use Env’s recorded profile and report a missing recorded skill', t => {
  const f = fixture(t);
  const target = path.join(f.root, 'custom guided codex', 'skills');
  f.guided('codex', target);
  fs.rmSync(path.join(target, 'aify-comms-install'), { recursive: true });
  const row = f.inspect();
  assert.equal(row.code, 'stale');
  assert.ok(row.detail.includes(target));
  assert.match(row.detail, /missing.*aify-comms-install/);
});

test('a shared recorded destination is checked once and another guided service is not judged', t => {
  const f = fixture(t);
  const target = path.join(f.root, 'shared skills');
  f.guided('codex', target);
  f.standalone('codex', target);
  const foreign = path.join(f.root, 'unrelated service skills');
  f.guided('codex', foreign, 'other-service');
  fs.rmSync(foreign, { recursive: true });
  const row = f.inspect();
  assert.equal(row.ok, true, row.detail);
  assert.equal(row.detail.split(target).length - 1, 1);
  assert.equal(row.detail.includes(foreign), false);
});

test('existing matching skill files without either receipt do not pass strict doctor', t => {
  const f = fixture(t);
  fs.cpSync(path.join(repo, '.claude', 'skills'), path.join(f.home, '.claude', 'skills'), { recursive: true });
  const row = f.inspect();
  assert.equal(row.code, 'not-installed');
  assert.match(row.detail, /no record of where aify-comms skills were placed/i);
  assert.match(row.fix, /rerun/i);
});

for (const kind of ['guided', 'standalone']) test(`invalid ${kind} evidence fails even beside healthy placements`, t => {
  const f = fixture(t);
  f.guided('claude', path.join(f.root, 'guided skills'));
  f.standalone('codex');
  const file = kind === 'guided' ? f.guidedFile : f.standaloneFile('codex');
  fs.writeFileSync(file, 'invalid private fixture content');
  const row = f.inspect();
  assert.equal(row.code, 'unverified');
  assert.match(row.detail, /invalid or unreadable/);
  assert.doesNotMatch(row.detail, /private fixture content/);
  assert.equal(fs.readFileSync(file, 'utf8'), 'invalid private fixture content');
});

test('an actual receipt read error cannot be mistaken for absence', t => {
  const f = fixture(t);
  f.standalone('claude');
  f.guided('codex', path.join(f.root, 'guided skills'));
  const receipts = new StandaloneSkillReceipts(f.home);
  assert.deepEqual(receipts.list().map(row => row.client), ['claude']);
  assert.equal(installedSkillsVerdict({ repo, home: f.home }).ok, true);
  const read = fs.readFileSync;
  const denied = t.mock.method(fs, 'readFileSync', (file, ...args) => {
    if (file === f.standaloneFile('claude')) throw Object.assign(new Error('fixture access denied'), { code: 'EACCES' });
    return read(file, ...args);
  });
  try {
    const verdict = installedSkillsVerdict({ repo, home: f.home });
    assert.equal(verdict.code, 'unverified');
    assert.match(verdict.detail, /standalone placement record is invalid or unreadable/);
    assert.ok(denied.mock.calls.some(call => call.arguments[0] === f.standaloneFile('claude')));
  } finally { denied.mock.restore(); }
});
