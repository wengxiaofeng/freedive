# Freefall protocol

`freefall-protocol.v1.json` is the client-brain wire contract as JSON Schema
(draft 2020-12). One WebSocket per session at `ws://127.0.0.1:8765/v1/session`.
Each text frame is one JSON envelope `{type, id, session, ts, data}` and
validates against the schema; binary frames carry media with a 13-byte header
(`x-media`).

## What the file holds

- `$defs/Envelope`: the envelope, the list of event types, and which `data`
  schema each type uses. Brain frames always carry `id`, `session` and `ts`.
- One `$defs` entry per payload, with `x-events` (the event names that use it),
  `x-direction` (`client-to-brain` or `brain-to-client`), `x-swift` (the
  Swift type) and `examples`.
- `x-media`, `x-modes` (`dry-run` is the default), `x-capabilities`,
  `x-client-errors` and `x-observed-via`: the enumerations clients share.
- `x-draw`: drawing on screen (shapes, ink, the answer card): the lines, options,
  limits and user controls. The macOS client implements it; Windows and Linux
  are marked TODO there and do not send the `draw` capability yet.

Unknown fields are rejected (`additionalProperties: false`), so a field added
on one side and not here fails the tests.

## Who checks it

| Implementation | Test |
|---|---|
| Python brain | `tests/test_protocol_spec.py`: the events the brain receives and emits match the spec, emitted keyword fields are known, every frame of a fake dry-run session validates, the media header and modes match |
| Swift client | `tests/test_protocol_spec.py` reads `Protocol.swift` (events, fields, JSON types, what may be null); `ProtocolSpecTests.swift` decodes every example into the Swift types |
| Rust clients | `clients/core/tests/spec.rs`: events, media header, modes, client payload keys, brain examples parse |
| Rust brain | `clients/protocol/tests/spec.rs`: every client example decodes for each of its events, every payload accepts all of its schema's properties and rejects unknown ones |

`make test-protocol` runs all four.

## Changing the protocol

1. Edit the schema first, with an example for any new payload.
2. Update the brain, the Swift client and `clients/protocol/src/` (`lib.rs`
   for the clients, `brain.rs` for what the brain receives).
3. `make test-protocol`. A new optional field keeps v1; removing or renaming a
   field, or changing what a field means, needs v2 at a new path.

## Rules every client keeps

- Dry-run is the default mode: plan every event, post nothing.
- Guide mode never acts: the client itself refuses every input-posting line
  (click, press, type, element lines) in a guide session, whatever the brain sends.
- `session.create.platform` (`macos`, `windows`, `linux`; absent: the brain
  assumes its own OS) tells the brain which keyboard to plan for: ctrl
  shortcuts on Windows and Linux, where `cmd` is the Windows or Super key.
- Full-screen capture is the default; Private mode binds to one app instance
  (pid plus start time) and fails closed (no window, no frame; a foreign frame
  or a reused pid stops capture for good).
- Accessibility reads only the bound target. Secure text fields and everything
  under them are never read or listed. Another app's name never goes to the
  brain (`client.state.frontmost_app` is the target's name or null).
- Esc twice stops everything (`computer.input.nack` with scope `escape`). A client
  that draws clears its drawings on one Esc and says so (`draw.event` cleared).
- Drawings never post input and are never drawn over a password field.
- A client without UI denies every `confirm.request`.
- The brain listens on loopback only unless the user opts into a remote brain.

## Selecting a named background tab

`ax.tab` extends `ax.query` in background mode. The client searches only the
bound app when sharing one app. For display sharing it checks native tab
strips of visible apps on that display, with an unobscured tab centre.
The client must opt in for the
session. Only a direct local user request can start this exchange.
Ordinary queries, element tables and clicks keep their
existing meaning. A brain must never send tab fields to a client that did
not advertise `ax.tab`.

For a standalone tab lookup, omit both `app` and `open_cmd_id`. A lookup
following an `open` command also requires the `ax.tab.open` capability.
Provide the original application name in `app` and that command's `cmd_id`
in `open_cmd_id`. The client must verify both against the preceding successful
open and restrict the lookup to that app. Reject missing, null or mismatched
bindings. Never retry a bound request as a standalone lookup or an ordinary
AX read. Ordinary queries can still provide `app` without any tab fields.

1. Send `ax.query` with `tab_label`, the current `frame_seq` and a fresh
   `query_id` made from `ax_` and a random UUID. The lookup performs no input.
2. Echo the ID in `ax.result`. For one match, return the requested frame's
   `frame: [width, height]` and just that tab in `elements` with
   `role: "AXTab"`, `label`, and `x, y, w, h` entirely inside those pixel
   bounds. An unselected tab has `tab_status: "found"` and
   `value: "0"`. An already selected tab has `tab_status: "selected"` and
   `value: "1"`. For `missing`, `ambiguous` or `unavailable`, send `elements: []`.
3. Only `found` can lead to a command. Send one background `click X Y` with
   `tab_query_id` set to the lookup's ID. The command's `frame_seq` must
   reference the same frame or a newer one with the same pixel mapping. Use
   `X = x + w // 2` and `Y = y + h // 2`. If present, `target.x` and
   `target.y` must equal those coordinates. The client checks the single-use
   ID, target, frame, tab and exact centre again before acting through AX.
   Never post a mouse event for this command.
4. Acknowledge success with `ok: true`, `observed.via: "ax-tab"` and `observed.tab_selected: "1"`
   only after AX confirms selection. Stop on an uncertain result. Never
   retry automatically or convert the command into a plain click.

## Checking menu shortcuts on macOS

Before planning the first action in an app, a brain can ask a client
advertising `ax.shortcuts` to look up its current target's menu bindings.
Send `ax.query` with a fresh `query_id`, `shortcuts: true` and the current
`frame_seq`. Omit `app`, `tab_label` and `open_cmd_id`. Reject malformed
queries, including false or null, without falling back to a general AX
query. The lookup performs no input and cannot select another app.

Return `ax.result` with the same `query_id`, `elements: []` and a
`shortcuts` object mapping at most 128 key combinations to localized
static command titles. Use an empty object if unavailable. Include no
other fields. Filter locally before sending. Never return recent files,
bookmarks, dynamic menu entries or document and window names. Each title
follows the same rules as `shortcut_title` below.

For example, TextEdit can report the following binding.

```json
{"query_id": "ax_3", "elements": [], "shortcuts": {"cmd+s": "保存", "cmd+shift+g": "查找上一个"}}
```

The lookup is a planning hint. Focus or enabled commands may change.
The Mac client may reuse filtered hints within a task after checking the
process instance, keyboard layout, window, focus, menu bar and overlays.
Each query still needs a fresh frame and the usual input and sharing checks.
An `ax.result` therefore counts a reply, not necessarily a full menu scan.
The client must independently verify the requested chord at execution time,
including conflicts with other bindings.
Only send `WireCommand.shortcut_title` to a macOS client advertising
`ax.shortcut`. For a planned menu shortcut, send `press KEY+KEY` with
the expected localized menu title, the command's own `frame_seq` and
`mode` set to `background` or `drive`. The title is a single line of
1–100 Unicode scalar values without control characters or surrounding
whitespace. Omit `target`, `image`, `element`, `ax_only`, `tab_query_id`
and `browser`. Ordinary commands omit `shortcut_title`.

The client checks the current target application and focus, the menu
item's title and enabled state, and its key and modifiers immediately
before posting. Keep the full menu local. The title only constrains the
key press and grants no permission to invoke a menu item directly.
Reject malformed bindings, including explicit null. If the shortcut
cannot be verified, report `shortcut_unavailable` without sending any
keys. Never strip the binding and retry. The planner can use a visible
control instead. Successful dispatch still requires checking the
resulting screen before relying on a change of focus.

## Background browser navigation

Only send `WireCommand.browser` to a client advertising `browser.navigate`
for a direct local user request. Each command needs `mode: "background"`
and its own `frame_seq`. Omit `target`, `image`, `element`, `ax_only`,
`shortcut_title` and `tab_query_id`. The client must reject an invalid or unsupported binding,
including explicit null, without executing any ordinary open or keypress.

`browser.name` selects `chrome`, `safari`, `edge`, `firefox`, `brave` or the
system `default`. A successful result echoes the command ID with `ok: true`
and the following fields in `observed`.

| Command | Binding | `via` | `browser` | `open` |
|---|---|---|---|---|
| `open "浏览器"` | `default` | `workspace` | `app` | `app` |
| Open a quoted HTTP(S) URL | Any supported name | `workspace` | `url` | `url` |
| `press control+tab` or `press control+shift+tab` | Named browser | `pid-events` | `switched` | Omit |
| `press cmd+r` | Same named browser and `after` | `pid-events` | `refresh_sent` | Omit |

For `url`, verify the destination locally without returning the address.
Content may still be loading. Send `switched` only after AX confirms the
selected tab changed. Only a refresh may carry `browser.after`, which must
match the preceding verified switch's `cmd_id`. Recheck the selected tab
before posting the refresh. `refresh_sent` only confirms dispatch to that
same tab. Stop on uncertainty and never retry automatically.

## Corrections and voice recordings

For a running, user-started Codex task, a new user request can revise the
current plan. A standalone stop ends it. Replayed titles and routine runs
do not steer a plan. Clients can attach `expected_task_id` to
`input.text.append` and `input.audio.end`. Use the task ID when input began,
or the empty string when idle. The brain discards mismatches. Older clients
can omit the field.

Use a fresh `recording_id` (1 to 64 characters) on each `input.audio.end`.
The brain echoes it on a corresponding `error` with `speech_fallback`.
Only transcribe the matching recording. Send its original task ID and echo
the error's `recording_id` on the resulting `input.text.append` with
`spoken: true`. A recording that supplied an ID requires the same ID
on its single-use reply. Discard late results after a typed correction,
another recording, a stop or a task change.
The optional `pointer` records the position when talk was released.

During a user-started Codex plan, the Mac client freezes queued input on
talk key-down. A queued action that became stale receives a command result
with `ok: false` and `error: "stale_target"`. Releases still run. The brain
pauses on the first audio chunk and waits for the transcript or cancellation
before sending more input. Each overlapping recording owns its own pause.

## Action results and task completion

With the local safety checker, the acting planner uses the command results
and a fresh post-action frame to judge completion. A `done` emitted alongside
an action cannot confirm its effect. The next planning turn can use the
updated screen without repeating the action.

For automatic history selection the brain keeps up to 20 masked frames
within 4 MiB per task. It favors distinct views over near duplicates at
eviction. After reserving explicit references, it prefers views that differ
most from the current frame and those already selected. Up to four historical
previews precede the current frame in time order. Only the current frame
supplies action coordinates and element IDs.

## Local color conditions on macOS

During a regular planning task, a Mac client advertising `watch.color` can
receive a single `watch_until` line alone in `computer.commands`. This requires
a verified local brain, Background mode, app capture with a bound target,
password manager masking and Live off. The planner supplies a condition,
never executable code. The user-facing `/watch` flow below stays read-only.

```text
watch_until {"condition":{"type":"color_ratio","color":"#0066FF","min_ratio":0.6,"region":[0.1,0.1,0.8,0.8]},"start_action":"play","on_match":"pause","timeout_ms":30000}
```

Limit the line to 1024 printable ASCII bytes. Reject unknown and duplicate
fields. Use `#RRGGBB`, a `min_ratio` from 0.01 to 1 and optional integer
`tolerance` from 0 to 60 (default 20, hue degrees for chromatic colors).
The optional normalized `[x,y,width,height]` must fit inside the shared
image and defaults to the whole image. Integer `timeout_ms` ranges from
500 to 60000, capped by the remaining task deadline.

For observation use `on_match: "notify"` with `start_action: "none"`
(the default). Only user-authorized media tasks may use `on_match: "pause"`
and optionally `start_action: "play"`. Check the initial frame before playing.
Media control requires Accessibility and may require Automation permission.
Sample only masked frames of the bound process and window. Skip composite
frames without extending the deadline. Cancel on loss of target or change
of mapping. A `watch.cancel` event revokes only the matching `cmd_id`.

Wait for one command result without replanning on motion. Require `ok: true`
and `observed.watch` equal to `matched` for notification or `paused` for a
verified pause. Expiry returns `watch_timeout`. Cancellation and expiry do
not reverse playback that already started.

## Read-only screen checks

A request beginning with `/watch`, `/观察` or `持续观察` starts a one-shot
watch. Clients receive `computer.label.updated` with label `Watching`, then
one `say` on a match. The existing task limits and stop mechanism apply.
Watch checks never send `computer.commands`. With Codex, each check runs
in a separate read-only thread.
The planner's `recall SEQ` request is local to the brain and cannot be
submitted as a client action.

An optional `[x,y,width,height]` after the watch prefix selects a rectangle
in screenshot pixels. The brain sends only that crop to the observer. A change
in display mapping ends a region watch. The client still shares masked
screenshots with the brain.

On the local owner's connection a user may append `=> follow-up` to a
condition. The brain keeps this suffix out of the observer request. A match
queues a proposal for the owner. No model reply can supply a follow-up.
Clients advertising `watch.review` receive two transient entries in
`task.updated.notes` on the queued proposal, `[watch-followup]` and a redacted
preview. Show these only for approval and strip them before persisting any
history. Confirm using `input.text.append` with `/continue ID`, or dismiss with
`/dismiss ID`. Proposals expire on disconnect. The confirmed task still uses
the usual input safety checks.

## Saved routines

A client that owns local routines advertises `routines` in `session.create`.
Wait for `session.created.routines == true` before sending `routines.set`.
That message replaces the named plans in this session only. An empty list
clears them. Registration never starts a task or reads another client's files.

In Private mode, the last `task.updated` for a successful, user-started
planner task can include a `routine` candidate. Offer it for review before
saving. A done status alone is insufficient. Each step names a role and
label, or explicitly returns control to the planner. A search step references
a one-based word in the original request. No element numbers, coordinates,
field values or raw typing commands belong in a routine. A single left click
can become a press on the named element under it. For other gestures the
element, when known, is only a hint for the planner.

The user can type or say `run <name>` in the same target app. An explicit Run
button sets `input.text.append.routine_only` to reject a missing routine
instead of treating the stale name as a new request. A unique,
enabled target in the current table goes through normal safety checks,
confirmation and client acknowledgment. An unresolved step passes the
original request and progress to the configured planner. A denial, a stop
or an uncertain acknowledgment ends the run. Guide never acts. Clients
without this capability keep the ordinary task flow.
