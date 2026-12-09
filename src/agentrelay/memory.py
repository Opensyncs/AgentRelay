"""Project-scoped, explicitly selected, versioned memory."""

from uuid import uuid4

from .errors import ConflictError, ValidationError
from .interchange import MAX_ITEMS, identifier, label, text
from .storage import connect, transaction, utc_now
from .workspace import Workspace


class MemoryRepository:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def _project(self, connection, project_id):
        identifier(project_id, "project ID")
        if not connection.execute(
            "SELECT 1 FROM projects WHERE id = ? AND workspace_id = ?",
            (project_id, self.workspace.id),
        ).fetchone():
            raise ConflictError(f"Project not found: {project_id}")

    def _entry(self, connection, entry_id):
        identifier(entry_id, "memory ID")
        row = connection.execute(
            """SELECT m.id, m.project_id, m.current_revision, m.archived,
                      r.title, r.body, r.created_at
               FROM memory_entries m JOIN projects p ON p.id = m.project_id
               JOIN memory_revisions r ON r.entry_id = m.id AND r.revision = m.current_revision
               WHERE m.id = ? AND p.workspace_id = ?""",
            (entry_id, self.workspace.id),
        ).fetchone()
        if row is None:
            raise ConflictError(f"Memory entry not found: {entry_id}")
        return dict(row)

    def add(self, project_id, title, body):
        title, body = label(title, "memory title"), text(body, "memory body", required=True)
        entry_id = str(uuid4())
        with connect(self.workspace.database) as connection, transaction(connection):
            self._project(connection, project_id)
            connection.execute("INSERT INTO memory_entries VALUES (?, ?, 1, 0)",
                               (entry_id, project_id))
            connection.execute("INSERT INTO memory_revisions VALUES (?, 1, ?, ?, ?)",
                               (entry_id, title, body, utc_now()))
            return self._entry(connection, entry_id)

    def get(self, entry_id):
        with connect(self.workspace.database) as connection:
            return self._entry(connection, entry_id)

    def list(self, project_id):
        with connect(self.workspace.database) as connection:
            self._project(connection, project_id)
            return [dict(row) for row in connection.execute(
                """SELECT m.id, m.current_revision, m.archived, r.title
                   FROM memory_entries m JOIN memory_revisions r
                   ON r.entry_id = m.id AND r.revision = m.current_revision
                   WHERE m.project_id = ? ORDER BY r.title, m.id""", (project_id,)
            )]

    def update(self, entry_id, *, title=None, body=None):
        if title is None and body is None:
            raise ValidationError("Provide a memory title or body.")
        with connect(self.workspace.database) as connection, transaction(connection):
            entry = self._entry(connection, entry_id)
            if entry["archived"]:
                raise ConflictError("Archived memory cannot be updated.")
            title = entry["title"] if title is None else label(title, "memory title")
            body = entry["body"] if body is None else text(body, "memory body", required=True)
            revision = entry["current_revision"] + 1
            connection.execute("INSERT INTO memory_revisions VALUES (?, ?, ?, ?, ?)",
                               (entry_id, revision, title, body, utc_now()))
            connection.execute("UPDATE memory_entries SET current_revision = ? WHERE id = ?",
                               (revision, entry_id))
            return self._entry(connection, entry_id)

    def archive(self, entry_id):
        with connect(self.workspace.database) as connection, transaction(connection):
            self._entry(connection, entry_id)
            connection.execute("UPDATE memory_entries SET archived = 1 WHERE id = ?", (entry_id,))
            return self._entry(connection, entry_id)

    def snapshot(self, connection, project_id, entry_ids):
        if len(entry_ids) > MAX_ITEMS or len(set(entry_ids)) != len(entry_ids):
            raise ValidationError("Select at most 256 distinct memory entries.")
        result = []
        for entry_id in entry_ids:
            entry = self._entry(connection, entry_id)
            if entry["archived"] or entry["project_id"] != project_id:
                raise ConflictError("Memory must be active and belong to the task's project.")
            result.append({"entry_id": entry_id, "revision": entry["current_revision"],
                           "title": entry["title"], "body": entry["body"]})
        return result
