// A model that has nothing for an optional field often sends it anyway, empty: "" for a string or an enum, 0 for a
// number, [] for a list, {} for an object. Every comms tool means "left out" by those, so they are dropped before the
// tool's schema validates the call. Which fields are optional is read from the schema each tool is served with, never
// from a list of names. `false` is a value and is kept. A required field is passed through as sent.

/** True for the values a model sends when it has nothing to say: "", 0, [] and {}. */
export function isEmptyValue(value) {
  if (value === "" || value === 0) return true;
  if (Array.isArray(value)) return value.length === 0;
  return value !== null && typeof value === "object" && Object.getPrototypeOf(value) === Object.prototype
    && Object.keys(value).length === 0;
}

/** `args` without the empty values of the fields named in `optional`. */
export function withoutEmptyOptionals(args, optional) {
  if (!args || typeof args !== "object" || Array.isArray(args)) return args;
  return Object.fromEntries(Object.entries(args).filter(([name, value]) => !(optional.has(name) && isEmptyValue(value))));
}

/** The optional fields of a zod object schema (v4 `optin`, or v3 `isOptional()`). */
export function optionalFieldsOfZod(schema) {
  const shape = schema?._zod?.def?.shape ?? schema?.shape ?? {};
  return new Set(Object.entries(shape)
    .filter(([, field]) => field?._zod ? field._zod.optin === "optional" : field?.isOptional?.() === true)
    .map(([name]) => name));
}

/**
 * Drops empty optional values from every call to `server`'s tools before the SDK validates it. The SDK validates in
 * `validateToolInput(tool, args, name)` and runs the handler on what that returns, so the published schemas are
 * untouched. A server without that step fails here, at start, not quietly at the first call.
 */
export function leaveOutEmptyOptionals(server) {
  const validate = server.validateToolInput;
  if (typeof validate !== "function") throw new Error("this MCP SDK has no validateToolInput step to leave out empty values before");
  server.validateToolInput = function validateWithoutEmptyOptionals(tool, args, name) {
    return validate.call(this, tool, withoutEmptyOptionals(args, optionalFieldsOfZod(tool?.inputSchema)), name);
  };
}
