# Independent reviews and human decisions

Milestone 1.3 completes the manual review and approval workflow. A review is an assistant's recommendation about a frozen proposal. A decision is a separate, explicitly confirmed local action by a human. Neither is evidence that code was executed or tests actually passed.

## Export and share a review request

Follow the [manual handoff guide](HANDOFFS.md) to create a task, export its handoff and import a proposal. Use full UUIDs or unique short CLI identifiers for the task and proposal. Interchange JSON still requires full UUIDs.

```text
agentrelay review export TASK_ID --proposal PROPOSAL_ID --out review-request.json
```

The request includes the exact original handoff, selected memory, proposal, and proposal SHA-256. Share this file manually with independent assistants, along with the [review format example](../examples/reading-list-review-a.json). No provider is contacted by AgentRelay. A single frozen request can be shared with multiple reviewers. Re-export to another filename if necessary; existing files are never overwritten. Review requests for historical proposals can be re-exported by explicit proposal ID but cannot reopen a review cycle.

For a paste-ready document with the frozen request and response template:

```text
agentrelay review export TASK_ID --out review.md --format markdown
agentrelay review template PROPOSAL_ID
```

Use `--format text` for a plain-text equivalent. The template pre-fills the request/proposal binding and all criterion indices; each reviewer must replace the placeholders and use a distinct label and UUID.

Use `--out -` to stream the same JSON, Markdown or text document to stdout with metadata on stderr. See [file and stream input/output](FILE_STREAMS.md).

Suggested reviewer prompt:

> Review the supplied proposal against the original task and every acceptance criterion. Return only an AgentRelay v1 review JSON object. Copy the request ID, proposal ID, proposal SHA-256, workspace ID, and task ID exactly. Generate a fresh lowercase UUID and UTC timestamp. Use the human-assigned reviewer label. Give an independent recommendation, specific findings and recommended changes, and assess every criterion by its 1-based index. Report only checks you actually performed, or an empty list if none. Mark uncertain criteria as uncertain.

Choose different human-assigned labels for the author and each reviewer. Labels are compared case-insensitively, but do not authenticate the people or assistants behind them.

## Import and compare reviews

Save each response as UTF-8 JSON without Markdown fences:

```text
agentrelay review import reviewer-a.json
agentrelay review import reviewer-b.json
agentrelay review list PROPOSAL_ID
agentrelay review show REVIEW_ID
agentrelay review compare PROPOSAL_ID
```

The comparison shows the exact proposal and its reported checks, each reviewer's recommendation, findings, independently reported checks, and criterion-by-criterion assessments. `conflicting_verdicts` indicates differing recommendations; `recommendations_allow_approval` means all imported reviewers recommend approval. `approval_eligible` additionally requires the current revision and `reviewed` task status.

The [versioned JSON schema](../schemas/interchange-v1.json) defines the four interchangeable record kinds. Review payload fields include:

| Field | Meaning |
| --- | --- |
| `request_id`, `proposal_id`, `proposal_sha256` | Exact frozen request and proposal binding |
| `reviewer` | Human-assigned participant label |
| `verdict` | `approve`, `changes_requested`, or `reject` recommendation |
| `summary` | Review summary |
| `findings` | Objects with `severity`, `description`, `recommendation` |
| `assessments` | Objects with 1-based `criterion_index`, `status`, `explanation` |
| `checks_reported` | Self-reported checks, not verified test results |

Finding severities are `info`, `low`, `medium`, `high`, and `critical`. Assessment statuses are `met`, `not_met`, and `uncertain`. Every criterion must be assessed exactly once. An approving recommendation requires all criteria marked `met` and no high or critical findings. Reviewers may assess a proposal at the design level; they should explain limitations instead of claiming tests ran.

The original interchange limits still apply, including a 2 MiB maximum for the combined review request. Duplicate identical imports are idempotent; conflicting IDs, duplicate reviewer labels, author self-reviews, wrong digests and new reviews of closed or stale revisions are rejected.

`agentrelay review import -` reads one bounded UTF-8 JSON response from stdin. It uses the same validation and revision binding as file input; it cannot record a human decision.

## Record a human decision

Approval requires at least one approving review and no negative recommendation for the exact current proposal. A conflicting review cannot be overridden by majority vote.

```text
agentrelay decision approve TASK_ID --proposal PROPOSAL_ID --human maintainer
agentrelay decision request-changes TASK_ID --proposal PROPOSAL_ID --human maintainer --explanation "Add regression coverage."
agentrelay decision reject TASK_ID --human maintainer --explanation "Task no longer needed."
agentrelay decision history TASK_ID
```

Each decision displays the target revision, current proposal, recommendations, outcome, and human label. Type `APPROVE`, `REQUEST-CHANGES`, or `REJECT` as prompted to confirm; any other response cancels the decision. There is no automatic confirmation flag. Explanations are optional. Approval and revision requests require a reviewed proposal; rejection is possible in any nonterminal state. The target and review set are revalidated under a database write lock after confirmation.

Decision history records the human label, timestamp, outcome, explanation, revision, proposal ID/digest when present, and the review IDs considered. An assistant cannot import a human decision. Approval records permission, not execution.

## Request a fresh revision

After a human requests changes, create a new draft revision:

```text
agentrelay task update TASK_ID --reason "Include nonempty regression coverage."
agentrelay handoff export TASK_ID --out revision-2.json
```

Changing task fields also creates a new draft; when no new reason is supplied, the prior human change-request explanation is carried forward (or a generic change rationale if none was supplied). Repeat proposal and review exchange for the new revision. Old reviews remain inspectable and cannot qualify a new revision for approval. Tasks under review must receive a human revision request or rejection before further edits. Approved and rejected tasks are terminal; subsequent work requires a new task.

## Example: conflicting reviewers

The fictional [review request](../examples/reading-list-review-request.json) accompanies the reading-list empty-state proposal from the handoff guide. [Reviewer A](../examples/reading-list-review-a.json) approves the design; [Reviewer B](../examples/reading-list-review-b.json) requests a regression test and expresses uncertainty about nonempty output. Neither claims tests were run. AgentRelay displays the conflict and blocks approval until a new proposal revision receives eligible reviews. The examples form a matching format-reference set rather than importable records for a new workspace.
