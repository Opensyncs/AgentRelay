"""Consistent, read-only workspace overview."""

from collections import Counter

from .errors import ValidationError
from .presentation import _full_id, safe_text, task_list
from .storage import connect
from .tasks import STATUSES, TaskRepository


def dashboard(workspace, *, recent=5):
    if type(recent) is not int or not 0 <= recent <= 100:
        raise ValidationError("--recent must be between 0 and 100.")
    with connect(workspace.database) as connection, connection:
        connection.execute("BEGIN")
        projects = [dict(row) for row in connection.execute(
            "SELECT id, name FROM projects WHERE workspace_id = ? ORDER BY name_key, id",
            (workspace.id,),
        )]
        repository = TaskRepository(workspace)
        tasks = [repository._summary(row) for row in repository._list_rows(connection)]
        decisions = [dict(row) for row in connection.execute(
            """SELECT d.id, d.task_id, d.task_revision, d.proposal_id, d.outcome,
                      d.human_label, d.explanation, d.created_at, r.title, p.name AS project_name
               FROM decisions d JOIN tasks t ON t.id = d.task_id
               JOIN projects p ON p.id = t.project_id
               JOIN task_revisions r ON r.task_id = t.id AND r.revision = d.task_revision
               WHERE p.workspace_id = ? ORDER BY d.created_at DESC, d.id DESC LIMIT ?""",
            (workspace.id, recent),
        )]
    counts = Counter(task["project_id"] for task in tasks)
    statuses = Counter(task["status"] for task in tasks)
    blocked_tasks = [task for task in tasks if task["blocked"]]
    for project in projects:
        project["task_count"] = counts[project["id"]]
    return {
        "workspace": {"id": workspace.id, "name": workspace.name, "root": str(workspace.root)},
        "projects": projects,
        "status_counts": {status: statuses[status] for status in STATUSES},
        "tasks": tasks,
        "blocked_tasks": blocked_tasks,
        "blocked_count": len(blocked_tasks),
        "pending_reviews": [task for task in tasks if task["status"] in ("proposed", "in_review")],
        "pending_decisions": [task for task in tasks if task["status"] == "reviewed"],
        "recent_decisions": decisions,
    }


def render_dashboard(data, short=_full_id):
    lines = [f"Workspace: {safe_text(data['workspace']['name'])}",
             f"Location: {safe_text(data['workspace']['root'])}", "", "Projects:"]
    lines.extend(
        [f"  {short('project', p['id'])}  {safe_text(p['name'])} ({p['task_count']} tasks)"
         for p in data["projects"]] or ["  No projects. Run agentrelay project create --name NAME."]
    )
    lines.extend(["", "Task counts: " + " | ".join(
        f"{status}: {count}" for status, count in data["status_counts"].items()
    ), "", "Tasks:", task_list(data["tasks"], short),
        "", f"Blocked tasks ({data['blocked_count']}):"])
    for task in data["blocked_tasks"]:
        lines.append(f"  {short('task', task['id'])} {safe_text(task['title'])}")
        for item in task["dependencies"]:
            if not item["satisfied"]:
                lines.append(f"    requires {short('task', item['task_id'])} "
                             f"{safe_text(item['title'])} [{item['status']}] - human approval required")
    if not data["blocked_tasks"]:
        lines.append("  None.")
    lines.extend(["", "Pending reviews:"])
    for task in data["pending_reviews"]:
        command = (f"agentrelay review export {short('task', task['id'])} --out review-request.json --format markdown"
                   if task["status"] == "proposed" else "Await a response; run agentrelay review import FILE.")
        lines.append(f"  {safe_text(task['title'])} [{task['status']}] — {command}")
    if not data["pending_reviews"]:
        lines.append("  None.")
    lines.extend(["", "Pending human decisions:"])
    for task in data["pending_decisions"]:
        lines.append(f"  {safe_text(task['title'])} — agentrelay review compare {short('proposal', task['proposal_id'])}")
    if not data["pending_decisions"]:
        lines.append("  None.")
    lines.extend(["", "Recent human decisions:"])
    lines.extend(
        [f"  {d['created_at']}  {d['outcome']}  {safe_text(d['project_name'])} / "
         f"{safe_text(d['title'])} (r{d['task_revision']}) by {safe_text(d['human_label'])}"
         for d in data["recent_decisions"]] or ["  None."]
    )
    return "\n".join(lines)
