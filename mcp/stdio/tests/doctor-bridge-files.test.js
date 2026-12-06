import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { installedBridgeFilesVerdict } from '../doctor-bridge-files.mjs';
import { compareDoctorFileTrees, readDoctorFiles, readDoctorFileTree } from '../doctor-file-tree.mjs';

function fixture(t) {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'comms-bridge-files-')));
  t.after(() => fs.rmSync(root, { force: true, recursive: true }));
  const repo = path.join(root, 'repo');
  const source = path.join(repo, 'mcp', 'stdio');
  const installed = path.join(root, 'installed');
  fs.mkdirSync(source, { recursive: true });
  fs.mkdirSync(installed);
  const git = (...args) => execFileSync('git', args, { cwd: repo, encoding: 'utf8' });
  git('init', '-q', '--template=');
  return { repo, source, installed, git, track: (...files) => git('add', '--', ...files.map(file => `mcp/stdio/${file}`)) };
}

test('installedBridgeFilesVerdict ignores runtime-written data and extra untracked files', t => {
  const { repo, source, installed, git, track } = fixture(t);
  fs.writeFileSync(path.join(repo, '.gitignore'), 'mcp/stdio/.messages/\n');
  for (const [dir, value] of [[source, 'checkout'], [installed, 'installed']]) {
    fs.mkdirSync(path.join(dir, '.messages'));
    fs.writeFileSync(path.join(dir, '.messages', 'fixture.json'), value);
    fs.writeFileSync(path.join(dir, 'server.js'), 'fixture code');
  }
  fs.writeFileSync(path.join(installed, 'installed-only.js'), 'not tracked');
  track('server.js');
  assert.match(git('check-ignore', '--', 'mcp/stdio/.messages/fixture.json'), /\.messages\/fixture\.json/);
  const row = installedBridgeFilesVerdict({ repo, installed });
  assert.equal(row.ok, true, row.detail);
  fs.appendFileSync(path.join(installed, 'server.js'), ' changed');
  const changed = installedBridgeFilesVerdict({ repo, installed });
  assert.equal(changed.code, 'stale');
  assert.match(changed.detail, /changed: "server\.js"/);
  assert.doesNotMatch(changed.detail, /\.messages|installed-only/);
});

// The full tree comparison still matters for skills, where extra files are part of the installed tree.
test('readDoctorFileTree and compareDoctorFileTrees preserve skills extras; readDoctorFiles selects only tracked files', t => {
  const { repo, source, installed, track } = fixture(t);
  for (const [dir, name, bytes] of [
    [source, 'missing.js', 'm'], [source, 'changed.js', Buffer.from([0x80])],
    [installed, 'changed.js', Buffer.from([0x81])], [installed, 'extra.js', 'e'],
  ]) fs.writeFileSync(path.join(dir, name), bytes);
  assert.deepEqual(compareDoctorFileTrees(readDoctorFileTree(source), readDoctorFileTree(installed)), {
    missing: ['missing.js'], changed: ['changed.js'], extra: ['extra.js'],
  });
  track('missing.js', 'changed.js');
  assert.deepEqual([...readDoctorFiles(installed, ['missing.js', 'changed.js']).keys()], ['changed.js']);
  const row = installedBridgeFilesVerdict({ repo, installed });
  assert.equal(row.code, 'stale');
  assert.match(row.detail, /missing: "missing\.js"; changed: "changed\.js"/);
  assert.doesNotMatch(row.detail, /extra\.js/);
});

test('installedBridgeFilesVerdict refuses a linked ancestor of a tracked file', t => {
  const { repo, source, installed, track } = fixture(t);
  const dir = path.join(source, 'linked');
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, 'server.js'), 'fixture');
  track('linked/server.js');
  const alias = path.join(installed, 'linked');
  fs.symlinkSync(dir, alias, process.platform === 'win32' ? 'junction' : 'dir');
  const row = installedBridgeFilesVerdict({ repo, installed });
  assert.equal(row.code, 'unverified');
  assert.ok(row.detail.includes(alias), row.detail);
});
