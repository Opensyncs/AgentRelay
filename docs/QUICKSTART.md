# Your first handoff in five minutes

**Goal:** create a local workspace, record a realistic task, and export a document ready to paste into any coding assistant. Five minutes after Python and the local wheel are available is the onboarding target; no API account, payment or network access is needed. Assistant response time is outside this estimate. The target is not a demonstrated new-user success rate.

## 1. Open a new workspace

Install AgentRelay using the [README](../README.md), or configure its offline source mode. Check `agentrelay --version` (expected: `agentrelay 0.2.0rc1`). The local release candidate's distribution is provisionally named `agentrelay-coordinator`; do not install unrelated packages with similar PyPI names. Run these examples in a new, existing project directory, separate from any other AgentRelay workspace.

```text
agentrelay init --name "Reading list"
agentrelay project create --name "Reading list CLI"
```

Copy the short project ID printed after `ID:`. Substitute it for `PROJECT_ID` below.
If the console command is missing, use the intended Python with `-m agentrelay doctor`
to diagnose installation and PATH.

## 2. Create a concrete task

This fictional reading-list CLI should display a friendly message when no books are saved. Keep nonempty output unchanged.

```text
agentrelay task create --project PROJECT_ID --title "Show empty reading list" --description "Display helpful text when no books are saved." --requirement "Preserve nonempty output." --criterion "An empty list prints No books yet." --priority normal --assignee assistant-a --format text
agentrelay dashboard
```

Copy the displayed short task ID for `TASK_ID`. To view the task without JSON:

```text
agentrelay task summary TASK_ID
```

## 3. Export and share

```text
agentrelay handoff export TASK_ID --out handoff.md --format markdown
```

**Your first handoff is ready.** Open `handoff.md`, inspect its contents and paste the entire document into ChatGPT, Claude, OpenCode, or any assistant of your choice. It contains the immutable task snapshot, instructions and a prefilled structured response template. The assistant only has to replace placeholders and provide its proposed changes.

Plain text works in the same way:

```text
agentrelay handoff export TASK_ID --out handoff.txt --format text
```

Both documents reference the same saved snapshot and digest. Neither command contacts an AI service.

## Optional: a one-command fictional demo

From the repository checkout, with the package installed or offline `PYTHONPATH` configured, create a new directory outside an existing workspace and run:

```powershell
# Windows PowerShell
$demo = Join-Path $env:TEMP ("agentrelay-demo-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $demo
python examples/quickstart.py $demo
Set-Location $demo
```

```sh
# Linux
demo="$(mktemp -d)"
python3 examples/quickstart.py "$demo"
cd "$demo"
```

The [quick-start script](../examples/quickstart.py) creates only fictional workspace data and a paste-ready Markdown handoff, prints the task and project IDs, and explains the next step. It rejects existing workspaces and output files. If installed in a virtual environment, use that environment's Python. The script does not create or approve any assistant response.

## 4. Return a proposal (optional continuation)

You can also retrieve just the prefilled template:

```text
agentrelay proposal template TASK_ID
```

Save the completed assistant response as `proposal.json` (UTF-8 JSON without Markdown fences). Import it deliberately, then copy its displayed proposal ID:

```text
agentrelay proposal import proposal.json --format text
agentrelay proposal summary PROPOSAL_ID
agentrelay dashboard
```

The proposal must reference the actual saved handoff and contain a new UUID and UTC timestamp. The [fictional proposal example](../examples/reading-list-proposal.json) illustrates the structure.

## 5. Review and decide

```text
agentrelay review export TASK_ID --out review.md --format markdown
```

Share the request with one or more independent reviewers. Each returns a separate JSON review with a distinct label and new UUID. The exported document contains a review response template; alternatively use `agentrelay review template PROPOSAL_ID`.

```text
agentrelay review import reviewer-a.json
agentrelay review compare PROPOSAL_ID
agentrelay decision approve TASK_ID --proposal PROPOSAL_ID --human maintainer
```

Only approve after reading the recommendations and confirming the action explicitly. Conflicting or negative recommendations block approval. See [reviews and decisions](REVIEWS.md) for revision requests and rejection.

## Everyday commands

```text
agentrelay dashboard
agentrelay task list --status draft --format text
agentrelay task search "empty" --priority normal --format text
agentrelay task list --sort priority --descending --format text
agentrelay task history TASK_ID
agentrelay backup --out workspace-backup.sqlite3
```

See the [backup and restore guide](BACKUPS.md) for recovering the workspace into a separate directory.
