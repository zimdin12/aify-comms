# Empty optional fields

Run `node docs/evidence/empty-values-2026-12-20/check.mjs` from the repository root, with the agent variables
(`AIFY_*`, `CLAUDE_*`, `HERDR*`) unset. It calls every bridge tool through the real McpServer, as `server.js`
serves it, against the tool-replies loopback service, which records each request. For each optional field it
starts from every recorded case of that tool that succeeds and calls twice: once with the field left out, once
filled the way a model fills it (`""` for a string or an enum, `0` for a number, `false` for a boolean, `[]` for a
list, `{}` for an object). Both calls must send the same requests and get the same answer. A difference prints the
request keys or the answer that changed. It takes under a minute.

| Tree | Filled fields | Different |
| --- | --- | --- |
| 5587b382, before (`before.txt`) | 80 | 39 |
| this change (`after.txt`) | 78 | 0 |

The before run copies this `check.mjs` into a checkout of 5587b382. Its 39 differences cover every field the
24-row inventory names:
- 7 changed what happened: `steer: false` on both sends, `requireReply: false`, `comms_register description: ""`,
  `comms_compact recentMessages: 0`, `comms_files limit: 0` and `comms_console_input enter: false`.
- 24 were refused, or took a path the service refuses:
  - `comms_spawn forkFrom: ""` took the fork path;
  - the 14 enum fields and `comms_channel_send mention` refused `""`;
  - in native mode `comms_compact` refused 6 handoff fields sent empty;
  - `comms_contracts limit` and `comms_console_tail lines` refused `0`.
- 8 sent `""`, `0` or `{}` where a left-out field sends nothing, such as `inReplyTo: ""`, `note: ""` and
  `envVars: {}`. The service happened to read those as unset.

The bridge now drops `""`, `0`, `[]` and `{}` from optional fields before the SDK validates a call
(`mcp/stdio/empty-optionals.mjs`, installed by `registerAllTools`). It reads which fields are optional from the
schema each tool is served with. `false` is kept as a value. Where `false` meant something, the field changed:

- `comms_send` and `comms_channel_send` no longer take `steer`. `queueIfBusy: true` is the way to wait for the next
  turn. An old caller's `steer: false` is dropped by the schema, so it now steers like any send.
- `requireReply` acts only on `true`. `false` is the same as leaving it out.
- `comms_console_input` takes `typeOnly` (true types without Enter) in place of `enter`. An old caller's
  `enter: false` is dropped, so that input is now submitted.

No field keeps an empty value as an answer. Two empty values lost a meaning they had: `comms_register description: ""`
no longer clears a stored description, and `comms_compact recentMessages: 0` no longer asks for a brief with no
messages. Either is one named exception away if it is needed.

`tools-list.txt` compares the published tools of both trees. Only `steer`, `enter`/`typeOnly` and their wording
changed. `a-model-filled-empty-optional-is-left-out.test.js` checks that `tools/list` is identical with and without
the new step. It holds 14 cases about what reaches the service. Each part of the change was reverted on its own,
and each revert failed a named case: the step itself (6 cases), dropping `false` too, dropping required fields too,
honouring `steer`, sending `requireReply: false`, honouring `enter`, and a server with no validation step. In the
service copy, reverting `requireReply`, `typeOnly` or the steer default each failed the shared tool-replies cases.

Not covered:
- The service's `/mcp/http` copy publishes the same fields but does not yet drop empty values; that is the next
  change.
- `comms_share_file` and `comms_save_file`, the channel's own tools, are not on this server. Their handlers already
  read `""` as left out.
- Values nested inside an object, such as an empty entry inside `envVars`, are passed through as sent.
