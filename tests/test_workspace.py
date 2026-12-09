from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.storage import APPLICATION_ID, MIGRATIONS, SCHEMA_VERSION, connect, migrate, transaction
from agentrelay.workspace import discover, initialize


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_initialize_and_discover_from_child(self):
        workspace = initialize(self.root, "  Example  ")
        child = self.root / "subdir"
        child.mkdir()
        self.assertEqual(workspace.name, "Example")
        self.assertEqual(discover(child), workspace)
        with self.assertRaises(StorageError):
            discover(child, search_parents=False)
        with self.assertRaises(ConflictError):
            initialize(child)

    def test_duplicate_preserves_database(self):
        workspace = initialize(self.root)
        original = workspace.database.read_bytes()
        with self.assertRaises(ConflictError):
            initialize(self.root)
        self.assertEqual(workspace.database.read_bytes(), original)

    def test_invalid_name_and_missing_directory(self):
        for name in ("", " ", "a" * 129, "\x1b[31m"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                initialize(self.root, name)
        self.assertFalse((self.root / ".agentrelay").exists())
        with self.assertRaises(ValidationError):
            initialize(self.root / "missing")

    def test_incomplete_workspace_is_not_replaced(self):
        marker = self.root / ".agentrelay"
        marker.mkdir()
        with self.assertRaises(StorageError):
            discover(self.root)
        with self.assertRaises(ConflictError):
            initialize(self.root)
        self.assertEqual(list(marker.iterdir()), [])

    def test_corrupted_database_is_not_replaced(self):
        workspace = initialize(self.root)
        workspace.database.write_bytes(b"not a SQLite database")
        with self.assertRaises(StorageError):
            discover(self.root)
        with self.assertRaises(ConflictError):
            initialize(self.root)
        self.assertEqual(workspace.database.read_bytes(), b"not a SQLite database")

    def test_foreign_database_is_rejected(self):
        marker = self.root / ".agentrelay"
        marker.mkdir()
        database = marker / "workspace.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (value TEXT)")
        original = database.read_bytes()
        with self.assertRaisesRegex(StorageError, "Not an AgentRelay"):
            discover(self.root)
        self.assertEqual(database.read_bytes(), original)

    def test_newer_schema_is_rejected_without_modification(self):
        workspace = initialize(self.root)
        with connect(workspace.database) as connection:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        original = workspace.database.read_bytes()
        with self.assertRaisesRegex(StorageError, "newer"):
            discover(self.root)
        self.assertEqual(workspace.database.read_bytes(), original)

    def test_invalid_schema_version_is_rejected_without_modification(self):
        workspace = initialize(self.root)
        with connect(workspace.database) as connection:
            connection.execute("PRAGMA user_version = -1")
        original = workspace.database.read_bytes()
        with self.assertRaisesRegex(StorageError, "schema version is invalid"):
            discover(self.root)
        self.assertEqual(workspace.database.read_bytes(), original)

    def test_migration_history_and_rollback(self):
        workspace = initialize(self.root)
        with connect(workspace.database) as connection:
            self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0],
                             APPLICATION_ID)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                             SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with patch("agentrelay.storage.SCHEMA_VERSION", SCHEMA_VERSION + 1), patch(
            "agentrelay.storage.MIGRATIONS",
            MIGRATIONS + (("CREATE TABLE temporary_change (id INTEGER)", "INVALID SQL"),),
        ):
            with self.assertRaises(StorageError), connect(workspace.database) as connection:
                migrate(connection)
        with connect(workspace.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                             SCHEMA_VERSION)
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'temporary_change'"
            ).fetchone())
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM schema_migrations"
            ).fetchone()[0], SCHEMA_VERSION)

    def test_successful_future_migration(self):
        workspace = initialize(self.root)
        from agentrelay.storage import MIGRATIONS
        with patch("agentrelay.storage.SCHEMA_VERSION", SCHEMA_VERSION + 1), patch(
            "agentrelay.storage.MIGRATIONS",
            MIGRATIONS + (("CREATE TABLE future_table (id INTEGER)",),),
        ):
            self.assertEqual(discover(self.root), workspace)
            self.assertEqual(discover(self.root), workspace)
        with connect(workspace.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                             SCHEMA_VERSION + 1)

    def test_transaction_rolls_back_on_exception(self):
        workspace = initialize(self.root)
        with connect(workspace.database) as connection:
            with self.assertRaises(RuntimeError), transaction(connection):
                connection.execute("UPDATE workspace SET name = 'Changed'")
                raise RuntimeError("simulated failure")
        self.assertEqual(discover(self.root), workspace)

    def test_initialization_failure_does_not_leave_partial_schema(self):
        with patch("agentrelay.storage.MIGRATIONS", (("INVALID SQL",),)):
            with self.assertRaisesRegex(StorageError, "initialization failed"):
                initialize(self.root)
        database = self.root / ".agentrelay" / "workspace.sqlite3"
        with connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0], 0)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM sqlite_master"
            ).fetchone()[0], 0)
        with self.assertRaises(ConflictError):
            initialize(self.root)

    def test_failed_commit_rolls_back(self):
        workspace = initialize(self.root)
        with connect(workspace.database) as connection:
            connection.execute("""
                CREATE TABLE deferred_reference (
                    workspace_id TEXT REFERENCES workspace(id)
                    DEFERRABLE INITIALLY DEFERRED
                )
            """)
            with self.assertRaises(sqlite3.IntegrityError), transaction(connection):
                connection.execute("UPDATE workspace SET name = 'Changed'")
                connection.execute("INSERT INTO deferred_reference VALUES ('missing')")
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM deferred_reference"
            ).fetchone()[0], 0)
        self.assertEqual(discover(self.root), workspace)
