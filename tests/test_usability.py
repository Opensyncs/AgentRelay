import json
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.dashboard import dashboard, render_dashboard
from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.interchange import canonical, digest
from agentrelay.memory import MemoryRepository
from agentrelay.presentation import proposal_summary, response_template, task_summary
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import MIGRATIONS, SCHEMA_VERSION, connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import discover, initialize
from test_reviews import review_for
from test_tasks import proposal_for


class UsabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.workspace = initialize(self.source, "Reading list")
        self.projects = ProjectRepository(self.workspace)
        self.project = self.projects.create("Reading CLI")
        self.tasks = TaskRepository(self.workspace)
        self.reviews = ReviewRepository(self.workspace)

    def task(self, title="Show empty state", *, project=None, priority="normal",
             description="Use a friendly message.", assignee=None):
        return self.tasks.create((project or self.project).id, TaskRevision(
            title, description, ["Preserve nonempty output"], ["Print No books yet."],
            priority, assignee,
        ))["task"]["id"]

    def write(self, record):
        path = self.root / "import.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def propose(self, task):
        proposal = proposal_for(self.tasks.handoff(task))
        return self.tasks.import_proposal(self.write(proposal))

    def test_search_filters_and_sorting(self):
        other = self.projects.create("Library")
        first = self.task("Alphabetize books", priority="low", description="Café 100%")
        second = self.task("Zebra display", project=other, priority="urgent", assignee="Reviewer-A")
        third = self.task("Middle item", priority="high", assignee="Reviewer-A")
        self.tasks.handoff(third)
        self.assertEqual([r["id"] for r in self.tasks.list(search="CAFÉ 100%")], [first])
        self.assertEqual(self.tasks.list(search="_"), [])
        self.assertEqual([r["id"] for r in self.tasks.list(search="no books")],
                         [first, second, third])
        self.assertEqual([r["id"] for r in self.tasks.list(search="library")], [second])
        self.assertEqual([r["id"] for r in self.tasks.list(assignee="reviewer-a", sort="priority",
                                                          descending=True)], [second, third])
        self.assertEqual([r["id"] for r in self.tasks.list(self.project.id, status="handed_off")],
                         [third])
        self.assertEqual([r["id"] for r in self.tasks.list(priority="urgent")], [second])
        self.assertEqual([r["id"] for r in self.tasks.list(sort="title")], [first, third, second])
        self.assertEqual(self.tasks.list(sort="created"), self.tasks.list())
        for kwargs in ({"status": "missing"}, {"priority": "missing"}, {"sort": "missing"},
                       {"search": " "}, {"assignee": "\x1b"}):
            with self.assertRaises(ValidationError):
                self.tasks.list(**kwargs)

    def test_dashboard_pending_review_decision_and_empty_projects(self):
        self.projects.create("Empty project")
        needs_request = self.task("Needs request")
        self.propose(needs_request)
        awaiting_review = self.task("Awaiting review")
        self.propose(awaiting_review)
        self.reviews.request(awaiting_review)
        reviewed_task = self.task("Ready for decision")
        self.propose(reviewed_task)
        request = self.reviews.request(reviewed_task)
        self.reviews.import_review(self.write(review_for(request)))
        approved_task = self.task("Approved item")
        self.propose(approved_task)
        approved_request = self.reviews.request(approved_task)
        self.reviews.import_review(self.write(review_for(approved_request)))
        self.reviews.decide(self.reviews.decision_target(approved_task), "approved", "Maintainer")
        data = dashboard(self.workspace)
        self.assertEqual({r["id"] for r in data["pending_reviews"]}, {needs_request, awaiting_review})
        self.assertEqual([r["id"] for r in data["pending_decisions"]], [reviewed_task])
        self.assertEqual(data["status_counts"]["approved"], 1)
        self.assertEqual(data["recent_decisions"][0]["task_id"], approved_task)
        self.assertEqual(next(p for p in data["projects"] if p["name"] == "Empty project")["task_count"], 0)
        self.assertEqual(dashboard(self.workspace, recent=0)["recent_decisions"], [])
        with self.assertRaises(ValidationError):
            dashboard(self.workspace, recent=-1)
        rendered = render_dashboard(data)
        self.assertIn("Pending human decisions", rendered)
        self.assertIn("agentrelay review export", rendered)
        self.assertIn("Approved item", rendered)

    def test_paste_ready_formats_templates_and_summaries(self):
        task = self.task(description="Line one\n\x1b[31mLine two", assignee="assistant-a")
        memory = MemoryRepository(self.workspace).add(self.project.id, "Style", "Use plain text.")
        markdown = self.root / "handoff.md"
        with self.assertRaises(ValidationError):
            self.tasks.export(task, markdown, format="xml")
        self.assertEqual(self.tasks.get(task)["task"]["status"], "draft")
        handoff = self.tasks.export(task, markdown, memory_ids=[memory["id"]], format="markdown")
        document = markdown.read_text(encoding="utf-8")
        self.assertIn("# AgentRelay task handoff", document)
        blocks = document.split("```json\n")
        self.assertEqual(json.loads(blocks[1].split("\n```")[0]), handoff)
        template = json.loads(blocks[2].split("\n```")[0])
        self.assertEqual(template, response_template(self.tasks.get_handoff(task)))
        self.assertEqual(template["payload"]["handoff_sha256"], digest(handoff))
        self.assertEqual(template["payload"]["author"], "assistant-a")
        self.assertNotIn("\x1b", document)
        plaintext = self.root / "handoff.txt"
        self.assertEqual(self.tasks.export(task, plaintext, format="text"), handoff)
        self.assertIn("RESPONSE TEMPLATE (JSON)", plaintext.read_text(encoding="utf-8"))
        with self.assertRaises(ConflictError):
            self.tasks.export(task, markdown, format="markdown")
        self.assertEqual(len(self.tasks.history(task)), 2)
        summary = task_summary(self.tasks.get(task))
        self.assertIn("Acceptance criteria:", summary)
        self.assertIn("Line one", summary)
        self.assertNotIn("\x1b", summary)
        proposal = proposal_for(handoff)
        proposal["payload"]["checks_reported"] = ["A check was reported."]
        self.tasks.import_proposal(self.write(proposal))
        self.assertIn("Self-reported checks (unverified)", proposal_summary(proposal))
        request_file = self.root / "review.md"
        request = self.reviews.export(task, request_file, format="markdown")
        review_template = response_template(self.reviews.get_request(proposal["id"]))
        self.assertEqual(review_template["payload"]["proposal_sha256"], digest(proposal))
        self.assertEqual(review_template["payload"]["assessments"][0]["criterion_index"], 1)
        self.assertIn("REPLACE_WITH_REVIEWER_LABEL", request_file.read_text(encoding="utf-8"))
        review_text = self.root / "review.txt"
        self.assertEqual(self.reviews.export(task, review_text, format="text"), request)
        self.assertEqual(len(self.tasks.history(task)), 4)

    def test_backup_restore_roundtrip_and_no_overwrite(self):
        task = self.task()
        memory = MemoryRepository(self.workspace).add(self.project.id, "Style", "Plain text")
        proposal = proposal_for(self.tasks.handoff(task, memory_ids=[memory["id"]]))
        self.tasks.import_proposal(self.write(proposal))
        request = self.reviews.request(task)
        review = self.reviews.import_review(self.write(review_for(request)))
        decision = self.reviews.decide(self.reviews.decision_target(task), "approved", "Maintainer")
        path = self.root / "backup.sqlite3"
        self.assertEqual(backup_workspace(self.workspace, path), path)
        original = path.read_bytes()
        with self.assertRaises(ConflictError):
            backup_workspace(self.workspace, path)
        with self.assertRaises(ConflictError):
            restore_workspace(self.source, path)
        child = self.source / "child"
        child.mkdir()
        with self.assertRaises(ConflictError):
            restore_workspace(child, path)
        target = self.root / "restored"
        target.mkdir()
        restored = restore_workspace(target, path)
        self.assertEqual(restored, discover(target))
        self.assertEqual(restored.id, self.workspace.id)
        self.assertEqual(ProjectRepository(restored).get(self.project.id), self.project)
        self.assertEqual(TaskRepository(restored).history(task), self.tasks.history(task))
        self.assertEqual(TaskRepository(restored).proposal(proposal["id"]), proposal)
        self.assertEqual(ReviewRepository(restored).show(review["id"]), review)
        self.assertEqual(ReviewRepository(restored).decisions(task), [decision])
        self.assertEqual(MemoryRepository(restored).get(memory["id"]), memory)
        ProjectRepository(restored).update(self.project.id, name="Restored copy")
        self.assertEqual(self.projects.get(self.project.id), self.project)
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaises(ConflictError):
            restore_workspace(target, path)

    def test_restore_rejects_invalid_snapshots_and_leaves_no_marker(self):
        path = self.root / "backup.sqlite3"
        target = self.root / "target"
        target.mkdir()
        path.write_bytes(b"not SQLite")
        with self.assertRaises(StorageError):
            restore_workspace(target, path)
        self.assertFalse((target / ".agentrelay").exists())
        path.unlink()
        backup_workspace(self.workspace, path)
        with connect(path) as connection:
            connection.execute("CREATE TABLE unexpected (id INTEGER)")
        with self.assertRaisesRegex(StorageError, "schema"):
            restore_workspace(target, path)
        self.assertFalse((target / ".agentrelay").exists())
        path.unlink()
        task = self.task()
        self.tasks.handoff(task)
        backup_workspace(self.workspace, path)
        with connect(path) as connection:
            connection.execute("UPDATE handoffs SET digest = 'invalid'")
        with self.assertRaisesRegex(StorageError, "digest"):
            restore_workspace(target, path)
        self.assertFalse((target / ".agentrelay").exists())
        self.assertEqual(list(target.iterdir()), [])

    def test_restore_legacy_backup_and_failed_publication(self):
        legacy = self.root / "legacy"
        legacy.mkdir()
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:1]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 1
        ):
            workspace = initialize(legacy)
            project = ProjectRepository(workspace).create("Legacy")
        original = workspace.database.read_bytes()
        target = self.root / "target"
        target.mkdir()
        with patch("agentrelay.backup._publish", side_effect=StorageError("simulated failure")):
            with self.assertRaises(StorageError):
                restore_workspace(target, workspace.database)
        self.assertEqual(list(target.iterdir()), [])
        restored = restore_workspace(target, workspace.database)
        self.assertEqual(ProjectRepository(restored).get(project.id), project)
        with connect(restored.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertEqual(workspace.database.read_bytes(), original)

    def test_restore_rejects_foreign_newer_and_invalid_references(self):
        target = self.root / "target"
        target.mkdir()
        foreign = self.root / "foreign.sqlite3"
        with closing(sqlite3.connect(foreign)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (id INTEGER)")
        with self.assertRaisesRegex(StorageError, "not an AgentRelay"):
            restore_workspace(target, foreign)
        newer = self.root / "newer.sqlite3"
        backup_workspace(self.workspace, newer)
        with connect(newer) as connection:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with self.assertRaisesRegex(StorageError, "Unsupported backup schema"):
            restore_workspace(target, newer)
        invalid = self.root / "invalid.sqlite3"
        backup_workspace(self.workspace, invalid)
        with connect(invalid) as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("UPDATE projects SET workspace_id = 'missing'")
        with self.assertRaisesRegex(StorageError, "foreign key"):
            restore_workspace(target, invalid)
        self.assertEqual(list(target.iterdir()), [])

    def test_restore_schema_two_keeps_frozen_handoff(self):
        legacy = self.root / "legacy-two"
        legacy.mkdir()
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:2]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 2
        ):
            workspace = initialize(legacy)
            project = ProjectRepository(workspace).create("Legacy reading list")
            tasks = TaskRepository(workspace)
            task = tasks.create(project.id, TaskRevision(
                "Empty state", "", [], ["Show a message."], "normal", None
            ))["task"]["id"]
            handoff = tasks.handoff(task)
        original = workspace.database.read_bytes()
        target = self.root / "restored-two"
        target.mkdir()
        restored = restore_workspace(target, workspace.database)
        self.assertEqual(TaskRepository(restored).get_handoff(task), handoff)
        self.assertEqual(TaskRepository(restored).get(task)["task"]["status"], "handed_off")
        self.assertEqual(workspace.database.read_bytes(), original)

    def test_restore_rejects_rehashed_but_inconsistent_record(self):
        task = self.task()
        other = self.task("Other task")
        handoff = self.tasks.handoff(task)
        path = self.root / "backup.sqlite3"
        backup_workspace(self.workspace, path)
        handoff["task_id"] = other
        with connect(path) as connection:
            connection.execute("UPDATE handoffs SET envelope = ?, digest = ?",
                               (canonical(handoff).decode("utf-8"), digest(handoff)))
        target = self.root / "target"
        target.mkdir()
        with self.assertRaisesRegex(StorageError, "does not match its task revision"):
            restore_workspace(target, path)
        self.assertEqual(list(target.iterdir()), [])

    def test_restore_rejects_inconsistent_decision_review_set(self):
        task = self.task()
        self.propose(task)
        request = self.reviews.request(task)
        self.reviews.import_review(self.write(review_for(request)))
        self.reviews.decide(self.reviews.decision_target(task), "approved", "Maintainer")
        path = self.root / "backup.sqlite3"
        backup_workspace(self.workspace, path)
        with connect(path) as connection:
            connection.execute("UPDATE decisions SET review_ids = '[]'")
        target = self.root / "target"
        target.mkdir()
        with self.assertRaisesRegex(StorageError, "does not match its review set"):
            restore_workspace(target, path)
        self.assertEqual(list(target.iterdir()), [])

    def test_restore_rejects_missing_decision_and_invalid_task_content(self):
        self.task()
        target = self.root / "target"
        target.mkdir()
        snapshot = self.root / "status.sqlite3"
        backup_workspace(self.workspace, snapshot)
        with connect(snapshot) as connection:
            connection.execute("UPDATE tasks SET status = 'approved'")
        with self.assertRaisesRegex(StorageError, "missing its human decision"):
            restore_workspace(target, snapshot)
        malformed = self.root / "content.sqlite3"
        backup_workspace(self.workspace, malformed)
        with connect(malformed) as connection:
            connection.execute("UPDATE task_revisions SET requirements = 'not JSON'")
        with self.assertRaisesRegex(StorageError, "record validation failed"):
            restore_workspace(target, malformed)
        self.assertEqual(list(target.iterdir()), [])

    def test_online_backup_includes_committed_wal_data(self):
        path = self.root / "wal-backup.sqlite3"
        with connect(self.workspace.database) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            project = self.projects.create("New committed project")
            backup_workspace(self.workspace, path)
        target = self.root / "restored"
        target.mkdir()
        restored = restore_workspace(target, path)
        self.assertEqual(ProjectRepository(restored).get(project.id), project)
