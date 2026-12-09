"""AR-M24-02 consolidated dependency history invariants."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import MIGRATIONS, connect
from agentrelay.tasks import TaskRepository
from agentrelay.workspace import discover, initialize
from test_dependencies import approve_task, review_task, revision
import test_m24_history


class DependencyHistoryInvariantTests(unittest.TestCase):
    assert_rejected = test_m24_history.CompletePrerequisiteHistoryTests.assert_rejected

    def fixture(self, root, *, reserve_gap=False):
        workspace, records = test_m24_history.CompletePrerequisiteHistoryTests.fixture(
            self, root, reserve_gap=reserve_gap)
        project = ProjectRepository(workspace).list()[0].id
        records["unrelated"] = TaskRepository(workspace).create(
            project, revision("Unrelated draft"))["task"]["id"]
        return workspace, records

    def test_duplicate_request_event_on_another_task(self):
        for key in ("request", "first_request"):
            with self.subTest(record=key):
                def change(connection, records):
                    self.duplicate_record_event(connection, records, key)
                self.assert_rejected(change, "audit event")

    def test_duplicate_decision_event_on_another_task(self):
        for key in ("approval", "change_request"):
            with self.subTest(record=key):
                def change(connection, records):
                    self.duplicate_record_event(connection, records, key)
                self.assert_rejected(change, "audit event")

    @staticmethod
    def duplicate_record_event(connection, records, key, kind=None):
        connection.execute(
            """INSERT INTO task_events (task_id,task_revision,kind,record_id,created_at)
               SELECT ?,1,COALESCE(?,kind),record_id,created_at
               FROM task_events WHERE record_id = ?""",
            (records["unrelated"], kind, records[key]["id"]),
        )

    def test_alternate_revision_start_is_invalid(self):
        for number, kind in ((1, "revised"), (2, "created")):
            with self.subTest(revision=number):
                def change(connection, records):
                    connection.execute(
                        """INSERT INTO task_events (id,task_id,task_revision,kind,created_at)
                           VALUES (?, ?, ?, ?, '2024-01-01T12:00:00Z')""",
                        (records["gap"], records["gate"], number, kind),
                    )
                self.assert_rejected(change, "revision", reserve_gap=True)

    def test_duplicate_handoff_and_proposal_events_on_another_task(self):
        for key in ("handoff", "first_proposal", "dependent_handoff"):
            with self.subTest(record=key):
                def change(connection, records):
                    self.duplicate_record_event(connection, records, key)
                self.assert_rejected(change, "audit event")

    def test_record_reference_with_wrong_event_kind(self):
        for key, kind in (("request", "reviewed"), ("approval", "rejected"),
                          ("change_request", "unknown")):
            with self.subTest(record=key, kind=kind):
                def change(connection, records):
                    self.duplicate_record_event(connection, records, key, kind)
                self.assert_rejected(change, "audit event")

    def test_revision_start_missing_or_misbound(self):
        for sql in (
            "DELETE FROM task_events WHERE task_id = ? AND kind = 'revised'",
            "UPDATE task_events SET record_id = task_id WHERE task_id = ? AND kind = 'revised'",
            "UPDATE task_events SET kind = 'created' WHERE task_id = ? AND kind = 'revised'",
        ):
            with self.subTest(sql=sql):
                def change(connection, records):
                    connection.execute(sql, (records["gate"],))
                self.assert_rejected(change, "revision|dependency history")

    def test_request_and_decision_events_must_have_correct_owner(self):
        for key in ("first_request", "approval", "change_request"):
            with self.subTest(record=key):
                def change(connection, records):
                    connection.execute("UPDATE task_events SET task_id = ?, task_revision = 1 "
                                       "WHERE record_id = ?",
                                       (records["unrelated"], records[key]["id"]))
                self.assert_rejected(change, "audit event")

    def test_valid_legacy_prerequisite_history_can_be_used_after_upgrade(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / "legacy"
            work.mkdir()
            with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:3]), patch(
                "agentrelay.storage.SCHEMA_VERSION", 3
            ):
                legacy = initialize(work)
            project = ProjectRepository(legacy).create("Reading list").id
            tasks, reviews = TaskRepository(legacy), ReviewRepository(legacy)
            gate = tasks.create(project, revision("Legacy prerequisite"))["task"]["id"]
            review_task(tasks, reviews, gate)
            reviews.decide(reviews.decision_target(gate), "changes_requested", "human")
            tasks.update(gate, title="Revision after review")
            approve_task(tasks, reviews, gate)
            history = tasks.history(gate)
            workspace = discover(work)
            tasks = TaskRepository(workspace)
            dependent = tasks.create(project, revision("Follow-up"), depends_on=[gate])["task"]["id"]
            handoff = tasks.handoff(dependent)
            snapshot = root / "snapshot.sqlite3"
            backup_workspace(workspace, snapshot)
            target = root / "restored"
            target.mkdir()
            restored = TaskRepository(restore_workspace(target, snapshot))
            self.assertEqual(restored.history(gate), history)
            self.assertEqual(restored.get_handoff(dependent), handoff)

    def test_valid_full_lifecycles_and_historical_records(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, records = self.fixture(root)
            tasks, reviews = TaskRepository(workspace), ReviewRepository(workspace)
            project = ProjectRepository(workspace).list()[0].id
            # A prerequisite may revise before review, or be rejected even
            # after a change request. A pending dependent must stay blocked.
            gate = tasks.create(project, revision("Pending prerequisite"))["task"]["id"]
            tasks.handoff(gate)
            tasks.update(gate, title="Revised before proposal")
            review_task(tasks, reviews, gate)
            reviews.decide(reviews.decision_target(gate), "changes_requested", "human")
            reviews.decide(reviews.decision_target(gate), "rejected", "human")
            pending = tasks.create(project, revision("Blocked"), depends_on=[gate])["task"]["id"]
            ready = tasks.create(project, revision("Ready"), depends_on=[records["gate"]])["task"]["id"]
            approve_task(tasks, reviews, ready)
            snapshot = root / "snapshot.sqlite3"
            backup_workspace(workspace, snapshot)
            target = root / "restored"
            target.mkdir()
            restored = restore_workspace(target, snapshot)
            with connect(workspace.database) as original, connect(restored.database) as copy:
                self.assertEqual(list(original.iterdump()), list(copy.iterdump()))
            self.assertTrue(TaskRepository(restored).get(pending)["blocked"])
            self.assertFalse(TaskRepository(restored).get(ready)["blocked"])


class DependencyRemovalHistoryTests(unittest.TestCase):
    assert_rejected = test_m24_history.CompletePrerequisiteHistoryTests.assert_rejected

    def fixture(self, root, *, reserve_gap=False):
        workspace, records = test_m24_history.CompletePrerequisiteHistoryTests.fixture(
            self, root, reserve_gap=reserve_gap)
        tasks = TaskRepository(workspace)
        tasks.update(records["dependent"], depends_on=[], rationale="Remove dependency")
        records["removed_handoff"] = tasks.handoff(records["dependent"])
        return workspace, records

    def test_removal_audit_must_precede_handoff_even_without_prerequisites(self):
        # The audit FK has no ON UPDATE CASCADE; use a transactional move
        # of both the audit row and its event rather than disabling checks.
        def move_audit(connection, records):
            old = connection.execute("SELECT id FROM task_events WHERE task_id = ? "
                                     "AND task_revision = 2 AND kind = 'dependencies_changed'",
                                     (records["dependent"],)).fetchone()[0]
            new = connection.execute(
                """INSERT INTO task_events (task_id,task_revision,kind,record_id,created_at)
                   SELECT task_id,task_revision,kind,record_id,created_at FROM task_events WHERE id = ?""",
                (old,),
            ).lastrowid
            connection.execute("UPDATE task_dependency_events SET event_id = ? WHERE event_id = ?", (new, old))
            connection.execute("DELETE FROM task_events WHERE id = ?", (old,))
        self.assert_rejected(move_audit, "audit order")
