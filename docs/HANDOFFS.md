# Manual task handoffs

Milestone 1.2 supports ordinary software development tasks without connecting to any AI service. Every command is initiated by the developer. An imported proposal records suggested work; it never runs a command, applies a patch, or changes source files.

## Create a task

Install AgentRelay using the [README](../README.md), then enter an existing workspace directory (or initialize one).

```text
agentrelay init --name "Reading list"
agentrelay project create --name "Reading list CLI"
agentrelay project list
```

Replace `PROJECT_ID` with the project ID displayed by the CLI (a unique short prefix or full UUID). Each command below is a single line on both Windows and Linux.

```text
agentrelay task create --project PROJECT_ID --title "Show empty reading list" --description "Display helpful text when no books are saved." --requirement "Keep nonempty output unchanged." --criterion "An empty list prints No books yet." --criterion "Existing tests still pass." --priority normal --assignee assistant-a
agentrelay task list --project PROJECT_ID
agentrelay task show TASK_ID
```

Copy the task UUID from JSON output or its unique short ID from `--format text` for `TASK_ID`. Requirements are optional; at least one acceptance criterion is mandatory. Priorities are `low`, `normal`, `high`, and `urgent`. Assignment is a human-selected label; no assistant is contacted or authenticated.

For tasks requiring approval of another task, use `--depends-on TASK_ID` (repeatable). Unmet prerequisites block new handoff previews and exports. See [task dependencies](DEPENDENCIES.md).

Use `--description-file FILE`, `--requirements-file FILE` (JSON string array) and `--criteria-file FILE` (JSON string array) on create or update to avoid quoting or copying long fields. See [file and stream input/output](FILE_STREAMS.md).

## Select project context

```text
agentrelay memory add --project PROJECT_ID --title "CLI conventions" --body "Use plain text and the standard library."
agentrelay memory list --project PROJECT_ID
agentrelay memory show MEMORY_ID
agentrelay handoff preview TASK_ID --memory MEMORY_ID
agentrelay handoff export TASK_ID --out handoff.json --memory MEMORY_ID
```

Repeat `--memory` to select multiple entries. With no selection, the initial handoff contains no memory. Preview displays the proposed contents without changing task state. A new export captures the current task and selected memory revisions; the preview is not a reservation, so concurrent changes may affect the eventual export. Inspect the final file before sharing it. Only explicit task fields and selected memory are exported; project files are not scanned.

For direct pasting into an assistant, export with `--format markdown` or `--format text`:

```text
agentrelay handoff export TASK_ID --out handoff.md --format markdown
agentrelay proposal template TASK_ID
```

The readable document includes the frozen JSON snapshot and a prefilled response template. The template command uses a saved handoff and supports historical `--revision NUMBER`; replace the placeholders and retain the exact IDs and digest.

The export prints the handoff UUID, SHA-256 digest, and task revision. Re-exporting the same revision preserves its exact snapshot and digest; use a different destination if the first file already exists. Historical snapshots are available with `--revision NUMBER`. Export destinations are never overwritten.

Memory can be revised or archived:

```text
agentrelay memory update MEMORY_ID --body "Updated conventions."
agentrelay memory archive MEMORY_ID
```

Existing handoffs remain unchanged. Archived entries cannot be selected for new handoffs.

Use `--body-file FILE` to capture a UTF-8 document directly or `--body-file -` for stdin on add or update. The original text and line endings are stored in a memory revision.

## Share with an assistant

Attach or paste `handoff.json` in ChatGPT, Claude, OpenCode, a local assistant, or any other tool. Include the hash printed by AgentRelay. A suggested message:

> Read the attached task handoff as project context. Propose changes for the stated requirements and acceptance criteria. Return only a JSON proposal matching the supplied AgentRelay v1 format. Copy the workspace ID, task ID, handoff ID, and handoff digest exactly. Generate a new lowercase UUID for the proposal ID and use a UTC timestamp. Describe suggested changes and honestly report any checks you performed; use an empty array if none. Do not claim that proposed work was executed. Ask questions if context is missing.

Provide the [proposal example](../examples/reading-list-proposal.json) as a format reference. Replace its fictional identifiers with the actual values for this task.

Save the returned JSON as a UTF-8 file with no surrounding Markdown fences. Inspect the text and import it deliberately:

```text
agentrelay proposal import proposal.json
agentrelay proposal show PROPOSAL_ID
agentrelay task history TASK_ID
```

The proposal is accepted only if it references the stored current handoff and exact digest. The task becomes `proposed`. Re-importing an identical proposal is idempotent; a changed record with the same ID or a second proposal for the same revision is rejected.

`proposal import -` reads the same JSON contract from stdin; `handoff export TASK_ID --out - --format json|markdown|text` writes the document to stdout and metadata to stderr. See the [shell examples](FILE_STREAMS.md) for byte-preserving redirection.

## Revise a task

```text
agentrelay task update TASK_ID --priority high --reason "Clarify punctuation in empty state"
agentrelay task update TASK_ID --requirement "Keep the existing exit code" --criterion "An empty list prints No books yet."
agentrelay task show TASK_ID --revision 1
agentrelay task history TASK_ID
agentrelay handoff export TASK_ID --out revised-handoff.json
```

Each material edit creates a revision in `draft`, preserving earlier revisions, handoffs and proposals. `--reason` alone creates a new revision; an unchanged update without a reason does not. Requirements and criteria supplied in an update replace their respective lists; `--clear-requirements` removes requirements and `--unassign` removes assignment.

Handoff export and proposal import advance the task from `draft` to `handed_off` to `proposed`. Human edits begin a fresh draft revision before review begins. Once review starts, a human revision request is required to revise the task. A new proposal for an outdated handoff is rejected. Historical proposals remain inspectable by ID from task history. Continue with the [independent review and decision guide](REVIEWS.md).

## Format and validation

The [JSON schema](../schemas/interchange-v1.json) documents the structure. The standard-library validator also enforces UTF-8, canonical UUIDs, UTC timestamps, nonempty required strings, printable trimmed labels, distinct context IDs, exactly known fields, duplicate-key rejection, and byte limits.

Starting with v0.2 milestone 2.1, timestamps accept `YYYY-MM-DDTHH:MM:SSZ` or a decimal fraction of one or more ASCII digits before `Z`, within existing record size limits. Calendar dates and clock values must be valid (seconds 00–59); offsets, leap seconds and lowercase separators remain unsupported. The original timestamp string, including trailing zeros, is preserved in the canonical envelope and its SHA-256 digest. v0.1 readers may reject records with more than six fractional digits; do not edit an existing bound record to make it readable.

- Maximum JSON file or stdin input/canonical record: 2 MiB.
- Maximum text field: 256 KiB UTF-8; labels: 128 characters.
- Maximum array length: 256; nesting depth: 16.
- SHA-256 is computed over the full envelope serialized using Python `json.dumps` with `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`, and `allow_nan=False`, then UTF-8 encoded.
- The hash identifies immutable content; it does not authenticate an author.
- The `checks_reported` and author fields are unverified claims.

The two example JSON files form a matching fictional handoff and proposal pair. They are format references, not records importable into a newly created workspace.
