// How to reach the aify service: where it is, what key opens it, and the call that fails over.
//
// v0.5.4 layer 0 of the server.js decomposition (docs/JS_SERVER_JS_PROOF_PACKET.md). server.js is the live
// MCP bridge and this is its hottest path, so it moved first, smallest, and alone.
//
// WHY THIS POPULATION AND NOT THE 144 LINES THE PACKET PROMISED. The packet scoped layer 0 as the failover
// latch plus its readers. Measuring the move exposed a constraint it had missed: `SERVER_URLS` is BUILT with
// `uniqueServerUrls` at module scope, and `httpCall` reads `SERVER_URLS`. Leaving the constant in server.js
// while moving the function would have made this leaf import upward from the bridge — a cycle. URL
// resolution therefore belongs here too, which is also the more honest subject: not "the latch", but how to
// reach the service at all.
//
// THE LATCH IS THE POINT. `ACTIVE_SERVER_URL` is a multi-URL failover latch with exactly ONE writer, inside
// `httpCall`, advanced only after a request succeeds. Module state in ESM is a per-process singleton, so
// moving it here preserves exactly one instance — that is what makes this a relocation rather than a
// redesign. It must stay one instance: two copies would let the bridge and its callers disagree about which
// server is live, silently.
//
// API_KEY IS NEVER LOGGED, never captured in a fixture, never returned. Naming the binding is the whole
// of what this comment does. It said "env-derived and STAYS that way" until 2026-09-07; it is now env
// first and then the credential the registry names, for the reason written above `API_KEY` itself --
// a standalone claimer has no environment to inherit a key from, and five agents went deaf proving it.
//
// DEPLOYMENT: host code. Nothing here is live until `install.sh` is re-run (sequentially, never in parallel)
// AND every wrapper relaunches. Running bridges keep executing the copy they loaded at boot, so a green
// suite proves the repo, not the fleet. `aify-comms doctor`'s `bridge-current` will read red until the
// relaunch, and that red is accurate.

import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { resolveServiceKeySync } from "aify-env/client/credentials";

// The credential aify-env holds for this service, read the way that daemon stores it. See
// `API_KEY` below for why the environment alone was not enough.
import { keyForEndpoint, sameEndpoint, transportBase } from "./registry-credential.mjs";
import { API_KEY_ENV_NAMES, ENDPOINT_ENV_NAMES, commsBridgeEndpoint } from "./service-env-names.mjs";
export { API_KEY_ENV_NAMES, ENDPOINT_ENV_NAMES };


/**
 * The environment names that carry the key opening that service, in precedence order.
 *
 * SAME ARGUMENT AS `ENDPOINT_ENV_NAMES` below -- named rather than pointed at, because this block had
 * to move above its own reader and a "see above" would then have pointed the wrong way. It was left
 * half-applied for a year. The per-server MCP env block is key-scoped,
 * so a key name this bridge reads but the registry does not declare is INHERITED from whatever
 * launched the runtime -- which for a credential is worse than an endpoint: one service's key reaches
 * another service's bridge and the request is accepted or refused for reasons nobody can see from
 * either side.
 *
 * Five modules typed this precedence out by hand. One list, read here and declared in the registry.
 */

/**
 * The key this process was given, or "" when it was given none.
 *
 * "" IS A REAL ANSWER, not a failure: a service running without `API_KEY` set accepts unauthenticated
 * calls, and every caller must be able to say "I have no key" without inventing one.
 *
 * @param {object} [env] the environment to read; injected so a test need not mutate the real one
 */
export function apiKeyFrom(env = process.env) {
  return legacyExportedKey("http://127.0.0.1", env).value;
}



// Windows + Docker Desktop: `localhost` resolves to IPv6 ::1 first, but
// Docker Desktop's IPv6 port forwarding is unreliable — HTTP requests
// time out silently. Force the IPv4 loopback. Benign on Linux/macOS.
//
// This comment arrived in v0.5.4 from `server.js`, where it had been left behind when the function it
// describes moved here. It had come to sit above `IS_REMOTE`, which is not what it is about — a reader
// would have taken it as an explanation of remote-mode detection. Comments do not follow code unless
// someone moves them.
// Comms explicitly permits an operator-exported key on each configured failover.
// Bind a fresh manual entry with no stored reference to the actual transport.
export function legacyExportedKey(url, env) {
  return resolveServiceKeySync({ endpoint: url, keyEnv: API_KEY_ENV_NAMES },
    { url, env, home: "", mode: "explicit-first" });
}

/**
 * The environment names this bridge reads to find its service, in precedence order.
 *
 * Exported because something outside has to say the same thing and must not say it from memory: the
 * service registry declares which env names carry a service's endpoint, and a runtime's per-server MCP
 * env block is KEY-SCOPED — proven on Claude Code 2.1.236, where a per-server AIFY_SERVER_URL beat an
 * inherited value while an inherited AIFY_COMMS_URL passed through untouched. So a name this bridge
 * reads but the registry does not declare would be INHERITED from whatever launched the runtime,
 * quietly and correctly-looking, until two services disagree about where they point.
 *
 * One list, read here and declared there. Not a regex over this file, and not a second hand-typed copy.
 */


const SERVER_URL = transportBase(commsBridgeEndpoint());

/**
 * The key this process authenticates with: the environment first, then the credential aify-env holds.
 *
 * THE COMMENT ABOVE SAID "ENV-DERIVED AND STAYS THAT WAY" UNTIL 2026-09-07, and this is the change
 * that argues with it rather than quietly contradicting it. Its security claim -- read here, never
 * logged, never captured in a fixture, never returned -- is untouched. What changed is the SOURCE,
 * because environment alone is not reachable by every process that needs a key.
 *
 * WHAT ENV-ONLY COST. A standalone claimer (`nohup node hermes-managed-host.js run <agent>`, from the
 * launcher) inherits `AIFY_SERVER_URL` and no key: no launcher exports one and the wrapper template
 * has no placeholder for it. Once the service enforced `API_KEY`, every 30-second liveness beat came
 * back 401 and was swallowed, so five hermes agents read `online` while claiming nothing.
 *
 * AND FIXING ONLY `aify-http.mjs` FIXED HALF OF IT. That module resolves its own `AIFY_API_KEY`,
 * while `server.js`, `claude-channel.js`, `hermes-channel.js`, `hermes-managed-host.js`,
 * `notify-check.js` and `runtimes-codex.js` all import `API_KEY` from HERE. The delivery loops
 * recovered and the MCP tools kept returning 401 -- reported by the reviewer as "native comms_send
 * returned HTTP401 twice this turn, despite incoming delivery working". Two spellings of one fact,
 * which is this repo's most familiar defect; there is now one.
 *
 * THE REGISTRY IS THE SAFER SOURCE, on this file's own argument. The paragraph above warns that a key
 * name this bridge reads but the registry does not declare is INHERITED from whatever launched the
 * runtime, so "one service's key reaches another service's bridge". A credential the registry NAMES
 * for this service is the opposite of that: scoped by declaration rather than by inheritance.
 *
 * Environment still wins, so an operator or a test can override without touching the store, and a
 * host with no registry behaves exactly as before. A miss is re-read, and a 401 invalidates the cache.
 */
/**
 * The key for each destination, resolved the one way every bridge component must use.
 *
 * An EXPORTED key is the operator's explicit choice and applies wherever they pointed the process.
 * Otherwise the credential aify-env holds opens ONLY the endpoint the registry names for it. The
 * claude channel sidecar and the notify hook resolved from the environment alone until 0.7.0 (B5),
 * so a host that turned API_KEY on after install got MCP tools that authenticated and a wake path
 * that 401ed in silence. They call this after loading their settings env, which is why it takes
 * `env` rather than reading the module-level value below.
 */
export function destinationKeyResolver(serverUrl, {
  env = process.env, readFile = (f) => readFileSync(f), joinPath = join, homeDir = homedir(),
  onDiagnostic = (message) => console.error(message), ...rest
} = {}) {
  let store = null;
  let lastReason = "";
  return (url, { refresh = false } = {}) => {
    const exported = legacyExportedKey(url, env);
    if (exported.state !== "absent") return exported.value;
    if (refresh || !store?.key) {
      store = keyForEndpoint({ env, readFile, join: joinPath, homeDir, endpoint: serverUrl, ...rest,
        onRefusal: (reason) => {
          if (serverUrl && reason !== lastReason) {
            onDiagnostic(reason === "no_stored_key"
              ? "[aify-comms] this host has no stored key for the service; it needs one only if the service sets API_KEY"
              : `[aify-comms] credential unavailable: ${reason}; will re-resolve`);
          }
          lastReason = reason;
        },
      });
      if (store.key) lastReason = "";
    }
    return sameEndpoint(store.endpoint, url) ? store.key : "";
  };
}

const KEY_FOR_URL = destinationKeyResolver(SERVER_URL);

/**
 * The key authorised for ONE destination.
 *
 * PER-DESTINATION, NOT PER-PROCESS, and that distinction is the whole of finding R2's second half.
 * Binding the credential once to `SERVER_URL` was not enough: `httpCall` FAILS OVER across
 * `SERVER_URLS`, and the header was attached before that loop -- so a matching primary returning 503
 * sent the registry's credential on to the next destination in the list. Review reproduced a foreign
 * receiver getting the key that way. Configuring a fallback is not authority to reuse a credential
 * there; the registry names one endpoint, and that is the only one it opens.
 *
 * An environment key is different in kind: the operator exported it, which is a choice about their
 * own configuration, so it travels wherever they pointed this process.
 */
export function keyForUrl(url, opts) {
  const key = KEY_FOR_URL(url, opts);
  if (sameEndpoint(SERVER_URL, url)) API_KEY = key;
  return key;
}

//: What this process sends to its PRIMARY endpoint. Exported for the callers bound to `SERVER_URL`;
//: anything iterating destinations must ask `keyForUrl` per destination instead.
let API_KEY = KEY_FOR_URL(SERVER_URL);

// Whether a service URL is configured. Without one every tool call fails (local mode was deleted in 0.9.11).
//
// Declared in `server.js` until v0.5.4, where it was one line — `!!SERVER_URL` — reading a value this
// module already owned, and read from 55 places. That made it look like a dependency of whatever tool
// group was being extracted at the time; it is not. It is a property OF the endpoint, and its owner is
// the module that resolves the endpoint.
const IS_REMOTE = !!SERVER_URL;

function defaultFallbackServerUrls(primary) {
  const match = /^(https?):\/\/(localhost|127\.0\.0\.1)(:\d+)?(?:\/|$)/i.exec(String(primary || ""));
  if (!match) return [];
  // Loopback only, and the SAME PORT: the other spelling of the address the operator chose. It once
  // added host.docker.internal and a hardcoded LAN IP, which failed a local bridge over to a shared
  // server; and until 0.7.0 it added :8800 for a loopback primary on ANY port, so a refused
  // connection to a second service or a test instance moved the bridge to the live one on :8800 and
  // latched there (v0.7, B9). Set AIFY_SERVER_FALLBACK_URLS / CLAUDE_MCP_FALLBACK_URLS to opt into
  // any other fallback explicitly.
  const [, scheme, , port = ""] = match;
  return [`${scheme}://127.0.0.1${port}`, `${scheme}://localhost${port}`];
}

function splitServerUrls(value) {
  return String(value || "")
    .split(/[,\s]+/)
    .map(item => transportBase(item.trim().replace(/\/+$/, "")))
    .filter(Boolean);
}

function uniqueServerUrls(urls) {
  const seen = new Set();
  const result = [];
  for (const url of urls) {
    if (!url || seen.has(url)) continue;
    seen.add(url);
    result.push(url);
  }
  return result;
}

const SERVER_URLS = uniqueServerUrls([
  SERVER_URL,
  ...splitServerUrls(process.env.CLAUDE_MCP_FALLBACK_URLS || process.env.AIFY_SERVER_FALLBACK_URLS || ""),
  ...defaultFallbackServerUrls(SERVER_URL),
]);

let ACTIVE_SERVER_URL = SERVER_URLS[0] || "";

const HTTP_RETRY_ATTEMPTS = 3;

const HTTP_RETRY_BASE_MS = 250;

const HTTP_TIMEOUT_MS = Math.max(1000, Number(process.env.AIFY_HTTP_TIMEOUT_MS || 20000));
// Characters of an error body a tool reports, in both copies (service/sse/api_client.py).
export const ERROR_BODY_LIMIT = 300;

const RETRIABLE_POST_PATHS = new Set([
  "/agents",              // INSERT OR REPLACE — idempotent
  "/channels/join",       // channel join is idempotent (SKIP suffix match below)
]);

function isRetriableRequest(method, endpoint, body = null) {
  const m = String(method || "").toUpperCase();
  if (m === "GET" || m === "PATCH" || m === "DELETE") return true;
  if (m !== "POST") return false;
  const path = String(endpoint || "");
  if (RETRIABLE_POST_PATHS.has(path)) return true;
  // Per-agent heartbeat and per-channel join are idempotent but have
  // dynamic path segments, so match by suffix.
  if (/^\/agents\/[^/]+\/heartbeat$/.test(path)) return true;
  if (path === "/environments/heartbeat") return true;
  if (/^\/channels\/[^/]+\/join$/.test(path)) return true;
  // /messages/send is idempotent ONLY when the body carries a clientNonce (#240):
  // the server collapses a retry to the original message. A nonce-less send is NOT
  // retriable (it would double-send), so gate on the nonce actually being present.
  if (path === "/messages/send" && body && typeof body === "object" && String(body.clientNonce || "").trim()) return true;
  return false;
}

function isTransientHttpError(error) {
  if (!error) return false;
  const name = String(error.name || "");
  const code = String(error.code || "");
  const message = String(error.message || "");
  if (name === "AbortError" || name === "TimeoutError") return true;
  if (/ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|EPIPE|socket hang up|fetch failed|network/i.test(code + " " + message)) {
    return true;
  }
  return false;
}

/** What every comms call without a service URL answers: local mode, which used to serve it, was deleted in 0.9.11. */
export const NO_SERVICE_URL = "no aify-comms service URL is configured (AIFY_SERVER_URL); re-run install.sh with the service's endpoint";

async function httpCall(method, endpoint, body = null, opts = {}) {
  // opts.timeoutMs overrides the default per-attempt abort timeout. Long-poll claim
  // calls pass a value larger than the server's max hold so the bridge does NOT abort
  // (and trip its failure counter) while the server is legitimately holding the request.
  // With no URL the loop below never runs and the call would reject with `undefined`.
  if (!IS_REMOTE) throw new Error(NO_SERVICE_URL);
  const callTimeoutMs = Math.max(1, Number(opts.timeoutMs) || HTTP_TIMEOUT_MS);
  const baseOptions = { method, headers: {} };
  // NO CREDENTIAL HERE. It is attached per destination inside the loop below, because this request
  // may fail over to a URL the registry never authorised its key for (R2).
  if (body) {
    baseOptions.headers["Content-Type"] = "application/json";
    baseOptions.body = JSON.stringify(body);
  }
  const retriable = isRetriableRequest(method, endpoint, body);
  const maxAttempts = retriable ? HTTP_RETRY_ATTEMPTS : 1;
  let lastError;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const urls = uniqueServerUrls([ACTIVE_SERVER_URL, ...SERVER_URLS]);
    for (const baseUrl of urls) {
      const url = `${baseUrl}/api/v1${endpoint}`;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), callTimeoutMs);
      try {
        const headers = { ...baseOptions.headers };
        // The raw localhost fallback may use a different IP stack. Preserve the
        // attempt, but only explicit comms failover keys may cross that boundary.
        const usesCanonicalBase = baseUrl === transportBase(baseUrl);
        const keyHere = usesCanonicalBase ? keyForUrl(baseUrl) : legacyExportedKey(baseUrl, process.env).value;
        if (keyHere) headers["X-API-Key"] = keyHere;
        const options = { ...baseOptions, headers, signal: controller.signal };
        // NEVER FOLLOWED, and this is a credential boundary rather than a nicety. `fetch` follows
        // redirects by DEFAULT and re-sends the request headers, so a service answering 302 --
        // compromised, misconfigured, or simply a proxy somebody put in front of it -- collects
        // `X-API-Key` from a client that was authorised to send it somewhere else entirely.
        // Review reproduced exactly that against a synthetic receiver, on BOTH http clients,
        // AFTER I had fixed only the doctor's probes. A 3xx now arrives intact and fails `res.ok`
        // like any other non-2xx, which is the honest answer: a redirect is not an API response.
        const res = await fetch(url, { ...options, redirect: "manual" });
        if (!res.ok) {
          if (res.status === 401 && usesCanonicalBase) {
            keyForUrl(baseUrl, { refresh: true });
          }
          const text = await res.text();
          // Cut short: an agent reads this, and a proxy's error page would push its answer out of context.
          const err = new Error(`HTTP ${res.status}: ${text.slice(0, ERROR_BODY_LIMIT)}`);
          err.status = res.status;
          err.serverUrl = baseUrl;
          // 5xx is retriable as a transient server blip, but only on safe
          // methods. 4xx is a real error — never retry.
          if (!(retriable && res.status >= 500 && res.status < 600 && attempt < maxAttempts)) {
            throw err;
          }
          lastError = err;
          continue;
        }
        ACTIVE_SERVER_URL = baseUrl;
        return res.json();
      } catch (error) {
        if (error?.name === "AbortError") {
          const timeoutError = new Error(`HTTP ${method} ${endpoint} timed out after ${callTimeoutMs}ms`);
          timeoutError.name = "TimeoutError";
          timeoutError.serverUrl = baseUrl;
          lastError = timeoutError;
        } else {
          error.serverUrl = error.serverUrl || baseUrl;
          lastError = error;
        }
        if (error?.status === 401 || !isTransientHttpError(error) || !retriable) throw lastError;
      } finally {
        clearTimeout(timeout);
      }
    }
    if (attempt >= maxAttempts) throw lastError;
    await new Promise((r) => setTimeout(r, HTTP_RETRY_BASE_MS * 2 ** (attempt - 1)));
  }
  throw lastError || new Error("httpCall exhausted retries without error");
}


/**
 * The URL the last successful request used. READ-ONLY ACCESSOR, deliberately.
 *
 * `noteControlClaimFailure` and `noteSpawnClaimFailure` log which server a claim failed against. They are
 * claim/spawn bookkeeping, not HTTP ownership — `noteSpawnClaimFailure` also drives spawn-loop counters —
 * so the reviewer ruled they stay in server.js and read the latch through this rather than move here.
 *
 * That is a DECLARED SUBSTITUTION, not a byte-identical relocation: those two helpers now call
 * `activeServerUrl()` where they read `ACTIVE_SERVER_URL`. Same value, one owner, no second latch.
 */
export function activeServerUrl() {
  return ACTIVE_SERVER_URL;
}


export { API_KEY, IS_REMOTE, SERVER_URL, SERVER_URLS, transportBase as coerceLoopbackToIPv4, uniqueServerUrls, httpCall,
         // splitServerUrls / defaultFallbackServerUrls joined the surface in v0.5.4, when three other
         // modules stopped declaring their own copies of these helpers.
         splitServerUrls, defaultFallbackServerUrls,
         isRetriableRequest, isTransientHttpError, HTTP_TIMEOUT_MS, HTTP_RETRY_ATTEMPTS,
         HTTP_RETRY_BASE_MS, RETRIABLE_POST_PATHS };

// How a failed call to the service is REPORTED, which is a property of the endpoint rather than of whoever
// made the call. A transient failure — the service restarting, a connection reset — is expected operation
// and says which URL it was talking to and that it will retry; anything else is a real error and is logged
// as one. It joins this module because all three things it consults (`isTransientHttpError`,
// `activeServerUrl`, `SERVER_URL`) are defined here, and because a caller that logged a transient failure as
// an error would make an ordinary restart look like a fault.
export function logTransientOrError(prefix, error) {
  if (isTransientHttpError(error)) {
    const target = error?.serverUrl || activeServerUrl() || SERVER_URL;
    console.error(`${prefix}: transient HTTP error against ${target}: ${error?.message || String(error)}; retrying`);
    return;
  }
  console.error(`${prefix}:`, error);
}
