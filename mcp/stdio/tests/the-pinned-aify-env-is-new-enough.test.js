// The aify-env this checkout pins must pass what the installer asks of a recorded one: the minimum version and every
// capability question. It fails when the minimum is raised, or a new question is asked, without moving the pin. It
// cannot see a new need that nobody turned into either: MINIMUM_AIFY_ENV_VERSION says to raise it in that change.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { MINIMUM_AIFY_ENV_VERSION, compareVersions } from "../tier-version-check.mjs";

const STDIO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const ENV = path.join(STDIO, "node_modules", "aify-env");
const asks = (question) => spawnSync(process.execPath, [path.join(ENV, "bin", "aify-env-install.mjs"), question], { input: "", timeout: 60_000 }).status;

test("the pinned aify-env meets the minimum version", () => {
  const { version } = JSON.parse(fs.readFileSync(path.join(ENV, "package.json"), "utf8"));
  assert.ok(compareVersions(version, MINIMUM_AIFY_ENV_VERSION) >= 0 && compareVersions(version, MINIMUM_AIFY_ENV_VERSION) !== null,
    `the pinned aify-env is ${version}, and this build needs ${MINIMUM_AIFY_ENV_VERSION}: move the pin`);
});

test("the pinned aify-env answers yes to every question the handoff asks", () => {
  // The questions are read from the script, so a new one is asked here the day it is written.
  const handoff = fs.readFileSync(path.join(STDIO, "..", "..", "scripts", "chain-handoff.sh"), "utf8");
  const questions = [...new Set(handoff.match(/--supports-[a-z0-9-]+/g))];
  assert.ok(questions.includes("--supports-skills-handoff-v1"), `CONTROL: the known question was not found among ${questions}`);
  for (const question of questions) assert.equal(asks(question), 0, `the pinned aify-env does not answer yes to ${question}: move the pin`);
  assert.notEqual(asks("--supports-something-nobody-built"), 0, "CONTROL: a question it does not know is not a yes");
});
