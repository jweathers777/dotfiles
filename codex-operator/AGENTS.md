# Unattended computations

For local computations and cloud jobs, use the maintained launcher at
~/.local/bin/codex-computation. Read ~/.local/share/codex-operator/README.md.
This applies to coordinators and workers across all projects.

Before relinquishing control, launch the approved command with a unique job ID,
the originating chat UUID and a durable checkpoint. Confirm that the launcher
reports armed. When only unattended computation remains, end the turn. Keep
routine monitoring and preapproved transitions in software. Never renew a model
wait, poll job status through the model, or schedule a recurring model prompt
merely to keep a computation alive. The same rule applies to a coordinator
waiting for a worker's computation. Route the decision to one owner.

On a completion callback, read its recorded outcome, acknowledge delivery using
the launcher's ack command, and analyze or decide the next authorized action.
Reconcile interrupted work or uncertain delivery before retrying. Queue
acceptance alone does not establish that the callback started a new turn.

Treat this launcher, its tests and these instructions as maintained operator
source. Repository cleanup and task retirement must preserve the capability.
If a migration changes its location, update the installation and run the actual
idle-chat smoke test before removing the old location.
