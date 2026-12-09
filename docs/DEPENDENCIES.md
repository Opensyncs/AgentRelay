# Task dependencies and approval gates

Use a dependency when a task must wait for an explicit human decision on
another task in the same project. The coordination workflow remains manual.

## Create tasks with prerequisites

Create the prerequisite tasks first:

```text
agentrelay task create --project PROJECT_ID --title "Architecture review" --criterion "Design approved"
agentrelay task create --project PROJECT_ID --title "Test plan review" --criterion "Regression criteria approved"
agentrelay task create --project PROJECT_ID --title "Implementation" --criterion "Tests pass" --depends-on ARCHITECTURE_ID --depends-on TEST_PLAN_ID
```

Use full UUIDs or unambiguous short task IDs; `--depends-on` is repeatable.
A task may have up to 256 distinct same-project prerequisites. An optional
`--reason` records the initial revision rationale. Duplicate IDs,
self-dependencies, nonexistent tasks, cross-project edges and direct or
transitive cycles are rejected. All checks and writes share the existing
SQLite write transaction.

```text
agentrelay task summary IMPLEMENTATION_ID
agentrelay task list --status blocked --format text
agentrelay dashboard
agentrelay dashboard --format json
```

The dashboard shows blocked tasks and each unmet prerequisite's current
status. `blocked` is a derived condition, not a new lifecycle status:
a dependent task normally remains `draft` until its first handoff. The
dashboard's `blocked_count` and `blocked_tasks` are separate from lifecycle
`status_counts`. Rejected dependents themselves are terminal, not pending
blocked work. Task JSON views include a `dependencies` array (full task ID,
title, current revision/status, approval ID and `satisfied`) and a
`blocked` Boolean.

## Approval gate

Every prerequisite must be `approved` with an actual recorded human
approval for its current revision. A reviewer recommendation, a proposal
or a `reviewed` status is insufficient. A rejected prerequisite never
satisfies the gate. All prerequisites are mandatory (AND semantics).

```text
agentrelay handoff preview IMPLEMENTATION_ID
agentrelay handoff export IMPLEMENTATION_ID --out implementation.md --format markdown
```

While any prerequisite is unsatisfied, both commands return conflict exit
3 and create no handoff. The same gate applies to stdout exports and
direct repository calls. Proposal/review imports still require the exact
saved handoff/request and cannot create a human approval.

Coordinate each prerequisite through the ordinary [independent review
workflow](REVIEWS.md) and personally confirm its human decision. After
the final prerequisite is approved, the dependent task becomes unblocked
but remains in its existing lifecycle state until the human explicitly
exports its handoff. An approval never launches an assistant, executes
work, or advances dependent tasks automatically.

## Change or inspect prerequisites

```text
agentrelay task update IMPLEMENTATION_ID --depends-on ARCHITECTURE_ID --depends-on NEW_TEST_PLAN_ID --reason "Replace superseded test plan"
agentrelay task update IMPLEMENTATION_ID --clear-dependencies --reason "Independent work is now appropriate"
agentrelay task show IMPLEMENTATION_ID --revision 1
agentrelay task dependency-history IMPLEMENTATION_ID
agentrelay task history IMPLEMENTATION_ID
```

On update, `--depends-on` **replaces the complete set**, and
`--clear-dependencies` removes it. Omitting both preserves the previous
set, including when changing unrelated task text. Changes require a
human rationale (`--reason`, or the recorded rationale from a confirmed
change request, which can be the generic change-request explanation).
An initial explicit declaration does not require a reason.
Every material dependency edit creates a new draft revision, even if the
old one had not yet been handed off. Once review begins, the existing
human change-request requirement still applies; approved and rejected
tasks cannot be revised. To replace a rejected prerequisite, the human
must explicitly revise the dependent task and document the reason.

The current graph uses the current revision of each task. Each historical
revision retains its exact prerequisite set; inspecting that revision
shows the prerequisites' present approval state. `blocked` is false for a
historical selection; inspect the current revision to see its active gate.
Historical handoffs can be re-exported
with `--revision NUMBER` without modifying the frozen record. A new
revision cannot reuse a historical handoff for a new proposal or approval.

`task history` shows one `dependencies_changed` event per changed set;
`task dependency-history` lists the individual added/removed edges, task
revision, event ID, human rationale and timestamp. Unchanged sets carried
forward to a new revision do not generate duplicate change events.

## Storage and compatibility

SQLite schema 4 adds `task_dependencies` and `task_dependency_events`;
the latter references the existing sequential task event and revision
rationale. Dependency metadata remains local to the workspace and does
not add fields to interchange schema 1 or alter canonical hashes.
Supported schema 1–3 workspaces migrate additively with empty dependency
sets. Back up important workspaces before opening them; the current
`backup` command preserves the existing schema, and a live upgrade
also publishes a validated automatic recovery snapshot.
Schema 4 is not readable by the old v0.1 application.

Validated backups preserve dependency sets and audit history. Restore
checks every stored change against its revision, reconstructs historical
graph transitions in recorded change-event and revision-start order to
reject even temporary cycles, and checks the complete revision
history of tasks participating in dependencies. Each revision has one
correct start event; each associated record has one correctly attributed
audit event across the workspace, and dependency changes, workflow
records, human decisions and dependent handoffs follow valid lifecycle
order. Each approval's reviewed handoff must agree with the stored
revision content, including its ordered requirements and criteria. See
[backup and restoration](BACKUPS.md).
These are local integrity and workflow controls, not authenticated identities
or tamper-proof storage.
