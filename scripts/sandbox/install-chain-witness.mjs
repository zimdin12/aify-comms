// Guided install S2's witness table, run for real: a throwaway comms built from this checkout's commit, and fresh
// node+git containers that install from nothing. Nothing here can reach the live service: the comms under test
// publishes no port and holds a key made for this run, and every installer container starts empty.
//
//   node scripts/sandbox/install-chain-witness.mjs --env-ref <aify-env sha> --other-env-ref <another aify-env sha>
//     --wrapper-ref <aify-wrapper sha> --out <dir>
//
// The other aify-env is one that can run the install and is not the one this checkout pins, such as the pin before it.
// Needs: both aify-env refs pushed, this checkout clean and its HEAD pushed (the served spec names HEAD as the artifact's git revision, and
// the chain clones it from GitHub); AIFY_ENV_REPO and AIFY_WRAPPER_REPO checkouts holding the two refs.
//
// OWNERSHIP: a run owns only the names it creates (s2w-<run>-*), records each as it is made, removes only those, and
// reads each one back. A read-back is "absent" only when Docker answers that it does not exist; any other failure
// (Docker unavailable, a timeout) is UNKNOWN, and an unknown cleanup fails the run, naming what it could not confirm.
//
// Rows (plan guided-install/S2-chain.md, "Witnesses"). Each ENTRY run (render-after; no-recursion) starts on a host
// nothing ran on before (review E1), so a first-invocation defect cannot hide behind prerequisites an earlier row
// installed. The rows after an entry (key-from-store, no-key-in-argv, keyed-continuation, path-not-selection) read the
// state that entry left on the same host, and no-early-store's host is prepared on purpose (aify-env installed, an
// OLD key stored) before its entry runs. So is old-npm-install's (an aify-env in npm's global folder).
//   unapproved        an artifact is not approved: refused naming its --approve digest; nothing connected
//   root-policy       every artifact approved, no managed Claude policy on this host: as root, which every container here
//                     is, the install writes it and says so. Every other host starts with that file
//   missing-key       then, no key supplied or stored: exit non-zero naming credentialRef;
//                     no registry, no launcher
//   render-after      cold host, aify-env's entry run from another directory with a RELATIVE key file (C6): acquires,
//                     connects, renders; claude absent, so exit non-zero naming `claude: pending (CLI absent)`; the
//                     launcher's fingerprint is current (aify-wrapper-check), so it was rendered after connect
//   key-from-store    that bridge, no key in its environment, authenticates through its production httpCall from the
//                     key connect published; control: the same call with the registry pointed away is refused
//   no-recursion      cold host, comms' installer as the entry with the key: entered once, registry unchanged by assets
//   own-folder        on that host: a stack record, nothing of ours in npm's global folder, no temporary folder left
//   own-commands      aify-wrapper-check calls none of the stack's own commands an unknown or stale launcher, and neither
//                     doctor names one; control: the record names herdr-aify, which has a launcher's shape
//   node-switch       with no node on PATH, as after a version manager's switch, aify-wrapper-check still runs
//   second-run        the same install again runs the recorded aify-env and brings none
//   old-npm-install   an aify-env from npm's global folder comes first on PATH: installed, exit 79, the npm step named
//   no-key-in-argv    that run's claude children (argv and environment) never carry the key value (C1); controls: the
//                     instrument finds the key where it is, and finds the registration it inspects
//   keyed-continuation  that host's bridge then authenticates through httpCall from the published key alone
//   path-not-selection  codex on PATH, not selected: never run, no codex launcher, no codex skills; claude's skills are
//                     there (engaged); control: codex assets applied by hand make the same detector say PRESENT (E2)
//   other-env-stays   a host with the other aify-env and its own Wrapper, updated by comms' installer with nobody to ask:
//                     exit 0, both unchanged, and the last lines name the pinned commit and the command that brings it
//   other-env-brought  that very command: the aify-env and the Wrapper this checkout pins are installed, and a next run
//                     says nothing about them
//   no-early-store    cold host holding an OLD key under the default reference: a plain comms install with a NEW key
//                     whose artifact is unapproved is refused, and the stored key is still OLD (C2)

import { spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { classifyReadBack, inspectArgs } from "./docker-readback.mjs";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const arg = (name) => { const i = process.argv.indexOf(`--${name}`); return i === -1 ? "" : process.argv[i + 1]; };
const ENV_REF = arg("env-ref"), OTHER_ENV_REF = arg("other-env-ref"), WRAPPER_REF = arg("wrapper-ref"), OUT = arg("out");
const ENV_REPO = process.env.AIFY_ENV_REPO || path.join(os.homedir(), "projects", "aify-env");
const WRAPPER_REPO = process.env.AIFY_WRAPPER_REPO || path.join(os.homedir(), "projects", "aify-wrapper");
const IMAGE = process.env.WITNESS_NODE_IMAGE || "node:22-bookworm";
const CLAUDE = process.env.WITNESS_CLAUDE_VERSION || "2.1.316"; // the real CLI, never logged in: it registers servers and plugins
if (!ENV_REF || !OTHER_ENV_REF || !WRAPPER_REF || !OUT) { console.error("usage: --env-ref <sha> --other-env-ref <sha> --wrapper-ref <sha> --out <dir>"); process.exit(64); }
if (fs.existsSync(OUT)) { console.error(`${OUT} exists; a run writes a new directory`); process.exit(64); }
fs.mkdirSync(OUT, { recursive: true });

const RUN = randomBytes(4).toString("hex");
const KEY = randomBytes(24).toString("hex");
const OLD = randomBytes(24).toString("hex");
const owned = [];
const lines = [];
const log = (line) => { const text = String(line).replaceAll(KEY, "<key>").replaceAll(OLD, "<old-key>"); lines.push(text); console.log(text); };
const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { encoding: "utf8", maxBuffer: 64 << 20, timeout: opts.timeout ?? 1_200_000, ...opts, env: { ...process.env, ...(opts.env ?? {}) } });
  return { status: r.status ?? 1, out: `${r.stdout ?? ""}${r.stderr ?? ""}` };
};
// Only docker gets MSYS_NO_PATHCONV (its container paths must stay literal): stamp.sh under it handed node a /c/... path
// that Node reads as C:\c\..., wrote no spec, and the fixture served 503.
const docker = (args, opts = {}) => run("docker", args, { ...opts, env: { MSYS_NO_PATHCONV: "1", ...(opts.env ?? {}) } });
const must = (what, r) => { if (r.status !== 0) throw new Error(`${what} failed (${r.status}): ${r.out.slice(-2000)}`); return r; };
const own = (kind, name) => { owned.push({ kind, name }); log(`owned ${kind} ${name}`); };
const sh = (container, script, opts = {}) => docker(["exec", "-i", container, "bash", "-lc", script], { input: opts.input ?? "", timeout: opts.timeout });
const save = (file, text) => fs.writeFileSync(path.join(OUT, file), String(text).replaceAll(KEY, "<key>").replaceAll(OLD, "<old-key>"));

/**
 * Remove every owned resource, then read each back by its exact name (scripts/sandbox/docker-readback.mjs): absent only
 * on Docker's own not-found for that name. Every command, exit, output and classification goes to cleanup.json.
 */
function cleanup() {
  const receipts = [];
  for (const { kind, name } of [...owned].reverse()) {
    const argv = kind === "image" ? ["rmi", "-f", name] : kind === "network" ? ["network", "rm", name] : ["rm", "-f", "-v", name];
    const r = docker(argv);
    receipts.push({ step: "remove", kind, name, argv, exit: r.status, out: r.out.trim() });
  }
  for (const target of owned) {
    const argv = inspectArgs(target);
    const r = docker(argv);
    receipts.push({ step: "read-back", kind: target.kind, name: target.name, argv, exit: r.status, out: r.out.trim().slice(-400), classification: classifyReadBack(target, r) });
  }
  fs.writeFileSync(path.join(OUT, "cleanup.json"), `${JSON.stringify(receipts, null, 1)}\n`);
  const open = receipts.filter((x) => x.step === "read-back" && x.classification !== "absent");
  log(open.length ? `cleanup: NOT CONFIRMED, ${open.map((x) => `${x.kind} ${x.name} ${x.classification}`).join("; ")}` : "cleanup: complete, every owned resource read back absent by Docker's not-found for its name");
  return open.length === 0;
}

/** A fresh installer host on the run's network, holding the three sources and the key file. */
const POLICY = "/etc/claude-code/managed-settings.json";
let policyText = "";
function host(label, { commandsOnPath = true } = {}) {
  const name = `s2w-${RUN}-${label}`;
  must("start host", docker(["run", "-d", "--name", name, "--network", `s2w-${RUN}`, `s2w-${RUN}-host`, "sleep", "infinity"]));
  own("container", name);
  for (const [repo, ref, dir] of [[ENV_REPO, ENV_REF, "aify-env"], [WRAPPER_REPO, WRAPPER_REF, "aify-wrapper"], [REPO, "HEAD", "aify-comms"]]) {
    const tar = path.join(OUT, `${dir}.tar`);
    if (!fs.existsSync(tar)) must(`archive ${dir}`, run("git", ["-C", repo, "archive", "--format=tar", "-o", tar, ref]));
    must(`copy ${dir}`, docker(["cp", tar, `${name}:/tmp/${dir}.tar`]));
    must(`extract ${dir}`, sh(name, `mkdir -p /src/${dir} && tar -xf /tmp/${dir}.tar -C /src/${dir}`));
  }
  must("key file", sh(name, "umask 077; cat > /tmp/key", { input: KEY }));
  if (commandsOnPath) must("commands on PATH", sh(name, `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.profile`));
  if (policyText) must("channel policy", sh(name, `mkdir -p ${path.posix.dirname(POLICY)} && cat > ${POLICY}`, { input: policyText }));
  return name;
}

/** Runtime CLIs that record their argv and their environment's key variables, one log each. claude then runs for real. */
const stubs = (container, names) => must("stubs", sh(container, names.map((c) =>
  `printf '#!/usr/bin/env bash\\necho "%s $*" >> /tmp/${c}.log\\nenv | grep -i key >> /tmp/${c}.env || true\\n${c === "claude" ? 'exec /opt/claude/bin/claude "$@"\\n' : ""}' ${c} > /usr/local/bin/${c}; chmod +x /usr/local/bin/${c}`).join("; ")));

/** The installed bridge's own httpCall, no key in its environment: "ok <status>" or the error it raised. */
const bridgeCall = (container, extraEnv = "") => sh(container, `cd ~/.aify-comms/mcp/stdio && env -u AIFY_API_KEY -u CLAUDE_MCP_API_KEY CLAUDE_MCP_SERVER_URL=http://comms:8800 AIFY_SERVER_URL=http://comms:8800 ${extraEnv} node --input-type=module -e '
  const m = await import(process.cwd() + "/aify-service-endpoint.mjs");
  try { await m.httpCall("GET", "/agents"); console.log("httpCall ok"); } catch (e) { console.log("httpCall refused:", String(e.message).slice(0, 120)); }' 2>&1`);

const results = [];
function row(id, ok, detail) { results.push({ id, ok, detail }); log(`row ${id}: ${ok ? "PASS" : "FAIL"} -- ${detail}`); }
const exists = (container, file) => sh(container, `test -e ${file}`).status === 0;
const ENV_ENTRY = "AIFY_INSTALL_WRAPPER_SOURCE=/src/aify-wrapper bash /src/aify-env/install.sh --connect aify-comms=http://comms:8800 --client claude --no-prompt";
// aify-env by commit from GitHub, the kind of source the pin names. A host's own /src/aify-env runs only as ENV_ENTRY.
const COMMS_ENTRY = `AIFY_INSTALL_ENV_SOURCE=github:zimdin12/aify-env#${ENV_REF} AIFY_INSTALL_WRAPPER_SOURCE=/src/aify-wrapper bash install.sh --client claude http://comms:8800 2>&1 </dev/null`;
// The last one: a refusal repeats the approvals it was given and ends with the one that is missing.
const digestIn = (out) => [...out.matchAll(/'?--approve'? '?([0-9a-f]{64})/g)].at(-1)?.[1];

let ok = false;
try {
  const head = must("head", run("git", ["-C", REPO, "rev-parse", "HEAD"])).out.trim();
  if (must("status", run("git", ["-C", REPO, "status", "--porcelain"])).out.trim()) throw new Error("this checkout is dirty");
  log(`comms ${head}, aify-env ${ENV_REF}, aify-wrapper ${WRAPPER_REF}, run ${RUN}`);

  must("stamp", run("bash", [path.join(REPO, "scripts", "stamp.sh")], { cwd: REPO }));
  must("build comms", docker(["build", "-q", "-t", `s2w-${RUN}-comms`, REPO], { timeout: 1_800_000 }));
  own("image", `s2w-${RUN}-comms`);
  must("build host", docker(["build", "-q", "-t", `s2w-${RUN}-host`, "-"], { timeout: 1_200_000,
    input: `FROM ${IMAGE}\nRUN npm install -g --prefix /opt/claude --no-audit --no-fund @anthropic-ai/claude-code@${CLAUDE}\n` }));
  own("image", `s2w-${RUN}-host`);
  must("network", docker(["network", "create", `s2w-${RUN}`]));
  own("network", `s2w-${RUN}`);
  must("comms", docker(["run", "-d", "--name", `s2w-${RUN}-comms`, "--network", `s2w-${RUN}`, "--network-alias", "comms",
    "-e", "API_KEY", "-e", "DATA_DIR=/data", "-e", "TRUSTED_HOSTS=comms:8800,comms", `s2w-${RUN}-comms`], { env: { API_KEY: KEY } }));
  own("container", `s2w-${RUN}-comms`);
  for (let i = 0; i < 60 && docker(["exec", `s2w-${RUN}-comms`, "python", "-c", "import urllib.request;urllib.request.urlopen('http://localhost:8800/health',timeout=3)"]).status !== 0; i += 1) spawnSync(process.execPath, ["-e", "setTimeout(()=>{},2000)"]);
  const spec = must("spec", docker(["exec", `s2w-${RUN}-comms`, "python", "-c", "import urllib.request;print(urllib.request.urlopen('http://localhost:8800/.well-known/aify-service').read().decode())"]));
  const revision = JSON.parse(spec.out).artifacts?.[0]?.source?.git?.revision;
  log(`served artifact revision ${revision}`);
  if (revision !== head) throw new Error(`the fixture serves revision ${revision}, not HEAD ${head}`);

  // Refusals, on one host: each artifact unapproved in turn, then no key.
  const a = host("a");
  const digests = [];
  let refusal = sh(a, `${ENV_ENTRY} 2>&1`);
  save("unapproved.txt", refusal.out);
  const early = exists(a, POLICY);
  row("unapproved", refusal.status !== 0 && Boolean(digestIn(refusal.out)) && !exists(a, "~/.aify/services.json"), `exit ${refusal.status}; digest ${digestIn(refusal.out) ?? "none"}`);
  for (let digest = digestIn(refusal.out); digest && !digests.includes(digest); digest = digestIn(refusal.out)) {
    digests.push(digest);
    refusal = sh(a, `${ENV_ENTRY} ${digests.map((d) => `--approve ${d}`).join(" ")} 2>&1`);
  }
  save("root-policy.txt", refusal.out);
  const said = refusal.out.includes(`running as root: wrote Claude's channel policy, ${POLICY}`);
  row("root-policy", !early && said && exists(a, POLICY), `before any approval ${early ? "WRITTEN" : "absent"}; then ${exists(a, POLICY) ? "written" : "ABSENT"}, ${said ? "and said so" : "but NOT said"}`);
  policyText = must("policy text", sh(a, `cat ${POLICY}`)).out;
  refusal = sh(a, `${ENV_ENTRY} ${digests.map((d) => `--approve ${d}`).join(" ")} 2>&1`);
  save("missing-key.txt", refusal.out);
  row("missing-key", refusal.status !== 0 && /credentialRef is required and none is stored or supplied/.test(refusal.out) && !exists(a, "~/.aify/services.json") && !exists(a, "~/.local/bin/claude-aify"),
    `exit ${refusal.status} after ${digests.length} approvals; registry ${exists(a, "~/.aify/services.json") ? "written" : "absent"}; launcher ${exists(a, "~/.local/bin/claude-aify") ? "written" : "absent"}`);
  const approvals = digests.map((digest) => `--approve ${digest}`).join(" "), APPROVED = `AIFY_API_KEY=$(cat /tmp/key) AIFY_INSTALL_APPROVE="${digests.join(" ")}"`;

  // Cold positive through aify-env's entry, from /tmp with a RELATIVE key file.
  const c = host("c");
  const full = sh(c, `cd /tmp && ${ENV_ENTRY} --secret aify-comms.credentialRef=key ${approvals} 2>&1`);
  save("render-after.txt", full.out);
  const check = sh(c, "aify-wrapper-check --json");
  save("render-after-check.json", check.out);
  let current = false;
  try { const j = JSON.parse(check.out); current = j.current?.length > 0 && !j.stale?.length && !j.unknown?.length; } catch { /* stays false */ }
  row("render-after", full.status !== 0 && /claude: pending \(CLI absent\)/.test(full.out) && /chain: entered/.test(full.out) && /connected aify-comms at http:\/\/comms:8800: committed/.test(full.out) && current,
    `exit ${full.status}; relative key file ${/committed/.test(full.out) ? "read" : "NOT read"}; launcher fingerprint ${current ? "current" : "NOT current"}`);
  const stored = bridgeCall(c), away = bridgeCall(c, "AIFY_SERVICE_REGISTRY=/nonexistent/services.json");
  save("key-from-store.txt", `${stored.out}\n--- control, registry pointed away ---\n${away.out}`);
  row("key-from-store", /httpCall ok/.test(stored.out) && /httpCall refused/.test(away.out), `published key: ${stored.out.trim().split("\n").pop()}; registry away: ${away.out.trim().split("\n").pop()}`);

  // Cold keyed positive through comms' own installer.
  const b = host("b");
  stubs(b, ["claude", "codex"]);
  const entry = sh(b, `cd /src/aify-comms && ${APPROVED} ${COMMS_ENTRY}`);
  save("no-recursion.txt", entry.out);
  const entered = (entry.out.match(/chain: entered/g) ?? []).length;
  const before = /registry before assets: ([0-9a-f]{64})/.exec(entry.out)?.[1], after = /registry after assets: ([0-9a-f]{64})/.exec(entry.out)?.[1];
  row("no-recursion", entry.status === 0 && entered === 1 && before && before === after,
    `exit ${entry.status}; entered ${entered}; registry ${before ?? "?"} -> ${after ?? "?"}`);
  const folders = sh(b, `test -f ~/.local/share/aify/stack.json && echo record; ls "$(npm root -g)"; ls -d /tmp/tmp.* 2>/dev/null; true`).out.trim().split("\n");
  row("own-folder", folders.join(" ") === "record corepack npm", `found: ${folders.join(" ")}`);
  const stack = JSON.parse(must("record", sh(b, "cat ~/.local/share/aify/stack.json")).out);
  const judged = JSON.parse(sh(b, "aify-wrapper-check --json 2>/dev/null").out);
  const misjudged = [...judged.unknown, ...judged.stale].map((launcher) => launcher.name).filter((name) => Object.hasOwn(stack.commands, name));
  const doctors = Object.fromEntries(["aify-comms", "aify-env"].map((tool) => [tool, sh(b, `${tool} doctor --json 2>&1`)]));
  for (const [tool, said] of Object.entries(doctors)) save(`${tool}-doctor.txt`, said.out);
  const naming = Object.entries(doctors).filter(([, said]) => !/"id":/.test(said.out) || /herdr-aify/.test(said.out)).map(([tool]) => tool);
  row("own-commands", Object.hasOwn(stack.commands, "herdr-aify") && misjudged.length === 0 && naming.length === 0,
    `misjudged by aify-wrapper-check: ${misjudged.join(", ") || "none"}; doctors naming one or giving no report: ${naming.join(", ") || "none"}`);
  const nodeless = sh(b, `export PATH="$HOME/.local/bin:/usr/bin:/bin"; command -v node || echo no-node; aify-wrapper-check --json`);
  save("node-switch.txt", nodeless.out);
  row("node-switch", nodeless.out.startsWith("no-node\n") && /"current": *\[/.test(nodeless.out), `exit ${nodeless.status}; ${nodeless.out.split("\n")[0]}`);
  const again = sh(b, `cd /src/aify-comms && ${APPROVED} ${COMMS_ENTRY}`);
  save("second-run.txt", again.out);
  row("second-run", /Bringing aify-env/.test(entry.out) && !/Bringing aify-env/.test(again.out) && again.status === 0, `exit ${again.status}; first run brought it ${/Bringing aify-env/.test(entry.out)}, second ${/Bringing aify-env/.test(again.out)}`);
  const children = sh(b, "cat /tmp/claude.log /tmp/claude.env 2>/dev/null").out;
  save("no-key-in-argv.txt", children);
  const instrument = sh(b, `grep -c ${KEY} /tmp/key`).out.trim() === "1";
  const registration = /claude mcp add .*AIFY_SERVER_URL=http:\/\/comms:8800/.test(children);
  row("no-key-in-argv", !children.includes(KEY) && instrument && registration,
    `key in claude argv/env: ${children.includes(KEY) ? "PRESENT" : "absent"}; control: grep finds the key in /tmp/key ${instrument}, registration inspected ${registration}`);
  const continued = bridgeCall(b);
  save("keyed-continuation.txt", continued.out);
  row("keyed-continuation", /httpCall ok/.test(continued.out), continued.out.trim().split("\n").pop());
  const codexSkills = () => exists(b, "~/.codex/skills/aify-comms");
  const unselected = !exists(b, "/tmp/codex.log") && !exists(b, "~/.local/bin/codex-aify") && !codexSkills();
  const engaged = exists(b, "~/.claude/skills/aify-comms/SKILL.md");
  const byHand = sh(b, "cd /src/aify-comms && bash install.sh --assets-only --client codex http://comms:8800 </dev/null");
  const byHandRefused = byHand.status === 78 && /requires Env to place skills first/.test(byHand.out) && !codexSkills();
  row("path-not-selection", unselected && engaged && byHandRefused,
    `codex unselected: ${unselected ? "nothing" : "SOMETHING"} applied; claude skills ${engaged ? "present" : "ABSENT"}; by-hand assets without placement ${byHandRefused ? "refused" : "NOT refused"}`);

  // Another aify-env, with the Wrapper it pins, then this checkout's installer as a user updates with it.
  const u = host("u");
  stubs(u, ["claude"]);
  const pins = JSON.parse(fs.readFileSync(path.join(REPO, "mcp", "stdio", "package.json"), "utf8"));
  const installed = () => JSON.parse(must("installed versions", sh(u, `node -e '
    const { commands } = JSON.parse(require("fs").readFileSync(process.env.HOME + "/.local/share/aify/stack.json", "utf8"));
    const root = (name) => require("path").resolve(commands[name].script, "../.."), env = require(root("aify-env") + "/package.json");
    import("/src/aify-comms/scripts/stack-record.mjs").then(({ payloadDigest }) => console.log(JSON.stringify({ env: payloadDigest(root("aify-env")),
      pinsWrapper: env.aifyWrapper, wrapperOfPin: env.aifyWrapperPayload, wrapper: payloadDigest(root("aify-wrapper-check")) })))'`)).out);
  const update = (approved = APPROVED) => sh(u, `cd /src/aify-comms && ${approved} bash install.sh --client claude http://comms:8800 2>&1 </dev/null`);
  must("the other aify-env", sh(u, `cd /src/aify-comms && ${APPROVED} AIFY_INSTALL_ENV_SOURCE=github:zimdin12/aify-env#${OTHER_ENV_REF} bash install.sh --client claude http://comms:8800 2>&1 </dev/null`));
  const old = installed(), kept = update(), still = installed();
  save("other-env-stays.txt", `${JSON.stringify(old)}\n${kept.out}\n${JSON.stringify(still)}`);
  const last = kept.out.trimEnd().split("\n").slice(-4).join("\n");
  row("other-env-stays", kept.status === 0 && old.env !== pins.aifyEnvPayload && JSON.stringify(old) === JSON.stringify(still) && /were not changed/.test(last) && last.includes(pins.dependencies["aify-env"]),
    `exit ${kept.status}; ${JSON.stringify(old) === JSON.stringify(still) ? "unchanged" : "CHANGED"}; last lines ${/were not changed/.test(last) ? "say so" : "do NOT say so"}`);
  const command = last.split("\n").at(-1).trim();
  const brought = sh(u, `AIFY_API_KEY=$(cat /tmp/key) ${command} 2>&1 </dev/null`), updated = installed(), next = update();
  save("other-env-brought.txt", `${command}\n${brought.out}\n${JSON.stringify(updated)}\n--- next run ---\n${next.out}`);
  row("other-env-brought", brought.status === 0 && updated.env === pins.aifyEnvPayload && updated.pinsWrapper === pins.dependencies["aify-wrapper"] && updated.wrapper === updated.wrapperOfPin && next.status === 0 && !/were not changed/.test(next.out),
    `exit ${brought.status}; aify-env ${updated.env === pins.aifyEnvPayload ? "the pinned one" : "NOT the pinned one"}; aify-wrapper ${updated.wrapper === updated.wrapperOfPin ? "the one it pins" : "NOT the one it pins"}; next run exit ${next.status}, ${/were not changed/.test(next.out) ? "still offers" : "offers nothing"}`);

  // A credential already stored under the default reference survives a refused plain install (C2).
  const e = host("e");
  must("aify-env on e", sh(e, "AIFY_INSTALL_WRAPPER_SOURCE=/src/aify-wrapper node /src/aify-env/bin/aify-env-install.mjs --packages-only"));
  const ref = must("old key stored", sh(e, "aify-env credential set --service aify-comms --stdin", { input: OLD })).out.trim().split("\n").pop();
  const refused = sh(e, `cd /src/aify-comms && AIFY_API_KEY=$(cat /tmp/key) ${COMMS_ENTRY}`);
  save("no-early-store.txt", refused.out);
  const now = sh(e, `cat ~/.aify/credentials/${ref}`).out.replace(/\n$/, ""); // the store writes the value and one newline
  row("no-early-store", refused.status !== 0 && Boolean(digestIn(refused.out)) && now === OLD,
    `exit ${refused.status}; stored key under ${ref}: ${now === OLD ? "still OLD" : now === KEY ? "REPLACED by the new key" : "unreadable or other"}`);

  const o = host("old", { commandsOnPath: false });
  stubs(o, ["claude"]);
  must("npm's aify-env", sh(o, "npm install -g --install-links --no-audit --no-fund /src/aify-env >/dev/null 2>&1 && command -v aify-env"));
  const upgraded = sh(o, `cd /src/aify-comms && ${APPROVED} ${COMMS_ENTRY}`);
  save("old-npm-install.txt", upgraded.out);
  row("old-npm-install", upgraded.status === 79 && /npm uninstall -g aify-env aify-wrapper/.test(upgraded.out) && exists(o, "~/.local/share/aify/stack.json"), `exit ${upgraded.status}`);
  ok = results.every((r) => r.ok);
} catch (error) {
  log(`ERROR: ${error.message}`);
}
const clean = cleanup();
fs.writeFileSync(path.join(OUT, "results.json"), `${JSON.stringify({ run: RUN, envRef: ENV_REF, wrapperRef: WRAPPER_REF, results }, null, 1)}\n`);
for (const tar of ["aify-env", "aify-wrapper", "aify-comms"]) fs.rmSync(path.join(OUT, `${tar}.tar`), { force: true });
log(`terminal: ${ok && clean ? "exit 0" : "exit 1"}`);
fs.writeFileSync(path.join(OUT, "witness.txt"), `${lines.join("\n")}\n`);
process.exit(ok && clean ? 0 : 1);
