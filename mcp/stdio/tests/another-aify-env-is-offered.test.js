// An installed aify-env that can run the install, but is not the one this checkout is pinned to, is offered the pinned
// one and never swapped without a yes (#122). It is told apart by the hash of its files, so an aify-env that differs
// only in the aify-wrapper it pins counts too. After a no, the last lines say what stayed and how to bring the other.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";

import { payloadDigest } from "../node_modules/aify-env/lib/stack-packages.mjs";
import { handoff, handoffAtTerminal, host, removeHosts } from "./_stack-host.mjs";

const STDIO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const PACKAGE = JSON.parse(fs.readFileSync(path.join(STDIO, "package.json"), "utf8"));
const PIN = PACKAGE.dependencies["aify-env"];
const OTHER = "c".repeat(64), CHAINS_OWN = "d".repeat(64);
const STAYED = /aify-env and aify-wrapper were not changed/;
after(removeHosts);

const approvals = (install) => install.args.flatMap((arg, at) => (arg === "--approve" ? [install.args[at + 1]] : []));

test("the hash beside the pin is the pinned aify-env's", () => {
  assert.match(PIN, /#[0-9a-f]{40}$/, "CONTROL: the pin was not found");
  assert.equal(PACKAGE.aifyEnvPayload, payloadDigest(path.join(STDIO, "node_modules", "aify-env")), "the pin moved without its hash: update aifyEnvPayload");
});

test("the pinned aify-env itself is used without a word", () => {
  const out = handoff(host());
  assert.equal(out.status, 0, out.stderr);
  assert.deepEqual([out.installs.length, out.npm], [1, []]);
  assert.doesNotMatch(out.stderr, STAYED);
});

test("with nobody to ask, another aify-env stays, the install ends well, and the last lines say how to bring the pinned one", () => {
  const on = host({ pinned: OTHER });
  const out = handoff(on);
  assert.equal(out.status, 0, out.stderr);
  assert.deepEqual([out.installs.length, out.npm], [1, []], "it was replaced without a yes, or the install did not run");
  assert.ok(out.installs[0].from.startsWith(on.root), "another aify-env ran the install");
  const last = out.stderr.trimEnd().split("\n").slice(-4).join("\n");
  assert.match(last, STAYED);
  assert.match(last, /build 01dbu11d/, "the installed one is not named");
  assert.ok(last.includes(PIN.split("#")[1]), "the pinned commit is not named");
  assert.ok(last.includes(`AIFY_INSTALL_APPROVE="${OTHER}"`) && /install\.sh/.test(last) && last.includes("--client claude"), "the command that brings it is not there");
  assert.doesNotMatch(out.stderr, /\b(newer|outdated)\b/, "a hash does not tell which one is newer");
});

test("its hash among the approvals brings the pinned one, and is not passed on to the chain", () => {
  const on = host({ pinned: OTHER });
  const out = handoff(on, { env: { AIFY_INSTALL_APPROVE: `${CHAINS_OWN} ${OTHER}` } });
  assert.equal(out.status, 0, out.stderr);
  assert.equal(out.npm.length, 1, "it was not brought");
  assert.equal(out.npm[0].args.at(-1), PIN);
  assert.equal(fs.realpathSync.native(out.npm[0].node).toLowerCase(), on.nodeCopy.toLowerCase(), "the recorded Node brings it");
  assert.equal(out.installs.length, 1);
  assert.ok(!out.installs[0].from.startsWith(on.root), "the old one ran the install");
  assert.deepEqual(approvals(out.installs[0]), [CHAINS_OWN]);
  assert.doesNotMatch(out.stderr, STAYED);
  assert.deepEqual(out.temp, [], "the temporary folder was left behind");
});

test("another approval is not a yes to this", () => {
  const out = handoff(host({ pinned: OTHER }), { env: { AIFY_INSTALL_APPROVE: CHAINS_OWN } });
  assert.deepEqual([out.status, out.npm], [0, []], out.stderr);
  assert.deepEqual(approvals(out.installs[0]), [CHAINS_OWN]);
  assert.match(out.stderr, STAYED);
  assert.ok(out.stderr.includes(`AIFY_INSTALL_APPROVE="${CHAINS_OWN} ${OTHER}"`), "the command it prints drops the approvals this run had");
});

test("at a terminal it asks once, a yes brings the pinned one, and anything else keeps the installed one", async () => {
  const yes = await handoffAtTerminal(host({ pinned: OTHER }), "y");
  assert.deepEqual([yes.status, yes.asked, yes.npm.length, yes.installs.length], [0, 1, 1, 1], yes.screen);
  assert.match(yes.screen, /installed: aify-env [\s\S]*tested: [\s\S]*can also go back a version/);
  assert.doesNotMatch(yes.screen, STAYED);
  assert.ok(!yes.installs[0].args.includes("--no-prompt"), "CONTROL: this was not a terminal");
  for (const reply of ["", "n", "yess"]) {
    const no = await handoffAtTerminal(host({ pinned: OTHER }), reply);
    assert.deepEqual([no.status, no.asked, no.npm.length, no.installs.length], [0, 1, 0, 1], `${JSON.stringify(reply)}: ${no.screen}`);
    assert.match(no.screen, STAYED);
  }
  const same = await handoffAtTerminal(host(), "y");
  assert.deepEqual([same.status, same.asked, same.npm.length], [0, 0, 0], same.screen);
});

test("a source given by hand is not the pinned one, so nothing is offered", () => {
  const out = handoff(host({ pinned: OTHER }), { env: { AIFY_INSTALL_ENV_SOURCE: "github:somebody/aify-env#1" } });
  assert.deepEqual([out.status, out.npm], [0, []], out.stderr);
  assert.doesNotMatch(out.stderr, STAYED);
});

test("a checkout without the hash refuses before anything runs", () => {
  const out = handoff(host({ pinned: "" }));
  assert.equal(out.status, 78, out.stderr);
  assert.match(out.stderr, /records no hash for the aify-env it is pinned to/);
  assert.deepEqual([out.installs, out.npm, out.keys], [[], [], []]);
});

test("when only PATH is left to the user, what stayed is still said last", () => {
  const on = host({ pinned: OTHER });
  const out = handoff(on, { folders: [on.nvm] });
  assert.equal(out.status, 79, out.stderr);
  assert.match(out.stderr, /One step is left to you[\s\S]*aify-env and aify-wrapper were not changed/);
});

test("an aify-env that differs only in the aify-wrapper it pins counts as another", () => {
  const on = host();
  const file = path.join(on.pkg, "package.json");
  fs.writeFileSync(file, fs.readFileSync(file, "utf8").replace("#0000000", "#1111111"));
  const out = handoff(on);
  assert.equal(out.status, 0, out.stderr);
  assert.match(out.stderr, STAYED);
});

test("a linked checkout is never replaced, also with the approval, and the command is not offered", () => {
  const on = host({ linked: true, pinned: OTHER });
  const out = handoff(on, { env: { AIFY_INSTALL_APPROVE: OTHER } });
  assert.deepEqual([out.status, out.npm, out.installs.length], [0, [], 1], out.stderr);
  assert.ok(out.stderr.includes(path.join(on.home, "checkout")), "the checkout is not named");
  assert.doesNotMatch(out.stderr, /AIFY_INSTALL_APPROVE=/);
});

test("a failed install keeps its own status and last words", () => {
  const out = handoff(host({ pinned: OTHER }), { env: { STEP_EXIT: "70" } });
  assert.equal(out.status, 70, out.stderr);
  assert.doesNotMatch(out.stderr, STAYED);
});
