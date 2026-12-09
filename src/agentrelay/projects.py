"""Project metadata operations; all supplied content is stored as text."""

from dataclasses import dataclass
import sqlite3
from uuid import UUID, uuid4

from .errors import ConflictError, ValidationError
from .storage import connect, transaction, utc_now
from .workspace import Workspace, validate_name


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    description: str
    created_at: str
    updated_at: str


def _description(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError("Description must be text.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValidationError("Description must be valid UTF-8 text.") from exc
    if size > 256 * 1024 or "\x00" in value:
        raise ValidationError("Description exceeds 256 KiB or contains a NUL character.")
    return value


def _project_id(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationError("Project ID must be a UUID.") from exc


class ProjectRepository:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def _get(self, connection: sqlite3.Connection, project_id: str) -> Project:
        row = connection.execute(
            """SELECT id, name, description, created_at, updated_at FROM projects
               WHERE id = ? AND workspace_id = ?""",
            (project_id, self.workspace.id),
        ).fetchone()
        if row is None:
            raise ConflictError(f"Project not found: {project_id}")
        return Project(**dict(row))

    def create(self, name: str, description: str = "") -> Project:
        name = validate_name(name)
        description = _description(description)
        timestamp = utc_now()
        project = Project(str(uuid4()), name, description, timestamp, timestamp)
        with connect(self.workspace.database) as connection, transaction(connection):
            self._ensure_unique(connection, name)
            connection.execute(
                """INSERT INTO projects
                   (id, workspace_id, name, name_key, description, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (project.id, self.workspace.id, name, name.casefold(), description,
                 timestamp, timestamp),
            )
        return project

    def get(self, project_id: str) -> Project:
        with connect(self.workspace.database) as connection:
            return self._get(connection, _project_id(project_id))

    def list(self) -> list[Project]:
        with connect(self.workspace.database) as connection:
            rows = connection.execute(
                """SELECT id, name, description, created_at, updated_at FROM projects
                   WHERE workspace_id = ? ORDER BY name_key, id""",
                (self.workspace.id,),
            )
            return [Project(**dict(row)) for row in rows]

    def update(
        self, project_id: str, *, name: str | None = None, description: str | None = None
    ) -> Project:
        project_id = _project_id(project_id)
        if name is None and description is None:
            raise ValidationError("Provide a name or description to update.")
        if name is not None:
            name = validate_name(name)
        if description is not None:
            description = _description(description)
        with connect(self.workspace.database) as connection, transaction(connection):
            current = self._get(connection, project_id)
            new_name = current.name if name is None else name
            new_description = current.description if description is None else description
            self._ensure_unique(connection, new_name, project_id)
            connection.execute(
                """UPDATE projects SET name = ?, name_key = ?, description = ?, updated_at = ?
                   WHERE id = ? AND workspace_id = ?""",
                (new_name, new_name.casefold(), new_description, utc_now(),
                 project_id, self.workspace.id),
            )
            return self._get(connection, project_id)

    @staticmethod
    def _ensure_unique(
        connection: sqlite3.Connection, name: str, project_id: str = ""
    ) -> None:
        if connection.execute(
            "SELECT 1 FROM projects WHERE name_key = ? AND id != ?",
            (name.casefold(), project_id),
        ).fetchone():
            raise ConflictError(f"A project named {name!r} already exists.")
