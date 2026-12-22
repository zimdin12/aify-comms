// The `refusals` doctor row: how often the service turned something away since it started, per path and reason (#75).
//
// IT REPORTS AND NEVER FAILS OVER A COUNT. A refusal is usually the right answer, and how many are too many is the
// reader's call. What it must show is a 0 for a path that refused nothing, beside the time the counting began, so that
// a path refusing everything stops looking like an idle one. It is red only when the counts could not be read.

/** PURE. The row over a `/api/v1/refusals` answer, or null when there was none. */
export function refusalsVerdict(answer) {
  if (!Array.isArray(answer?.paths)) return { ok: false, code: "unknown", detail: "the service did not answer /api/v1/refusals" };
  const total = answer.paths.reduce((sum, path) => sum + path.total, 0);
  const says = answer.paths.map(({ path, total: count, reasons }) => {
    const why = Object.entries(reasons).map(([reason, number]) => `${reason} ${number}`).join(", ");
    return `${path} ${count}${why ? ` (${why})` : ""}`;
  });
  return { ok: true, code: total ? "counted" : "none", detail: `since ${answer.since}: ${says.join("; ")}` };
}

/** One read through the doctor's authenticated GET. */
export async function checkRefusals({ get, add }) {
  const { ok, code, detail } = refusalsVerdict(await get("/api/v1/refusals"));
  return add("refusals", ok, code, detail, ok ? "" : "See the `service` row; a service older than this check has no such answer.");
}
