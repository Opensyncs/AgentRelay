"""Persistent tasks, immutable revisions and manual handoffs."""

from dataclasses import dataclass, asdict
import json
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from .dependencies import (blocked, dependency_details, dependency_ids,
                           require_approved, validate_dependencies)
from .errors import ConflictError, StorageError, ValidationError
from .interchange import (
    PRIORITIES, canonical, digest, identifier, label, read_proposal, strings, text,
    validate, write_export,
)
from .storage import connect, transaction, utc_now
from .memory import MemoryRepository
from .presentation import EXPORT_FORMATS, render_exchange
from .workspace import Workspace

STATUSES = ("draft", "handed_off", "proposed", "in_review", "reviewed",
            "changes_requested", "approved", "rejected")
TASK_SORTS = ("created", "updated", "title", "priority", "status")


@dataclass(frozen=True)
class TaskRevision:
    title: str
    description: str
    requirements: list[str]
    acceptance_criteria: list[str]
    priority: str
    assignee: str | None

    def validated(self):
        if self.priority not in PRIORITIES:
            raise ValidationError("Invalid priority.")
        return TaskRevision(
            label(self.title, "title"),
            text(self.description, "description"),
            strings(self.requirements, "requirements"),
            strings(self.acceptance_criteria, "acceptance criteria", required=True),
            self.priority,
            None if self.assignee is None else label(self.assignee, "assignee"),
        )


class TaskRepository:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def _project(self, connection, project_id):
        identifier(project_id, "project ID")
        if not connection.execute(
            "SELECT 1 FROM projects WHERE id = ? AND workspace_id = ?",
            (project_id, self.workspace.id),
        ).fetchone():
            raise ConflictError(f"Project not found: {project_id}")

    def _task(self, connection, task_id):
        identifier(task_id, "task ID")
        row = connection.execute(
            """SELECT t.* FROM tasks t JOIN projects p ON p.id = t.project_id
               WHERE t.id = ? AND p.workspace_id = ?""",
            (task_id, self.workspace.id),
        ).fetchone()
        if row is None:
            raise ConflictError(f"Task not found: {task_id}")
        return dict(row)

    @staticmethod
    def _revision(connection, task_id, revision):
        row = connection.execute(
            "SELECT * FROM task_revisions WHERE task_id = ? AND revision = ?",
            (task_id, revision),
        ).fetchone()
        if row is None:
            raise ConflictError(f"Task revision not found: {revision}")
        result = dict(row)
        for field in ("requirements", "acceptance_criteria"):
            result[field] = json.loads(result[field])
        return result

    @staticmethod
    def _event(connection, task_id, revision, kind, record_id=None):
        return connection.execute(
            """INSERT INTO task_events (task_id, task_revision, kind, record_id, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (task_id, revision, kind, record_id, utc_now()),
        ).lastrowid

    @staticmethod
    def _insert_revision(connection, task_id, number, revision, rationale=None):
        connection.execute(
            """INSERT INTO task_revisions
               (task_id, revision, title, description, requirements, acceptance_criteria,
                priority, assignee, created_at, change_rationale)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (task_id, number, revision.title, revision.description,
             json.dumps(revision.requirements), json.dumps(revision.acceptance_criteria),
             revision.priority, revision.assignee, utc_now(), rationale),
        )

    def _record_dependencies(self, connection, task_id, revision, previous, current):
        if current:
            connection.executemany(
                "INSERT INTO task_dependencies VALUES (?, ?, ?)",
                [(task_id, revision, item) for item in current],
            )
        added = sorted(set(current) - set(previous))
        removed = sorted(set(previous) - set(current))
        if added or removed:
            event_id = self._event(connection, task_id, revision, "dependencies_changed")
            connection.executemany(
                "INSERT INTO task_dependency_events VALUES (?, ?, ?)",
                [(event_id, item, "added") for item in added]
                + [(event_id, item, "removed") for item in removed],
            )

    def _record(self, connection, task, revision):
        prerequisites = dependency_details(connection, task["id"], revision)[task["id"]]
        return {"task": task, "revision": self._revision(connection, task["id"], revision),
                "dependencies": prerequisites,
                "blocked": revision == task["current_revision"] and blocked(task, prerequisites)}

    def create(self, project_id, revision: TaskRevision, *, depends_on=None, rationale=None):
        revision = revision.validated()
        if rationale is not None:
            text(rationale, "change rationale", required=True)
        task_id = str(uuid4())
        with connect(self.workspace.database) as connection, transaction(connection):
            self._project(connection, project_id)
            prerequisites = validate_dependencies(connection, project_id, task_id,
                                                  [] if depends_on is None else depends_on)
            connection.execute(
                "INSERT INTO tasks VALUES (?, ?, 1, 'draft', ?)",
                (task_id, project_id, utc_now()),
            )
            self._insert_revision(connection, task_id, 1, revision, rationale)
            self._event(connection, task_id, 1, "created")
            self._record_dependencies(connection, task_id, 1, [], prerequisites)
            return self._record(connection, self._task(connection, task_id), 1)

    def get(self, task_id, revision=None):
        with connect(self.workspace.database) as connection, connection:
            connection.execute("BEGIN")
            task = self._task(connection, task_id)
            number = task["current_revision"] if revision is None else revision
            return self._record(connection, task, number)

    def _list_rows(self, connection, project_id=None):
        if project_id is not None:
            self._project(connection, project_id)
        rows = [dict(row) for row in connection.execute(
            """SELECT t.*, r.title, r.priority, r.assignee, r.description,
                      r.requirements, r.acceptance_criteria, p.name AS project_name,
                      COALESCE((SELECT MAX(e.created_at) FROM task_events e
                                WHERE e.task_id = t.id), t.created_at) AS updated_at,
                      proposal.id AS proposal_id, q.id AS review_request_id,
                      (SELECT COUNT(*) FROM reviews v WHERE v.request_id = q.id) AS review_count
               FROM tasks t JOIN projects p ON p.id = t.project_id
               JOIN task_revisions r ON r.task_id = t.id AND r.revision = t.current_revision
               LEFT JOIN handoffs h ON h.task_id = t.id AND h.task_revision = t.current_revision
               LEFT JOIN proposals proposal ON proposal.handoff_id = h.id
               LEFT JOIN review_requests q ON q.proposal_id = proposal.id
               WHERE p.workspace_id = ? AND (? IS NULL OR t.project_id = ?)
               ORDER BY t.created_at, t.id""",
            (self.workspace.id, project_id, project_id),
        )]
        prerequisites = dependency_details(connection)
        for row in rows:
            row["dependencies"] = prerequisites[row["id"]]
            row["blocked"] = blocked(row, row["dependencies"])
        return rows

    @staticmethod
    def _summary(row):
        return {key: value for key, value in row.items()
                if key not in ("description", "requirements", "acceptance_criteria")}

    def list(self, project_id=None, *, search=None, status=None, priority=None,
             assignee=None, sort="created", descending=False):
        if status is not None and status not in (*STATUSES, "blocked"):
            raise ValidationError("Unknown task status.")
        if priority is not None and priority not in PRIORITIES:
            raise ValidationError("Unknown task priority.")
        if sort not in TASK_SORTS:
            raise ValidationError("Unknown task sort order.")
        if search is not None:
            search = text(search, "search", required=True).casefold()
        if assignee is not None:
            assignee = label(assignee, "assignee filter").casefold()
        with connect(self.workspace.database) as connection, connection:
            connection.execute("BEGIN")
            rows = self._list_rows(connection, project_id)
        results = []
        for row in rows:
            if status == "blocked" and not row["blocked"]:
                continue
            if status is not None and status != "blocked" and row["status"] != status:
                continue
            if priority is not None and row["priority"] != priority:
                continue
            if assignee is not None and (row["assignee"] or "").casefold() != assignee:
                continue
            if search is not None:
                fields = [row["id"], row["title"], row["description"], row["project_name"],
                          row["assignee"] or "",
                          *json.loads(row["requirements"]), *json.loads(row["acceptance_criteria"])]
                if not any(search in field.casefold() for field in fields):
                    continue
            results.append(self._summary(row))
        keys = {
            "created": lambda row: row["created_at"],
            "updated": lambda row: row["updated_at"],
            "title": lambda row: row["title"].casefold(),
            "priority": lambda row: PRIORITIES.index(row["priority"]),
            "status": lambda row: STATUSES.index(row["status"]),
        }
        return sorted(results, key=keys[sort], reverse=descending)

    def update(self, task_id, *, rationale=None, depends_on=None, **changes):
        if rationale is not None:
            text(rationale, "change rationale", required=True)
        if not changes and rationale is None and depends_on is None:
            raise ValidationError("Supply task changes or a revision rationale.")
        with connect(self.workspace.database) as connection, transaction(connection):
            task = self._task(connection, task_id)
            if task["status"] not in ("draft", "handed_off", "proposed", "changes_requested"):
                raise ConflictError("Task cannot be revised in its current state; record a human decision first.")
            if task["status"] == "changes_requested" and rationale is None:
                decision = connection.execute(
                    """SELECT explanation FROM decisions WHERE task_id = ?
                       AND task_revision = ? AND outcome = 'changes_requested'""",
                    (task_id, task["current_revision"]),
                ).fetchone()
                if decision is None:
                    raise StorageError("Task is missing its recorded human change request.")
                rationale = decision["explanation"] or "Human requested changes."
            old = self._revision(connection, task_id, task["current_revision"])
            fields = TaskRevision.__dataclass_fields__
            if not changes.keys() <= fields.keys():
                raise ValidationError("Unknown task field.")
            values = {field: old[field] for field in fields}
            values.update(changes)
            revision = TaskRevision(**values).validated()
            number = task["current_revision"]
            previous = dependency_ids(connection, task_id, number)
            prerequisites = previous if depends_on is None else validate_dependencies(
                connection, task["project_id"], task_id, depends_on,
            )
            if prerequisites != previous and rationale is None:
                raise ValidationError("Provide a human rationale (--reason) for dependency changes.")
            if (asdict(revision) == {field: old[field] for field in fields}
                    and prerequisites == previous and rationale is None):
                return self._record(connection, task, number)
            number += 1
            self._insert_revision(connection, task_id, number, revision, rationale)
            connection.execute(
                "UPDATE tasks SET current_revision = ?, status = 'draft' WHERE id = ?",
                (number, task_id),
            )
            self._event(connection, task_id, number, "revised")
            self._record_dependencies(connection, task_id, number, previous, prerequisites)
            return self._record(connection, self._task(connection, task_id), number)

    def history(self, task_id):
        with connect(self.workspace.database) as connection:
            self._task(connection, task_id)
            return [dict(row) for row in connection.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)
            )]

    def dependency_history(self, task_id):
        with connect(self.workspace.database) as connection:
            self._task(connection, task_id)
            if connection.execute("PRAGMA user_version").fetchone()[0] < 4:
                return []
            return [dict(row) for row in connection.execute(
                """SELECT e.id AS event_id, e.task_id, e.task_revision, d.prerequisite_id,
                          d.action, r.change_rationale AS rationale, e.created_at
                   FROM task_dependency_events d JOIN task_events e ON e.id = d.event_id
                   JOIN task_revisions r ON r.task_id = e.task_id AND r.revision = e.task_revision
                   WHERE e.task_id = ? ORDER BY e.id, d.prerequisite_id""", (task_id,),
            )]

    def handoff(self, task_id, revision=None, memory_ids=None, *, preview=False):
        with connect(self.workspace.database) as connection, transaction(connection):
            task = self._task(connection, task_id)
            current = task["current_revision"]
            number = current if revision is None else revision
            existing = connection.execute(
                "SELECT envelope FROM handoffs WHERE task_id = ? AND task_revision = ?",
                (task_id, number),
            ).fetchone()
            if existing:
                record = json.loads(existing["envelope"])
                if memory_ids is not None and list(memory_ids) != [
                    entry["entry_id"] for entry in record["payload"]["context"]
                ]:
                    raise ConflictError("Handoff context is frozen; create a new task revision.")
                return record
            if number != current or task["status"] != "draft":
                raise ConflictError("Only a current draft revision can create a handoff.")
            require_approved(connection, task_id, number)
            data = self._revision(connection, task_id, number)
            previous = connection.execute(
                """SELECT p.id FROM proposals p JOIN handoffs h ON h.id = p.handoff_id
                   WHERE h.task_id = ? AND h.task_revision < ?
                   ORDER BY h.task_revision DESC LIMIT 1""",
                (task_id, number),
            ).fetchone()
            record = {
                "schema_version": 1, "kind": "task_handoff", "id": str(uuid4()),
                "workspace_id": self.workspace.id, "task_id": task_id,
                "created_at": utc_now(),
                "payload": {
                    **{field: data[field] for field in TaskRevision.__dataclass_fields__},
                    "project_id": task["project_id"], "task_revision": number,
                    "context": MemoryRepository(self.workspace).snapshot(
                        connection, task["project_id"], memory_ids or []
                    ),
                    "previous_proposal_id": previous["id"] if previous else None,
                    "change_rationale": data["change_rationale"],
                },
            }
            validate(record, "task_handoff")
            if preview:
                return record
            connection.execute(
                "INSERT INTO handoffs VALUES (?, ?, ?, ?, ?)",
                (record["id"], task_id, number, canonical(record).decode(), digest(record)),
            )
            connection.execute("UPDATE tasks SET status = 'handed_off' WHERE id = ?", (task_id,))
            self._event(connection, task_id, number, "handed_off", record["id"])
            return record

    def get_handoff(self, task_id, revision=None):
        with connect(self.workspace.database) as connection:
            task = self._task(connection, task_id)
            number = task["current_revision"] if revision is None else revision
            row = connection.execute(
                "SELECT envelope FROM handoffs WHERE task_id = ? AND task_revision = ?",
                (task_id, number),
            ).fetchone()
            if row is None:
                raise ConflictError("No saved handoff for this revision. Export the task handoff first.")
            return json.loads(row["envelope"])

    def export(self, task_id, path: Path | BinaryIO, revision=None, memory_ids=None, *, format="json"):
        if format not in EXPORT_FORMATS:
            raise ValidationError("Unknown export format.")
        record = self.handoff(task_id, revision, memory_ids)
        try:
            write_export(path, record, content=render_exchange(record, format))
        except (ConflictError, StorageError) as exc:
            raise type(exc)(
                f"{exc}; saved handoff {record['id']} (revision {record['payload']['task_revision']})."
            ) from exc
        return record

    def import_proposal(self, path: Path | BinaryIO):
        record = read_proposal(path)
        payload = record["payload"]
        checksum = digest(record)
        with connect(self.workspace.database) as connection, transaction(connection):
            if record["workspace_id"] != self.workspace.id:
                raise ConflictError("Proposal belongs to another workspace.")
            task = self._task(connection, record["task_id"])
            existing = connection.execute(
                "SELECT digest, envelope FROM proposals WHERE id = ?", (record["id"],)
            ).fetchone()
            if existing:
                if existing["digest"] == checksum:
                    return json.loads(existing["envelope"])
                raise ConflictError("Proposal ID already exists with different content.")
            handoff = connection.execute(
                "SELECT * FROM handoffs WHERE id = ? AND task_id = ?",
                (payload["handoff_id"], task["id"]),
            ).fetchone()
            if handoff is None or handoff["digest"] != payload["handoff_sha256"]:
                raise ConflictError("Proposal does not match a stored handoff and digest.")
            if handoff["task_revision"] != task["current_revision"] or task["status"] != "handed_off":
                raise ConflictError("Proposal is outdated or this revision already has a proposal.")
            for table in ("handoffs", "review_requests", "reviews", "decisions"):
                if connection.execute(f"SELECT 1 FROM {table} WHERE id = ?", (record["id"],)).fetchone():
                    raise ConflictError("Proposal ID conflicts with an existing record.")
            connection.execute(
                "INSERT INTO proposals VALUES (?, ?, ?, ?)",
                (record["id"], handoff["id"], canonical(record).decode(), checksum),
            )
            connection.execute("UPDATE tasks SET status = 'proposed' WHERE id = ?", (task["id"],))
            self._event(connection, task["id"], task["current_revision"], "proposed", record["id"])
        return record

    def proposal(self, proposal_id):
        identifier(proposal_id, "proposal ID")
        with connect(self.workspace.database) as connection:
            row = connection.execute(
                """SELECT p.envelope FROM proposals p JOIN handoffs h ON h.id = p.handoff_id
                   JOIN tasks t ON t.id = h.task_id JOIN projects j ON j.id = t.project_id
                   WHERE p.id = ? AND j.workspace_id = ?""",
                (proposal_id, self.workspace.id),
            ).fetchone()
            if row is None:
                raise ConflictError(f"Proposal not found: {proposal_id}")
            return json.loads(row["envelope"])
