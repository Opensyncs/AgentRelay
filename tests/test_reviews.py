from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from agentrelay.errors import ConflictError, StorageError, ValidationError
from agentrelay.interchange import canonical, digest, read_record, validate
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import MIGRATIONS, SCHEMA_VERSION, connect, transaction, utc_now
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import discover, initialize
from test_tasks import proposal_for


def review_for(request, reviewer="reviewer-a", verdict="approve"):
    criteria = request["payload"]["handoff"]["payload"]["acceptance_criteria"]
    return {
        "schema_version": 1, "kind": "review", "id": str(uuid4()),
        "workspace_id": request["workspace_id"], "task_id": request["task_id"],
        "created_at": utc_now(),
        "payload": {
            "request_id": request["id"],
            "proposal_id": request["payload"]["proposal_id"],
            "proposal_sha256": request["payload"]["proposal_sha256"],
            "reviewer": reviewer, "verdict": verdict,
            "summary": "Reviewed the empty reading-list behavior.",
            "findings": [] if verdict == "approve" else [{
                "severity": "medium", "description": "The regression test is missing.",
                "recommendation": "Add a test for nonempty output.",
            }],
            "assessments": [
                {"criterion_index": index, "status": "met" if verdict == "approve" else "uncertain",
                 "explanation": "Based on the supplied proposal only."}
                for index in range(1, len(criteria) + 1)
            ],
            "checks_reported": [],
        },
    }


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = initialize(self.root)
        self.project = ProjectRepository(self.workspace).create("Reading list")
        self.tasks = TaskRepository(self.workspace)
        self.reviews = ReviewRepository(self.workspace)
        self.task = self.new_task()
        self.proposal = self.propose(self.task)
        self.request = self.reviews.request(self.task)

    def new_task(self):
        return self.tasks.create(self.project.id, TaskRevision(
            "Show empty reading list", "Improve the reading list CLI.",
            ["Keep existing nonempty output"], ["Print No books yet.", "Preserve nonempty output"],
            "normal", "assistant-a",
        ))["task"]["id"]

    def write(self, record):
        path = self.root / "import.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def propose(self, task):
        proposal = proposal_for(self.tasks.handoff(task))
        return self.tasks.import_proposal(self.write(proposal))

    def import_review(self, record):
        return self.reviews.import_review(self.write(record))

    def test_conflicting_reviews_and_new_revision_approval(self):
        first = self.import_review(review_for(self.request))
        second = self.import_review(review_for(self.request, "reviewer-b", "changes_requested"))
        comparison = self.reviews.compare(self.proposal["id"])
        self.assertTrue(comparison["conflicting_verdicts"])
        self.assertFalse(comparison["recommendations_allow_approval"])
        self.assertEqual(len(comparison["criteria"][0]["assessments"]), 2)
        self.assertEqual(self.reviews.show(second["id"]), second)
        self.assertEqual(self.reviews.list(self.proposal["id"]), [first, second])
        target = self.reviews.decision_target(self.task)
        with self.assertRaises(ConflictError):
            self.reviews.decide(target, "approved", "maintainer")
        with self.assertRaises(ConflictError):
            self.tasks.update(self.task, priority="high")
        decision = self.reviews.decide(target, "changes_requested", "maintainer", "Add regression test.")
        self.assertEqual(decision["review_ids"], [first["id"], second["id"]])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "changes_requested")
        self.assertEqual(self.import_review(first), first)
        with self.assertRaises(ConflictError):
            self.import_review(review_for(self.request, "reviewer-c"))
        revised = self.tasks.update(self.task, priority="high")
        self.assertEqual(revised["revision"]["change_rationale"], "Add regression test.")
        self.assertEqual(revised["revision"]["revision"], 2)
        with self.assertRaises(ConflictError):
            self.reviews.decide(target, "approved", "maintainer")
        new_proposal = self.propose(self.task)
        new_request = self.reviews.request(self.task)
        new_review = self.import_review(review_for(new_request, "reviewer-b"))
        approved = self.reviews.decide(self.reviews.decision_target(self.task), "approved", "maintainer")
        self.assertEqual(approved["proposal_id"], new_proposal["id"])
        self.assertEqual(approved["review_ids"], [new_review["id"]])
        self.assertIsNone(approved["explanation"])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "approved")
        with self.assertRaises(ConflictError):
            self.tasks.update(self.task, priority="urgent")
        reopened = ReviewRepository(discover(self.root))
        self.assertEqual(reopened.decisions(self.task), [decision, approved])
        self.assertEqual(reopened.show(first["id"]), first)
        self.assertEqual(reopened.request(self.task, self.proposal["id"]), self.request)
        self.assertFalse(reopened.compare(self.proposal["id"])["is_current_revision"])
        self.assertFalse(reopened.compare(new_proposal["id"])["approval_eligible"])

    def test_stale_preview_after_additional_review(self):
        self.import_review(review_for(self.request))
        target = self.reviews.decision_target(self.task)
        self.import_review(review_for(self.request, "reviewer-b"))
        with self.assertRaisesRegex(ConflictError, "changed since"):
            self.reviews.decide(target, "approved", "maintainer")
        self.assertEqual(self.reviews.decisions(self.task), [])
        self.reviews.decide(self.reviews.decision_target(self.task), "approved", "maintainer")

    def test_reject_draft_and_reject_reviewed_proposal(self):
        draft = self.new_task()
        no_proposal = self.reviews.decide(self.reviews.decision_target(draft), "rejected", "maintainer")
        self.assertIsNone(no_proposal["proposal_id"])
        self.assertIsNone(no_proposal["proposal_digest"])
        self.assertEqual(no_proposal["review_ids"], [])
        with self.assertRaises(ConflictError):
            self.tasks.handoff(draft)
        self.import_review(review_for(self.request, verdict="reject"))
        rejected = self.reviews.decide(self.reviews.decision_target(self.task), "rejected", "maintainer")
        self.assertEqual(rejected["proposal_id"], self.proposal["id"])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "rejected")
        with self.assertRaises(ConflictError):
            self.reviews.decide(self.reviews.decision_target(self.task), "rejected", "maintainer")

    def test_unreviewed_proposal_cannot_be_approved(self):
        with self.assertRaises(ConflictError):
            self.reviews.decide(self.reviews.decision_target(self.task), "approved", "maintainer")
        self.assertEqual(self.reviews.decisions(self.task), [])
        draft = self.new_task()
        self.propose(draft)
        with self.assertRaises(ConflictError):
            self.reviews.decide(self.reviews.decision_target(draft), "approved", "maintainer")

    def test_duplicate_reviews_and_independent_labels(self):
        record = review_for(self.request)
        self.assertEqual(self.import_review(record), record)
        self.assertEqual(self.import_review(record), record)
        changed = deepcopy(record)
        changed["payload"]["summary"] = "Changed"
        with self.assertRaises(ConflictError):
            self.import_review(changed)
        for reviewer in ("REVIEWER-A", "ASSISTANT-A"):
            with self.assertRaises(ConflictError):
                self.import_review(review_for(self.request, reviewer))
        self.assertEqual(len(self.reviews.list(self.proposal["id"])), 1)

    def test_invalid_review_fields_and_mismatches(self):
        valid = review_for(self.request)
        for name, value in (
            ("verdict", "approved"), ("reviewer", "\x1b[31m"), ("findings", [{}]),
            ("assessments", []), ("checks_reported", [None]), ("decision", "approved"),
            ("proposal_sha256", "invalid"),
        ):
            record = deepcopy(valid)
            record["payload"][name] = value
            with self.subTest(name=name), self.assertRaises(ValidationError):
                self.import_review(record)
        for mutation in ("high", "missing", "duplicate", "uncertain", "boolean"):
            record = deepcopy(valid)
            if mutation == "high":
                record["payload"]["findings"] = [{"severity": "high", "description": "Missing test",
                                                   "recommendation": "Add a test"}]
            elif mutation == "missing":
                record["payload"]["assessments"].pop()
            elif mutation == "duplicate":
                record["payload"]["assessments"][1]["criterion_index"] = 1
            elif mutation == "boolean":
                record["payload"]["assessments"][0]["criterion_index"] = True
            else:
                record["payload"]["assessments"][0]["status"] = "uncertain"
            with self.subTest(mutation=mutation), self.assertRaises(ValidationError):
                self.import_review(record)
        for name, value in (("request_id", str(uuid4())), ("proposal_id", str(uuid4())),
                            ("proposal_sha256", "0" * 64)):
            record = deepcopy(valid)
            record["payload"][name] = value
            with self.assertRaises(ConflictError):
                self.import_review(record)
        record = deepcopy(valid)
        record["workspace_id"] = str(uuid4())
        with self.assertRaises(ConflictError):
            self.import_review(record)
        path = self.root / "malformed.json"
        for contents in (b'{"id":1,"id":2}', b"\xff", b"{}", b"[" * 1000):
            path.write_bytes(contents)
            with self.assertRaises(ValidationError):
                self.reviews.import_review(path)
        self.assertEqual(self.reviews.list(self.proposal["id"]), [])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "in_review")

    def test_request_export_retry_and_snapshot_validation(self):
        path = self.root / "request.json"
        path.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ConflictError, "saved review request"):
            self.reviews.export(self.task, path)
        self.assertEqual(path.read_text(encoding="utf-8"), "keep")
        copy = self.root / "copy.json"
        self.assertEqual(self.reviews.export(self.task, copy), self.request)
        self.assertEqual(read_record(copy, "review_request"), self.request)
        tampered = deepcopy(self.request)
        tampered["payload"]["proposal"]["payload"]["summary"] = "Modified"
        with self.assertRaises(ValidationError):
            validate(tampered, "review_request")

    def test_matching_fictional_review_examples(self):
        root = Path(__file__).resolve().parents[1] / "examples"
        request = read_record(root / "reading-list-review-request.json", "review_request")
        self.assertEqual(request["payload"]["handoff"],
                         read_record(root / "reading-list-handoff.json", "task_handoff"))
        self.assertEqual(request["payload"]["proposal"],
                         read_record(root / "reading-list-proposal.json", "proposal"))
        for suffix, verdict in (("a", "approve"), ("b", "changes_requested")):
            review = read_record(root / f"reading-list-review-{suffix}.json", "review")
            self.assertEqual(review["payload"]["request_id"], request["id"])
            self.assertEqual(review["payload"]["proposal_sha256"],
                             request["payload"]["proposal_sha256"])
            self.assertEqual(review["payload"]["verdict"], verdict)

    def test_transaction_failure_rolls_back_review_and_decision(self):
        record = review_for(self.request)
        with connect(self.workspace.database) as connection:
            connection.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON task_events
                BEGIN SELECT RAISE(FAIL, 'simulated event failure'); END""")
        with self.assertRaises(StorageError):
            self.import_review(record)
        self.assertEqual(self.reviews.list(self.proposal["id"]), [])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "in_review")
        with connect(self.workspace.database) as connection:
            connection.execute("DROP TRIGGER fail_event")
        self.import_review(record)
        with connect(self.workspace.database) as connection:
            connection.execute("""CREATE TRIGGER fail_decision BEFORE INSERT ON task_events
                BEGIN SELECT RAISE(FAIL, 'simulated decision failure'); END""")
        with self.assertRaises(StorageError):
            self.reviews.decide(self.reviews.decision_target(self.task), "approved", "maintainer")
        self.assertEqual(self.reviews.decisions(self.task), [])
        self.assertEqual(self.tasks.get(self.task)["task"]["status"], "reviewed")

    def test_migration_from_v2_preserves_existing_proposal(self):
        legacy = TemporaryDirectory()
        self.addCleanup(legacy.cleanup)
        root = Path(legacy.name)
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:2]), patch(
            "agentrelay.storage.SCHEMA_VERSION", 2
        ):
            old = initialize(root)
            project = ProjectRepository(old).create("Legacy reading list")
            tasks = TaskRepository(old)
            task = tasks.create(project.id, TaskRevision(
                "Empty state", "", [], ["Print a message."], "normal", None
            ))["task"]["id"]
            handoff = tasks.handoff(task)
            proposal = proposal_for(handoff)
            # Populate the exact schema-2 proposal layout before opening with schema 3.
            with connect(old.database) as connection, transaction(connection):
                connection.execute("INSERT INTO proposals VALUES (?, ?, ?, ?)",
                                   (proposal["id"], handoff["id"], canonical(proposal).decode(),
                                    digest(proposal)))
                connection.execute("UPDATE tasks SET status = 'proposed' WHERE id = ?", (task,))
                tasks._event(connection, task, 1, "proposed", proposal["id"])
        with patch("agentrelay.storage.MIGRATIONS", MIGRATIONS[:2] + (
            MIGRATIONS[2] + ("INVALID SQL",),
        )):
            with self.assertRaises(StorageError):
                discover(root)
        with connect(old.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        upgraded = discover(root)
        self.assertEqual(TaskRepository(upgraded).proposal(proposal["id"]), proposal)
        self.assertEqual(ProjectRepository(upgraded).get(project.id), project)
        self.assertEqual(TaskRepository(upgraded).get(task)["task"]["status"], "proposed")
        request = ReviewRepository(upgraded).request(task)
        self.assertEqual(request["payload"]["proposal"], proposal)
        with connect(upgraded.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
