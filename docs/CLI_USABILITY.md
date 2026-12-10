# Installation diagnostics and CLI identifiers

## Doctor

Use `agentrelay doctor` or `python -m agentrelay doctor` with the intended Python.
Use `--format json` for structured diagnostics. No workspace, internet access,
provider credentials or third-party runtime packages are needed.

The diagnostic reports the running interpreter, version, virtual environment,
`python`/`python3` PATH lookup, imported module path, distribution metadata and
expected/registered entry-point locations. `console.status` is one of:

| Status | Meaning |
| --- | --- |
| `missing` | Filesystem command lookup did not find `agentrelay`. |
| `mismatch` | Lookup found an executable outside the expected or registered locations. |
| `unverified` | The location looks plausible but the imported module, distribution version or launcher registration could not be matched. Includes source/edited and some editable installations. |
| `matches_installation` | The located executable is registered by the matching regular distribution. |

These statuses describe observable paths and metadata. They do not authenticate
the executable, inspect its embedded interpreter, evaluate shell aliases or
guarantee that invoking the command will work. Windows lookup can include the
current directory depending on Python and OS behavior. Path comparisons use
normalized spellings and, when they differ, existing filesystem identity so
aliases such as Windows short names can match the same file. The Python
mismatch flag compares the interpreter name and containing directory, so
separate virtual environments linking to the same binary still differ.
It does not authenticate the underlying binary. Doctor returns exit 0 on a
successful diagnostic even if discovery reports a problem. It does not launch a
discovered program, write workspace records, install anything, change PATH or
contact a service.

Follow the printed explicit-interpreter guidance. For a verified local wheel,
use that interpreter with `-m pip install --no-index --no-deps PATH_TO_WHEEL`.
For an offline source checkout, set `PYTHONPATH` to the absolute `src` directory,
then invoke the module from the project directory. See the [README](../README.md)
for shell-specific setup. The provisional distribution name is
`agentrelay-coordinator`; similar PyPI package names belong to other projects.

## Short IDs

Every CLI selector for a project, task, memory entry, proposal or review accepts
the existing full UUID or a compact hexadecimal prefix of 6–32 digits
(case-insensitive, no hyphens in short prefixes). Human-readable views show
normally eight digits, extending past the usual UUID hyphen positions until
unique. For example, two UUIDs starting `12345678-1...` and `12345678-2...`
display as `123456781` and `123456782`.

Resolution is by record type across the entire selected workspace, including
other projects, archived memory and historical proposals/reviews. Filters do not
change the collision domain. Missing and ambiguous prefixes return exit 3;
prefixes shorter than six digits return exit 2. Ambiguity errors show up to ten
candidate full UUIDs and a remaining count if applicable. All selectors
(including repeated `--memory` and a decision's `--proposal`) resolve against
the existing schema under the migration transaction's write lock, before any
persistent migration, command-specific changes or human confirmation prompt.
A short prefix for a record type not yet present in a legacy schema has no
matches and does not trigger an upgrade. Successful resolution allows normal
legacy upgrades, then dispatch uses the full identities. New records may
make an earlier displayed prefix ambiguous: re-enter a longer prefix or the
full UUID when that occurs. Resolution is a snapshot for the invocation; the
existing repository transaction and decision-preview checks retain their state
and revision guarantees.

## Output formats

Project commands, workspace init/status/restore, task create/update/show/summary/
list/search, memory commands, proposal import/show/summary and review
import/show/list accept `--format text|json|id`. Existing defaults are preserved:
project and workspace views and summaries default to text; other record commands
default to JSON. Text views shorten identifiers, JSON retains complete records
and full UUIDs, and `id` emits full UUIDs only, one per line (empty for an empty
list). Backup supports text or JSON path output.

Decision history accepts JSON or ID output. Explicit `--format json` or `id` on
a human decision sends the full preview and confirmation prompt to stderr and
only the recorded result to stdout; the default retains the original two-part
output. Confirmation is still mandatory. Exchange exports keep their existing
document `--format` argument and JSON metadata output (stderr when `--out -`
selects stdout for document bytes). Templates, previews,
comparison, history and dashboard JSON preserve all recorded identities and
existing shapes. Never shorten UUIDs in interchange documents.

### Command chaining

With the intended installed environment active, create a project and task
without retyping identifiers:

```powershell
$project = agentrelay project create --name "Reading list" --format id
$task = agentrelay task create --project $project --title "Empty state" --criterion "Print No books yet." --format id
agentrelay handoff export $task --out handoff.md --format markdown
```

```sh
project=$(agentrelay project create --name "Reading list" --format id) || exit
task=$(agentrelay task create --project "$project" --title "Empty state" --criterion "Print No books yet." --format id) || exit
agentrelay handoff export "$task" --out handoff.md --format markdown
```

Run in an initialized disposable workspace. In PowerShell, check `$LASTEXITCODE`
after each command before using its result. Machine-readable output has no
progress text on stdout.

Longer text and structured task lists can be read directly from files or
stdin, and exchange documents can be streamed. See [file and stream input/output](FILE_STREAMS.md).
