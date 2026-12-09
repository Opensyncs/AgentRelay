"""Workspace initialization and discovery."""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .errors import ConflictError, StorageError, ValidationError
from .storage import connect, migrate, utc_now, validate_existing

DIRECTORY = ".agentrelay"
DATABASE = "workspace.sqlite3"


def validate_name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("Name must not be empty.")
    value = value.strip()
    if len(value) > 128 or not value.isprintable():
        raise ValidationError("Name must be at most 128 printable characters.")
    return value


@dataclass(frozen=True)
class Workspace:
    root: Path
    id: str
    name: str
    created_at: str

    @property
    def database(self) -> Path:
        return self.root / DIRECTORY / DATABASE


def _root(path: Path) -> Path:
    try:
        root = path.resolve()
        if not root.is_dir():
            raise ValidationError(f"Workspace directory does not exist: {path}")
        return root
    except (OSError, RuntimeError) as exc:
        raise StorageError(f"Cannot access workspace directory: {exc}") from exc


def _marker_exists(root: Path) -> bool:
    marker = root / DIRECTORY
    return marker.exists() or marker.is_symlink()


def initialize(path: Path, name: str | None = None) -> Workspace:
    root = _root(path)
    name = validate_name(root.name if name is None else name)
    marker = root / DIRECTORY
    if any(_marker_exists(parent) for parent in (root, *root.parents)):
        raise ConflictError("A workspace already exists at this location or an ancestor.")
    try:
        marker.mkdir()
    except FileExistsError as exc:
        raise ConflictError(f"Workspace already exists: {marker}") from exc
    except OSError as exc:
        raise StorageError(f"Cannot create workspace: {exc}") from exc

    database = marker / DATABASE
    workspace = Workspace(root, str(uuid4()), name, utc_now())
    try:
        # Exclusive creation protects any existing database, even if initialization
        # is interrupted or another process attempts to initialize the same path.
        with database.open("xb"):
            pass
        with connect(database) as connection:
            migrate(
                connection,
                workspace_metadata=(workspace.id, workspace.name, workspace.created_at),
            )
    except (OSError, StorageError) as exc:
        raise StorageError(
            f"Workspace initialization failed; inspect {marker} before retrying: {exc}"
        ) from exc
    return workspace


def discover(path: Path, *, search_parents: bool = True, preflight=None,
             upgrade=True, on_snapshot=None) -> Workspace:
    start = _root(path)
    candidates = (start, *start.parents) if search_parents else (start,)
    for root in candidates:
        if _marker_exists(root):
            return _load(root, preflight, upgrade, on_snapshot)
    raise StorageError(f"No AgentRelay workspace found at {start}. Run agentrelay init.")


def _load(root: Path, preflight=None, upgrade=True, on_snapshot=None) -> Workspace:
    marker = root / DIRECTORY
    database = marker / DATABASE
    if marker.is_symlink() or database.is_symlink() or not database.is_file():
        raise StorageError(f"Invalid or incomplete workspace: {marker}")
    with connect(database, read_only=not upgrade) as connection:
        if not upgrade:
            connection.execute("BEGIN")
        checks = connection.execute("PRAGMA quick_check").fetchall()
        if len(checks) != 1 or checks[0][0] != "ok":
            raise StorageError("Database integrity check failed.")
        if upgrade:
            migrate(connection, preflight=preflight, on_snapshot=on_snapshot)
        else:
            validate_existing(connection)
            if preflight is not None:
                preflight(connection)
        rows = connection.execute("SELECT id, name, created_at FROM workspace").fetchall()
        if len(rows) != 1:
            raise StorageError("Workspace metadata is missing or invalid.")
        row = rows[0]
        return Workspace(root, row["id"], row["name"], row["created_at"])
