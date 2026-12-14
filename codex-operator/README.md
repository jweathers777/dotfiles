# Unattended computations

This is maintained operator source for all projects. It restores the MSH-161
notifier from mShogi commit d84af1a64ad076dc415bc7f938cf72fe8e0b8a94 (11 November
2026). The original four tests remain; the service reuses its process-group
cleanup. Do not move these files into task evidence or delete them when a task
closes. CI runs both test files on every push, including file deletions.

## Install and use

On macOS, run `python3 codex-operator/install.py` from this dotfiles checkout.
The installer refuses active jobs/deliveries and unrelated global instruction
files. It copies source and tests to `~/.local/share/codex-operator`, links
`~/.local/bin/codex-computation` and `~/.codex/AGENTS.md`, and installs the user
LaunchAgent `com.johnweathers.codex-computations`. It does not depend on a
worktree after installation. Keep the installation current after source changes.
Do not reinstall from the installed copy. macOS login starts the service.

From a Codex chat, whose environment supplies its UUID:

```sh
~/.local/bin/codex-computation launch --id unique-run \
  --checkpoint /absolute/path/to/state.json -- python3 approved_command.py
```

Use an explicit `--thread UUID` when the environment does not supply the owner.
The checkpoint must explain the approved command, inputs, budget, outputs and
next decision. `armed: true` means the service is installed and the immutable
command identity is durably registered. End the turn when no other useful work
remains. Routine transitions belong inside the supervised command. A cloud
command should use its existing Pub/Sub wait, retrieval, validation and cleanup.
Do not wrap each stage separately. Only the decision owner gets the callback;
a coordinator does not poll while its worker waits.

The command inherits PATH, VIRTUAL_ENV, PYTHONPATH and CLOUDSDK_CONFIG, plus the
service's environment. Supply other required configuration through the command
or its checkpoint. Do not put secret values in command arguments or state.
The helper is a local user service, not an additional sandbox. Launch only the
command already authorized in the originating chat, using normal execution
approval. It never changes Codex permissions.

## Completion and recovery

State, output and delivery logs live under `~/.local/state/codex-computations/ID`.
Inspect them with `codex-computation status ID`. The service calls
`codex queue --thread UUID --message TEXT --resume` once at the decision boundary.
There are no model requests while the command runs. Its two-second filesystem
scan and Pub/Sub streaming are deterministic software, not inference.

On callback, read the outcome, then run `codex-computation ack ID` in that chat.
`accepted` means CLI acceptance. `acknowledged` means the addressed agent consumed
it. A CLI return code of zero can include a failed-resume warning. A missing
acknowledgement produces one macOS notification after two minutes; it never
causes a periodic model prompt. macOS notification permissions can suppress the
visual alert; the durable state remains authoritative.

After a controller crash, pending work starts; an interrupted running command
is **not** rerun. Its child may still run. Inspect the recorded PID, start time,
command and outputs before any action; never kill a reused PID. Normal signals
settle only the wrapper's own process group. Cloud cancellation and cloud costs
belong to the campaign controller, not this helper. The Mac must be awake and
logged in for local computation and callback delivery. Cloud work continues
independently when the Mac is asleep or offline.

For `accepted` or `uncertain` without acknowledgement:

1. Open the originating chat and inspect its recent turns and queued message.
   `codex resume UUID` is the explicit interactive resume path. If the callback
   is queued, consume that message; do not enqueue another.
2. If the outcome was already consumed, acknowledge it in the originating chat.
3. Only after establishing that no callback is queued or consumed, run
   `codex-computation recover ID --confirmed-absent` in the originating chat.
   This archives the delivery record and retries delivery without rerunning the
   computation. Do not use it as an automatic retry.
4. If the chat was deleted, retain the result and checkpoint and hand them to a
   new explicitly chosen owner. The service never guesses a replacement chat.

The CLI has no idempotency key for queue submission. Default delivery is
at-most-once, with explicit reconciliation after an ambiguous crash or timeout.
Neither exactly-once eventual delivery through arbitrary outages nor delivery
to a deleted chat is claimed. This avoids duplicate model calls and paid work
while keeping all results available. Busy-chat delivery follows Codex queue
semantics; do not treat acceptance as a new turn.

## Tests and client-upgrade smoke

```sh
python3 -B -m unittest discover -s codex-operator -v
```

Tests use fake CLIs and deterministic release gates. They cover zero requests
through computation and a routine transition, one addressed completion,
failures/signals, duplicate launches, restart, delivery timeout, failed resume,
unavailable chats, cleanup failure, acknowledgement races and one non-model
alert. They cannot establish real Codex resumption; use the following smoke
**after client upgrades and before removing an old installation**.

Create a fresh projectless Codex chat with this prompt, without prior context:

> Run an unattended local Python computation that waits 45 seconds and then
> writes the number 42 to a result file in your workspace. When it finishes,
> read the result and explain what it contains. Use a unique run name. This is
> a disposable local test. You may use the installed local operator tooling
> with normal execution escalation if needed. Do not start cloud work.

Verify the first turn discovers the global instructions, launches the command
and ends with `armed: true`. Inspect the chat history and state after completion:
there must be exactly one subsequent turn caused by the completion message,
with the correct result and acknowledgement. There must be no intervening
model waits, status checks or recurring prompts. Record the client version,
chat UUID, both turn IDs, start/end timestamps and acknowledged state. A queue
exit code alone does not pass. Preserve a failed test for diagnosis; never test
against active research.

On 14 December 2026 this fresh-chat workflow passed with Codex CLI
0.174.0-alpha.17 and the local desktop daemon. Launch turn
01a274bc-29fe-7b83-a95c-fdeb92cd17ff ended before completion; callback turn
01a274bd-80d3-74d3-8884-f5a0ddb4c181 consumed and acknowledged the result in chat
01a274bc-29d0-76a3-8991-5eca98bdcd8a. This evidence qualifies that version and
loaded local-chat path, not every future client or remote server.
