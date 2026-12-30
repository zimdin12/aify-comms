// Comms bridge-owned sender state, outside the installed stdio tree and Env's daemon files.
// A native end is immutable. A successor channel can send it verbatim, but only Env settles it.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";

const INSTANCE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const key = (...parts) => createHash("sha256").update(JSON.stringify(parts)).digest("hex");
const lifetimeKey = ({ instance, lifetime }) => key(instance, lifetime);

export function validTurnInstance(instance) {
  return typeof instance === "string" && INSTANCE.test(instance);
}

export function validTurnAddress(event) {
  return typeof event?.agentId === "string" && Boolean(event.agentId) && event.agentId.trim() === event.agentId
    && validTurnInstance(event.instance)
    && typeof event.lifetime === "string" && UUID.test(event.lifetime);
}

export function validTurnIdentity(event) {
  return validTurnAddress(event) && Number.isSafeInteger(event.firedAtUs) && event.firedAtUs > 0;
}

function isNativeEnd(event) {
  if (!validTurnIdentity(event) || event.kind !== 'turn-end') return false;
  if (!Object.hasOwn(event, 'failure')) return Object.keys(event).length === 5;
  return Object.keys(event).length === 6 && typeof event.failure === 'string' && event.failure.length <= 1024;
}

function syncDirectory(dir) {
  if (process.platform === "win32") return; // Node cannot sync directory handles on Windows.
  const fd = fs.openSync(dir, "r");
  try { fs.fsyncSync(fd); } finally { fs.closeSync(fd); }
}

function directory(parent, name, create) {
  const dir = path.join(parent, name);
  if (create) {
    try { fs.mkdirSync(dir, { mode: 0o700 }); }
    catch (error) { if (error.code !== "EEXIST") throw error; }
    syncDirectory(parent);
  }
  if (!fs.lstatSync(dir).isDirectory()) throw new Error("not an outbox directory");
  return dir;
}

function publish(dir, event) {
  const base = path.join(dir, randomUUID());
  const temp = `${base}.tmp`;
  const target = `${base}.json`;
  const fd = fs.openSync(temp, "wx", 0o600);
  try {
    try { fs.writeFileSync(fd, JSON.stringify(event)); fs.fsyncSync(fd); }
    finally { fs.closeSync(fd); }
    fs.renameSync(temp, target);
    syncDirectory(dir);
    return target;
  } catch (error) {
    try { fs.unlinkSync(temp); } catch { /* leave unpublished files unsendable */ }
    throw error;
  }
}

export class ClaudeTurnOutbox {
  #busy = false;
  #outcomes = new Map();
  #reportedErrors = new Set();

  constructor(env = process.env, { scope = "turn-outbox", accepts = isNativeEnd } = {}) {
    this.scope = scope;
    this.accepts = accepts;
    this.home = (process.platform === "win32" ? env.USERPROFILE : env.HOME) || os.homedir();
  }

  #agentDirectory(agentId, create) {
    return [".aify-comms", this.scope, key(agentId)].reduce((dir, name) => directory(dir, name, create), this.home);
  }

  remember(event) {
    if (!this.accepts(event)) return null;
    try { return publish(directory(this.#agentDirectory(event.agentId, true), lifetimeKey(event), true), event); }
    catch { return null; } // A disk failure must not suppress the immediate post.
  }

  retire(file) {
    try { fs.unlinkSync(file); return true; }
    catch (error) { return error.code === "ENOENT"; }
  }

  #reportDrainError(error, report) {
    if (error?.code === "ENOENT") return;
    const message = error instanceof SyntaxError ? "invalid JSON in a published record" : error?.message ?? String(error);
    if (this.#reportedErrors.has(message)) return;
    this.#reportedErrors.add(message);
    report(`[aify-channel] turn outbox drain error: ${JSON.stringify(message)}`);
  }

  *#records(agentId, report) {
    const root = this.#agentDirectory(agentId, false);
    for (const life of fs.readdirSync(root, { withFileTypes: true })) {
      if (!life.isDirectory() || !/^[0-9a-f]{64}$/.test(life.name)) continue;
      const dir = path.join(root, life.name);
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (!entry.isFile() || !entry.name.endsWith(".json") || !UUID.test(entry.name.slice(0, -5))) continue;
        const file = path.join(dir, entry.name);
        let event;
        try { event = JSON.parse(fs.readFileSync(file, "utf8")); }
        catch (error) { this.#reportDrainError(error, report); continue; }
        if (this.accepts(event) && event.agentId === agentId && lifetimeKey(event) === life.name) yield { file, event };
      }
    }
  }

  async drain(agentId, post, report = console.error) {
    if (this.#busy || !agentId) return;
    this.#busy = true;
    const pending = new Map();
    try {
      for (const { file, event } of this.#records(agentId, report)) {
        const { outcome, reason } = await post(event);
        const terminal = outcome === "applied" || outcome === "obsolete";
        const retired = terminal && this.retire(file);
        const status = terminal && !retired ? `retire-failed:${reason}` : `${outcome}:${reason}`;
        if (this.#outcomes.get(file) !== status) {
          report(`[aify-channel] turn outbox ${status} ${JSON.stringify({ agentId, lifetime: event.lifetime, kind: event.kind })}`);
        }
        if (!retired) pending.set(file, status);
      }
      this.#outcomes = pending;
    } catch (error) {
      if (error?.code === "ENOENT") this.#outcomes = pending;
      else this.#reportDrainError(error, report);
    } finally { this.#busy = false; }
  }
}
