"""AR-M24-02: validate complete prerequisite review and decision history."""

import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.errors import StorageError
from agentrelay.interchange import canonical, digest
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import connect
from agentrelay.tasks import TaskRepository
from agentrelay.workspace import initialize
from test_dependencies import review_task, revision
from test_reviews import review_for


class CompletePrerequisiteHistoryTests(unittest.TestCase):
    def fixture(self, root, *, reserve_gap=False):
        work = root / "workspace"
        work.mkdir()
        workspace = initialize(work)
        project = ProjectRepository(workspace).create("Reading list").id
        tasks, reviews = TaskRepository(workspace), ReviewRepository(workspace)
        gate = tasks.create(project, revision("Architecture"))["task"]["id"]
        first_handoff, first_proposal, first_request, first_review = review_task(tasks, reviews, gate)
        second_prior_review = review_for(first_request, "reviewer-b")
        reviews.import_review(io.BytesIO(canonical(second_prior_review)))
        change_request = reviews.decide(reviews.decision_target(gate), "changes_requested",
                                        "fixture-human", "Clarify architecture")
        gap = None
        if reserve_gap:
            # Preserve order while creating a spare local event ID before the
            # change request, for a duplicate review on the old revision.
            with connect(workspace.database) as connection:
                event = connection.execute("SELECT id FROM task_events WHERE record_id = ?",
                                           (change_request["id"],)).fetchone()[0]
                connection.execute("UPDATE task_events SET id = ? WHERE id = ?", (event + 2, event))
                gap = event
        tasks.update(gate, title="Revised architecture")
        dependent = tasks.create(project, revision("Implementation"),
                                 depends_on=[gate])["task"]["id"]
        handoff, proposal, request, review = review_task(tasks, reviews, gate)
        second_review = review_for(request, "reviewer-b")
        reviews.import_review(io.BytesIO(canonical(second_review)))
        approval = reviews.decide(reviews.decision_target(gate), "approved", "fixture-human")
        dependent_handoff = tasks.handoff(dependent)
        return workspace, {
            "gate": gate, "dependent": dependent, "gap": gap,
            "first_handoff": first_handoff, "first_proposal": first_proposal,
            "first_request": first_request, "first_review": first_review,
            "second_prior_review": second_prior_review, "change_request": change_request,
            "handoff": handoff, "proposal": proposal, "request": request, "review": review,
            "second_review": second_review, "approval": approval,
            "dependent_handoff": dependent_handoff,
        }

    @staticmethod
    def swap_events(connection, first, second):
        left = connection.execute("SELECT id FROM task_events WHERE record_id = ?",
                                  (first,)).fetchone()[0]
        right = connection.execute("SELECT id FROM task_events WHERE record_id = ?",
                                   (second,)).fetchone()[0]
        connection.execute("UPDATE task_events SET id = -1 WHERE id = ?", (left,))
        connection.execute("UPDATE task_events SET id = ? WHERE id = ?", (left, right))
        connection.execute("UPDATE task_events SET id = ? WHERE id = -1", (right,))

    def assert_rejected(self, change, message, *, reserve_gap=False):
        # Independently construct the corrupt live database and corrupt
        # restoration input, so one rejected operation cannot mask the other.
        for operation in ("backup", "restore"):
            with self.subTest(operation=operation), TemporaryDirectory() as directory:
                root = Path(directory)
                workspace, records = self.fixture(root, reserve_gap=reserve_gap)
                source = workspace.database
                if operation == "restore":
                    source = root / "snapshot.sqlite3"
                    backup_workspace(workspace, source)
                with connect(source) as connection:
                    change(connection, records)
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                before = source.read_bytes()
                if operation == "backup":
                    destination = root / "invalid.sqlite3"
                    with self.assertRaisesRegex(StorageError, message):
                        backup_workspace(workspace, destination)
                    self.assertFalse(destination.exists())
                    self.assertEqual(list(root.glob(".agentrelay-snapshot-*")), [])
                else:
                    target = root / "restore"
                    target.mkdir()
                    with self.assertRaisesRegex(StorageError, message):
                        restore_workspace(target, source)
                    self.assertEqual(list(target.iterdir()), [])
                self.assertEqual(source.read_bytes(), before)

    def test_duplicate_bound_review_on_earlier_revision_is_invalid(self):
        def change(connection, records):
            connection.execute(
                """INSERT INTO task_events (id,task_id,task_revision,kind,record_id,created_at)
                   VALUES (?, ?, 1, 'reviewed', ?, '2024-01-01T12:00:00Z')""",
                (records["gap"], records["gate"], records["second_review"]["id"]),
            )
        self.assert_rejected(change, "prerequisite review", reserve_gap=True)

    def test_prior_change_request_cannot_precede_required_review(self):
        def change(connection, records):
            self.swap_events(connection, records["second_prior_review"]["id"],
                             records["change_request"]["id"])
        self.assert_rejected(change, "review.*(approval|decision)")

    def test_prior_review_must_follow_its_own_request(self):
        def change(connection, records):
            self.swap_events(connection, records["first_review"]["id"],
                             records["first_request"]["id"])
        self.assert_rejected(change, "prerequisite review")

    def test_missing_prior_review_or_decision_event_is_invalid(self):
        for key in ("first_review", "change_request"):
            with self.subTest(record=key):
                def change(connection, records):
                    connection.execute("DELETE FROM task_events WHERE record_id = ?",
                                       (records[key]["id"],))
                self.assert_rejected(change, "prerequisite|dependency history")

    def test_valid_complete_history_preserves_records_and_live_gate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, records = self.fixture(root)
            snapshot = root / "snapshot.sqlite3"
            backup_workspace(workspace, snapshot)
            target = root / "restored"
            target.mkdir()
            restored = restore_workspace(target, snapshot)
            tasks, reviews = TaskRepository(restored), ReviewRepository(restored)
            self.assertEqual(reviews.decisions(records["gate"]),
                             [records["change_request"], records["approval"]])
            self.assertEqual(tasks.get_handoff(records["gate"], 1), records["first_handoff"])
            self.assertEqual(tasks.get_handoff(records["dependent"]), records["dependent_handoff"])
            self.assertFalse(tasks.get(records["dependent"])["blocked"])
            self.assertEqual(tasks.get(records["dependent"])["dependencies"][0]["approval_id"],
                             records["approval"]["id"])
            with connect(restored.database) as connection:
                for table, keys in (
                    ("handoffs", ("first_handoff", "handoff", "dependent_handoff")),
                    ("proposals", ("first_proposal", "proposal")),
                    ("review_requests", ("first_request", "request")),
                    ("reviews", ("first_review", "second_prior_review", "review", "second_review")),
                ):
                    for key in keys:
                        record = records[key]
                        row = connection.execute(f"SELECT envelope,digest FROM {table} WHERE id = ?",
                                                 (record["id"],)).fetchone()
                        self.assertEqual(tuple(row), (canonical(record).decode(), digest(record)))
