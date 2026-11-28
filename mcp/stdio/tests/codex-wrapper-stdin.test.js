import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { renderWrapper } from "./wrapper-harness.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
// REPOINTED 2026-08-19 (v0.6 Phase 2): read install.sh's SOURCE until the codex-aify body moved into
// wrappers/codex-aify.sh.in. Reads the RENDERED wrapper now — the artifact an operator installs.
const installScript = readFileSync(join(renderWrapper("codex"), "codex-aify"), "utf8");

assert.match(
  installScript,
  /setsid "\$_codex_app_command" "\$\{CODEX_PERMISSION_FLAGS\[@\]\}" (?:"\$\{CODEX_HERDR_HOOKS\[@\]\}" )?(?:"\$\{CODEX_APP_SERVER_CONFIG\[@\]\}" )?app-server --listen "\$APP_SERVER_URL" "\$\{CODEX_APP_SERVER_AUTH\[@\]\}" <\/dev\/null >>"\$LOG_FILE" 2>&1 &/,
  "codex-aify must not leave the background app-server attached to terminal stdin",
);

assert.match(
  installScript,
  /run_codex_foreground --remote "\$APP_SERVER_URL" --remote-auth-token-env AIFY_CODEX_APP_SERVER_TOKEN "\$\{CODEX_PERMISSION_FLAGS\[@\]\}" "\$\{CODEX_ARGS\[@\]\}"/,
  "codex-aify must run the foreground Codex TUI through the wrapper helper",
);

assert.match(
  installScript,
  /codex "\$@"/,
  "codex-aify must keep the visible Codex TUI in the foreground so stdin stays a terminal",
);

assert.doesNotMatch(
  installScript,
  /codex "\$@" &/,
  "codex-aify must not background the visible Codex TUI; bash detaches stdin for async jobs",
);

// The bypass being ON by default, and --safe removing it, is proven by running the launcher in
// aify-wrapper's own tests. What only the text can show is the full list of opt-out spellings.
assert.match(
  installScript,
  /--safe\|--no-auto\|--no-dangerous-permissions/,
  "codex-aify should expose an explicit safe-mode opt-out",
);

console.log("codex-wrapper-stdin.test.js: all assertions passed");
