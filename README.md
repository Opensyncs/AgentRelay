# AgentRelay

**Coordinate AI coding assistants without giving up human control.**

AgentRelay is a lightweight, offline-first coordination tool for developers working with multiple AI coding assistants. It records task handoffs, project context, independent reviews, and human decisions in a local SQLite workspace. Use it with any assistant that can read and return structured text.

## Project status

**0.2.0b1 — feature-frozen public beta candidate.** The manual coordination workflow is implemented, including dependency gates and portable review bundles. The preceding rc1 source passed independent technical review and eight external CI jobs. Beta-specific verification and publication approval are required; independent first-time user testing is deferred until external users are available. See [beta status and feedback](docs/BETA.md), the [release procedure](docs/PUBLICATION.md) and [changelog](CHANGELOG.md).

**Start here:** [Your first handoff in five minutes](docs/QUICKSTART.md).

## Installation

Python 3.11–3.14 are supported targets. The preceding rc1 checkpoint passed the Windows and Ubuntu hosted matrix; the beta requires its own matrix.

The provisional distribution name is `agentrelay-coordinator`. The command and Python import remain `agentrelay`. **Do not install `agentrelay` or `agentrelay-cli` from PyPI:** those names belong to unrelated projects. This project has not been published.

From the repository checkout, create a virtual environment:

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\agentrelay.exe --help
$env:PATH = (Resolve-Path .venv\Scripts).Path + ";" + $env:PATH
```

```sh
# Linux
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/agentrelay --help
export PATH="$(pwd)/.venv/bin:$PATH"
```

Installation uses setuptools as a build dependency; the installed application has no third-party runtime dependencies. For a completely offline source checkout without build tools:

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m agentrelay --help
```

```sh
export PYTHONPATH="$(pwd)/src"
python3 -m agentrelay --help
```

If you have the verified local beta wheel, install it without package index access:

```text
python -m pip install --no-index --no-deps PATH_TO_AGENTRELAY_COORDINATOR_BETA_WHEEL
agentrelay --version
```

Use the version-specific beta directory and compare the wheel
against its SHA-256 checksum. Older v0.1.0 artifacts do not include v0.2
features. Installing a source distribution requires build tooling;
the runtime and wheel installation require no network or additional packages.

### Diagnose installation and PATH

If `agentrelay` is not found, use the intended interpreter directly (in its
environment or with offline source mode configured):

```text
python -m agentrelay doctor
python -m agentrelay doctor --format json
```

On Windows, `py -3.14 -m agentrelay doctor` is another option if that interpreter
can import AgentRelay; on Linux, use `python3` if appropriate. The command works
outside any workspace and reports the running Python, imported module, distribution
metadata, expected/registered console paths, PATH lookup and recommended next
steps. It does not run discovered executables, install software or modify PATH.
Path matching is observational; editable/source installations and shell aliases
may require manual verification. See [CLI identifiers and diagnostics](docs/CLI_USABILITY.md).

For the local source distribution, use `python -m pip install PATH_TO_SDIST`; building it may require downloading standard build tooling. Use the checksums provided with approved release artifacts.

## Workspace and project commands

Run these commands using the installed `agentrelay` executable (or substitute `python -m agentrelay` using the source setup above). The workspace directory must already exist.

```text
agentrelay init --name "My workspace"
agentrelay status
agentrelay project create --name "Example" --description "Project context"
agentrelay project list
```

Copy the ID printed by `create` or `list` and substitute it for `PROJECT_ID`.
Human-readable views normally display eight-character prefixes; full UUIDs remain
accepted. Use `--format json` for full project records or `--format id` for full
UUIDs only, one per line.

```text
agentrelay project show PROJECT_ID
agentrelay project update PROJECT_ID --name "Renamed project"
agentrelay project update PROJECT_ID --description "New context"
```

One workspace can hold multiple project records. Names are unique within the workspace, ignoring case and surrounding whitespace. An empty description clears existing text.

The database lives in `.agentrelay/workspace.sqlite3`. Commands discover the nearest workspace from the current directory and its ancestors; `--workspace PATH` before the command selects an exact directory instead. Initialization refuses existing workspace markers and nested workspaces. If initialization is interrupted, inspect the incomplete marker before retrying; AgentRelay does not replace it automatically.

Keep the database on a local filesystem. Use the [backup and restore commands](docs/BACKUPS.md) to make validated, non-overwriting snapshots. A database that fails validation produces an error; the application does not attempt automatic repair. Exit codes are `0` success, `1` storage/application error, `2` invalid input, and `3` conflict.

## Running tests

With the package installed (or `PYTHONPATH` configured as above), run from the repository root:

```sh
python -m unittest discover -s tests -v
```

## Structured tasks and manual handoffs

See the [step-by-step manual handoff guide](docs/HANDOFFS.md) for task creation, updates, project memory, preview/export, proposal import and historical inspection. The [versioned JSON schema](schemas/interchange-v1.json) and [example handoff](examples/reading-list-handoff.json) / [example proposal](examples/reading-list-proposal.json) are provider-independent format references.

Existing schema 1–3 databases upgrade automatically to schema 4 on normal workspace opening, after a validated pre-upgrade snapshot is published. `backup` itself does not migrate and can be used as the first command to preserve the original schema. Project metadata, tasks, handoffs, proposals, reviews, decisions and UUIDs are retained. Existing tasks have no inferred dependencies; v0.1 cannot open schema 4 databases. See [upgrade recovery](docs/BACKUPS.md#upgrade-snapshots-and-recovery).

For long descriptions, requirements, acceptance criteria and project memory, use
[file and stdin inputs](docs/FILE_STREAMS.md). Handoff and review exports also
support stdout with separate diagnostic output.

## Independent reviews and human approval

See the [review and decision guide](docs/REVIEWS.md) for manual review exchange, comparing findings and acceptance-criteria assessments, requesting revisions, and recording confirmed human approval or rejection. Assistant recommendations and self-reported checks are stored separately from human decisions.

Use [task dependencies](docs/DEPENDENCIES.md) to require approval of an architecture, test plan or other prerequisite before creating a dependent handoff:

```text
agentrelay task create --project PROJECT_ID --title Implementation --criterion "Tests pass" --depends-on ARCHITECTURE_ID --depends-on TEST_PLAN_ID
agentrelay task list --status blocked --format text
agentrelay dashboard
```

Blocked tasks retain their lifecycle status. Only a recorded human approval satisfies a prerequisite, and unblocking never automatically advances a task.

## Everyday development

```text
agentrelay dashboard
agentrelay task list --status draft --format text
agentrelay task search "empty" --sort priority --descending --format text
agentrelay task summary TASK_ID
agentrelay proposal summary PROPOSAL_ID
agentrelay handoff export TASK_ID --out handoff.md --format markdown
agentrelay review export TASK_ID --out review.txt --format text
agentrelay backup --out workspace-backup.sqlite3
```

The dashboard defaults to text (`--format json` is available). Existing task and proposal JSON output remains the default; use `--format text` on `show` and task-list commands for readable output. Search matches current task IDs, titles, descriptions, requirements, criteria, project names and assignees case-insensitively. Combine `--project`, `--status`, `--priority`, and `--assignee` filters. Sort by `created`, `updated`, `title`, `priority` or `status`; ascending is default and `--descending` reverses it. Markdown and plain text exports include the original frozen JSON and a response template; JSON remains the import format.

### Portable review bundles

```text
agentrelay artifact export --root . --file README.md --file docs/REVIEWS.md --out review-bundle
agentrelay artifact verify review-bundle
```

Export copies only the selected regular files and writes a deterministic SHA-256
manifest. Binary data, Unicode names and line endings are preserved. Optional
`--commit REVISION` exports exact committed Git blobs; Git is unnecessary for
working-file exports and verification. See the [artifact guide](docs/ARTIFACTS.md)
for preparing and transferring review bundles without checkout conversion.

## Design principles

- Python and SQLite, with Windows and Linux support.
- Manual exchange of structured, provider-independent records.
- Local operation without accounts, paid APIs, or proprietary AI dependencies.
- Human-controlled task assignment, review, and approval.
- No automatic execution of commands, application of patches, or launch of AI assistants.
- Portable records and documented formats.

## Workflow

1. A developer creates a task and adds relevant project context.
2. The developer exports a task handoff and shares it with an assistant of their choice.
3. The developer imports the assistant's proposed result.
4. The developer can inspect the proposal or revise the task.
5. The developer shares the frozen proposal with independent reviewers, imports their recommendations, and records a confirmed human decision.
6. The developer manually performs any approved work outside AgentRelay.

## Limitations and trust model

- Recommendations and `checks_reported` fields are self-reported; AgentRelay does not run tests or verify these claims. Actual test evidence must be obtained separately by the developer.
- Reviewer labels and confirmations are local workflow controls, not authenticated identities. SHA-256 digests bind records to snapshots, not authors.
- Workspace databases and backups are not encrypted or tamper-proof. Store them on a local filesystem with appropriate access controls; atomic publication requires hard-link support.
- Backups contain database records only. Search covers current task content; no expected reviewer count is tracked.
- No automatic provider communication, assistant launching, command execution, patch application, autonomous offensive workflows, or graphical interface.

## Documentation

- [Release procedure](docs/PUBLICATION.md)
- [Quick-start guide](docs/QUICKSTART.md)
- [Backup and restoration](docs/BACKUPS.md)
- [Future graphical interface evaluation](docs/GUI_EVALUATION.md)
- [Sanitized HomeNode case study](docs/HOMENODE_CASE_STUDY.md)
- [Architecture and technical requirements](docs/ARCHITECTURE.md)
- [Contribution guide](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## License

[MIT](LICENSE).
