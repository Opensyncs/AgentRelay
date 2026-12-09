"""Fractional-second interoperability without changing interchange identity."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agentrelay.backup import backup_workspace, restore_workspace
from agentrelay.errors import ConflictError, ValidationError
from agentrelay.interchange import canonical, digest, read_record, validate_timestamp
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import SCHEMA_VERSION, connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import discover, initialize
from test_reviews import review_for
from test_tasks import proposal_for


class TimestampTests(unittest.TestCase):
    def test_historical_example_digests(self):
        # Canonical SHA-256 values of the original fictional v0.1 examples.
        examples = Path(__file__).resolve().parents[1] / "examples"
        for suffix, kind, expected in (
            ("handoff", "task_handoff", "fb87d38501449a302c37f3b48bb0274fb4720c3029b59d27e9c3eb5866b76624"),
            ("proposal", "proposal", "aa8acff4fa0971a971e83e3aca5913d1f81d43fce02d19e9cf5989f20854ba7c"),
            ("review-a", "review", "2e6fa8ff33f82f45889b1bd04d8f0eafa8ede8f8916f22c5fa9ccea5c9e37308"),
            ("review-b", "review", "aa80cdf318b57b19436f9c27faf52b4fcfe498674a72a282ce0e1f834a4d4123"),
            ("review-request", "review_request", "e07d2fdac49234e2b05e5e3d1285bd9c3c8b69df9d74f4938097c878f503225b"),
        ):
            with self.subTest(suffix=suffix):
                record = read_record(examples / f"reading-list-{suffix}.json", kind)
                self.assertEqual(digest(record), expected)

    def test_valid_precision_and_calendar(self):
        for fraction in ("", ".1", ".123456", ".1234567", ".123456789",
                         ".000000000", "." + "9" * 100):
            with self.subTest(fraction=fraction):
                validate_timestamp("2024-02-29T23:59:59" + fraction + "Z")

    def test_invalid_timestamps(self):
        for value in (
            None, 123, "", "2026-02-29T12:00:00.1234567Z",
            "2026-13-01T12:00:00Z", "0000-01-01T12:00:00Z",
            "2024-01-01T24:00:00Z", "2024-01-01T12:60:00Z",
            "2024-01-01T12:00:60Z", "2024-01-01T12:00:00.Z",
            "2024-01-01T12:00:00.123456aZ", "2024-01-01T12:00:00.١Z",
            "2024-01-01T12:00:00,1234567Z", "2024-01-01T12:00:00+00:00",
            "2024-01-01T12:00:00.1234567", "2024-01-01T12:00:00z",
            "2024-01-01 12:00:00Z", "2024-01-01T12:00:00Z\n",
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                validate_timestamp(value)

    def test_homenode_precision_roundtrip(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "workspace"
            root.mkdir()
            workspace = initialize(root)
            project = ProjectRepository(workspace).create("Disposable timestamp fixture")
            tasks = TaskRepository(workspace)
            reviews = ReviewRepository(workspace)
            task = tasks.create(project.id, TaskRevision(
                "Reading list", "", [], ["Show empty list"], "normal", None,
            ))["task"]["id"]
            handoff = tasks.handoff(task)
            proposal = proposal_for(handoff)
            proposal["created_at"] = "2024-02-29T12:34:56.123456Z"
            path = root / "proposal.json"
            path.write_bytes(canonical(proposal))
            self.assertEqual(tasks.import_proposal(path), proposal)
            request = reviews.request(task)
            self.assertEqual(request["payload"]["proposal"], proposal)
            self.assertEqual(request["payload"]["proposal_sha256"], digest(proposal))
            record = review_for(request)
            # Reproduce seven-digit precision with a fictional timestamp.
            record["created_at"] = "2024-02-29T12:34:56.1234567Z"
            path = root / "review.json"
            path.write_bytes(canonical(record))
            original = path.read_bytes()
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
                       PYTHONIOENCODING="utf-8")
            result = subprocess.run(
                [sys.executable, "-m", "agentrelay", "review", "import", str(path)],
                cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), record)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(reviews.import_review(path), record)
            changed = deepcopy(record)
            # Keep the instant but change its representation.
            changed["created_at"] = record["created_at"][:-1] + "0Z"
            path.write_bytes(canonical(changed))
            with self.assertRaises(ConflictError):
                reviews.import_review(path)
            invalid = review_for(request, "second-reviewer")
            invalid["created_at"] = "2024-02-30T12:34:56.123456789Z"
            path.write_bytes(canonical(invalid))
            with self.assertRaises(ValidationError):
                reviews.import_review(path)
            self.assertEqual(reviews.list(proposal["id"]), [record])
            self.assertEqual(reviews.decisions(task), [])
            self.assertTrue(reviews.compare(proposal["id"])["approval_eligible"])
            decision = reviews.decide(reviews.decision_target(task), "approved", "fixture-human")
            expected = {"handoffs": handoff, "proposals": proposal,
                        "review_requests": request, "reviews": record}

            def check_database(database):
                with connect(database) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                    for table, envelope in expected.items():
                        row = connection.execute(
                            f"SELECT envelope, digest FROM {table} WHERE id = ?", (envelope["id"],)
                        ).fetchone()
                        self.assertEqual(row["envelope"].encode("utf-8"), canonical(envelope))
                        self.assertEqual(row["digest"], hashlib.sha256(canonical(envelope)).hexdigest())

            check_database(discover(root).database)
            snapshot = root / "backup.sqlite3"
            backup_workspace(workspace, snapshot)
            target = Path(directory) / "restored"
            target.mkdir()
            restored = restore_workspace(target, snapshot)
            check_database(restored.database)
            self.assertEqual(ReviewRepository(restored).decisions(task), [decision])
            self.assertEqual(ReviewRepository(restored).show(record["id"]), record)

    def test_high_precision_proposal_and_nested_request(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "workspace"
            root.mkdir()
            workspace = initialize(root)
            project = ProjectRepository(workspace).create("Precision fixture")
            tasks = TaskRepository(workspace)
            reviews = ReviewRepository(workspace)
            task = tasks.create(project.id, TaskRevision(
                "Reading list", "", [], ["Show empty list"], "normal", None,
            ))["task"]["id"]
            proposal = proposal_for(tasks.handoff(task))
            proposal["created_at"] = "2024-02-29T12:34:56.123456789Z"
            path = root / "proposal.json"
            path.write_bytes(canonical(proposal))
            self.assertEqual(tasks.import_proposal(path), proposal)
            self.assertEqual(tasks.import_proposal(path), proposal)
            request = reviews.request(task)
            self.assertEqual(request["payload"]["proposal"], proposal)
            self.assertEqual(request["payload"]["proposal_sha256"], digest(proposal))
            record = review_for(request)
            record["created_at"] = "2024-02-29T12:34:56.123456789Z"
            path = root / "review.json"
            path.write_bytes(canonical(record))
            self.assertEqual(reviews.import_review(path), record)
            snapshot = root / "backup.sqlite3"
            backup_workspace(workspace, snapshot)
            target = Path(directory) / "restored"
            target.mkdir()
            restored = restore_workspace(target, snapshot)
            self.assertEqual(TaskRepository(restored).proposal(proposal["id"]), proposal)
            self.assertEqual(ReviewRepository(restored).show(record["id"]), record)
