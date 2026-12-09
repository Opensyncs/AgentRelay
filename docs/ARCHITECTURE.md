# AgentRelay architecture

**Status:** approved by maintainer; milestones 1.1 through 1.4 implemented and milestone 1.5 local verification complete

**Scope:** Phase 1

**Architecture style:** local-first Python CLI with an embedded SQLite database

## 1. Purpose and requirements

AgentRelay helps developers coordinate work across assistants that do not share a common API, account, or conversation history. The core value is a portable record of what was requested, what was proposed, what was reviewed, and what a human decided.

### Functional requirements

| ID | Requirement |
| --- | --- |
| F1 | Initialize and reopen a local project workspace. |
| F2 | Create, list, inspect, and track tasks with acceptance criteria. |
| F3 | Store versioned project memory and explicitly select context for handoffs. |
| F4 | Export structured task handoffs and import proposed results. |
| F5 | Export immutable proposal snapshots for independent review and import findings. |
| F6 | Record explicit human approval, change requests, and rejection. |
| F7 | Preserve task history and revision-specific review and decision records. |
| F8 | Support manual, offline file exchange between any assistants. |
| F9 | Provide a workspace dashboard, readable summaries and task search/filter/sort. |
| F10 | Export paste-ready Markdown and plain-text views with structured response templates. |
| F11 | Create and restore validated, non-overwriting workspace database snapshots. |

### Technical requirements

- Python 3.11 or later; standard library runtime dependencies only.
- SQLite through `sqlite3`; versioned schema migrations and foreign key enforcement.
- Windows and Linux support using `pathlib`, UTF-8, and portable CLI arguments.
- No required API credentials, network connections, provider SDKs, or proprietary service accounts.
- Automated testing with `unittest`; continuous integration on both operating systems once implementation starts.
- MIT license and documented interchange contracts.
- Imported content is data, never executable instructions.

### Non-goals

Phase 1 excludes autonomous orchestration, agent spawning, command generation or execution, automatic patch application, repository scanning, provider integrations, distributed synchronization, web servers, and multi-user authentication.

## 2. Components

```text
Developer / terminal
        |
        v
CLI (argparse)
        |
        v
Application services ---- Interchange validation / JSON
        |                          |
        v                          v
Domain rules                 Explicit export/import files
        |
        v
SQLite repositories
        |
        v
.agentrelay/workspace.sqlite3
```

| Component | Responsibility |
| --- | --- |
| CLI | Parse arguments, display records, collect explicit human decisions and show errors. |
| Application services | Implement use cases and transaction boundaries. |
| Domain | Task state, revision rules, review eligibility and value validation. |
| Interchange | Strict decoding, version dispatch, canonical record serialization and validation. |
| Storage | Parameterized SQL, migrations, repository queries and atomic updates. |

Domain rules have no dependency on CLI, SQLite, or AI providers. Application services coordinate domain rules and storage. Avoid frameworks and generic plugin abstractions until a concrete need emerges.

## 3. Workspace and storage

Each workspace has a local `.agentrelay/` directory containing a database. Commands discover the nearest workspace from the current directory and its ancestors, or use an exact explicit `--workspace` path. No implicit discovery outside an explicitly specified workspace and no automatic access to project source files.

Milestone 1.1 distinguishes the workspace container from project metadata records. A workspace may hold multiple named projects, each with a UUID, description, creation and update timestamps. Milestone 1.2 associates each task and memory entry with exactly one project.

Proposed logical tables:

| Table | Key data and relationships |
| --- | --- |
| `workspace` | Workspace UUID, display name, creation timestamp |
| `projects` | Project UUID, workspace UUID, display name, unique case-folded name, description and timestamps |
| `tasks` | Task UUID, project ID, status, current revision, creation timestamp |
| `task_revisions` | Task UUID, revision, title, description, requirements, criteria, priority, assignee, rationale, timestamp |
| `memory_entries` | Entry UUID, project ID, current revision, archived flag |
| `memory_revisions` | Entry UUID, monotonically increasing revision, title, body, timestamp |
| `handoffs` | Handoff UUID, task ID/revision, immutable exported task/context snapshot and digest |
| `proposals` | Proposal UUID, unique handoff ID, immutable envelope and digest |
| `review_requests` | Request UUID, proposal ID, immutable review snapshot, digest |
| `reviews` | Review UUID, request ID, normalized reviewer label, immutable envelope, digest, import timestamp |
| `decisions` | Decision UUID, task ID/revision, nullable proposal ID and digest, human label, outcome, optional explanation, review ID list, timestamp |
| `task_events` | Local sequential ID, task ID/revision, event type, referenced record ID, timestamp |
| `task_dependencies` | Immutable prerequisite task IDs per dependent task revision |
| `task_dependency_events` | Added/removed prerequisite IDs linked to audited `dependencies_changed` task event and revision rationale |
| `schema_migrations` | Applied schema version and timestamp |

Schema v1 implements `workspace`, `projects`, and `schema_migrations`. Schema v2 adds tasks, task revisions, memory, handoffs, proposals and task events. Schema v3 expands the task status constraint and adds review requests, reviews and decisions. Schema v4 additively creates dependency and audit tables and the prerequisite index; no old row is rewritten or inferred to have dependencies. SQLite `application_id` identifies AgentRelay databases and `user_version` tracks the current migration. The v3 table rebuild uses SQLite's foreign-key-off migration procedure and checks all references before commit, restoring enforcement afterward. Initialization creates the schema and workspace row in a single transaction. Existing workspace markers are never overwritten.

Use UUIDs for externally referenced records and UTC timestamps in RFC 3339 format. Acceptance criteria, findings and snapshots may use JSON text columns with application-level shape validation. Foreign keys, unique constraints, and check constraints protect relational integrity. Store normalized participant labels for comparisons.

Proposal revisions, review records, decisions, exported snapshots, and history events are append-only at the application level. Task status and current revision pointers are mutable. Each import and state transition uses one transaction, revalidating current state under a write lock before commit. Use a finite SQLite busy timeout and report contention clearly.

Use SQLite's default rollback journaling initially for simplicity; do not assume safe concurrent use over network or synchronized filesystems. Backups should use SQLite's backup API or a closed database. Migration failures must roll back, and newer unsupported database schemas must be rejected without modification.

AR-M24-01 requires a validated non-overwriting original-schema snapshot before any live legacy upgrade. The existing migration write lock covers preflight, committed snapshot creation through a separate read-only SQLite connection, validation/publication and migration. An explicit backup uses read-only workspace discovery without upgrade. During restoration, the validated original source remains unchanged while only its unpublished staged copy upgrades. See [upgrade recovery](BACKUPS.md#upgrade-snapshots-and-recovery).

## 4. Task lifecycle

| Current state | Action | Next state |
| --- | --- | --- |
| `draft` | Human creates a handoff | `handed_off` |
| `handed_off` | Import proposal for active handoff | `proposed` |
| `draft`, `handed_off`, `proposed` | Human edits task or explicitly creates a new revision | `draft` |
| `proposed` | Human exports review request | `in_review` |
| `in_review` | Import first valid independent review | `reviewed` |
| `reviewed` | Import additional review | `reviewed` |
| `reviewed` | Human approves eligible revision | `approved` |
| `reviewed` | Human requests changes | `changes_requested` |
| `changes_requested` | Human creates new task revision | `draft` |
| Any nonterminal state | Human rejects task | `rejected` |

`approved` and `rejected` are terminal. Subsequent work requires a new task. Existing snapshots and decisions remain available for inspection. Re-exporting an existing snapshot does not create a new state transition.

A new handoff after task edits or changes are requested retains previous revisions and captures the updated context and human change rationale. Each revision allows one frozen handoff and one imported proposal. Each proposal supports one frozen review request and multiple reviews from distinct normalized reviewer labels. Old review requests cannot qualify a newer revision for approval. Duplicate imports of identical records are idempotent even after a task advances; an existing ID with differing content is a conflict. Once review has begun, a human revision request or rejection is mandatory before task edits.

Approval requires at least one `approve` review of the exact current proposal and no `changes_requested` or `reject` verdict for that revision. An explicitly requested new revision is the path to address conflicting reviews. A human can reject at any nonterminal stage; before a proposal exists, a rejection decision references only the task revision (proposal references are nullable and the review ID list is empty). Approval and change requests require an explicit CLI action and are never imported. The confirmed decision target, including the review set, must still match under the write lock.

Approval records a human decision; it does not execute or apply anything, nor does it attest that proposed work was performed.

Milestone 2.4 adds same-project prerequisite task IDs to each revision as a separate immutable set. A prerequisite is satisfied only by the current approved status plus a recorded human `approved` decision for that revision. `blocked` is derived for nonterminal current tasks with unsatisfied prerequisites; it is not a lifecycle state. All prerequisite validation, cycle checks, revision/audit writes and handoff gate checks share the existing write transactions. Dependency changes create a new revision (even for a draft); unchanged edits carry the set forward. A changed set on update requires human rationale, including the existing reason from a recorded change request. Historical handoff re-export remains unchanged. No dependencies or approval state are inserted into interchange v1 envelopes. Approval changes the derived gate only and never starts a dependent task. See [task dependencies](DEPENDENCIES.md).

## 5. Provider-independent interchange

The initial format is UTF-8 JSON with a common envelope. Markdown may appear inside text fields. The four record types are `task_handoff`, `proposal`, `review_request`, and `review`.

All envelopes require:

| Field | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | Format version, initially `1` |
| `kind` | string | One of the four types above |
| `id` | UUID string | Unique record identity |
| `workspace_id` | UUID string | Origin workspace |
| `task_id` | UUID string | Associated task |
| `created_at` | UTC timestamp string | Record creation time |
| `payload` | object | Type-specific fields |

### Type-specific payloads

| Kind | Required fields |
| --- | --- |
| `task_handoff` | `project_id` (UUID), `task_revision` (positive integer), `title` (string), `description` (string), `requirements` (array of strings), `acceptance_criteria` (nonempty array of strings), `priority` (`low`, `normal`, `high`, `urgent`), `assignee` (label or null), `context` (array of objects containing `entry_id`, `revision`, `title`, `body`), `previous_proposal_id` (UUID or null), `change_rationale` (string or null) |
| `proposal` | `handoff_id` (UUID), `handoff_sha256` (digest), `author` (label), `summary` (string), `proposed_changes` (string), `checks_reported` (array of strings), `open_questions` (array of strings) |
| `review_request` | `proposal_id` (UUID), `proposal_sha256` (digest), `handoff` (complete handoff envelope), `proposal` (complete proposal envelope) |
| `review` | `request_id` (UUID), `proposal_id` (UUID), `proposal_sha256` (digest), `reviewer` (label), `verdict` (`approve`, `changes_requested`, `reject`), `summary` (string), `findings` (array of objects containing `severity`, `description`, `recommendation`), `assessments` (array of objects containing `criterion_index`, `status`, `explanation`), `checks_reported` (array of strings) |

Finding severity is one of `info`, `low`, `medium`, `high`, or `critical`. Assessments cover every acceptance criterion exactly once using its 1-based position, with status `met`, `not_met`, or `uncertain`. An approving review must mark every criterion met and cannot contain high or critical findings. Labels are human-assigned identifiers rather than provider names or verified identities. Proposal and review checks are self-reported, not verified test results.

### Example proposal

```json
{
  "schema_version": 1,
  "kind": "proposal",
  "id": "d427bd99-59fe-4027-9328-195f63000e41",
  "workspace_id": "5aafbe07-f776-468b-896b-b2fdecb64540",
  "task_id": "1f810508-d643-4e98-baf2-2c9f733ea6e5",
  "created_at": "2024-01-01T12:00:00Z",
  "payload": {
    "handoff_id": "a89f8364-0c06-4c9d-b58a-3477860c4fbb",
    "handoff_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
    "author": "assistant-a",
    "summary": "Propose improving the help text.",
    "proposed_changes": "Clarify the workspace argument in the documentation.",
    "checks_reported": [],
    "open_questions": []
  }
}
```

The example digest is a placeholder; a usable import must reference the actual stored handoff digest.

### Validation and compatibility

- Hash the full validated, immutable envelope using SHA-256 over canonical JSON: Python `json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)` encoded as UTF-8. This is the AgentRelay v1 canonicalization contract, not a digital signature.
- Milestone 2.1 accepts UTC timestamps ending in `Z` with optional decimal fractions of any positive digit count within the existing record size limit. Validate calendar and clock independently of fractional precision; preserve the original timestamp string in the envelope and digest. No interchange or database schema change is required.
- Reject unrecognized versions, kinds, fields, duplicate JSON keys, invalid UTF-8, invalid types, non-finite numbers, and malformed identifiers.
- Limit input to 2 MiB per file, nesting to 16 levels, individual text fields to 256 KiB of UTF-8, arrays to 256 entries, and participant labels to 128 characters. Apply the same limits to exported envelopes; reject an oversized combined review snapshot before recording its creation.
- Verify workspace, task, handoff, request, proposal identity and recorded digest before mutation.
- Normalize participant labels by trimming whitespace and Unicode case folding; compare the normalized reviewer and proposal author for independence.
- Treat all assistant-reported checks and identities as unverified claims. The developer is responsible for choosing a genuinely independent reviewer.
- The [interchange schema](../schemas/interchange-v1.json), [handoff guide](HANDOFFS.md), [review guide](REVIEWS.md), and matching example fixtures document all four implemented v1 types. Incompatible changes require a new schema version.

## 6. CLI design

Proposed command surface (subject to implementation review):

Implemented in milestone 1.1:

```text
agentrelay init [--name NAME]
agentrelay status
agentrelay project create --name NAME [--description TEXT]
agentrelay project list
agentrelay project show PROJECT_ID
agentrelay project update PROJECT_ID [--name NAME] [--description TEXT]
```

Implemented in milestone 1.2 (see [handoff guide](HANDOFFS.md) for flags):

```text
agentrelay init
agentrelay task create --project PROJECT_ID --title TITLE --criterion TEXT
agentrelay task list --project PROJECT_ID
agentrelay task show TASK_ID
agentrelay task update TASK_ID --reason TEXT
agentrelay task history TASK_ID
agentrelay memory add --project PROJECT_ID --title TITLE --body TEXT
agentrelay memory update ENTRY_ID
agentrelay memory list --project PROJECT_ID
agentrelay memory show ENTRY_ID
agentrelay memory archive ENTRY_ID
agentrelay handoff preview TASK_ID --memory ENTRY_ID
agentrelay handoff export TASK_ID --out FILE --memory ENTRY_ID
agentrelay proposal import FILE
agentrelay proposal show PROPOSAL_ID
```

Implemented in milestone 1.3 (see [review guide](REVIEWS.md)):

```text
agentrelay review export TASK_ID --out FILE
agentrelay review import FILE
agentrelay review show REVIEW_ID
agentrelay review list PROPOSAL_ID
agentrelay review compare PROPOSAL_ID
agentrelay decision approve TASK_ID --proposal PROPOSAL_ID --human LABEL
agentrelay decision request-changes TASK_ID --proposal PROPOSAL_ID --human LABEL
agentrelay decision reject TASK_ID --human LABEL
agentrelay decision history TASK_ID
```

Task creation accepts structured CLI inputs. Decisions display the target task, revision, proposal when present, and reviews, require a human label and explicit typed confirmation, and record an optional explanation. No noninteractive approval switch in Phase 1.

Implemented in milestone 1.4:

```text
agentrelay dashboard [--format text|json] [--recent NUMBER]
agentrelay task list [--project PROJECT_ID] [--status STATUS] [--format text|json]
agentrelay task search QUERY [--priority PRIORITY] [--sort FIELD] [--descending]
agentrelay task summary TASK_ID
agentrelay proposal summary PROPOSAL_ID
agentrelay handoff export TASK_ID --out FILE --format markdown|text|json
agentrelay review export TASK_ID --out FILE --format markdown|text|json
agentrelay proposal template TASK_ID
agentrelay review template PROPOSAL_ID
agentrelay backup --out FILE
agentrelay --workspace DIRECTORY restore FILE
```

The dashboard uses a consistent read transaction and current-revision joins. Pending review tasks are `proposed` or `in_review`; reviewed tasks are pending human decisions. No expected reviewer count is tracked. Search is a case-folded literal substring over current task content, with composable filters and deterministic sort order. No new indexes or schema migration are required.

The presentation layer produces readable summaries and Markdown/plain-text wrappers over the same frozen JSON record; the canonical record and its digest are unchanged. Response templates carry the existing identity and digest values and require human/assistant completion. Only JSON is accepted for imports.

Backups are complete SQLite snapshots staged with the online backup API. Restoration uses a read-only source, validates the database identity, known schema objects, migration history, SQLite integrity, foreign-key references, stored interchange record hashes and linked record/decision bindings, and migrates the staged copy before publication. Exclusive workspace marker creation and hard-link publication prevent replacement. Source files and exports are outside backup scope. Restoration retains the workspace ID and all record IDs; it does not synchronize diverging copies.

The [quick-start guide](QUICKSTART.md) and [local GUI evaluation](GUI_EVALUATION.md) document intended onboarding and future interface options. The CLI remains the only application interface.

Imports accept explicitly supplied regular files or explicitly selected binary stdin. File exports use explicitly supplied destinations, refuse accidental overwrite, and write through a temporary file published by an atomic hard link on supported local filesystems. A stdout export writes the same rendered UTF-8 bytes to the stream with metadata and diagnostics on stderr. Persist the snapshot before writing either destination; if writing fails, report its ID and revision so the same snapshot can be exported again. Display the record ID and digest on export so the human can share them without requiring the assistant to calculate a hash. Exported files and streams do not become authoritative database records.

Exit codes: `0` success, `1` application/storage error, `2` invalid usage or input, `3` state or identity conflict. Human-readable output is the default.

Milestone 2.2 adds workspace-independent installation diagnostics and CLI-only short identifiers. Resolve all supplied prefixes by record type within the selected workspace under the migration transaction's write lock after identity and migration-history validation, before persistent schema changes and command dispatch. A failed preflight rolls back without upgrading the workspace; pass resolved full UUIDs to existing repository and interchange validation. Text views use collision-aware prefixes; JSON, ID-only output, exports and stored records retain full UUIDs. No new schema change is required. See [CLI usability](CLI_USABILITY.md) for output formats and diagnostic limitations.

Milestone 2.3 shares bounded binary file/stream readers across interchange and explicit text inputs. Decode strict UTF-8 without newline conversion, validate text fields and JSON arrays through existing limits, and consume the complete input before the command-specific write transaction. Task and memory input flags are mutually exclusive with their inline equivalents. Stdout export uses the same frozen snapshot and rendering as file export; an interrupted stream cannot roll back an already saved snapshot and may contain partial bytes, so retry the saved export. See [file and stream input/output](FILE_STREAMS.md). No database or interchange schema change is required.

Milestone 2.4 extends task create/update with repeatable `--depends-on`, `--clear-dependencies` on update, `task dependency-history`, and the derived `task list --status blocked` filter. Dashboard and task views report prerequisite approval state separately from stored lifecycle status. Schema 4 backup validation checks same-project edges, matching revision audit deltas, acyclic historical graph transitions (not the union of revisions), and complete histories of tasks participating in dependencies (AR-M24-02). The validator matches each revision to exactly its expected start, dependency-change and workflow events; each record-bound event must be unique across the workspace and correctly attributed to its task, revision and kind. The lifecycle sequence includes review requests, all reviews, human revision requests and decisions, and prerequisite approval before dependent handoff. Schema 1–3 snapshots continue to restore through the existing validated migration chain.

## 7. Trust boundaries

- Assistant handoffs, proposed changes, findings, and memory are untrusted text. AgentRelay does not execute, evaluate, interpolate into shell commands, or automatically apply them.
- Escape terminal control characters when displaying imported text. No HTML rendering in Phase 1.
- Use parameterized SQL and allow-listed interchange fields.
- No imported field determines a filesystem destination or triggers a state transition reserved for a human.
- Export only selected memory revisions; preview the selected content and warn that exported files may contain sensitive project information.
- Local database confidentiality relies on operating-system permissions. The application does not claim encryption, tamper resistance, cryptographic actor authentication, or enforcement against someone who can directly edit the database.
- No telemetry or network communication in the core.

## 8. Test strategy

| Layer | Coverage |
| --- | --- |
| Domain unit tests | Valid and invalid state transitions, revision binding, review verdict rules, participant comparison |
| Interchange unit tests | Valid records, malformed input, duplicate keys, size limits, unknown versions, digest consistency |
| Storage integration tests | Reopen, foreign keys, migration rollback, transactions, conflicting imports and concurrent writes |
| CLI integration tests | Exit codes, confirmation, export failure recovery, Unicode paths and output, full offline workflow |

Use temporary directories and fictional fixtures. CI should run the tests on Windows and Linux for Python 3.11 and the latest supported stable Python version. Tests must verify that imported text does not cause process execution or project file modifications.

## 9. Repository layout

```text
AgentRelay/
  README.md
  LICENSE
  CONTRIBUTING.md
  .gitignore
  .editorconfig
  docs/
    ROADMAP.md
    ARCHITECTURE.md
    ARCHITECTURE_REVIEW.md
  src/
    agentrelay/          # CLI, domain, services, storage, interchange
  tests/                # Unit and integration tests
  schemas/              # Versioned interchange schemas
  examples/             # Fictional handoff and review examples
```

Packaging (`pyproject.toml`), actual modules, schema files, fixtures, and continuous integration configuration are introduced with their implementation milestones.

## 10. Key architecture decisions

| Decision | Rationale |
| --- | --- |
| SQLite instead of loose JSON storage | Atomic transitions, relational integrity, local querying and migrations |
| JSON interchange instead of provider messages | Portable, readily validated, usable with manual copy/file exchange |
| CLI before GUI | Small dependency footprint and cross-platform operation |
| Immutable revision-specific snapshots | Prevent accidental reuse of stale reviews and retain context |
| Explicit approval action | Keep assistant input separate from human decisions |
| Standard library first | Offline operation and minimal installation burden |
