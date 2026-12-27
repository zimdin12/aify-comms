import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { API_KEY_ENV_NAMES } from '../service-env-names.mjs';

const repo = fileURLToPath(new URL('../../../', import.meta.url));
const git = (...args) => execFileSync('git', ['-C', repo, ...args], { encoding: 'utf8' }).trim();
const bash = process.platform === 'win32' ? path.resolve(git('--exec-path'), '../../../usr/bin/bash.exe') : 'bash';
const installer = fs.readFileSync(path.join(repo, 'install.sh'), 'utf8');
const prefix = installer.split('# Default the server URL', 1)[0];
const functions = ['is_git_bash_windows', 'path_for_node', 'install_skill_tree', 'install_standalone_skills']
  .map(name => installer.match(new RegExp(`^${name}\\(\\) \\{[\\s\\S]*?^\\}$`, 'm'))?.[0]);
assert.ok(functions.every(Boolean), 'the real install and path functions must be present');
const guidance = installer.slice(installer.indexOf('echo "[2/4]'), installer.indexOf('echo "[3/4]'));
assert.match(guidance, /install_standalone_skills/);
const head = git('rev-parse', 'HEAD');
const platformEnv = Object.fromEntries(Object.entries(process.env)
  .filter(([name]) => /^(path|systemroot|windir|comspec|pathext)$/i.test(name)));

function fixture(t) {
  const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'comms standalone receipt-')));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const dir = path.join(home, '.aify-comms', 'standalone-skill-placements');
  const receipt = client => path.join(dir, `${client}.json`);
  function run(client, extra = {}, mode = ['--standalone'], body = guidance) {
    const script = `${prefix}
SCRIPT_DIR="$PLACEMENT_TEST_REPO"
${functions.join('\n')}
MSYS_NO_PATHCONV=1 node -e 'const fs=require("node:fs"); if(fs.realpathSync(process.argv[1])!==fs.realpathSync(process.argv[2]))process.exit(99)' "$(path_for_node "$HOME")" "$PLACEMENT_TEST_HOME" || exit 99
copy_claude_assets() { :; }; copy_hermes_assets() { :; }
${body}
printf 'GUIDANCE-COMPLETE\\n'
`;
    const portable = file => file.replaceAll('\\', '/');
    const exec = spawnSync(bash, ['-s', '--', '--client', client, ...mode], {
      cwd: repo, input: script, encoding: 'utf8', env: { ...platformEnv, HOME: portable(home), USERPROFILE: portable(home),
        MSYSTEM: 'MINGW64', PLACEMENT_TEST_HOME: portable(home), PLACEMENT_TEST_REPO: portable(repo), ...extra },
    });
    assert.ifError(exec.error);
    assert.ok(Number.isInteger(exec.status) && exec.status !== 99, exec.stdout + exec.stderr);
    return exec;
  }
  return { home, dir, receipt, run };
}

function complete(result) {
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /^GUIDANCE-COMPLETE\r?$/m);
}

function incomplete(result, diagnostic) {
  assert.equal(result.status, 78, result.stdout + result.stderr);
  assert.match(result.stderr, diagnostic);
  assert.doesNotMatch(result.stdout, /^GUIDANCE-COMPLETE\r?$/m);
}

function placed(f, client, destination) {
  const expected = { version: 1, client, destination, revision: head };
  assert.deepEqual(JSON.parse(fs.readFileSync(f.receipt(client), 'utf8')), expected);
  const source = path.join(repo, client === 'claude' ? '.claude' : '.agents', 'skills');
  const files = fs.readdirSync(source, { recursive: true, withFileTypes: true }).filter(file => file.isFile());
  assert.ok(files.length > 0);
  for (const { parentPath, name } of files) {
    const relative = path.relative(source, path.join(parentPath, name));
    assert.deepEqual(fs.readFileSync(path.join(destination, relative)), fs.readFileSync(path.join(source, relative)), relative);
  }
}

test('standalone Claude then Codex retains both exact placements', t => {
  const f = fixture(t);
  complete(f.run('claude'));
  placed(f, 'claude', path.join(f.home, '.claude', 'skills'));
  const before = fs.readFileSync(f.receipt('claude'));
  complete(f.run('codex'));
  placed(f, 'codex', path.join(f.home, '.codex', 'skills'));
  assert.deepEqual(fs.readFileSync(f.receipt('claude')), before);
  assert.deepEqual(fs.readdirSync(f.dir).sort(), ['claude.json', 'codex.json']);
});

test('standalone Codex records the selected custom profile, even with a separate bridge root', t => {
  const f = fixture(t);
  const profile = path.join(f.home, 'custom codex profile');
  const native = path.join(f.home, 'custom bridge');
  complete(f.run('codex', { CODEX_HOME: profile.replaceAll('\\', '/'), AIFY_HOME: native.replaceAll('\\', '/') }));
  placed(f, 'codex', path.join(profile, 'skills'));
  assert.equal(fs.existsSync(path.join(f.home, '.codex')), false);
  assert.equal(fs.existsSync(native), false);
  complete(f.run('codex'));
  placed(f, 'codex', path.join(f.home, '.codex', 'skills'));
  assert.ok(fs.existsSync(path.join(profile, 'skills', 'aify-comms', 'SKILL.md')));
  assert.deepEqual(fs.readdirSync(f.dir), ['codex.json']);
});

test('standalone records a byte-identical pre-receipt installation without rewriting a skill', t => {
  const f = fixture(t);
  const destination = path.join(f.home, '.claude', 'skills');
  fs.cpSync(path.join(repo, '.claude', 'skills'), destination, { recursive: true });
  const skill = path.join(destination, 'aify-comms', 'SKILL.md');
  const old = new Date('2025-01-02T03:04:05Z');
  fs.utimesSync(skill, old, old);
  const before = fs.statSync(skill).mtimeMs;
  assert.equal(fs.existsSync(f.receipt('claude')), false);
  complete(f.run('claude'));
  placed(f, 'claude', destination);
  assert.equal(fs.statSync(skill).mtimeMs, before);
});

test('standalone warns about a conflicting or linked skill without replacing it or prior evidence', t => {
  const f = fixture(t);
  complete(f.run('codex'));
  const prior = fs.readFileSync(f.receipt('codex'));
  const root = path.join(f.home, '.codex', 'skills');
  const changed = path.join(root, 'aify-comms', 'SKILL.md');
  fs.writeFileSync(changed, 'operator-owned text\n');
  const other = path.join(f.home, 'another profile');
  const skills = path.join(other, 'skills');
  const outside = path.join(f.home, 'separate skill');
  fs.mkdirSync(skills, { recursive: true });
  fs.mkdirSync(outside);
  fs.writeFileSync(path.join(outside, 'SKILL.md'), 'do not change\n');
  const linked = path.join(skills, 'aify-comms');
  fs.symlinkSync(outside, linked, process.platform === 'win32' ? 'junction' : 'dir');
  const linkedProfile = path.join(f.home, 'linked profile');
  fs.symlinkSync(outside, linkedProfile, process.platform === 'win32' ? 'junction' : 'dir');
  for (const extra of [{}, ...[other, linkedProfile].map(dir => ({ CODEX_HOME: dir.replaceAll('\\', '/') }))]) {
    const result = f.run('codex', extra, ['--standalone'], 'install_standalone_skills');
    complete(result);
    assert.match(result.stderr, /aify-comms.*doctor will report standalone skills as unverified/i);
  }
  assert.equal(fs.readFileSync(changed, 'utf8'), 'operator-owned text\n');
  assert.equal(fs.readFileSync(path.join(outside, 'SKILL.md'), 'utf8'), 'do not change\n');
  assert.deepEqual(fs.readdirSync(outside), ['SKILL.md']);
  assert.equal(fs.lstatSync(linked).isSymbolicLink(), true);
  assert.deepEqual(fs.readFileSync(f.receipt('codex')), prior);
  assert.deepEqual(fs.readdirSync(f.dir), ['codex.json']);
});

test('standalone refuses a corrupt existing receipt before writing any skill', t => {
  const f = fixture(t);
  fs.mkdirSync(f.dir, { recursive: true });
  fs.writeFileSync(f.receipt('codex'), '{broken\n');
  incomplete(f.run('codex', {}, ['--standalone'], 'install_standalone_skills'), /placement record.*invalid/i);
  assert.equal(fs.readFileSync(f.receipt('codex'), 'utf8'), '{broken\n');
  assert.equal(fs.existsSync(path.join(f.home, '.codex', 'skills')), false);
  assert.deepEqual(fs.readdirSync(f.dir), ['codex.json']);
});

test('guided assets never create a standalone placement record or skill tree', t => {
  const f = fixture(t);
  complete(f.run('claude', {}, ['--assets-only', '--skills-placed-v1']));
  assert.equal(fs.existsSync(f.dir), false);
  assert.equal(fs.existsSync(path.join(f.home, '.claude', 'skills')), false);
});

// Run the whole installer. The external runtime records argv, package boundaries are fixtures,
// and the Windows user-PATH writer and provider preflight are deliberately not admitted.
function standaloneFlow(t, gitSource) {
  const f = fixture(t);
  const source = path.join(f.home, 'source');
  const bin = path.join(f.home, 'fixture-bin');
  fs.mkdirSync(bin);
  if (gitSource) git('clone', '--local', '--shared', '--no-checkout', '--template=', '--', repo, source);
  else fs.mkdirSync(source);
  function copy(rel) {
    const target = path.join(source, rel);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.cpSync(path.join(repo, rel), target, { recursive: true });
  }
  for (const rel of ['install.sh', 'VERSION', '.agents/skills', 'mcp/stdio/server.js', 'mcp/stdio/standalone-skill-receipts.mjs']) copy(rel);
  for (const name of fs.readdirSync(path.join(repo, 'scripts'))) {
    if (/\.(?:sh|mjs|cjs)$/.test(name) && name !== 'add-to-user-path.sh') copy(`scripts/${name}`);
  }
  function file(rel, text) {
    const target = path.join(source, rel);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, text);
  }
  file('scripts/add-to-user-path.sh', 'exit 0\n');
  file('mcp/stdio/register-service-cli.mjs', 'export {};\n');
  file('mcp/stdio/node_modules/node-pty/index.js', 'module.exports = {};\n');
  const wrapper = 'mcp/stdio/node_modules/aify-wrapper';
  file(`${wrapper}/lib/registry-cli.mjs`, 'process.stdout.write("fixture");\n');
  file(`${wrapper}/lib/launcher-rerender.mjs`, `export function registryPairs(text) {
    if (text !== "") throw new Error("standalone must request no-declaration defaults");
    return { pairs: ["CLAUDE_CHANNEL_PLAN_B64=", "ENDPOINT_OVERRIDE_FRAME="] };
  }\n`);
  // The real helper: its own package is a fixture here, so it runs from this checkout's.
  file(`${wrapper}/lib/launcher-cmd.mjs`, `import { spawnSync } from "node:child_process";
    const helper = ${JSON.stringify(path.join(repo, wrapper, 'lib', 'launcher-cmd.mjs'))};
    process.exitCode = spawnSync(process.execPath, [helper, ...process.argv.slice(2)], { stdio: "inherit" }).status ?? 1;\n`);
  file(`${wrapper}/lib/codex-profile-turn-start.mjs`, 'export const codexProfileTurnStartGroup = () => ({ hooks: [{type: "command", command: "fixture-context-not-executed"}] });\n');
  file(`${wrapper}/wrappers/codex-aify.sh.in`, '#!/bin/sh\n');
  file(`${wrapper}/render.sh`, 'cp "${0%/*}/wrappers/$1" "$2"\n');
  const stub = (name, body) => fs.writeFileSync(path.join(bin, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  stub('npm', 'case "$*" in "install --silent"|"root -g") exit 0;; *) exit 97;; esac');
  stub('codex', 'test "$1" = mcp || exit 98; printf "%s\\n" "$*" >> "$INSTALL_CALLS"; env > "$INSTALL_ENV"');
  for (const name of ['curl', 'powershell.exe', 'pwsh.exe', 'reg.exe', 'docker', 'aify-env']) stub(name, 'exit 98');
  const portable = file => file.replaceAll('\\', '/');
  const log = path.join(f.home, 'codex-cli.log');
  const envLog = path.join(f.home, 'codex-env.log');
  const result = (mode = ['--standalone'], extraEnv = {}) => spawnSync(bash, ['-c', `
    set -eu
    b="$1"; if command -v cygpath >/dev/null 2>&1; then b="$(cygpath -u "$b")"; fi
    export PATH="$b:$PATH"
    [ "$HOME" -ef "$3" ] && [ "$(command -v codex)" = "$b/codex" ] && [ "$(command -v npm)" = "$b/npm" ] || exit 99
    installer="$2"; shift 3
    exec bash "$installer" "$@" --client codex http://127.0.0.1:1
  `, 'fixture', portable(bin), portable(path.join(source, 'install.sh')), portable(f.home), ...mode], {
    cwd: source, encoding: 'utf8', env: { ...platformEnv, HOME: portable(f.home), USERPROFILE: portable(f.home),
      GIT_CEILING_DIRECTORIES: portable(f.home), AIFY_NO_PROMPT: '1', INSTALL_CALLS: portable(log), INSTALL_ENV: portable(envLog),
      TMP: portable(f.home), TEMP: portable(f.home), TMPDIR: portable(f.home),
      APPDATA: portable(f.home), LOCALAPPDATA: portable(f.home), XDG_CONFIG_HOME: portable(f.home), ...extraEnv },
  });
  return { ...f, source, log, envLog, result };
}

test('guided assets withhold both legacy key aliases even after keyEnv is gone', t => {
  const f = standaloneFlow(t, false);
  // Assets run after acquire has installed the bridge and its pinned Wrapper.
  fs.cpSync(path.join(f.source, 'mcp', 'stdio'), path.join(f.home, '.aify-comms', 'mcp', 'stdio'), { recursive: true });
  const registry = path.join(f.home, '.aify', 'services.json');
  const original = JSON.stringify({ services: { 'aify-comms': { endpoint: 'http://127.0.0.1:1' } } });
  fs.mkdirSync(path.dirname(registry), { recursive: true });
  fs.writeFileSync(registry, original);
  const planted = Object.fromEntries(API_KEY_ENV_NAMES.map((name, i) => [name, `synthetic-assets-key-${i}`]));
  const config = path.join(f.home, '.codex', 'config.toml');
  fs.mkdirSync(path.dirname(config), { recursive: true });
  fs.writeFileSync(config, '[mcp_servers.aify-comms]\ncommand = "fixture"\n');
  const result = f.result(['--assets-only', '--skills-placed-v1'], {
    AIFY_SERVICE_REGISTRY: registry.replaceAll('\\', '/'), ...planted,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  const argv = fs.readFileSync(f.log, 'utf8');
  const env = fs.readFileSync(f.envLog, 'utf8');
  assert.match(argv, /^mcp add aify-comms .*server\.js\r?$/m);
  assert.match(env, /^INSTALL_CALLS=.+$/m, 'the runtime recorder captured its child environment');
  for (const [name, value] of Object.entries(planted)) {
    assert.ok(!env.includes(`${name}=`), `assets forwarded the retired ${name} to the runtime`);
    for (const text of [argv, fs.readFileSync(config, 'utf8'), result.stdout, result.stderr]) {
      assert.ok(!text.includes(value), `assets wrote the planted ${name}`);
    }
  }
  assert.equal(fs.readFileSync(registry, 'utf8'), original);
});

test('a guided Windows install leaves a launcher that cmd starts, and claims none that is not there',
  { skip: process.platform !== 'win32' && 'cmd and its .cmd files exist only on Windows' }, t => {
  // An older aify-env that the host keeps renders the launcher without a .cmd: cmd then said "not recognized" (#49).
  const f = standaloneFlow(t, false);
  fs.cpSync(path.join(f.source, 'mcp', 'stdio'), path.join(f.home, '.aify-comms', 'mcp', 'stdio'), { recursive: true });
  const registry = path.join(f.home, '.aify', 'services.json'), commands = path.join(f.home, '.local', 'bin');
  const portable = file => file.replaceAll('\\', '/');
  fs.mkdirSync(path.dirname(registry), { recursive: true });
  execFileSync(process.execPath, [path.join(repo, 'mcp/stdio/register-service-cli.mjs'), registry, 'http://127.0.0.1:1', path.join(repo, 'mcp/stdio')]);
  const assets = () => {
    const result = f.result(['--assets-only', '--skills-placed-v1'], { AIFY_SERVICE_REGISTRY: portable(registry) });
    assert.equal(result.status, 0, result.stdout + result.stderr);
    return result.stdout;
  };
  assert.doesNotMatch(assets(), /installed at .*codex-aify/, 'a launcher was claimed that nobody had written');

  const render = spawnSync(bash, [portable(path.join(repo, 'mcp/stdio/node_modules/aify-wrapper/install.sh')), '--client', 'codex',
    '--service', 'aify-comms', '--endpoint', 'http://127.0.0.1:1', '--registry', portable(registry), '--render-only', portable(commands)],
  { encoding: 'utf8', env: { ...platformEnv, HOME: portable(f.home), USERPROFILE: portable(f.home) } });
  assert.equal(render.status, 0, render.stdout + render.stderr);
  assert.match(assets(), /Windows shim installed at .*codex-aify\.cmd/);
  // As cmd finds it: by its name, through PATH.
  const { Path, PATH, path: lower, ...env } = platformEnv;
  const started = spawnSync('cmd.exe', ['/d', '/c', 'codex-aify --check'], { cwd: f.home, encoding: 'utf8',
    env: { ...env, Path: [commands, path.join(f.home, 'fixture-bin'), Path ?? PATH ?? lower].join(';'), HOME: f.home, USERPROFILE: f.home } });
  assert.equal(started.status, 0, started.stdout + started.stderr);
  assert.match(started.stdout, /codex-aify/);
});

function checkInstalled(f, result) {
  assert.ifError(result.error);
  assert.match(fs.existsSync(f.log) ? fs.readFileSync(f.log, 'utf8') : '', /^mcp add aify-comms .*server\.js\r?$/m,
    `installer did not reach Codex MCP registration:\n${result.stdout}${result.stderr}`);
  for (const name of ['aify-comms', 'codex-aify', 'aify-doctor']) assert.ok(fs.existsSync(path.join(f.home, '.local', 'bin', name)), `${name}\n${result.stdout}${result.stderr}`);
  assert.ok(JSON.parse(fs.readFileSync(path.join(f.home, '.codex', 'hooks.json'), 'utf8')).hooks.Stop.length);
}

test('full standalone install completes registration and hooks before reporting the conflicting skill', t => {
  const f = standaloneFlow(t, true);
  const destination = path.join(f.home, '.codex', 'skills');
  const changed = path.join(destination, 'aify-comms', 'SKILL.md');
  fs.mkdirSync(path.dirname(changed), { recursive: true });
  fs.writeFileSync(changed, 'user edit\n');
  fs.mkdirSync(f.dir, { recursive: true });
  const prior = JSON.stringify({ version: 1, client: 'codex', destination, revision: head });
  fs.writeFileSync(f.receipt('codex'), prior);
  const result = f.result();
  checkInstalled(f, result);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /=== Installation complete ===/);
  assert.match(result.stderr.trim().split(/\r?\n/).at(-1), /aify-comms.*doctor will report standalone skills as unverified/i);
  assert.equal(fs.readFileSync(changed, 'utf8'), 'user edit\n');
  assert.equal(fs.readFileSync(f.receipt('codex'), 'utf8'), prior);
});

test('full standalone archive install copies skills and warns once without creating a receipt', t => {
  const f = standaloneFlow(t, false);
  const result = f.result();
  checkInstalled(f, result);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /=== Installation complete ===/);
  assert.equal((result.stderr.match(/no Git source revision/g) ?? []).length, 1, result.stderr);
  assert.deepEqual(fs.readFileSync(path.join(f.home, '.codex', 'skills', 'aify-comms', 'SKILL.md')),
    fs.readFileSync(path.join(repo, '.agents', 'skills', 'aify-comms', 'SKILL.md')));
  assert.equal(fs.existsSync(f.receipt('codex')), false);
});
