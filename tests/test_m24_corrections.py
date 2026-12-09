"""AR-M24-01 pre-upgrade recovery and AR-M24-02 prerequisite chronology."""

from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import UUID

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.errors import ConflictError, StorageError
from agentrelay.interchange import canonical, digest
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import MIGRATIONS, connect
from agentrelay.tasks import TaskRepository
from agentrelay.workspace import discover, initialize
from test_cli_usability import run_cli
from test_dependencies import approve_task, review_task, revision
from test_reviews import review_for


def database_contents(path):
    with connect(path) as connection:
        return (connection.execute("PRAGMA user_version").fetchone()[0],
                list(connection.iterdump()))


class PreUpgradeSnapshotTests(unittest.TestCase):
    def legacy(self, root, version):
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:version]), patch(
            "agentrelay.storage.SCHEMA_VERSION", version
        ):
            workspace = initialize(root)
        project = ProjectRepository(workspace).create("Reading list").id
        if version >= 2:
            tasks = TaskRepository(workspace)
            task = tasks.create(project, revision("Architecture"))["task"]["id"]
            if version == 2:
                tasks.handoff(task)
            else:
                approve_task(tasks, ReviewRepository(workspace), task)
        return workspace

    def snapshots(self, workspace):
        return sorted(workspace.database.parent.glob("pre-upgrade-schema-*.sqlite3"))

    def test_backup_first_command_preserves_each_legacy_schema(self):
        for version in (1, 2, 3):
            with self.subTest(version=version), TemporaryDirectory() as directory:
                root = Path(directory)
                work = root / "workspace"
                work.mkdir()
                workspace = self.legacy(work, version)
                before = workspace.database.read_bytes()
                original = database_contents(workspace.database)
                destination = root / "before-upgrade.sqlite3"
                run_cli(work, "backup", "--out", str(destination))
                self.assertEqual(database_contents(destination), original)
                self.assertEqual(database_contents(workspace.database), original)
                self.assertEqual(workspace.database.read_bytes(), before)
                self.assertEqual(self.snapshots(workspace), [])
                saved = destination.read_bytes()
                run_cli(work, "backup", "--out", str(destination), code=3)
                self.assertEqual(destination.read_bytes(), saved)
                self.assertEqual(workspace.database.read_bytes(), before)

                result = run_cli(work, "status", "--format", "json")
                self.assertIn("pre-upgrade", result.stderr)
                snapshots = self.snapshots(workspace)
                self.assertEqual(len(snapshots), 1)
                self.assertEqual(database_contents(snapshots[0]), original)
                self.assertEqual(database_contents(workspace.database)[0], 4)
                frozen = snapshots[0].read_bytes()
                run_cli(work, "status")
                self.assertEqual(self.snapshots(workspace), snapshots)
                self.assertEqual(snapshots[0].read_bytes(), frozen)
                self.assertEqual(destination.read_bytes(), saved)

                restored_root = root / "restored"
                restored_root.mkdir()
                restored = restore_workspace(restored_root, snapshots[0])
                self.assertEqual(restored.id, workspace.id)
                self.assertEqual(database_contents(restored.database)[0], 4)
                self.assertEqual(snapshots[0].read_bytes(), frozen)
                self.assertEqual(list(restored.database.parent.glob("pre-upgrade-schema-*")), [])

    def test_preupgrade_snapshot_failure_does_not_modify_legacy_workspace(self):
        for target in ("_staged_snapshot", "_validate_database", "_publish"):
            with self.subTest(target=target), TemporaryDirectory() as directory:
                workspace = self.legacy(Path(directory), 3)
                baseline = workspace.database.read_bytes()
                original = database_contents(workspace.database)
                with patch(f"agentrelay.backup.{target}", side_effect=StorageError("simulated snapshot failure")):
                    with self.assertRaisesRegex(StorageError, "simulated snapshot failure"):
                        discover(workspace.root)
                self.assertEqual(workspace.database.read_bytes(), baseline)
                self.assertEqual(database_contents(workspace.database), original)
                self.assertEqual(self.snapshots(workspace), [])
                self.assertEqual(list(workspace.database.parent.glob(".agentrelay-snapshot-*")), [])

    def test_invalid_legacy_digest_aborts_upgrade(self):
        with TemporaryDirectory() as directory:
            workspace = self.legacy(Path(directory), 3)
            with connect(workspace.database) as connection:
                connection.execute("UPDATE handoffs SET digest = 'invalid'")
            baseline = workspace.database.read_bytes()
            with self.assertRaisesRegex(StorageError, "digest"):
                discover(workspace.root)
            self.assertEqual(workspace.database.read_bytes(), baseline)
            self.assertEqual(database_contents(workspace.database)[0], 3)
            self.assertEqual(self.snapshots(workspace), [])

    def test_migration_failure_keeps_validated_preupgrade_snapshot(self):
        with TemporaryDirectory() as directory:
            workspace = self.legacy(Path(directory), 3)
            original = database_contents(workspace.database)
            baseline = workspace.database.read_bytes()
            with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:3] + (MIGRATIONS[3] + ("INVALID SQL",),)):
                with self.assertRaises(StorageError):
                    discover(workspace.root)
            self.assertEqual(workspace.database.read_bytes(), baseline)
            first = self.snapshots(workspace)
            self.assertEqual(len(first), 1)
            self.assertEqual(database_contents(first[0]), original)
            frozen = first[0].read_bytes()
            discover(workspace.root)
            saved = self.snapshots(workspace)
            self.assertEqual(len(saved), 2)
            self.assertEqual(first[0].read_bytes(), frozen)
            for snapshot in saved:
                self.assertEqual(database_contents(snapshot), original)

    def test_existing_preupgrade_destination_is_never_replaced(self):
        with TemporaryDirectory() as directory:
            workspace = self.legacy(Path(directory), 3)
            candidate = UUID("12345678-1234-4234-8234-123456789012")
            destination = workspace.database.parent / f"pre-upgrade-schema-3-{candidate}.sqlite3"
            destination.write_bytes(b"Existing recovery file")
            baseline = workspace.database.read_bytes()
            with patch("agentrelay.backup.uuid4", return_value=candidate):
                with self.assertRaises(ConflictError):
                    discover(workspace.root)
            self.assertEqual(destination.read_bytes(), b"Existing recovery file")
            self.assertEqual(workspace.database.read_bytes(), baseline)
            self.assertEqual(database_contents(workspace.database)[0], 3)

    def test_ambiguous_preflight_does_not_create_snapshot(self):
        with TemporaryDirectory() as directory:
            workspace = self.legacy(Path(directory), 3)
            project = ProjectRepository(workspace).list()[0].id
            for digit in (1, 2):
                with patch("agentrelay.tasks.uuid4", return_value=UUID(
                    f"12345678-{digit}000-4000-8000-000000000001"
                )):
                    TaskRepository(workspace).create(project, revision(f"Task {digit}"))
            baseline = workspace.database.read_bytes()
            run_cli(workspace.root, "task", "show", "12345678", code=3)
            self.assertEqual(workspace.database.read_bytes(), baseline)
            self.assertEqual(self.snapshots(workspace), [])

    def test_concurrent_upgrade_and_committed_wal_snapshot(self):
        with TemporaryDirectory() as directory:
            workspace = self.legacy(Path(directory), 3)
            barrier = Barrier(2)

            def open_workspace():
                barrier.wait(timeout=10)
                return discover(workspace.root)

            with connect(workspace.database) as connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA wal_autocheckpoint = 0")
                connection.execute("UPDATE projects SET description = 'Committed WAL data'")
                original = database_contents(workspace.database)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(open_workspace) for _ in range(2)]
                    self.assertEqual([future.result(timeout=30) for future in futures],
                                     [workspace, workspace])
            snapshots = self.snapshots(workspace)
            self.assertEqual(len(snapshots), 1)
            self.assertEqual(database_contents(snapshots[0]), original)
            self.assertEqual(database_contents(workspace.database)[0], 4)


class DependencyChronologyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "workspace"
        self.work.mkdir()
        self.workspace = initialize(self.work)
        self.project = ProjectRepository(self.workspace).create("Reading list").id
        self.tasks = TaskRepository(self.workspace)
        self.reviews = ReviewRepository(self.workspace)
        self.gate = self.tasks.create(self.project, revision("Architecture"))["task"]["id"]
        review_task(self.tasks, self.reviews, self.gate)
        self.change_request = self.reviews.decide(
            self.reviews.decision_target(self.gate), "changes_requested",
            "fixture-human", "Clarify architecture",
        )
        self.tasks.update(self.gate, title="Revised architecture")
        self.dependent = self.tasks.create(self.project, revision("Implementation"),
                                           depends_on=[self.gate])["task"]["id"]
        self.handoff, self.proposal, self.request, self.review = review_task(
            self.tasks, self.reviews, self.gate)
        self.second_review = review_for(self.request, "reviewer-b")
        self.reviews.import_review(io.BytesIO(canonical(self.second_review)))
        self.decision = self.reviews.decide(self.reviews.decision_target(self.gate),
                                            "approved", "fixture-human")
        self.dependent_handoff = self.tasks.handoff(self.dependent)

    def assert_invalid_history(self, change, message):
        source = self.root / "valid.sqlite3"
        backup_workspace(self.workspace, source)
        with connect(source) as connection:
            change(connection)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        invalid = source.read_bytes()
        target = self.root / "restore"
        target.mkdir()
        with self.assertRaisesRegex(StorageError, message):
            restore_workspace(target, source)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(source.read_bytes(), invalid)
        with connect(self.workspace.database) as connection:
            change(connection)
        before = self.workspace.database.read_bytes()
        destination = self.root / "invalid-backup.sqlite3"
        with self.assertRaisesRegex(StorageError, message):
            backup_workspace(self.workspace, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(self.workspace.database.read_bytes(), before)

    def test_prerequisite_revision_cannot_follow_its_approval_or_dependent_handoff(self):
        def change(connection):
            connection.execute("UPDATE task_events SET id = (SELECT MAX(id)+1 FROM task_events) "
                               "WHERE task_id = ? AND task_revision = 2 AND kind = 'revised'",
                               (self.gate,))
        self.assert_invalid_history(change, "prerequisite revision")

    def test_required_review_cannot_follow_human_approval_or_dependent_handoff(self):
        def change(connection):
            connection.execute("UPDATE task_events SET id = (SELECT MAX(id)+1 FROM task_events) "
                               "WHERE task_id = ? AND kind = 'reviewed' AND record_id = ?",
                               (self.gate, self.second_review["id"]))
        self.assert_invalid_history(change, "review.*approval")

    def test_review_after_approval_even_before_dependent_handoff_is_invalid(self):
        def change(connection):
            review = connection.execute("SELECT id FROM task_events WHERE record_id = ?",
                                        (self.second_review["id"],)).fetchone()[0]
            approval = connection.execute("SELECT id FROM task_events WHERE record_id = ?",
                                          (self.decision["id"],)).fetchone()[0]
            connection.execute("UPDATE task_events SET id = -1 WHERE id = ?", (review,))
            connection.execute("UPDATE task_events SET id = ? WHERE id = ?", (review, approval))
            connection.execute("UPDATE task_events SET id = ? WHERE id = -1", (approval,))
        self.assert_invalid_history(change, "review.*approval")

    def test_missing_required_review_event_is_invalid(self):
        def change(connection):
            connection.execute("DELETE FROM task_events WHERE record_id = ? AND kind = 'reviewed'",
                               (self.second_review["id"],))
        self.assert_invalid_history(change, "review.*approval")

    def test_valid_revised_prerequisite_history_restores(self):
        source = self.root / "valid.sqlite3"
        backup_workspace(self.workspace, source)
        target = self.root / "restored"
        target.mkdir()
        restored = restore_workspace(target, source)
        tasks, reviews = TaskRepository(restored), ReviewRepository(restored)
        self.assertEqual(tasks.get_handoff(self.dependent), self.dependent_handoff)
        self.assertEqual(tasks.get_handoff(self.gate), self.handoff)
        self.assertEqual(reviews.decisions(self.gate), [self.change_request, self.decision])
        self.assertEqual(reviews.show(self.review["id"]), self.review)
        self.assertEqual(reviews.show(self.second_review["id"]), self.second_review)
        self.assertEqual(tasks.get(self.dependent)["dependencies"][0]["approval_id"], self.decision["id"])
        self.assertFalse(tasks.get(self.dependent)["blocked"])
        with connect(restored.database) as connection:
            row = connection.execute("SELECT envelope,digest FROM handoffs WHERE id = ?",
                                     (self.dependent_handoff["id"],)).fetchone()
            self.assertEqual(tuple(row), (canonical(self.dependent_handoff).decode(),
                                         digest(self.dependent_handoff)))
