"""Task prerequisites, revision audit, transactional gates and recovery."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.dashboard import dashboard, render_dashboard
from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.interchange import MAX_ITEMS, canonical, digest
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import MIGRATIONS, connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import discover, initialize
from test_cli_usability import run_cli
from test_reviews import review_for
from test_tasks import proposal_for


def revision(title):
    return TaskRevision(title, "", [], ["Record the agreed result"], "normal", None)


def review_task(tasks, reviews, task):
    handoff = tasks.handoff(task)
    proposal = proposal_for(handoff)
    tasks.import_proposal(io.BytesIO(canonical(proposal)))
    request = reviews.request(task)
    review = review_for(request)
    reviews.import_review(io.BytesIO(canonical(review)))
    return handoff, proposal, request, review


def approve_task(tasks, reviews, task):
    records = review_task(tasks, reviews, task)
    decision = reviews.decide(reviews.decision_target(task), "approved", "fixture-human")
    return (*records, decision)


class DependencyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "workspace"
        self.source.mkdir()
        self.workspace = initialize(self.source)
        self.projects = ProjectRepository(self.workspace)
        self.project = self.projects.create("Reading list").id
        self.tasks = TaskRepository(self.workspace)
        self.reviews = ReviewRepository(self.workspace)

    def task(self, title, depends_on=None, project=None):
        return self.tasks.create(project or self.project, revision(title),
                                 depends_on=depends_on)["task"]["id"]

    def cli(self, *args, **kwargs):
        return run_cli(self.source, *args, **kwargs)

    def test_multiple_prerequisites_require_human_approval(self):
        architecture = self.task("Architecture")
        criteria = self.task("Test plan")
        result = self.cli("task", "create", "--project", self.project[:8], "--title", "Implementation",
                          "--criterion", "Tests pass", "--depends-on", architecture[:8],
                          "--depends-on", criteria[:8])
        record = json.loads(result.stdout)
        dependent = record["task"]["id"]
        later = self.task("Documentation", [dependent])
        self.assertTrue(record["blocked"])
        self.assertEqual(record["task"]["status"], "draft")
        self.assertEqual({d["task_id"] for d in record["dependencies"]}, {architecture, criteria})
        state = dashboard(self.workspace)
        self.assertEqual(state["blocked_count"], 2)
        self.assertEqual({t["id"] for t in state["blocked_tasks"]}, {dependent, later})
        self.assertIn("Blocked tasks (2)", render_dashboard(state))
        self.assertIn("human approval required", self.cli("task", "summary", dependent[:8]).stdout)
        self.assertEqual({t["id"] for t in json.loads(
            self.cli("task", "list", "--status", "blocked").stdout)}, {dependent, later})
        baseline = self.workspace.database.read_bytes()
        for args in (
            ("handoff", "preview", dependent),
            ("handoff", "export", dependent, "--out", "blocked.json"),
            ("handoff", "export", dependent, "--out", "-"),
        ):
            result = self.cli(*args, code=3)
            self.assertIn("blocked", result.stderr)
            self.assertIn(architecture, result.stderr)
            self.assertEqual(result.stdout, "")
        self.assertFalse((self.source / "blocked.json").exists())
        with self.assertRaises(ConflictError):
            self.tasks.handoff(dependent, preview=True)
        with self.assertRaises(ConflictError):
            self.tasks.export(dependent, io.BytesIO())
        with self.assertRaises(ConflictError):
            self.reviews.decide(self.reviews.decision_target(dependent), "approved", "fixture-human")
        self.assertEqual(self.workspace.database.read_bytes(), baseline)

        _, proposal, _, _ = review_task(self.tasks, self.reviews, architecture)
        self.assertTrue(self.reviews.compare(proposal["id"])["approval_eligible"])
        self.assertTrue(self.tasks.get(dependent)["blocked"])
        self.cli("decision", "approve", architecture, "--proposal", proposal["id"],
                 "--human", "fixture-human", confirmation="no\n", code=3)
        self.assertTrue(self.tasks.get(dependent)["blocked"])
        self.cli("decision", "approve", architecture, "--proposal", proposal["id"],
                 "--human", "fixture-human", confirmation="APPROVE\n")
        self.assertTrue(self.tasks.get(dependent)["blocked"])
        approve_task(self.tasks, self.reviews, criteria)
        self.assertFalse(self.tasks.get(dependent)["blocked"])
        self.assertEqual(self.tasks.get(dependent)["task"]["status"], "draft")
        self.assertEqual([e["kind"] for e in self.tasks.history(dependent)],
                         ["created", "dependencies_changed"])
        self.assertTrue(self.tasks.get(later)["blocked"])
        handoff = self.tasks.handoff(dependent)
        self.assertNotIn("dependencies", handoff["payload"])
        approve_task(self.tasks, self.reviews, dependent)
        self.assertFalse(self.tasks.get(later)["blocked"])
        self.assertEqual(self.tasks.get(later)["task"]["status"], "draft")

    def test_rejected_prerequisite_and_revision_audit(self):
        rejected = self.task("Rejected alternative")
        approved = self.task("Accepted alternative")
        self.reviews.decide(self.reviews.decision_target(rejected), "rejected", "fixture-human")
        approve_task(self.tasks, self.reviews, approved)
        task = self.task("Implementation", [rejected])
        self.assertTrue(self.tasks.get(task)["blocked"])
        self.assertEqual(self.tasks.get(task)["dependencies"][0]["status"], "rejected")
        carried = self.tasks.update(task, title="Revised title")
        self.assertTrue(carried["blocked"])
        self.assertEqual(carried["revision"]["revision"], 2)
        self.assertEqual(len(self.tasks.dependency_history(task)), 1)
        with self.assertRaises(ValidationError):
            self.tasks.update(task, depends_on=[])
        with self.assertRaises(ConflictError):
            self.tasks.handoff(task)
        update = json.loads(self.cli("task", "update", task, "--depends-on", approved[:8],
                                     "--reason", "Use approved alternative").stdout)
        self.assertFalse(update["blocked"])
        self.assertEqual(update["revision"]["revision"], 3)
        handoff = self.tasks.handoff(task)
        frozen = canonical(handoff)
        previous_proposal = proposal_for(handoff)
        self.tasks.import_proposal(io.BytesIO(canonical(previous_proposal)))
        revised = self.tasks.update(task, depends_on=[rejected], rationale="Reconsider alternative")
        self.assertTrue(revised["blocked"])
        self.assertEqual(revised["revision"]["revision"], 4)
        self.assertEqual(self.tasks.get(task, 1)["dependencies"][0]["task_id"], rejected)
        self.assertEqual(self.tasks.get(task, 3)["dependencies"][0]["task_id"], approved)
        self.assertEqual(canonical(self.tasks.get_handoff(task, 3)), frozen)
        output = io.BytesIO()
        self.tasks.export(task, output, revision=3)
        self.assertEqual(output.getvalue(), frozen)
        with self.assertRaises(ConflictError):
            self.tasks.handoff(task)
        with self.assertRaises(ConflictError):
            self.tasks.handoff(task, revision=2)
        # Identical historical proposal remains idempotent, but new results are stale.
        self.assertEqual(self.tasks.import_proposal(io.BytesIO(canonical(previous_proposal))),
                         previous_proposal)
        stale = proposal_for(handoff)
        with self.assertRaises(ConflictError):
            self.tasks.import_proposal(io.BytesIO(canonical(stale)))
        history = json.loads(self.cli("task", "dependency-history", task[:8]).stdout)
        self.assertEqual(len(history), 5)
        self.assertEqual({(row["task_revision"], row["action"], row["prerequisite_id"])
                          for row in history},
                         {(1, "added", rejected), (3, "removed", rejected),
                          (3, "added", approved), (4, "removed", approved),
                          (4, "added", rejected)})
        self.assertTrue(all(row["rationale"] for row in history if row["task_revision"] > 1))
        self.assertEqual([e["task_revision"] for e in self.tasks.history(task)
                          if e["kind"] == "dependencies_changed"], [1, 3, 4])
        self.cli("task", "update", task, "--clear-dependencies", "--reason", "Remove gate")
        self.assertFalse(self.tasks.get(task)["blocked"])
        self.assertEqual(self.tasks.get(task)["revision"]["revision"], 5)
        with self.assertRaises(ConflictError):
            self.tasks.update(rejected, depends_on=[approved], rationale="Cannot revise terminal task")
        with self.assertRaises(ConflictError):
            self.tasks.update(approved, depends_on=[rejected], rationale="Cannot revise terminal task")

    def test_invalid_edges_and_cycles_are_atomic(self):
        a = self.task("A")
        b = self.task("B", [a])
        c = self.task("C", [b])
        other = self.task("Other project", project=self.projects.create("Other").id)
        baseline = self.workspace.database.read_bytes()
        for target, prerequisites, error in (
            (a, [a], ConflictError), (a, [b], ConflictError), (a, [c], ConflictError),
            (a, [other], ConflictError), (a, [str(uuid4())], ConflictError),
            (a, [b, b], ValidationError), (a, [b] * (MAX_ITEMS + 1), ValidationError),
        ):
            with self.subTest(prerequisites=prerequisites[:3]):
                with self.assertRaises(error):
                    self.tasks.update(target, depends_on=prerequisites, rationale="Invalid change")
                self.assertEqual(self.workspace.database.read_bytes(), baseline)
        with self.assertRaises(ConflictError):
            self.tasks.create(self.project, revision("Invalid"), depends_on=[other])
        new_id = uuid4()
        with patch("agentrelay.tasks.uuid4", return_value=new_id), self.assertRaises(ConflictError):
            self.tasks.create(self.project, revision("Self"), depends_on=[str(new_id)])
        self.cli("task", "update", a, "--depends-on", b, "--depends-on", b[:8],
                 "--reason", "Duplicate", code=2)
        for options in (("--clear-dependencies", "--depends-on", b),
                        ("--depends-on", b, "--clear-dependencies")):
            self.cli("task", "update", a, *options, "--reason", "Conflict", code=2)
        self.assertEqual(self.workspace.database.read_bytes(), baseline)

    def test_dependency_edit_requires_new_revision_and_review_disposition(self):
        gate = self.task("Gate")
        task = self.task("Dependent")
        handoff, proposal, _, _ = review_task(self.tasks, self.reviews, task)
        with self.assertRaises(ConflictError):
            self.tasks.update(task, depends_on=[gate], rationale="Add gate")
        self.reviews.decide(self.reviews.decision_target(task), "changes_requested",
                            "fixture-human", "Add required architecture gate")
        revised = self.tasks.update(task, depends_on=[gate])
        self.assertEqual(revised["revision"]["revision"], 2)
        self.assertTrue(revised["blocked"])
        self.assertEqual(self.tasks.dependency_history(task)[0]["rationale"],
                         "Add required architecture gate")
        self.assertEqual(self.tasks.get_handoff(task, 1), handoff)
        self.assertFalse(self.reviews.compare(proposal["id"])["approval_eligible"])
        with self.assertRaises(ConflictError):
            self.tasks.handoff(task)

    def test_missing_human_approval_record_cannot_satisfy_gate(self):
        prerequisite = self.task("Prerequisite")
        dependent = self.task("Dependent", [prerequisite])
        # A status flag alone must not unlock the gate, even on an inconsistent DB.
        with connect(self.workspace.database) as connection:
            connection.execute("UPDATE tasks SET status = 'approved' WHERE id = ?", (prerequisite,))
        self.assertTrue(self.tasks.get(dependent)["blocked"])
        with self.assertRaises(ConflictError):
            self.tasks.handoff(dependent)
        # A syntactically valid proposal with no saved handoff cannot bypass it.
        other = self.task("Other")
        proposal = proposal_for(self.tasks.handoff(other))
        proposal["task_id"] = dependent
        with self.assertRaises(ConflictError):
            self.tasks.import_proposal(io.BytesIO(canonical(proposal)))
        with self.assertRaises(ConflictError):
            self.reviews.request(dependent)
        with connect(self.workspace.database) as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("UPDATE task_dependencies SET prerequisite_id = ? WHERE task_id = ?",
                               (str(uuid4()), dependent))
        with self.assertRaisesRegex(StorageError, "invalid prerequisite"):
            self.tasks.handoff(dependent)

    def test_concurrent_cycle_creation_serializes(self):
        a, b = self.task("A"), self.task("B")
        barrier = Barrier(2)

        def update(task, prerequisite):
            barrier.wait(timeout=10)
            try:
                self.tasks.update(task, depends_on=[prerequisite], rationale="Declare dependency")
                return "success"
            except ConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(update, a, b), pool.submit(update, b, a)]
            results = [future.result(timeout=20) for future in futures]
        self.assertCountEqual(results, ["success", "conflict"])
        self.assertEqual(sum(len(self.tasks.get(task)["dependencies"]) for task in (a, b)), 1)
        self.assertEqual(sum(len(self.tasks.dependency_history(task)) for task in (a, b)), 1)

    def test_concurrent_gate_edit_and_handoff(self):
        gate, task = self.task("Gate"), self.task("Dependent")
        barrier = Barrier(2)

        def edit():
            barrier.wait(timeout=10)
            return self.tasks.update(task, depends_on=[gate], rationale="Add prerequisite")

        def export():
            barrier.wait(timeout=10)
            try:
                return self.tasks.handoff(task)
            except ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(edit), pool.submit(export)
            result, handoff = first.result(timeout=20), second.result(timeout=20)
        self.assertEqual(result["revision"]["revision"], 2)
        self.assertTrue(self.tasks.get(task)["blocked"])
        with self.assertRaises(ConflictError):
            self.tasks.get_handoff(task, 2)
        if handoff is not None:
            self.assertEqual(handoff["payload"]["task_revision"], 1)
            self.assertEqual(self.tasks.get_handoff(task, 1), handoff)
        else:
            with self.assertRaises(ConflictError):
                self.tasks.get_handoff(task, 1)

    def test_failed_audit_write_rolls_back_creation_and_revision(self):
        gate, task = self.task("Gate"), self.task("Dependent")
        with connect(self.workspace.database) as connection:
            connection.execute("""CREATE TRIGGER fail_dependency_event BEFORE INSERT ON task_dependency_events
                                  BEGIN SELECT RAISE(FAIL, 'simulated audit failure'); END""")
        baseline = self.workspace.database.read_bytes()
        with self.assertRaises(StorageError):
            self.tasks.create(self.project, revision("New"), depends_on=[gate])
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        with self.assertRaises(StorageError):
            self.tasks.update(task, depends_on=[gate], rationale="Add gate")
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        self.assertEqual(self.tasks.get(task)["revision"]["revision"], 1)
        self.assertEqual(self.tasks.dependency_history(task), [])

    def test_schema_three_migration_rollback_and_legacy_restore(self):
        root = self.root / "legacy"
        root.mkdir()
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:3]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 3
        ):
            legacy = initialize(root)
        project = ProjectRepository(legacy).create("Legacy").id
        tasks, reviews = TaskRepository(legacy), ReviewRepository(legacy)
        task = tasks.create(project, revision("Accepted"))["task"]["id"]
        records = approve_task(tasks, reviews, task)
        baseline = legacy.database.read_bytes()
        with connect(legacy.database) as connection:
            original = list(connection.iterdump())
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'schema_migrations'"
            )]
            original_rows = {name: [tuple(row) for row in connection.execute(
                f"SELECT * FROM {name} ORDER BY rowid"
            )] for name in tables}
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:3] + (MIGRATIONS[3] + ("INVALID SQL",),)):
            with self.assertRaises(StorageError):
                discover(root)
        self.assertEqual(legacy.database.read_bytes(), baseline)
        with connect(legacy.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(list(connection.iterdump()), original)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        snapshot = self.root / "legacy.sqlite3"
        backup_workspace(legacy, snapshot)
        snapshot_bytes = snapshot.read_bytes()
        target = self.root / "restored-legacy"
        target.mkdir()
        restored = restore_workspace(target, snapshot)
        self.assertEqual(legacy.database.read_bytes(), baseline)
        self.assertEqual(snapshot.read_bytes(), snapshot_bytes)
        upgraded = discover(root)
        for workspace in (restored, upgraded):
            tasks, reviews = TaskRepository(workspace), ReviewRepository(workspace)
            handoff, proposal, request, review, decision = records
            self.assertEqual(tasks.get_handoff(task), handoff)
            self.assertEqual(tasks.proposal(proposal["id"]), proposal)
            self.assertEqual(reviews.get_request(proposal["id"]), request)
            self.assertEqual(reviews.show(review["id"]), review)
            self.assertEqual(reviews.decisions(task), [decision])
            self.assertEqual(tasks.get(task)["dependencies"], [])
            with connect(workspace.database) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 4)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                for table, rows in original_rows.items():
                    self.assertEqual([tuple(row) for row in connection.execute(
                        f"SELECT * FROM {table} ORDER BY rowid"
                    )], rows)
                for table, record in (("handoffs", handoff), ("proposals", proposal),
                                      ("review_requests", request), ("reviews", review)):
                    row = connection.execute(f"SELECT envelope,digest FROM {table}").fetchone()
                    self.assertEqual(tuple(row), (canonical(record).decode(), digest(record)))
            self.assertFalse(tasks.create(project, revision("Follow-up"), depends_on=[task])["blocked"])

    def test_dependency_prefix_rejected_before_legacy_migration(self):
        root = self.root / "legacy-prefix"
        root.mkdir()
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:3]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 3
        ):
            legacy = initialize(root)
        project = ProjectRepository(legacy).create("Legacy").id
        for digit in (1, 2):
            with patch("agentrelay.tasks.uuid4", return_value=UUID(
                f"12345678-{digit}000-4000-8000-000000000001"
            )):
                TaskRepository(legacy).create(project, revision(f"Task {digit}"))
        baseline = legacy.database.read_bytes()
        result = run_cli(root, "task", "create", "--project", project, "--title", "Dependent",
                         "--criterion", "Gate", "--depends-on", "12345678", code=3)
        self.assertIn("Ambiguous", result.stderr)
        self.assertEqual(legacy.database.read_bytes(), baseline)
        with connect(legacy.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_backup_restore_preserves_historical_graph_and_gate(self):
        a, b = self.task("A"), self.task("B")
        self.tasks.update(a, depends_on=[b], rationale="Initial dependency")
        self.tasks.update(a, depends_on=[], rationale="Remove initial dependency")
        self.tasks.update(b, depends_on=[a], rationale="Reverse after removal")
        approve_task(self.tasks, self.reviews, a)
        frozen = self.tasks.handoff(b)
        # Historical union has a cycle, but the graph at each revision was acyclic.
        snapshot = self.root / "snapshot.sqlite3"
        backup_workspace(self.workspace, snapshot)
        target = self.root / "restored"
        target.mkdir()
        restored = restore_workspace(target, snapshot)
        tasks = TaskRepository(restored)
        for task in (a, b):
            self.assertEqual(tasks.get(task), self.tasks.get(task))
            self.assertEqual(tasks.history(task), self.tasks.history(task))
            self.assertEqual(tasks.dependency_history(task), self.tasks.dependency_history(task))
        self.assertEqual(tasks.get(b)["dependencies"][0]["approval_id"],
                         self.reviews.decisions(a)[0]["id"])
        self.assertEqual(tasks.get_handoff(b), frozen)
        self.assertEqual(dashboard(restored)["tasks"], dashboard(self.workspace)["tasks"])

    def test_restore_rejects_corrupt_dependency_history(self):
        a, b = self.task("A"), self.task("B")
        c = self.task("C", [a])
        d = self.task("D", [b])
        self.tasks.update(b, title="Revised B", rationale="Clarify B")
        other = self.task("Other project", project=self.projects.create("Other").id)
        approve_task(self.tasks, self.reviews, a)
        self.tasks.handoff(c)
        for case in ("audit", "cross-project", "cycle", "approval-order", "missing-approval"):
            with self.subTest(case=case):
                snapshot = self.root / f"{case}.sqlite3"
                backup_workspace(self.workspace, snapshot)
                with connect(snapshot) as connection:
                    if case == "audit":
                        connection.execute("DELETE FROM task_dependency_events")
                    elif case == "cross-project":
                        connection.execute("INSERT INTO task_dependencies VALUES (?, 1, ?)", (c, other))
                    elif case == "cycle":
                        # B depends on D in the stored revision, while D depends on B.
                        connection.execute("INSERT INTO task_dependencies VALUES (?, 2, ?)", (b, d))
                        event = connection.execute(
                            "INSERT INTO task_events (task_id,task_revision,kind,created_at) "
                            "VALUES (?,2,'dependencies_changed','2024-01-01T12:00:00Z')", (b,),
                        ).lastrowid
                        connection.execute("INSERT INTO task_dependency_events VALUES (?,?,'added')", (event, d))
                    elif case == "approval-order":
                        connection.execute("UPDATE task_events SET id = (SELECT MAX(id)+1 FROM task_events) "
                                           "WHERE task_id = ? AND kind = 'approved'", (a,))
                    else:
                        # Alter the dependency and audit consistently to a draft prerequisite.
                        connection.execute("UPDATE task_dependencies SET prerequisite_id = ? WHERE task_id = ?", (b, c))
                        connection.execute("UPDATE task_dependency_events SET prerequisite_id = ? "
                                           "WHERE prerequisite_id = ?", (b, a))
                target = self.root / f"restore-{case}"
                target.mkdir()
                messages = {"audit": "audit", "cross-project": "same project",
                            "cycle": "circular dependency", "approval-order": "predates prerequisite approval",
                            "missing-approval": "unapproved prerequisite"}
                with self.assertRaisesRegex(StorageError, messages[case]):
                    restore_workspace(target, snapshot)
                self.assertEqual(list(target.iterdir()), [])
