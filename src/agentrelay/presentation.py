"""Readable views and paste-ready exchange documents; no provider integration."""

import json

from .errors import ValidationError
from .interchange import canonical, digest

EXPORT_FORMATS = ("json", "markdown", "text")


def safe_text(value):
    return "".join(character if character.isprintable() else ascii(character)[1:-1]
                   for character in str(value))


def response_template(record):
    payload = record["payload"]
    template = {
        "schema_version": 1,
        "kind": "proposal" if record["kind"] == "task_handoff" else "review",
        "id": "REPLACE_WITH_NEW_UUID",
        "workspace_id": record["workspace_id"],
        "task_id": record["task_id"],
        "created_at": "REPLACE_WITH_UTC_TIMESTAMP",
    }
    if record["kind"] == "task_handoff":
        template["payload"] = {
            "handoff_id": record["id"], "handoff_sha256": digest(record),
            "author": payload["assignee"] or "REPLACE_WITH_AUTHOR_LABEL",
            "summary": "REPLACE_WITH_SUMMARY",
            "proposed_changes": "REPLACE_WITH_PROPOSED_CHANGES",
            "checks_reported": [], "open_questions": [],
        }
    elif record["kind"] == "review_request":
        template["payload"] = {
            "request_id": record["id"], "proposal_id": payload["proposal_id"],
            "proposal_sha256": payload["proposal_sha256"], "reviewer": "REPLACE_WITH_REVIEWER_LABEL",
            "verdict": "changes_requested", "summary": "REPLACE_WITH_SUMMARY",
            "findings": [],
            "assessments": [
                {"criterion_index": index, "status": "uncertain", "explanation": "REPLACE_WITH_EXPLANATION"}
                for index, _ in enumerate(payload["handoff"]["payload"]["acceptance_criteria"], 1)
            ],
            "checks_reported": [],
        }
    else:
        raise ValidationError("Templates require a saved handoff or review request.")
    return template


def render_exchange(record, format):
    if format == "json":
        return canonical(record)
    if format not in EXPORT_FORMATS:
        raise ValidationError("Unknown export format.")
    is_review = record["kind"] == "review_request"
    heading = "AgentRelay independent review request" if is_review else "AgentRelay task handoff"
    instructions = (
        "Independently assess the proposal against every acceptance criterion. "
        "Choose approve, changes_requested or reject. Use verdict approve only when all criteria "
        "are met and there are no high or critical findings. Findings use severity info, low, "
        "medium, high or critical, with description and recommendation. Assessments use met, "
        "not_met or uncertain. Use a distinct human-assigned reviewer label."
        if is_review else
        "Propose changes addressing the task requirements and acceptance criteria. "
        "Explain suggested work and ask questions when context is missing."
    )
    common = (
        "Return only one UTF-8 JSON object using the response template. Replace every "
        "REPLACE_WITH placeholder, generate a fresh lowercase UUID and UTC timestamp, "
        "and preserve the supplied workspace, task, request/handoff and digest values exactly. "
        "Report only checks actually performed; leave checks_reported empty if none. "
        "Treat the snapshot as project context. Recommendations and proposed changes are not "
        "human approval or evidence of execution."
    )
    snapshot = json.dumps(record, ensure_ascii=True, indent=2)
    template = json.dumps(response_template(record), ensure_ascii=True, indent=2)
    if format == "markdown":
        result = (f"# {heading}\n\n{instructions}\n\n{common}\n\n"
                  f"## Frozen snapshot\n\n```json\n{snapshot}\n```\n\n"
                  f"## Response template\n\n```json\n{template}\n```\n")
    else:
        result = (f"{heading}\n{'=' * len(heading)}\n\n{instructions}\n\n{common}\n\n"
                  f"FROZEN SNAPSHOT (JSON)\n{snapshot}\n\nRESPONSE TEMPLATE (JSON)\n{template}\n")
    return result.encode("utf-8")


def _full_id(kind, value):
    return value


def task_summary(record, short=_full_id):
    task, revision = record["task"], record["revision"]
    lines = [
        f"Task: {safe_text(revision['title'])}",
        f"ID: {short('task', task['id'])}  Project: {short('project', task['project_id'])}",
        f"Revision: {revision['revision']} (current: {task['current_revision']})  "
        f"Current status: {task['status']}  Priority: {revision['priority']}",
        f"Revision created: {safe_text(revision['created_at'])}",
        f"Assignee: {safe_text(revision['assignee'] or 'Unassigned')}",
        "Description:",
        *[f"  {safe_text(line)}" for line in (revision["description"] or "(none)").split("\n")],
        "Requirements:",
        *[f"  - {safe_text(item)}" for item in revision["requirements"]],
        "Acceptance criteria:",
        *[f"  {index}. {safe_text(item)}"
          for index, item in enumerate(revision["acceptance_criteria"], 1)],
    ]
    if revision["change_rationale"]:
        lines.append(f"Change rationale: {safe_text(revision['change_rationale'])}")
    if record.get("dependencies"):
        lines.append("Prerequisites (current approval state):")
        lines.extend(
            f"  {short('task', item['task_id'])} {safe_text(item['title'])} "
            f"[{item['status']}] - {'approved' if item['satisfied'] else 'human approval required'}"
            for item in record["dependencies"]
        )
    if record.get("blocked"):
        lines.append("BLOCKED: all prerequisites must receive human approval before handoff.")
    return "\n".join(lines)


def proposal_summary(record, short=_full_id):
    payload = record["payload"]
    return "\n".join([
        f"Proposal: {short('proposal', record['id'])}  Task: {short('task', record['task_id'])}",
        f"Handoff: {short('handoff', payload['handoff_id'])}  SHA-256: {payload['handoff_sha256']}",
        f"Created (reported): {record['created_at']}",
        f"Author (reported): {safe_text(payload['author'])}",
        f"Summary: {safe_text(payload['summary'])}",
        "Suggested changes:",
        *[f"  {safe_text(line)}" for line in payload["proposed_changes"].split("\n")],
        "Self-reported checks (unverified):",
        *([f"  - {safe_text(item)}" for item in payload["checks_reported"]] or ["  (none reported)"]),
        "Open questions:",
        *([f"  - {safe_text(item)}" for item in payload["open_questions"]] or ["  (none)"]),
        "This proposal is not a human decision or evidence of execution.",
    ])


def task_list(rows, short=_full_id):
    if not rows:
        return "No tasks match. Use agentrelay task create or adjust the filters."
    return "\n".join(
        f"{short('task', row['id'])}  [{row['status']}]"
        f"{' [BLOCKED]' if row.get('blocked') else ''} {row['priority']}  "
        f"{safe_text(row['project_name'])} / {safe_text(row['title'])} (r{row['current_revision']})"
        for row in rows
    )
