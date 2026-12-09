import os
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from agentrelay.interchange import digest
from agentrelay.storage import utc_now
from test_reviews import review_for
from test_tasks import proposal_for


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "workspace with spaces"
        self.root.mkdir()

    def run_cli(self, *args, code=0, cwd=None, confirmation=None):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-m", "agentrelay", *args],
            cwd=cwd or self.root, env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=15, input=confirmation,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def test_offline_workflow(self):
        self.run_cli("init", "--name", "Demo")
        self.assertIn("Demo", self.run_cli("status").stdout)
        self.assertIn("No projects", self.run_cli("project", "list").stdout)
        result = self.run_cli("project", "create", "--name", "Café",
                              "--description", "Initial")
        project_id = result.stdout.splitlines()[0].split(": ", 1)[1]
        child = self.root / "child"
        child.mkdir()
        self.assertIn("Café", self.run_cli("project", "list", cwd=child).stdout)
        self.run_cli("project", "update", project_id, "--description", "Changed")
        self.assertIn("Changed", self.run_cli(
            "--workspace", str(self.root), "project", "show", project_id, cwd=child
        ).stdout)
        self.run_cli("--workspace", str(child), "status", code=1)

    def test_errors_and_safe_display(self):
        self.run_cli("status", code=1)
        self.run_cli("init")
        self.run_cli("init", code=3)
        self.run_cli("project", "create", "--name", " ", code=2)
        self.run_cli("project", "show", "invalid", code=2)
        result = self.run_cli(
            "project", "create", "--name", "Literal",
            "--description", "\x1b[31m\n$(echo example)"
        )
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn(r"\x1b", result.stdout)
        self.assertIn("$(echo example)", result.stdout)
        self.run_cli("project", "create", "--name", "literal", code=3)
        database = self.root / ".agentrelay" / "workspace.sqlite3"
        database.write_bytes(b"broken")
        error = self.run_cli("status", code=1)
        self.assertIn("Database error", error.stderr)
        self.assertNotIn("Traceback", error.stderr)

    def test_manual_handoff_demo(self):
        self.run_cli("init", "--name", "Reading list demo")
        result = self.run_cli("project", "create", "--name", "Reading list CLI")
        project_id = result.stdout.splitlines()[0].split(": ", 1)[1]
        memory = json.loads(self.run_cli(
            "memory", "add", "--project", project_id, "--title", "Style",
            "--body", "Use plain text and standard library only."
        ).stdout)
        task = json.loads(self.run_cli(
            "task", "create", "--project", project_id, "--title", "Show empty reading list",
            "--description", "Display helpful text when no books are saved.",
            "--requirement", "Keep nonempty list output unchanged.",
            "--criterion", "An empty list prints No books yet.",
            "--priority", "high", "--assignee", "assistant-a",
        ).stdout)
        task_id = task["task"]["id"]
        preview = json.loads(self.run_cli(
            "handoff", "preview", task_id, "--memory", memory["id"]
        ).stdout)
        self.assertEqual(preview["payload"]["context"][0]["title"], "Style")
        handoff_file = self.root / "handoff.json"
        result = json.loads(self.run_cli(
            "handoff", "export", task_id, "--out", str(handoff_file),
            "--memory", memory["id"],
        ).stdout)
        handoff = json.loads(handoff_file.read_text(encoding="utf-8"))
        self.assertEqual(result["sha256"], digest(handoff))
        proposal = {
            "schema_version": 1, "kind": "proposal", "id": str(uuid4()),
            "workspace_id": handoff["workspace_id"], "task_id": task_id,
            "created_at": utc_now(),
            "payload": {
                "handoff_id": result["id"], "handoff_sha256": result["sha256"],
                "author": "assistant-a", "summary": "Add an empty-list message",
                "proposed_changes": "If the list is empty, print No books yet. "
                                    "Otherwise keep existing formatting.\n\x1b[31m",
                "checks_reported": [], "open_questions": [],
            },
        }
        proposal_file = self.root / "proposal.json"
        proposal_file.write_text(json.dumps(proposal), encoding="utf-8")
        imported = self.run_cli("proposal", "import", str(proposal_file))
        self.assertNotIn("\x1b", imported.stdout)
        self.assertEqual(json.loads(imported.stdout), proposal)
        self.assertEqual(json.loads(self.run_cli(
            "proposal", "show", proposal["id"]
        ).stdout), proposal)
        self.assertEqual(json.loads(self.run_cli(
            "task", "list", "--project", project_id
        ).stdout)[0]["status"], "proposed")
        revised = json.loads(self.run_cli(
            "task", "update", task_id, "--reason", "Clarify punctuation", "--unassign"
        ).stdout)
        self.assertEqual(revised["revision"]["revision"], 2)
        self.assertIsNone(revised["revision"]["assignee"])
        self.assertEqual(json.loads(self.run_cli(
            "task", "show", task_id, "--revision", "1"
        ).stdout)["revision"]["assignee"], "assistant-a")
        self.assertEqual(len(json.loads(self.run_cli("task", "history", task_id).stdout)), 4)

    def test_independent_review_demo(self):
        self.run_cli("init", "--name", "Reading list review demo")
        project_id = self.run_cli(
            "project", "create", "--name", "Reading list CLI"
        ).stdout.splitlines()[0].split(": ", 1)[1]
        task = json.loads(self.run_cli(
            "task", "create", "--project", project_id, "--title", "Improve empty list output",
            "--criterion", "Print No books yet.", "--criterion", "Keep nonempty output unchanged.",
        ).stdout)["task"]["id"]
        handoff_path = self.root / "handoff.json"
        self.run_cli("handoff", "export", task, "--out", str(handoff_path))
        proposal = proposal_for(json.loads(handoff_path.read_text(encoding="utf-8")))
        proposal_path = self.root / "proposal.json"
        proposal_path.write_text(json.dumps(proposal), encoding="utf-8")
        self.run_cli("proposal", "import", str(proposal_path))
        request_path = self.root / "review-request.json"
        self.run_cli("review", "export", task, "--proposal", proposal["id"],
                     "--out", str(request_path))
        request = json.loads(request_path.read_text(encoding="utf-8"))
        for reviewer, verdict in (("reviewer-a", "approve"), ("reviewer-b", "changes_requested")):
            review_path = self.root / f"{reviewer}.json"
            review_path.write_text(json.dumps(review_for(request, reviewer, verdict)), encoding="utf-8")
            self.run_cli("review", "import", str(review_path))
        comparison = json.loads(self.run_cli("review", "compare", proposal["id"]).stdout)
        self.assertTrue(comparison["conflicting_verdicts"])
        self.assertFalse(comparison["recommendations_allow_approval"])
        self.run_cli("decision", "approve", task, "--proposal", proposal["id"],
                     "--human", "maintainer", confirmation="APPROVE\n", code=3)
        self.run_cli("decision", "request-changes", task, "--proposal", proposal["id"],
                     "--human", "maintainer", confirmation="no\n", code=3)
        self.assertEqual(json.loads(self.run_cli("decision", "history", task).stdout), [])
        self.run_cli("decision", "request-changes", task, "--proposal", proposal["id"],
                     "--human", "maintainer", "--explanation", "Add regression coverage.",
                     confirmation="REQUEST-CHANGES\n")
        history = json.loads(self.run_cli("decision", "history", task).stdout)
        self.assertEqual(history[0]["outcome"], "changes_requested")
        self.assertEqual(len(history[0]["review_ids"]), 2)
        self.run_cli("task", "update", task, "--reason", "Add regression coverage.")
        self.run_cli("decision", "approve", task, "--proposal", proposal["id"],
                     "--human", "maintainer", code=3, confirmation="APPROVE\n")
        self.assertEqual(json.loads(self.run_cli("task", "show", task).stdout)["task"]["status"],
                         "draft")
        revised_handoff = self.root / "revised-handoff.json"
        self.run_cli("handoff", "export", task, "--out", str(revised_handoff))
        revised_proposal = proposal_for(json.loads(revised_handoff.read_text(encoding="utf-8")))
        revised_proposal["payload"]["proposed_changes"] = (
            "Print No books yet. for an empty list; retain existing output and add two regression tests."
        )
        proposal_path.write_text(json.dumps(revised_proposal), encoding="utf-8")
        self.run_cli("proposal", "import", str(proposal_path))
        revised_request_path = self.root / "revised-request.json"
        self.run_cli("review", "export", task, "--out", str(revised_request_path))
        revised_request = json.loads(revised_request_path.read_text(encoding="utf-8"))
        review_path.write_text(json.dumps(review_for(revised_request, "reviewer-b")), encoding="utf-8")
        self.run_cli("review", "import", str(review_path))
        self.run_cli("decision", "approve", task, "--proposal", revised_proposal["id"],
                     "--human", "maintainer", confirmation="APPROVE\n")
        self.assertEqual(json.loads(self.run_cli("task", "show", task).stdout)["task"]["status"],
                         "approved")
        self.assertEqual([d["outcome"] for d in json.loads(self.run_cli(
            "decision", "history", task
        ).stdout)], ["changes_requested", "approved"])

    def test_usability_commands_and_backup_restore(self):
        self.run_cli("init", "--name", "Reading list")
        project = self.run_cli("project", "create", "--name", "Reading CLI").stdout.splitlines()[0][4:]
        task = json.loads(self.run_cli(
            "task", "create", "--project", project, "--title", "Empty state",
            "--criterion", "Print No books yet.", "--priority", "high", "--assignee", "assistant-a",
        ).stdout)["task"]["id"]
        self.assertIn("Reading CLI", self.run_cli("dashboard").stdout)
        self.assertIn("Acceptance criteria:", self.run_cli("task", "summary", task).stdout)
        self.assertIn("Empty state", self.run_cli("task", "show", task, "--format", "text").stdout)
        self.assertIn(task[:8], self.run_cli("task", "search", "EMPTY", "--priority", "high",
                                       "--sort", "priority", "--descending", "--format", "text").stdout)
        self.assertEqual(self.run_cli("task", "search", "EMPTY", "--format", "id").stdout.strip(), task)
        self.assertEqual(json.loads(self.run_cli("task", "list", "--status", "approved").stdout), [])
        export = self.root / "handoff.md"
        metadata = json.loads(self.run_cli(
            "handoff", "export", task, "--out", str(export), "--format", "markdown"
        ).stdout)
        self.assertIn("Response template", export.read_text(encoding="utf-8"))
        bad_import = self.run_cli("proposal", "import", str(export), code=2)
        self.assertIn("no Markdown fences", bad_import.stderr)
        template = json.loads(self.run_cli("proposal", "template", task).stdout)
        self.assertEqual(template["payload"]["handoff_sha256"], metadata["sha256"])
        template["id"], template["created_at"] = str(uuid4()), utc_now()
        template["payload"]["summary"] = "Display the empty state."
        template["payload"]["proposed_changes"] = "Show the requested message when no books exist."
        proposal_path = self.root / "proposal.json"
        proposal_path.write_text(json.dumps(template), encoding="utf-8")
        self.run_cli("proposal", "import", str(proposal_path))
        self.assertIn("Self-reported checks (unverified)",
                      self.run_cli("proposal", "summary", template["id"]).stdout)
        review_file = self.root / "review.txt"
        self.run_cli("review", "export", task, "--out", str(review_file), "--format", "text")
        review_template = json.loads(self.run_cli("review", "template", template["id"]).stdout)
        self.assertEqual(review_template["payload"]["proposal_id"], template["id"])
        self.assertIn("RESPONSE TEMPLATE (JSON)", review_file.read_text(encoding="utf-8"))
        overview = json.loads(self.run_cli("dashboard", "--format", "json", "--recent", "0").stdout)
        self.assertEqual(overview["pending_reviews"][0]["id"], task)
        self.assertEqual(overview["status_counts"]["in_review"], 1)
        self.run_cli("dashboard", "--recent", "-1", code=2)
        backup = self.root.parent / "snapshot.sqlite3"
        self.run_cli("backup", "--out", str(backup))
        self.assertIn("Hint:", self.run_cli("backup", "--out", str(backup), code=3).stderr)
        target = self.root.parent / "restored"
        target.mkdir()
        self.run_cli("--workspace", str(target), "restore", str(backup))
        self.assertIn(task, self.run_cli("--workspace", str(target), "dashboard", "--format", "json").stdout)
        self.assertIn("Hint:", self.run_cli("task", "show", "invalid", code=2).stderr)

    def test_guided_quickstart_script(self):
        env = os.environ.copy()
        repo = Path(__file__).resolve().parents[1]
        env["PYTHONPATH"] = str(repo / "src")
        env["PYTHONIOENCODING"] = "utf-8"
        command = [sys.executable, str(repo / "examples" / "quickstart.py"), str(self.root)]
        result = subprocess.run(command, env=env, capture_output=True, text=True,
                                encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Created first handoff", result.stdout)
        self.assertIn("Response template", (self.root / "reading-list-handoff.md").read_text(encoding="utf-8"))
        data = json.loads(self.run_cli("dashboard", "--format", "json").stdout)
        self.assertEqual(data["status_counts"]["handed_off"], 1)
        duplicate = subprocess.run(command, env=env, capture_output=True, text=True,
                                   encoding="utf-8", timeout=15)
        self.assertEqual(duplicate.returncode, 3)
        self.assertEqual(json.loads(self.run_cli("dashboard", "--format", "json").stdout), data)

    def test_version_and_narrow_terminal_output(self):
        self.assertEqual("agentrelay 0.2.0rc1", self.run_cli("--version").stdout.strip())
        self.run_cli("init", "--name", "Reading café")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONIOENCODING"] = "ascii"
        result = subprocess.run(
            [sys.executable, "-m", "agentrelay", "dashboard"],
            cwd=self.root, env=env, capture_output=True, encoding="ascii", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(r"caf\xe9", result.stdout)
