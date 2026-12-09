"""A dependency edit emits adjacent events, not necessarily consecutive row IDs."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import connect, transaction
from agentrelay.tasks import TaskRepository
from agentrelay.workspace import initialize
from test_dependencies import approve_task, revision
from test_m24_frozen_graph import assert_round_trip
import test_m24_history


class DependencyTransactionOrderTests(unittest.TestCase):
    assert_rejected = test_m24_history.CompletePrerequisiteHistoryTests.assert_rejected

    def fixture(self, root, *, reserve_gap=False):
        work = root / "workspace"
        work.mkdir()
        workspace = initialize(work)
        projects = ProjectRepository(workspace)
        project = projects.create("Main").id
        independent = projects.create("Independent").id
        tasks = TaskRepository(workspace)
        gate = tasks.create(project, revision("Gate"))["task"]["id"]
        approve_task(tasks, ReviewRepository(workspace), gate)
        other = tasks.create(independent, revision("Other project"))["task"]["id"]
        dependent = tasks.create(project, revision("Dependent"), depends_on=[gate])["task"]["id"]
        tasks.handoff(dependent)
        tasks.update(other, title="Other project update")
        tasks.update(dependent, depends_on=[], rationale="Remove the prerequisite")
        return workspace, {"other": other, "dependent": dependent, "gate": gate}

    def move_start(self, db, records, number, *, interleave):
        # Move only revision starts (neither has dependency-audit child rows).
        # Place the dependent start in the other project's former slot; put
        # the other start between the pair, or outside it for the valid gap.
        kind = "created" if number == 1 else "revised"
        def start(task):
            return db.execute("SELECT id FROM task_events WHERE task_id=? AND task_revision=? AND kind=?",
                              (records[task], number, kind)).fetchone()[0]
        other, dependent = start("other"), start("dependent")
        later = db.execute("SELECT MAX(id)+1 FROM task_events").fetchone()[0]
        with transaction(db):
            db.execute("UPDATE task_events SET id=? WHERE id=?", (later, other))
            db.execute("UPDATE task_events SET id=? WHERE id=?", (other, dependent))
            if interleave:
                db.execute("UPDATE task_events SET id=? WHERE id=?", (dependent, later))

    def test_create_audit_cannot_be_separated_by_another_project(self):
        self.assert_rejected(lambda db, records: self.move_start(db, records, 1, interleave=True),
                             "immediately follow")

    def test_update_audit_cannot_be_separated_by_another_project(self):
        self.assert_rejected(lambda db, records: self.move_start(db, records, 2, interleave=True),
                             "immediately follow")

    def test_adjacent_creation_and_update_allow_unused_event_ids(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, records = self.fixture(root)
            with connect(workspace.database) as db:
                for number in (1, 2):
                    self.move_start(db, records, number, interleave=False)
                    pair = db.execute("SELECT id FROM task_events WHERE task_id=? AND task_revision=? "
                                      "AND kind IN ('created','revised','dependencies_changed') ORDER BY id",
                                      (records["dependent"], number)).fetchall()
                    first, second = (row[0] for row in pair)
                    self.assertGreater(second - first, 1)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM task_events WHERE id>? AND id<?",
                                                (first, second)).fetchone()[0], 0)
            assert_round_trip(self, workspace, root)

    def test_revision_with_unchanged_dependencies_needs_no_adjacent_event(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, records = self.fixture(root)
            tasks = TaskRepository(workspace)
            task = records["dependent"]
            tasks.update(task, depends_on=[records["gate"]], rationale="Restore the prerequisite")
            tasks.update(task, title="Same prerequisite, new wording")
            tasks.update(records["other"], title="Independent edit")
            tasks.handoff(task)
            self.assertEqual([event["kind"] for event in tasks.history(task) if event["task_revision"] == 4],
                             ["revised", "handed_off"])
            assert_round_trip(self, workspace, root)
