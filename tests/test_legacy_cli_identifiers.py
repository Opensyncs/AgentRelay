"""Resolve short CLI identifiers before upgrading existing workspaces."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from agentrelay.errors import ConflictError
from agentrelay.interchange import canonical, digest
from agentrelay.memory import MemoryRepository
from agentrelay.projects import ProjectRepository
from agentrelay.storage import MIGRATIONS, SCHEMA_VERSION, connect, migrate, transaction
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import initialize
from test_cli_usability import run_cli
from test_tasks import proposal_for


class LegacyIdentifierTests(unittest.TestCase):
    def fixture(self, root, version):
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:version]), patch(
            "agentrelay.storage.SCHEMA_VERSION", version
        ):
            workspace = initialize(root)
        projects = ProjectRepository(workspace)
        project_ids = []
        for index in (1, 2):
            with patch("agentrelay.projects.uuid4",
                       return_value=UUID(f"12345678-{index}000-4000-8000-000000000001")):
                project_ids.append(projects.create(f"Project {index}").id)
        task_ids, memory_ids, proposals = [], [], []
        if version >= 2:
            tasks = TaskRepository(workspace)
            memory = MemoryRepository(workspace)
            for index, project in enumerate(project_ids, 1):
                with patch("agentrelay.tasks.uuid4",
                           return_value=UUID(f"23456789-{index}000-4000-8000-000000000001")):
                    task = tasks.create(project, TaskRevision(
                        f"Task {index}", "", [], ["Show empty state"], "normal", None,
                    ))["task"]["id"]
                task_ids.append(task)
                with patch("agentrelay.memory.uuid4",
                           return_value=UUID(f"34567890-{index}000-4000-8000-000000000001")):
                    memory_ids.append(memory.add(project, f"Memory {index}", "Context")["id"])
                handoff = tasks.handoff(task)
                proposal = proposal_for(handoff)
                proposal["id"] = f"45678901-{index}000-4000-8000-000000000001"
                # The historical schema-2 proposal table predates review tables.
                # Populate the valid legacy layout without invoking discovery.
                with connect(workspace.database) as connection, transaction(connection):
                    connection.execute("INSERT INTO proposals VALUES (?, ?, ?, ?)",
                                       (proposal["id"], handoff["id"],
                                        canonical(proposal).decode(), digest(proposal)))
                    connection.execute("UPDATE tasks SET status = 'proposed' WHERE id = ?", (task,))
                    tasks._event(connection, task, 1, "proposed", proposal["id"])
                proposals.append(proposal)
        return workspace, project_ids, task_ids, memory_ids, proposals

    def assert_ambiguous_unchanged(self, workspace, version, args, prefix, candidates):
        baseline = workspace.database.read_bytes()
        with connect(workspace.database) as connection:
            original = list(connection.iterdump())
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
        result = run_cli(workspace.root, *args, code=3, confirmation="APPROVE\n")
        self.assertIn(f"ID prefix {prefix}", result.stderr)
        self.assertIn("Ambiguous", result.stderr)
        for value in candidates:
            self.assertIn(value, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Type APPROVE", result.stderr)
        self.assertNotIn("Type REJECT", result.stderr)
        with connect(workspace.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
            self.assertEqual(list(connection.iterdump()), original)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertTrue(workspace.database.read_bytes() == baseline, "Database bytes changed.")

    def test_schema_one_ambiguity_does_not_upgrade(self):
        with TemporaryDirectory() as directory:
            workspace, projects, _, _, _ = self.fixture(Path(directory), 1)
            for args in (
                ("project", "update", "12345678", "--name", "Changed"),
                ("task", "create", "--project", "12345678", "--title", "Blocked",
                 "--criterion", "No writes"),
            ):
                with self.subTest(args=args):
                    self.assert_ambiguous_unchanged(workspace, 1, args, "12345678", projects)

    def test_schema_two_and_three_ambiguity_does_not_upgrade_or_dispatch(self):
        for version in (2, 3):
            with self.subTest(version=version), TemporaryDirectory() as directory:
                workspace, projects, tasks, memory, proposals = self.fixture(Path(directory), version)
                for args, prefix, candidates in (
                    (("project", "update", "12345678", "--name", "Changed"),
                     "12345678", projects),
                    (("task", "update", "23456789", "--title", "Changed"),
                     "23456789", tasks),
                    (("memory", "archive", "34567890"), "34567890", memory),
                    (("handoff", "export", "234567891", "--out", "blocked.json",
                      "--memory", memory[0], "--memory", "34567890"), "34567890", memory),
                    (("decision", "approve", "234567891", "--proposal", "45678901",
                      "--human", "fixture"), "45678901", [p["id"] for p in proposals]),
                    (("decision", "reject", "23456789", "--human", "fixture"),
                     "23456789", tasks),
                ):
                    with self.subTest(args=args):
                        self.assert_ambiguous_unchanged(workspace, version, args, prefix, candidates)
                self.assertFalse((workspace.root / "blocked.json").exists())

    def test_unambiguous_legacy_commands_upgrade_and_preserve_records(self):
        for version in (1, 2, 3):
            with self.subTest(version=version), TemporaryDirectory() as directory:
                workspace, projects, tasks, memory, proposals = self.fixture(Path(directory), version)
                if version == 1:
                    result = run_cli(workspace.root, "project", "update", "123456781",
                                     "--name", "Renamed", "--format", "id")
                    self.assertEqual(result.stdout.strip(), projects[0])
                    self.assertEqual(ProjectRepository(workspace).get(projects[0]).name, "Renamed")
                else:
                    result = run_cli(workspace.root, "review", "export", "234567891",
                                     "--proposal", "456789011", "--out", "request.json")
                    self.assertTrue(result.stdout)
                    self.assertTrue((workspace.root / "request.json").is_file())
                    for proposal in proposals:
                        self.assertEqual(TaskRepository(workspace).proposal(proposal["id"]), proposal)
                    for entry in memory:
                        self.assertEqual(MemoryRepository(workspace).get(entry)["id"], entry)
                with connect(workspace.database) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                                     SCHEMA_VERSION)
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual([row[0] for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )], list(range(1, SCHEMA_VERSION + 1)))
                self.assertEqual(run_cli(workspace.root, "project", "show", projects[1],
                                         "--format", "id").stdout.strip(), projects[1])

    def test_legacy_prefix_for_record_type_not_yet_present(self):
        for version, commands in (
            (1, (("task", "show"), ("memory", "show"), ("proposal", "show"), ("review", "show"))),
            (2, (("review", "show"),)),
        ):
            with self.subTest(version=version), TemporaryDirectory() as directory:
                workspace, _, _, _, _ = self.fixture(Path(directory), version)
                baseline = workspace.database.read_bytes()
                for command in commands:
                    with self.subTest(command=command):
                        result = run_cli(workspace.root, *command, "abcdef01", code=3)
                        self.assertIn(f"No {command[0]} matches ID prefix", result.stderr)
                        with connect(workspace.database) as connection:
                            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                                             version)
                        self.assertTrue(workspace.database.read_bytes() == baseline)

    def test_full_ids_and_commands_without_selectors_upgrade_legacy_workspaces(self):
        for version in (1, 2):
            for use_full_id in (True, False):
                with self.subTest(version=version, full_id=use_full_id), TemporaryDirectory() as directory:
                    workspace, projects, _, _, _ = self.fixture(Path(directory), version)
                    if use_full_id:
                        result = run_cli(workspace.root, "project", "show", projects[0], "--format", "id")
                        self.assertEqual(result.stdout.strip(), projects[0])
                    else:
                        result = run_cli(workspace.root, "status", "--format", "id")
                        self.assertEqual(result.stdout.strip(), workspace.id)
                    with connect(workspace.database) as connection:
                        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                                         SCHEMA_VERSION)
                        self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_preflight_runs_under_migration_write_lock_and_rolls_back(self):
        with TemporaryDirectory() as directory:
            workspace, _, _, _, _ = self.fixture(Path(directory), 1)
            baseline = workspace.database.read_bytes()

            def reject(connection):
                self.assertTrue(connection.in_transaction)
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                with connect(workspace.database) as other:
                    other.execute("PRAGMA busy_timeout = 0")
                    with self.assertRaises(sqlite3.OperationalError):
                        other.execute("BEGIN IMMEDIATE")
                raise ConflictError("Simulated ambiguous identifier")

            with connect(workspace.database) as connection:
                with self.assertRaisesRegex(ConflictError, "ambiguous identifier"):
                    migrate(connection, preflight=reject)
                self.assertFalse(connection.in_transaction)
                self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertTrue(workspace.database.read_bytes() == baseline)
