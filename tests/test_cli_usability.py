"""Milestone 2.2 regressions using disposable workspaces and environments."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from agentrelay.diagnostics import diagnose
from agentrelay.interchange import canonical, digest
from agentrelay.memory import MemoryRepository
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import SCHEMA_VERSION, connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import initialize
from test_reviews import review_for
from test_tasks import proposal_for


SOURCE = str(Path(__file__).resolve().parents[1] / "src")


def run_cli(root, *args, code=0, confirmation=None, path=None):
    env = dict(os.environ, PYTHONPATH=SOURCE, PYTHONIOENCODING="utf-8")
    if path is not None:
        env["PATH"] = str(path)
    result = subprocess.run(
        [sys.executable, "-m", "agentrelay", *args], cwd=root, env=env,
        input=confirmation, encoding="utf-8", capture_output=True, timeout=20,
    )
    if result.returncode != code:
        raise AssertionError(f"{args}: exit {result.returncode}, expected {code}\n{result.stderr}")
    return result


class DoctorTests(unittest.TestCase):
    def test_workspace_independent_and_missing_path(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            result = run_cli(root, "--workspace", str(root / "nonexistent"),
                             "doctor", "--format", "json", path=root)
            data = json.loads(result.stdout)
            self.assertEqual(data["python"]["executable"], sys.executable)
            self.assertEqual(data["console"]["status"], "missing")
            self.assertIsNone(data["console"]["path_executable"])
            self.assertIn("agentrelay-coordinator", " ".join(data["guidance"]))
            self.assertIn("-m agentrelay", " ".join(data["guidance"]))
            self.assertIn("Console status: missing", run_cli(root, "doctor", path=root).stdout)
            self.assertEqual(list(root.iterdir()), [])

    def test_mismatched_launcher_is_not_executed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = root / ("agentrelay.exe" if os.name == "nt" else "agentrelay")
            launcher.write_bytes(b"#!/bin/sh\ntouch unexpected-execution\n")
            launcher.chmod(0o755)
            interpreter = root / ("python.exe" if os.name == "nt" else "python")
            interpreter.write_bytes(b"not a Python interpreter")
            interpreter.chmod(0o755)
            before = sorted(root.iterdir())
            data = json.loads(run_cli(root, "doctor", "--format", "json", path=root).stdout)
            self.assertEqual(data["console"]["status"], "mismatch")
            self.assertEqual(Path(data["console"]["path_executable"]), launcher)
            self.assertTrue(data["python"]["path_mismatch"])
            self.assertEqual(sorted(root.iterdir()), before)

    def test_registered_installation_and_shadowed_module(self):
        from importlib.metadata import PackagePath
        from agentrelay import __version__
        from agentrelay import diagnostics

        with TemporaryDirectory() as directory:
            root = Path(directory)
            name = "agentrelay.exe" if os.name == "nt" else "agentrelay"
            launcher = root / name
            module = Path(diagnostics.__file__).resolve().with_name("__init__.py")
            distribution = Mock(version=__version__)
            distribution.files = [PackagePath("agentrelay/__init__.py"), PackagePath(name)]
            locations = {"agentrelay/__init__.py": module, name: launcher, "": root}
            distribution.locate_file.side_effect = lambda file: locations[str(file)]
            with patch.object(diagnostics.metadata, "distribution", return_value=distribution), \
                    patch.object(diagnostics.shutil, "which", side_effect=lambda name: (
                        str(launcher) if name == "agentrelay" else sys.executable
                    )):
                data = diagnose()
                self.assertEqual(data["console"]["status"], "matches_installation")
                self.assertTrue(data["installation"]["module_registered"])
                self.assertFalse(data["python"]["path_mismatch"])
                locations["agentrelay/__init__.py"] = root / "other" / "__init__.py"
                self.assertEqual(diagnose()["console"]["status"], "unverified")
                locations["agentrelay/__init__.py"] = module
                distribution.version = "9.9.9"
                self.assertEqual(diagnose()["console"]["status"], "unverified")


class IdentifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = initialize(self.root)
        self.projects = ProjectRepository(self.workspace)
        self.tasks = TaskRepository(self.workspace)
        self.memory = MemoryRepository(self.workspace)

    def run_cli(self, *args, **kwargs):
        return run_cli(self.root, *args, **kwargs)

    def record(self, *args):
        return json.loads(self.run_cli(*args).stdout)

    def project(self, value, name):
        with patch("agentrelay.projects.uuid4", return_value=UUID(value)):
            return self.projects.create(name).id

    def task(self, value, project, name):
        with patch("agentrelay.tasks.uuid4", return_value=UUID(value)):
            return self.tasks.create(project, TaskRevision(
                name, "", [], ["Show empty list"], "normal", None,
            ))["task"]["id"]

    def memory_entry(self, value, project, name):
        with patch("agentrelay.memory.uuid4", return_value=UUID(value)):
            return self.memory.add(project, name, "Context")["id"]

    def test_collisions_are_type_scoped_and_include_filtered_records(self):
        first = self.project("12345678-1000-4000-8000-000000000001", "One")
        second = self.project("12345678-2000-4000-8000-000000000002", "Two")
        task_one = self.task("12345678-a000-4000-8000-000000000001", first, "First")
        task_two = self.task("12345678-b000-4000-8000-000000000002", second, "Second")
        memory_one = self.memory_entry("12345678-c000-4000-8000-000000000001", first, "Memory")
        memory_two = self.memory_entry("12345678-d000-4000-8000-000000000002", second, "Archived")
        self.memory.archive(memory_two)
        self.assertEqual(self.record("project", "show", "123456781", "--format", "json")["id"], first)
        self.assertEqual(self.record("task", "show", "12345678A")["task"]["id"], task_one)
        self.assertEqual(self.record("memory", "show", "12345678c")["id"], memory_one)
        self.assertIn("12345678a ", self.run_cli("task", "list", "--project", first,
                                                "--format", "text").stdout)
        self.assertIn("12345678c ", self.run_cli("memory", "list", "--project", first,
                                                "--format", "text").stdout)
        self.assertIn("123456781 ", self.run_cli("project", "list").stdout)
        self.assertEqual(self.run_cli("task", "list", "--project", second, "--format", "id")
                         .stdout.strip(), task_two)
        baseline = self.workspace.database.read_bytes()
        for args, candidates in (
            (("project", "update", "12345678", "--name", "Changed"), (first, second)),
            (("task", "create", "--project", "12345678", "--title", "Blocked",
              "--criterion", "No writes"), (first, second)),
            (("task", "update", "12345678", "--title", "Changed"), (task_one, task_two)),
            (("memory", "archive", "12345678"), (memory_one, memory_two)),
            (("handoff", "export", task_one, "--out", "blocked.json", "--memory", "12345678"),
             (memory_one, memory_two)),
            (("decision", "reject", "12345678", "--human", "fixture"), (task_one, task_two)),
        ):
            with self.subTest(args=args):
                result = self.run_cli(*args, code=3)
                self.assertIn("Ambiguous", result.stderr)
                for candidate in candidates:
                    self.assertIn(candidate, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.workspace.database.read_bytes(), baseline)
        self.assertFalse((self.root / "blocked.json").exists())
        self.run_cli("task", "show", "12345", code=2)
        self.run_cli("task", "show", "abcdef", code=3)
        self.run_cli("handoff", "export", task_one, "--out", "duplicate.json",
                     "--memory", memory_one, "--memory", "12345678c", code=2)
        self.assertFalse((self.root / "duplicate.json").exists())
        self.assertEqual(self.workspace.database.read_bytes(), baseline)

    def test_historical_proposal_and_review_collisions_block_decision(self):
        project = self.projects.create("Project").id
        reviews = ReviewRepository(self.workspace)
        tasks, proposals, responses = [], [], []
        for index, digit in enumerate(("1", "2"), 1):
            task = self.task(f"abcdef01-{index}000-4000-8000-000000000001", project, f"Task {index}")
            tasks.append(task)
            proposal = proposal_for(self.tasks.handoff(task))
            proposal["id"] = f"abcdef02-1234-4{digit}00-8000-000000000001"
            path = self.root / "proposal.json"
            path.write_bytes(canonical(proposal))
            self.tasks.import_proposal(path)
            proposals.append(proposal)
            response = review_for(reviews.request(task))
            response["id"] = f"abcdef03-1234-4{digit}00-8000-000000000001"
            path = self.root / "review.json"
            path.write_bytes(canonical(response))
            reviews.import_review(path)
            responses.append(response)
        reviews.decide(reviews.decision_target(tasks[0]), "approved", "fixture")
        baseline = self.workspace.database.read_bytes()
        error = self.run_cli("decision", "approve", tasks[1], "--proposal", "abcdef02",
                             "--human", "fixture", confirmation="APPROVE\n", code=3)
        self.assertIn("Ambiguous proposal", error.stderr)
        self.assertNotIn("Type APPROVE", error.stderr)
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        self.run_cli("review", "show", "abcdef03", code=3)
        proposal_short = proposals[1]["id"].replace("-", "")[:14]
        review_short = responses[1]["id"].replace("-", "")[:14]
        self.assertIn(proposal_short, self.run_cli("dashboard").stdout)
        self.assertIn(review_short, self.run_cli("review", "list", proposal_short,
                                                 "--format", "text").stdout)
        self.assertEqual(self.record("review", "show", review_short), responses[1])
        self.assertEqual(self.record("proposal", "show", proposal_short), proposals[1])

    def test_short_workflow_and_full_machine_output(self):
        project = self.run_cli("project", "create", "--name", "Reading", "--format", "id").stdout.strip()
        task = self.run_cli("task", "create", "--project", project[:6], "--title", "Reading list",
                            "--criterion", "Show empty list", "--format", "id").stdout.strip()
        memory = self.run_cli("memory", "add", "--project", project[:8], "--title", "Context",
                              "--body", "Literal text", "--format", "id").stdout.strip()
        self.assertEqual(self.record("project", "list", "--format", "json")[0]["id"], project)
        self.assertEqual(self.run_cli("status", "--format", "id").stdout.strip(), self.workspace.id)
        self.assertEqual(self.run_cli("task", "search", "Reading", "--format", "id").stdout.strip(), task)
        self.assertIn(task[:8], self.run_cli("task", "summary", task[:8]).stdout)
        self.assertEqual(self.record("task", "show", task[:8]), self.record("task", "show", task))
        self.run_cli("task", "update", task[:8], "--title", "Revised", "--format", "id")
        self.run_cli("memory", "update", memory[:8], "--body", "Updated", "--format", "id")
        preview = self.record("handoff", "preview", task[:8], "--memory", memory[:8])
        self.assertEqual(preview["payload"]["context"][0]["entry_id"], memory)
        self.run_cli("handoff", "export", task[:8], "--memory", memory[:8], "--out", "handoff.json")
        handoff = json.loads((self.root / "handoff.json").read_bytes())
        self.assertEqual(handoff["task_id"], task)
        self.assertEqual(handoff["payload"]["project_id"], project)
        self.assertEqual(handoff["payload"]["context"][0]["entry_id"], memory)
        proposal = proposal_for(handoff)
        (self.root / "proposal.json").write_bytes(canonical(proposal))
        self.assertEqual(self.run_cli("proposal", "import", "proposal.json", "--format", "id")
                         .stdout.strip(), proposal["id"])
        self.assertEqual(self.record("proposal", "show", proposal["id"][:8]), proposal)
        self.assertIn(proposal["id"][:8], self.run_cli("proposal", "summary", proposal["id"][:8]).stdout)
        self.run_cli("review", "export", task[:8], "--proposal", proposal["id"][:8],
                     "--out", "request.json")
        request = json.loads((self.root / "request.json").read_bytes())
        self.assertEqual(request["payload"]["proposal_sha256"], digest(proposal))
        review = review_for(request)
        (self.root / "review.json").write_bytes(canonical(review))
        self.assertEqual(self.run_cli("review", "import", "review.json", "--format", "id")
                         .stdout.strip(), review["id"])
        self.assertEqual(self.record("review", "show", review["id"][:8]), review)
        self.assertEqual(self.record("review", "list", proposal["id"][:8]), [review])
        self.assertEqual(self.record("review", "template", proposal["id"][:8])["payload"]["proposal_id"],
                         proposal["id"])
        self.assertTrue(self.record("review", "compare", proposal["id"][:8])["approval_eligible"])
        result = self.run_cli("decision", "approve", task[:8], "--proposal", proposal["id"][:8],
                              "--human", "fixture", "--format", "json", confirmation="APPROVE\n")
        decision = json.loads(result.stdout)
        self.assertIn("decision_preview", result.stderr)
        self.assertEqual(decision["task_id"], task)
        self.assertEqual(decision["proposal_id"], proposal["id"])
        self.assertEqual(self.record("decision", "history", task[:8]), [decision])
        self.assertEqual(self.record("dashboard", "--format", "json")["tasks"][0]["id"], task)
        self.assertIn(task[:8], self.run_cli("dashboard").stdout)
        self.run_cli("memory", "archive", memory[:8])
        with connect(self.workspace.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            for table, record in (("handoffs", handoff), ("proposals", proposal),
                                  ("review_requests", request), ("reviews", review)):
                row = connection.execute(f"SELECT envelope, digest FROM {table}").fetchone()
                self.assertEqual(row["envelope"].encode(), canonical(record))
                self.assertEqual(row["digest"], digest(record))
