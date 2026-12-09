from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.interchange import MAX_FILE, digest, read_proposal, validate
from agentrelay.memory import MemoryRepository
from agentrelay.projects import ProjectRepository
from agentrelay.storage import MIGRATIONS, SCHEMA_VERSION, connect, utc_now
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import discover, initialize


def proposal_for(handoff):
    return {
        "schema_version": 1, "kind": "proposal", "id": str(uuid4()),
        "workspace_id": handoff["workspace_id"], "task_id": handoff["task_id"],
        "created_at": utc_now(),
        "payload": {
            "handoff_id": handoff["id"], "handoff_sha256": digest(handoff),
            "author": "assistant-a", "summary": "Add empty-list message",
            "proposed_changes": "Return a friendly message when there are no items.",
            "checks_reported": [], "open_questions": [],
        },
    }


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = initialize(self.root)
        self.project = ProjectRepository(self.workspace).create("Reading list")
        self.tasks = TaskRepository(self.workspace)
        self.memory = MemoryRepository(self.workspace)
        self.task = self.tasks.create(self.project.id, TaskRevision(
            "Show empty state", "Improve the reading list CLI.", ["Keep text output"],
            ["Empty list displays a friendly message"], "normal", "assistant-a",
        ))["task"]["id"]
        self.file = self.root / "proposal.json"

    def write(self, record):
        self.file.write_text(json.dumps(record), encoding="utf-8")
        return self.file

    def test_workflow_and_revision_history(self):
        self.assertEqual(self.tasks.list(self.project.id)[0]["status"], "draft")
        handoff = self.tasks.export(self.task, self.root / "handoff.json")
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "handed_off")
        proposal = proposal_for(handoff)
        self.assertEqual(self.tasks.import_proposal(self.write(proposal)), proposal)
        reopened = TaskRepository(discover(self.root))
        self.assertEqual(reopened.get(self.task)["task"]["status"], "proposed")
        self.assertEqual(reopened.proposal(proposal["id"]), proposal)
        updated = reopened.update(self.task, priority="high", rationale="Include a count")
        self.assertEqual(updated["task"]["status"], "draft")
        self.assertEqual(updated["revision"]["revision"], 2)
        self.assertEqual(reopened.get(self.task, 1)["revision"]["priority"], "normal")
        revised = reopened.handoff(self.task)
        self.assertEqual(revised["payload"]["previous_proposal_id"], proposal["id"])
        self.assertEqual(revised["payload"]["change_rationale"], "Include a count")
        self.assertEqual(reopened.handoff(self.task, 1), handoff)
        self.assertEqual(reopened.import_proposal(self.write(proposal)), proposal)
        second = proposal_for(revised)
        reopened.import_proposal(self.write(second))
        self.assertEqual(reopened.proposal(proposal["id"]), proposal)
        self.assertEqual([e["kind"] for e in reopened.history(self.task)],
                         ["created", "handed_off", "proposed", "revised", "handed_off", "proposed"])

    def test_duplicate_and_stale_proposals(self):
        handoff = self.tasks.handoff(self.task)
        old = proposal_for(handoff)
        self.tasks.update(self.task, rationale="Clarify requirements")
        with self.assertRaises(ConflictError):
            self.tasks.import_proposal(self.write(old))
        current = self.tasks.handoff(self.task)
        proposal = proposal_for(current)
        self.tasks.import_proposal(self.write(proposal))
        self.tasks.import_proposal(self.write(proposal))
        changed = deepcopy(proposal)
        changed["payload"]["summary"] = "Different"
        with self.assertRaises(ConflictError):
            self.tasks.import_proposal(self.write(changed))
        with self.assertRaises(ConflictError):
            self.tasks.import_proposal(self.write(proposal_for(current)))
        self.assertEqual(len(self.tasks.history(self.task)), 5)

    def test_mismatched_identity_and_digest(self):
        handoff = self.tasks.handoff(self.task)
        for field, value in (("workspace_id", str(uuid4())), ("task_id", str(uuid4()))):
            record = proposal_for(handoff)
            record[field] = value
            with self.assertRaises(ConflictError):
                self.tasks.import_proposal(self.write(record))
        for field, value in (("handoff_id", str(uuid4())), ("handoff_sha256", "0" * 64)):
            record = proposal_for(handoff)
            record["payload"][field] = value
            with self.assertRaises(ConflictError):
                self.tasks.import_proposal(self.write(record))
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "handed_off")

    def test_invalid_tasks_and_revision_edits(self):
        for changes in ({"title": ""}, {"priority": "critical"}, {"acceptance_criteria": []},
                        {"requirements": [""]}, {"assignee": "\x1b"}, {"description": "\x00"}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.tasks.update(self.task, **changes)
        self.assertEqual(self.tasks.update(self.task, priority="normal")["revision"]["revision"], 1)
        self.assertEqual(len(self.tasks.history(self.task)), 1)
        with self.assertRaises(ConflictError):
            self.tasks.get(self.task, 99)
        with self.assertRaises(ConflictError):
            self.tasks.list(str(uuid4()))

    def test_memory_selection_and_immutable_snapshot(self):
        entry = self.memory.add(self.project.id, "Style", "Use plain text.")
        other = ProjectRepository(self.workspace).create("Other")
        unrelated = self.memory.add(other.id, "Private", "Unrelated context.")
        with self.assertRaises(ConflictError):
            self.tasks.handoff(self.task, memory_ids=[unrelated["id"]])
        with self.assertRaises(ValidationError):
            self.tasks.handoff(self.task, memory_ids=[entry["id"], entry["id"]])
        preview = self.tasks.handoff(self.task, memory_ids=[entry["id"]], preview=True)
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "draft")
        record = self.tasks.handoff(self.task, memory_ids=[entry["id"]])
        self.assertEqual(record["payload"]["context"], preview["payload"]["context"])
        self.memory.update(entry["id"], body="Updated style.")
        self.assertEqual(self.tasks.handoff(self.task), record)
        self.memory.archive(entry["id"])
        self.tasks.update(self.task, rationale="New context")
        with self.assertRaises(ConflictError):
            self.tasks.handoff(self.task, memory_ids=[entry["id"]])
        self.assertEqual(self.tasks.handoff(self.task)["payload"]["context"], [])

    def test_failed_export_retry_no_overwrite(self):
        destination = self.root / "existing.json"
        destination.write_text("keep me", encoding="utf-8")
        with self.assertRaisesRegex(ConflictError, "saved handoff"):
            self.tasks.export(self.task, destination)
        self.assertEqual(destination.read_text(encoding="utf-8"), "keep me")
        record = self.tasks.export(self.task, self.root / "retry.json")
        self.assertEqual(record, self.tasks.handoff(self.task))
        self.assertEqual(len(self.tasks.history(self.task)), 2)

    def test_failed_import_and_task_revision_are_atomic(self):
        handoff = self.tasks.handoff(self.task)
        proposal = proposal_for(handoff)
        with connect(self.workspace.database) as connection:
            connection.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON task_events
                BEGIN SELECT RAISE(FAIL, 'simulated failure'); END""")
        with self.assertRaises(StorageError):
            self.tasks.import_proposal(self.write(proposal))
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "handed_off")
        with self.assertRaises(ConflictError):
            self.tasks.proposal(proposal["id"])
        with self.assertRaises(StorageError):
            self.tasks.update(self.task, priority="high")
        self.assertEqual(self.tasks.get(self.task)["revision"]["revision"], 1)
        with self.assertRaises(ConflictError):
            self.tasks.get(self.task, 2)

    def test_malformed_imports_leave_state_unchanged(self):
        handoff = self.tasks.handoff(self.task)
        valid = proposal_for(handoff)
        changes = [
            ("schema_version", True), ("schema_version", 2), ("kind", "review"),
            ("id", "not-a-uuid"), ("created_at", "2026-02-30T12:00:00Z"),
            ("unexpected", "field"),
        ]
        for field, value in changes:
            record = deepcopy(valid)
            record[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                self.tasks.import_proposal(self.write(record))
        for field, value in (("summary", "\ud800"), ("author", "\x1b[31m"),
                             ("checks_reported", "not array"), ("open_questions", [None])):
            record = deepcopy(valid)
            record["payload"][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self.tasks.import_proposal(self.write(record))
        for raw in (b"\xff", b"{", b'{"a":1,"a":2}', b'{"a":NaN}',
                    b"[" * 1000 + b"]" * 1000, b" " * (MAX_FILE + 1)):
            self.file.write_bytes(raw)
            with self.assertRaises(ValidationError):
                self.tasks.import_proposal(self.file)
        with self.assertRaises(ValidationError):
            read_proposal(self.root)
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "handed_off")
        self.assertEqual(len(self.tasks.history(self.task)), 2)

    def test_upgrade_from_milestone_1_1(self):
        legacy = TemporaryDirectory()
        self.addCleanup(legacy.cleanup)
        root = Path(legacy.name)
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:1]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 1
        ):
            old = initialize(root)
            project = ProjectRepository(old).create("Legacy", "Existing metadata")
        upgraded = discover(root)
        self.assertEqual(upgraded, old)
        self.assertEqual(ProjectRepository(upgraded).get(project.id), project)
        with connect(upgraded.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(TaskRepository(upgraded).list(project.id), [])
        self.assertEqual(discover(root), upgraded)

    def test_failed_v1_upgrade_preserves_projects(self):
        legacy = TemporaryDirectory()
        self.addCleanup(legacy.cleanup)
        root = Path(legacy.name)
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:1]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 1
        ):
            old = initialize(root)
            project = ProjectRepository(old).create("Legacy")
        with patch("agentrelay.storage.MIGRATIONS",
                   (MIGRATIONS[0], MIGRATIONS[1] + ("INVALID SQL",), *MIGRATIONS[2:])):
            with self.assertRaises(StorageError):
                discover(root)
        with connect(old.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'tasks'"
            ).fetchone())
        self.assertEqual(ProjectRepository(old).get(project.id), project)
        self.assertEqual(discover(root), old)

    def test_example_pair_matches_validator_and_digest(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        handoff = json.loads((examples / "reading-list-handoff.json").read_text(encoding="utf-8"))
        validate(handoff, "task_handoff")
        proposal = read_proposal(examples / "reading-list-proposal.json")
        self.assertEqual(proposal["payload"]["handoff_sha256"], digest(handoff))
        self.assertEqual(proposal["task_id"], handoff["task_id"])
        self.assertEqual(proposal["workspace_id"], handoff["workspace_id"])
