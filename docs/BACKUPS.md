# Workspace backup and restoration

AgentRelay can make a consistent SQLite snapshot of an existing workspace, including its project metadata, tasks, memory, handoffs, proposals, reviews, decisions, revision dependencies and audit history.

## Create a backup

From a workspace directory:

```text
agentrelay backup --out workspace-backup.sqlite3
```

An explicit workspace is also supported:

```text
agentrelay --workspace PATH backup --out workspace-backup.sqlite3
```

The destination's parent directory must already exist. AgentRelay uses SQLite's online backup API, stages a complete database, validates it, then publishes it without replacing an existing file. Committed WAL data is included. If a workspace is busy for too long, retry when it is idle.

`backup` does **not** migrate the workspace. You can use it as your first
command with a legacy workspace to obtain an explicitly named validated
snapshot in the original schema. The live schema and records remain
unchanged. A concurrent command may independently migrate the workspace;
the explicit backup captures the committed database available to its
snapshot reader.

## Upgrade snapshots and recovery

Normal workspace opening upgrades supported schema 1–3 databases to
schema 4. After existing identity/history and identifier preflight
checks, AgentRelay holds the SQLite migration write lock and uses a
separate read-only SQLite backup connection to capture the original
committed records, including WAL data. It validates the staged snapshot
in the original schema and publishes it without replacement before
executing migration statements. The automatic snapshot is stored in
the workspace marker:

```text
.agentrelay/pre-upgrade-schema-3-UUID.sqlite3
```

The number is the actual original schema version. The CLI identifies
the published snapshot on stderr (so JSON/ID output is unaffected).
Each upgrade attempt uses a fresh UUID; neither explicit backup nor
automatic snapshot publication replaces an existing destination.
Concurrent upgrade attempts serialize under the SQLite write lock; only
the attempt that still sees a pending migration creates a snapshot.
Snapshot creation, validation or publication failure aborts the migration.
A later migration failure rolls back the live schema and retains the
already validated original snapshot. Repeated attempts may leave multiple
recovery files; AgentRelay does not delete them automatically.

To recover:

1. Retain the original workspace, its automatic snapshot(s), and any
   newer history. Stop using the affected workspace while choosing the
   recovery copy.
2. Identify the desired `pre-upgrade-schema-<version>-<uuid>.sqlite3`
   file or your explicitly named pre-upgrade backup. Keep the source
   file intact.
3. Create a separate, existing directory outside any workspace and use
   `agentrelay --workspace RECOVERY_DIRECTORY restore SNAPSHOT_FILE`
   to validate and restore it with the current application. Restoration
   migrates only its staged copy to the current schema.
4. If returning to an earlier application, use that verified version's
   `restore` command with the original snapshot in a separate directory.
   It upgrades only to its own supported schema. The original snapshot
   and any schema 4 history remain untouched.

There is no automatic downgrade or destructive replacement. If snapshot
creation fails, inspect the reported storage/validation error and retain
the legacy workspace; do not attempt to force an upgrade.

## Restore a backup

Create a new directory outside any existing workspace. Substitute its path below:

```text
agentrelay --workspace RESTORE_DIRECTORY restore workspace-backup.sqlite3
agentrelay --workspace RESTORE_DIRECTORY dashboard
```

Restoration copies the source database using the SQLite backup API, validates the staged copy and upgrades older supported schemas to the current version before publishing. The source is opened read-only and retained, so upgrading the unpublished staged restoration copy does not create another automatic recovery file. A new `.agentrelay` directory is reserved exclusively; an existing workspace, incomplete workspace marker, or ancestor workspace blocks restoration. Existing source and destination files are never overwritten.

The restored copy retains the workspace and record UUIDs so history and handoff bindings remain intact. It is an independent copy, not a synchronization mechanism. Choose one copy as the active workspace to avoid divergent histories.

## Validation and limitations

- The SQLite application identity, supported schema version, expected schema objects, migration history, workspace metadata, database integrity and foreign-key references are checked.
- Stored handoffs, proposals, review requests and reviews are checked against their versioned interchange contract, canonical SHA-256 digest and linked task/proposal/request identities. Task revision content, current task status, decision review sets and proposal revision bindings are also validated.
- Each handoff must match the revision it froze, including the exact requirements, acceptance criteria in their reviewed order, change rationale and previous proposal link. Later revisions may have different content.
- Dependency changes are checked for cycles in recorded change-event order as well as revision-start order. All additions and removals in one change take effect together; a temporary cycle invalidates a history even if the final graph is acyclic.
- A revision that changes dependencies must be immediately followed by its `dependencies_changed` event in workspace-wide task-event order, including when a task is created with prerequisites. Unused event IDs are allowed. A revision that retains its dependencies emits no such event.
- Schema 4 dependency sets and audit deltas are validated against revision history, same-project rules and historical cycle checks. Tasks participating in current or historical dependencies have their complete revision histories checked: exactly one correct revision-start event, matching dependency-change events, and exactly one audit event across the workspace for each associated handoff, proposal, request, review and human decision. Events must have the correct task, revision and kind, with no extra revision events. Changes precede handoffs; reviews follow their request and precede human decisions. Superseding a revision after a review request requires a confirmed change request. The final approval must precede each dependent handoff that relies on it. Ordering uses local sequential event IDs, not wall-clock time.
- Unexpected schema objects, such as custom triggers or tables, are rejected. Backups are intended for standard AgentRelay databases.
- Validation detects structural corruption and mismatched stored record hashes. It is not comprehensive semantic audit, cryptographic authentication or tamper-proof storage.
- Backup and restore operate on database content only. Source code, exported JSON/Markdown/text files and other project files are not included.
- Backups may contain confidential project memory and assistant content. Protect them using your operating system's access controls.
- Atomic non-overwriting publication requires a local filesystem supporting hard links (NTFS and typical Linux filesystems).

For a failed restore, inspect the error and retry with a valid snapshot and a new directory. AgentRelay does not attempt automatic database repair or destructive replacement.
