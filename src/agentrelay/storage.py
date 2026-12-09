"""SQLite connections, migration handling and transaction boundaries."""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from .errors import StorageError

APPLICATION_ID = 0x41524C59
MIGRATION_TABLE = """CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
)"""
MIGRATIONS = (
    (
        """CREATE TABLE workspace (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspace(id),
            name TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
    ),
    (
        """CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id),
            current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
            status TEXT NOT NULL CHECK (status IN ('draft', 'handed_off', 'proposed')),
            created_at TEXT NOT NULL,
            FOREIGN KEY (id, current_revision) REFERENCES task_revisions(task_id, revision)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        """CREATE TABLE task_revisions (
            task_id TEXT NOT NULL REFERENCES tasks(id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            requirements TEXT NOT NULL,
            acceptance_criteria TEXT NOT NULL,
            priority TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
            assignee TEXT,
            created_at TEXT NOT NULL,
            change_rationale TEXT,
            PRIMARY KEY (task_id, revision)
        )""",
        """CREATE TABLE handoffs (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            task_revision INTEGER NOT NULL,
            envelope TEXT NOT NULL,
            digest TEXT NOT NULL,
            UNIQUE (task_id, task_revision),
            FOREIGN KEY (task_id, task_revision) REFERENCES task_revisions(task_id, revision)
        )""",
        """CREATE TABLE proposals (
            id TEXT PRIMARY KEY,
            handoff_id TEXT NOT NULL UNIQUE REFERENCES handoffs(id),
            envelope TEXT NOT NULL,
            digest TEXT NOT NULL
        )""",
        """CREATE TABLE task_events (
            id INTEGER PRIMARY KEY,
            task_id TEXT NOT NULL,
            task_revision INTEGER NOT NULL,
            kind TEXT NOT NULL,
            record_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (task_id, task_revision) REFERENCES task_revisions(task_id, revision)
        )""",
        """CREATE TABLE memory_entries (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id),
            current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
            archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
            FOREIGN KEY (id, current_revision) REFERENCES memory_revisions(entry_id, revision)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        """CREATE TABLE memory_revisions (
            entry_id TEXT NOT NULL REFERENCES memory_entries(id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (entry_id, revision)
        )""",
        "CREATE INDEX tasks_project ON tasks(project_id)",
        "CREATE INDEX task_events_task ON task_events(task_id, id)",
    ),
    (
        """CREATE TABLE tasks_new (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id),
            current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
            status TEXT NOT NULL CHECK (status IN ('draft', 'handed_off', 'proposed',
                'in_review', 'reviewed', 'changes_requested', 'approved', 'rejected')),
            created_at TEXT NOT NULL,
            FOREIGN KEY (id, current_revision) REFERENCES task_revisions(task_id, revision)
                DEFERRABLE INITIALLY DEFERRED
        )""",
        "INSERT INTO tasks_new SELECT * FROM tasks",
        "DROP TABLE tasks",
        "ALTER TABLE tasks_new RENAME TO tasks",
        "CREATE INDEX tasks_project ON tasks(project_id)",
        """CREATE TABLE review_requests (
            id TEXT PRIMARY KEY,
            proposal_id TEXT NOT NULL UNIQUE REFERENCES proposals(id),
            envelope TEXT NOT NULL,
            digest TEXT NOT NULL
        )""",
        """CREATE TABLE reviews (
            id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL REFERENCES review_requests(id),
            reviewer_key TEXT NOT NULL,
            envelope TEXT NOT NULL,
            digest TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            UNIQUE (request_id, reviewer_key)
        )""",
        """CREATE TABLE decisions (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            task_revision INTEGER NOT NULL,
            proposal_id TEXT REFERENCES proposals(id),
            proposal_digest TEXT,
            human_label TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected', 'changes_requested')),
            explanation TEXT,
            review_ids TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((proposal_id IS NULL) = (proposal_digest IS NULL)),
            FOREIGN KEY (task_id, task_revision) REFERENCES task_revisions(task_id, revision)
        )""",
        "CREATE INDEX decisions_task ON decisions(task_id, task_revision)",
    ),
    (
        """CREATE TABLE task_dependencies (
            task_id TEXT NOT NULL,
            task_revision INTEGER NOT NULL,
            prerequisite_id TEXT NOT NULL REFERENCES tasks(id),
            PRIMARY KEY (task_id, task_revision, prerequisite_id),
            FOREIGN KEY (task_id, task_revision) REFERENCES task_revisions(task_id, revision),
            CHECK (task_id <> prerequisite_id)
        )""",
        "CREATE INDEX task_dependencies_prerequisite ON task_dependencies(prerequisite_id)",
        """CREATE TABLE task_dependency_events (
            event_id INTEGER NOT NULL REFERENCES task_events(id),
            prerequisite_id TEXT NOT NULL REFERENCES tasks(id),
            action TEXT NOT NULL CHECK (action IN ('added', 'removed')),
            PRIMARY KEY (event_id, prerequisite_id)
        )""",
    ),
)
SCHEMA_VERSION = len(MIGRATIONS)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@contextmanager
def connect(path: Path, *, read_only=False):
    """Open an existing database; never silently create one."""
    connection = None
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rw"),
            uri=True,
            timeout=5,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection
    except sqlite3.Error as exc:
        raise StorageError(f"Database error: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()


@contextmanager
def transaction(connection: sqlite3.Connection):
    """Commit a complete write or roll it back, including failed commits."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def migrate(
    connection: sqlite3.Connection,
    *,
    workspace_metadata: tuple[str, str, str] | None = None,
    preflight=None,
    on_snapshot=None,
    staged_restore=False,
) -> None:
    """Validate and migrate atomically, preserving a recovery snapshot before live upgrades.

    staged_restore is reserved for a validated restoration copy whose source
    remains unchanged by the operation.
    """
    # SQLite's documented table-rebuild procedure requires foreign keys to be
    # disabled outside the transaction. Verify all references before committing.
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        _migrate(connection, workspace_metadata, preflight, on_snapshot, staged_restore)
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


def validate_existing(connection):
    """Validate the existing database header and migration history without writing."""
    application_id = connection.execute("PRAGMA application_id").fetchone()[0]
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if application_id != APPLICATION_ID:
        raise StorageError("Not an AgentRelay database.")
    if version < 1:
        raise StorageError("Database schema version is invalid.")
    if version > SCHEMA_VERSION:
        raise StorageError(
            f"Database schema {version} is newer than supported {SCHEMA_VERSION}."
        )
    applied = [
        row[0] for row in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
    ]
    if applied != list(range(1, version + 1)):
        raise StorageError("Database migration history is inconsistent.")
    return version


def _migrate(connection, workspace_metadata, preflight, on_snapshot, staged_restore):
    with transaction(connection):
        if workspace_metadata is not None:
            application_id = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            objects = connection.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if application_id or version or objects:
                raise StorageError("Cannot initialize a nonempty database.")
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute(MIGRATION_TABLE)
        else:
            version = validate_existing(connection)
            # Preflight reads the validated existing schema under the same write
            # lock as migration. A failure must precede every persistent change.
            if preflight is not None:
                preflight(connection)
            if version < SCHEMA_VERSION and not staged_restore:
                # Reuse the validated backup implementation. Import lazily to
                # avoid the storage/workspace/backup module dependency cycle.
                from .backup import preserve_pre_upgrade
                snapshot = preserve_pre_upgrade(connection, version)
                if on_snapshot is not None:
                    on_snapshot(snapshot)
        for next_version in range(version + 1, SCHEMA_VERSION + 1):
            for statement in MIGRATIONS[next_version - 1]:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations VALUES (?, ?)",
                (next_version, utc_now()),
            )
            connection.execute(f"PRAGMA user_version = {next_version}")
        if workspace_metadata is not None:
            connection.execute(
                "INSERT INTO workspace VALUES (?, ?, ?)", workspace_metadata
            )
        if version < SCHEMA_VERSION and connection.execute("PRAGMA foreign_key_check").fetchone():
            raise StorageError("Migration would leave invalid foreign key references.")
