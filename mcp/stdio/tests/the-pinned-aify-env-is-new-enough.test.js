// The aify-env this checkout pins must pass what the installer asks of any aify-env: the minimum version and every
// ability. The installer brings that pinned one to a new host, so a pin that fails here is an install that refuses.
// It fails when the minimum is raised, or a new question is asked, without moving the pin. It cannot see a new need
// that nobody turned into either: MINIMUM_AIFY_ENV_VERSION says to raise it in that change.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { ABILITIES } from "../../../scripts/stack-record.mjs";
import { MINIMUM_AIFY_ENV_VERSION, compareVersions } from "../tier-version-check.mjs";

const STDIO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const ENV = path.join(STDIO, "node_modules", "aify-env");
const asks = (question) => spawnSync(process.execPath, [path.join(ENV, "bin", "aify-env-install.mjs"), question], { input: "", timeout: 60_000 }).status;

test("the pinned aify-env meets the minimum version", () => {
  const { version } = JSON.parse(fs.readFileSync(path.join(ENV, "package.json"), "utf8"));
  assert.ok(compareVersions(version, MINIMUM_AIFY_ENV_VERSION) >= 0 && compareVersions(version, MINIMUM_AIFY_ENV_VERSION) !== null,
    `the pinned aify-env is ${version}, and this build needs ${MINIMUM_AIFY_ENV_VERSION}: move the pin`);
});

test("the pinned aify-env answers yes to every question the installer asks", () => {
  const questions = Object.keys(ABILITIES);
  assert.ok(questions.includes("--supports-skills-handoff-v1"), `CONTROL: the known question was not found among ${questions}`);
  for (const question of questions) assert.equal(asks(question), 0, `the pinned aify-env does not answer yes to ${question}: move the pin`);
  assert.notEqual(asks("--supports-something-nobody-built"), 0, "CONTROL: a question it does not know is not a yes");
});

test("this checkout and its pinned aify-env pin the same aify-wrapper", () => {
  // The installer renders the channel plugin from this checkout's Wrapper, and the launchers come from Env's. A launcher
  // of another Wrapper can refuse the plugin's text, and then Claude asks about a development channel at every start.
  const pin = (file, read) => read(JSON.parse(fs.readFileSync(path.join(file, "package.json"), "utf8")));
  const ours = pin(STDIO, (pkg) => pkg.dependencies["aify-wrapper"]);
  assert.match(ours, /#[0-9a-f]{40}$/, "CONTROL: the pin was not found");
  assert.equal(pin(ENV, (pkg) => pkg.aifyWrapper), ours, "move the aify-env pin to one that pins this Wrapper, and only then this pin");
});
