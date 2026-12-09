"""The reviewed revision and the recorded dependency graph must tell the same history."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.interchange import canonical, digest
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import connect
from agentrelay.tasks import TaskRepository
from agentrelay.workspace import initialize
from test_dependencies import approve_task, review_task, revision
import test_m24_history


class FrozenRevisionTests(unittest.TestCase):
    assert_rejected = test_m24_history.CompletePrerequisiteHistoryTests.assert_rejected

    def fixture(self, root, *, reserve_gap=False):
        work = root / "workspace"
        work.mkdir()
        workspace = initialize(work)
        project = ProjectRepository(workspace).create("Reading list").id
        tasks, reviews = TaskRepository(workspace), ReviewRepository(workspace)
        gate = tasks.create(project, revision("Initial design"))["task"]["id"]
        review_task(tasks, reviews, gate)
        reviews.decide(reviews.decision_target(gate), "changes_requested", "human", "Split the checks")
        tasks.update(gate, title="Reviewed design", description="Updated scope", assignee="Ada",
                     requirements=["Keep A", "Keep B"], acceptance_criteria=["Verify A", "Verify B"])
        approve_task(tasks, reviews, gate)
        dependent = tasks.create(project, revision("Implementation"), depends_on=[gate])["task"]["id"]
        handoff = tasks.handoff(dependent)
        return workspace, {"gate": gate, "handoff": handoff}

    def test_approved_revision_cannot_differ_from_reviewed_content(self):
        for field, value in (
            ("requirements", '["Keep B","Keep A"]'), ("acceptance_criteria", '["Verify B","Verify A"]'),
            ("acceptance_criteria", '["Verify A","Different check"]'), ("title", "New scope"),
            ("description", "Unreviewed scope"), ("priority", "urgent"), ("assignee", None),
            ("change_rationale", "Different reason"),
        ):
            with self.subTest(field=field, value=value):
                def change(connection, records):
                    connection.execute(f"UPDATE task_revisions SET {field} = ? "
                                       "WHERE task_id = ? AND revision = 2", (value, records["gate"]))
                self.assert_rejected(change, "frozen handoff")

    def test_previous_change_request_revision_stays_bound(self):
        def change(connection, records):
            connection.execute("UPDATE task_revisions SET requirements = ? WHERE task_id = ? "
                               "AND revision = 1", ('["Unreviewed"]', records["gate"]))
        self.assert_rejected(change, "frozen handoff")

    def test_predecessor_is_from_same_task_even_with_valid_digest(self):
        def change(connection, records):
            handoff = records["handoff"]
            handoff["payload"]["previous_proposal_id"] = connection.execute(
                "SELECT id FROM proposals LIMIT 1").fetchone()[0]
            connection.execute("UPDATE handoffs SET envelope = ?, digest = ? WHERE id = ?",
                               (canonical(handoff).decode(), digest(handoff), handoff["id"]))
        self.assert_rejected(change, "previous proposal")

    def test_valid_differently_reviewed_revisions_round_trip(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, records = self.fixture(root)
            # Array order has meaning; spacing in SQLite's JSON columns does not.
            with connect(workspace.database) as conn:
                conn.execute("UPDATE task_revisions SET requirements = ? WHERE task_id = ? "
                             "AND revision = 2", (json.dumps(["Keep A", "Keep B"], indent=2), records["gate"]))
            assert_round_trip(self, workspace, root)


def assert_round_trip(test, workspace, root):
    snapshot = root / "snapshot.sqlite3"
    backup_workspace(workspace, snapshot)
    target = root / "restore"
    target.mkdir()
    restored = restore_workspace(target, snapshot)
    with connect(workspace.database) as source:
        original = list(source.iterdump())
    for database in (snapshot, restored.database):
        with connect(database) as result:
            test.assertEqual(list(result.iterdump()), original)


class RecordedGraphTests(unittest.TestCase):
    assert_rejected = test_m24_history.CompletePrerequisiteHistoryTests.assert_rejected

    def fixture(self, root, *, reserve_gap=False):
        work = root / "workspace"
        work.mkdir()
        workspace = initialize(work)
        project = ProjectRepository(workspace).create("Graph").id
        tasks = TaskRepository(workspace)
        c = tasks.create(project, revision("C"))["task"]["id"]
        b = tasks.create(project, revision("B"), depends_on=[c])["task"]["id"]
        a = tasks.create(project, revision("A"), depends_on=[b])["task"]["id"]
        d = tasks.create(project, revision("D"))["task"]["id"]
        tasks.update(a, depends_on=[d], rationale="Replace B with D")
        tasks.update(c, depends_on=[a], rationale="C can now depend on A")
        return workspace, {"a": a}

    def test_delayed_replacement_exposes_transient_indirect_cycle(self):
        def change(connection, records):
            # Keep the full delta, per-task order, revision starts and final DAG.
            # In recorded change order C -> A now closes A -> B -> C.
            old = connection.execute("SELECT id FROM task_events WHERE task_id = ? "
                                     "AND task_revision = 2 AND kind = 'dependencies_changed'",
                                     (records["a"],)).fetchone()[0]
            new = connection.execute(
                """INSERT INTO task_events (task_id, task_revision, kind, created_at)
                   SELECT task_id, task_revision, kind, created_at FROM task_events WHERE id = ?""",
                (old,)).lastrowid
            connection.execute("UPDATE task_dependency_events SET event_id = ? WHERE event_id = ?", (new, old))
            connection.execute("DELETE FROM task_events WHERE id = ?", (old,))
        self.assert_rejected(change, "circular dependency")

    def test_valid_replacement_before_reverse_path_round_trips(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, _ = self.fixture(root)
            assert_round_trip(self, workspace, root)
