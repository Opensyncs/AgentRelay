# File and stream input/output

Milestone 2.3 adds explicit file and stream selections to the existing manual
workflow. Imported content is data only; AgentRelay does not execute it,
interpret it as shell syntax, run proposed changes or contact assistants.

## Input files

Use UTF-8 files (without a BOM for JSON). Files are read in binary mode to
preserve Unicode, quotes, dollar signs, multiline text, CRLF, LF and trailing
newlines. The supplied text becomes a snapshot in the existing revision system;
later edits to a source file do not change stored records.

| Command | File option | Format | Existing inline equivalent |
| --- | --- | --- | --- |
| `memory add/update` | `--body-file FILE` | Plain UTF-8 text | `--body` |
| `task create/update` | `--description-file FILE` | Plain UTF-8 text | `--description` |
| `task create/update` | `--requirements-file FILE` | JSON array of strings | Repeated `--requirement`, or `--clear-requirements` |
| `task create/update` | `--criteria-file FILE` | Nonempty JSON array of strings | Repeated `--criterion` |

For example, `requirements.json`:

```json
[
  "Keep the existing output for nonempty lists.",
  "Use plain text.\r\nPreserve Unicode and \"quoted\" titles."
]
```

And `criteria.json`:

```json
[
  "An empty list prints \"No books yet.\"",
  "Existing nonempty output remains unchanged."
]
```

Use the JSON escapes for multiline strings; layout whitespace outside the
strings is JSON syntax. Requirements `[]` clears the list on update; criteria
must remain nonempty. An empty description file clears the description.

```text
agentrelay memory add --project PROJECT_ID --title "Notes" --body-file "project notes.md"
agentrelay memory update MEMORY_ID --body-file "updated notes.md"
agentrelay task create --project PROJECT_ID --title "Empty state" --description-file "description.md" --requirements-file requirements.json --criteria-file criteria.json
agentrelay task update TASK_ID --description-file "updated description.md" --criteria-file criteria.json
```

Each file option is mutually exclusive with its inline equivalent, even if
the inline description is explicitly empty (`--description ""` or
`--description=`). An omitted description defaults to empty on task creation
and leaves the existing description unchanged on update. Use `-`
instead of `FILE` to read from binary stdin; at most one task field may read
stdin in a command. The entire input is read and validated before the
command-specific mutation. Existing text limits (256 KiB per UTF-8 field,
no NUL, nonempty required text), array limit (256 entries), JSON nesting
and record limits (2 MiB) remain in force. The JSON list file itself is
also limited to 2 MiB. Malformed JSON, invalid encoding and oversized inputs
are rejected. A plain-text BOM, if present, is retained as a text character.
Files must be regular files. `-` is reserved for streams on these options;
use an absolute path if a real file is named `-`.

## Exchange streams

```text
agentrelay handoff export TASK_ID --out - --format json
agentrelay handoff export TASK_ID --out - --format markdown
agentrelay review export TASK_ID --out - --format text
agentrelay proposal import -
agentrelay review import -
```

The two imports read one bounded UTF-8 JSON envelope through EOF, with the
same strict parsing, digest binding and idempotence as file imports. They do
not accept Markdown fences, concatenated records or a human decision.

For `--out -`, stdout contains **only the document bytes** (the exact same
bytes as a file export of the same snapshot/format); metadata containing the
record ID and hash, context warnings and errors go to stderr. JSON document
output uses the canonical representation. Markdown/text documents still
include the full frozen JSON and response template. File exports retain their
existing JSON metadata on stdout and non-overwriting file publication.

Snapshot creation commits before document publication, as with file exports.
A broken pipe, interrupted write or flush error returns exit 1 with the saved
record identity; retry the same task/revision or proposal to another stream
or new file. A stream may contain partial bytes on failure; consumers must
check exit status before using it. An interrupted read reports an error
before command-specific mutation. Normal EOF is the input boundary: plain
text has no framing to distinguish a deliberately short input from a producer
that closed the stream early. JSON truncated in the middle of a record is
rejected. Keep human decision confirmation as an independent explicit action.

## Bash (Linux/WSL)

Run in an initialized workspace with the intended AgentRelay environment.
Use a full or unique short ID, or capture a full UUID with `--format id`.
The following uses the selected Python directly (set `AR_PYTHON` to its path).

```bash
AR_PYTHON=python3
project=$("$AR_PYTHON" -m agentrelay project create --name "Reading list" --format id) || exit
memory=$("$AR_PYTHON" -m agentrelay memory add --project "$project" --title Notes --body-file - --format id < "body input.txt") || exit
task=$("$AR_PYTHON" -m agentrelay task create --project "$project" --title "Empty state" --description-file "description.md" --requirements-file requirements.json --criteria-file criteria.json --format id) || exit
"$AR_PYTHON" -m agentrelay handoff export "$task" --memory "$memory" --out - > "handoff stream.json" || exit
# After manually obtaining the assistant response:
"$AR_PYTHON" -m agentrelay proposal import - < "proposal input.json" || exit
"$AR_PYTHON" -m agentrelay review export "$task" --out - > "review stream.json" || exit
# After manually obtaining an independent review:
"$AR_PYTHON" -m agentrelay review import - < "review input.json" || exit
```

Bash redirection preserves bytes; quoted paths and separate arguments keep
file contents out of the shell.

## Windows PowerShell

Prefer direct file options for text and JSON inputs, and file exports when
you need protected non-overwriting output. Use your intended interpreter
(replace the example path), with the package installed or source mode configured:

```powershell
$python = 'C:\Path To Environment\Scripts\python.exe'
$project = & $python -m agentrelay project create --name "Reading list" --format id
if ($LASTEXITCODE -ne 0) { throw "Project creation failed" }
$memory = & $python -m agentrelay memory add --project $project --title Notes --body-file "body input.txt" --format id
if ($LASTEXITCODE -ne 0) { throw "Memory capture failed" }
$task = & $python -m agentrelay task create --project $project --title "Empty state" --description-file "description.md" --requirements-file requirements.json --criteria-file criteria.json --format id
if ($LASTEXITCODE -ne 0) { throw "Task creation failed" }
```

Windows PowerShell 5.1 text pipelines and redirection can transcode data or
change newlines. To demonstrate byte-exact native stdin/stdout redirection
without interpolating Markdown or JSON into the shell, use `cmd.exe` and
PowerShell's Windows stop-parsing token with the known interpreter, IDs and
literal filenames. This pattern was tested on Windows PowerShell 5.1,
including interpreter and workspace paths containing spaces.

```powershell
$env:AR_PYTHON = $python
$env:AR_PROJECT = $project
$env:AR_TASK = $task
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay memory add --project %AR_PROJECT% --title More-notes --body-file - --format id < "additional notes.txt" > "memory id.txt""
if ($LASTEXITCODE -ne 0) { throw "Memory capture failed" }
$env:AR_MEMORY = (Get-Content "memory id.txt").Trim()
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay handoff export %AR_TASK% --memory %AR_MEMORY% --out - > "handoff stream.json""
if ($LASTEXITCODE -ne 0) { throw "Handoff export failed" }
# After manually obtaining the assistant response:
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay proposal import - < "proposal input.json""
if ($LASTEXITCODE -ne 0) { throw "Proposal import failed" }
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay review export %AR_TASK% --out - > "review stream.json""
if ($LASTEXITCODE -ne 0) { throw "Review export failed" }
# After manually obtaining an independent review:
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay review import - < "review input.json""
if ($LASTEXITCODE -ne 0) { throw "Review import failed" }
```

Only pass known interpreter paths, IDs and literal filenames to these
redirection examples. Never insert imported text into a shell command.
`Get-Content` above reads only the ASCII UUID, not the document. Both Bash
and `cmd.exe` shell `>` redirection can overwrite an existing file; choose
new destinations or use AgentRelay's protected `--out FILE` option instead.
