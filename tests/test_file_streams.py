"""File and binary stream exchange without shell interpolation."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agentrelay.errors import StorageError, ValidationError
from agentrelay.interchange import MAX_FILE, MAX_ITEMS, MAX_TEXT, canonical, digest, read_text
from agentrelay.memory import MemoryRepository
from agentrelay.projects import ProjectRepository
from agentrelay.reviews import ReviewRepository
from agentrelay.storage import connect
from agentrelay.tasks import TaskRepository, TaskRevision
from agentrelay.workspace import initialize
from test_reviews import review_for
from test_tasks import proposal_for


SOURCE = str(Path(__file__).resolve().parents[1] / "src")
CONTENT = 'Café 雪 "quoted" \'literal\'\r\n$variable $(literal text)\nLast line\r\n'


def environment():
    # Deliberately use a narrow text encoding: document bytes must bypass it.
    return dict(os.environ, PYTHONPATH=SOURCE, PYTHONIOENCODING="ascii")


class InterruptedInput:
    def __init__(self, first, error):
        self.first = first
        self.error = error

    def read(self, size):
        if self.first is not None:
            first, self.first = self.first, None
            return first
        raise self.error


class InterruptedOutput(io.BytesIO):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def flush(self):
        raise self.error


class ShortIO(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 7))

    def write(self, data):
        return super().write(data[:7])


class FileStreamTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "workspace with spaces"
        self.root.mkdir()
        self.workspace = initialize(self.root)
        self.project = ProjectRepository(self.workspace).create("Reading list").id
        self.tasks = TaskRepository(self.workspace)
        self.reviews = ReviewRepository(self.workspace)
        self.memory = MemoryRepository(self.workspace)

    def run_cli(self, *args, data=None, code=0):
        result = subprocess.run(
            [sys.executable, "-m", "agentrelay", *map(str, args)],
            cwd=self.root, env=environment(), input=data if data is not None else b"",
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, code, result.stderr.decode("ascii", errors="replace"))
        return result

    def record(self, *args, data=None):
        return json.loads(self.run_cli(*args, data=data).stdout)

    def file(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def task(self):
        return self.tasks.create(self.project, TaskRevision(
            "Reading list", CONTENT, ["Preserve output"], ["Show empty list"], "normal", None,
        ))["task"]["id"]

    def test_file_and_stdin_fields_preserve_history(self):
        body = self.file("memory body.txt", CONTENT.encode())
        memory = self.record("memory", "add", "--project", self.project, "--title", "Notes",
                             "--body-file", body)
        self.assertEqual(memory["body"], CONTENT)
        description = self.file("description.txt", CONTENT.encode())
        requirements = self.file("requirements.json", json.dumps([CONTENT, "Keep output"],
                                                                ensure_ascii=False).encode())
        criteria = self.file("criteria.json", json.dumps([CONTENT], ensure_ascii=False).encode())
        record = self.record("task", "create", "--project", self.project, "--title", "Task",
                             "--description-file", description, "--requirements-file", requirements,
                             "--criteria-file", criteria)
        task = record["task"]["id"]
        self.assertEqual(record["revision"]["description"], CONTENT)
        self.assertEqual(record["revision"]["requirements"], [CONTENT, "Keep output"])
        self.assertEqual(record["revision"]["acceptance_criteria"], [CONTENT])
        frozen = self.tasks.handoff(task, memory_ids=[memory["id"]])
        old_bytes = canonical(frozen)
        self.assertEqual(frozen["payload"]["context"][0]["body"], CONTENT)
        updated = self.record("memory", "update", memory["id"], "--body-file", "-",
                              data=(CONTENT + "Updated\r\n").encode())
        self.assertEqual(updated["body"], CONTENT + "Updated\r\n")
        changed = self.record("task", "update", task, "--description-file", "-",
                              "--requirements-file", requirements, "--criteria-file", criteria,
                              data=(CONTENT + "Task updated\r\n").encode())
        self.assertEqual(changed["revision"]["description"], CONTENT + "Task updated\r\n")
        self.assertEqual(changed["revision"]["revision"], 2)
        self.assertEqual(self.record("task", "show", task, "--revision", "1")["revision"],
                         record["revision"])
        self.assertEqual(canonical(self.tasks.get_handoff(task, 1)), old_bytes)
        new_handoff = self.tasks.handoff(task, memory_ids=[memory["id"]])
        self.assertEqual(new_handoff["payload"]["context"][0]["body"], CONTENT + "Updated\r\n")
        cleared = self.record("task", "update", task, "--requirements-file", "-",
                              "--description-file", self.file("empty.txt", b""),
                              data=b"[]")
        self.assertEqual(cleared["revision"]["requirements"], [])
        self.assertEqual(cleared["revision"]["description"], "")
        criteria_update = self.record("task", "update", task, "--criteria-file", "-",
                                      data=json.dumps([CONTENT, "New criterion"]).encode())
        self.assertEqual(criteria_update["revision"]["acceptance_criteria"], [CONTENT, "New criterion"])
        self.assertEqual(body.read_bytes(), CONTENT.encode())
        with connect(self.workspace.database) as connection:
            saved = connection.execute("SELECT envelope, digest FROM handoffs WHERE id = ?",
                                       (frozen["id"],)).fetchone()
            self.assertEqual(saved["envelope"].encode(), old_bytes)
            self.assertEqual(saved["digest"], digest(frozen))
            self.assertEqual(connection.execute(
                "SELECT body FROM memory_revisions WHERE entry_id = ? AND revision = 1",
                (memory["id"],)).fetchone()[0], CONTENT)

    def test_document_stdout_file_equivalence_and_imports(self):
        task = self.task()
        memory = self.memory.add(self.project, "Notes", CONTENT)
        first = self.run_cli("handoff", "export", task, "--memory", memory["id"], "--out", "-")
        handoff = json.loads(first.stdout)
        self.assertEqual(first.stdout, canonical(handoff))
        self.assertIn(CONTENT.encode().split(b"\r\n")[0].split(b'"')[0], first.stdout)
        self.assertIn(b"Selected memory", first.stderr)
        self.assertEqual(json.loads(first.stderr.split(b"\n", 1)[1])["sha256"], digest(handoff))
        proposal = proposal_for(handoff)
        proposal["payload"]["summary"] = CONTENT
        proposal["created_at"] = "2024-02-29T12:34:56.123456789Z"
        self.assertEqual(self.record("proposal", "import", "-", data=canonical(proposal)), proposal)
        self.assertEqual(self.record("proposal", "import", self.file("proposal.json", canonical(proposal))),
                         proposal)
        first_review = self.run_cli("review", "export", task, "--out", "-")
        request = json.loads(first_review.stdout)
        self.assertEqual(json.loads(first_review.stderr)["sha256"], digest(request))
        baseline = self.workspace.database.read_bytes()
        for command, record in (("handoff", handoff), ("review", request)):
            for format in ("json", "markdown", "text"):
                with self.subTest(command=command, format=format):
                    output = self.root / f"{command}.{format}"
                    file_result = self.run_cli(command, "export", task, "--out", output, "--format", format)
                    streamed = self.run_cli(command, "export", task, "--out", "-", "--format", format)
                    self.assertEqual(streamed.stdout, output.read_bytes())
                    self.assertEqual(json.loads(streamed.stderr), json.loads(file_result.stdout))
                    self.assertEqual(json.loads(streamed.stderr)["id"], record["id"])
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        review = review_for(request)
        review["payload"]["summary"] = CONTENT
        self.assertEqual(self.record("review", "import", "-", data=canonical(review)), review)
        self.assertEqual(self.record("review", "import", self.file("review.json", canonical(review))), review)
        self.assertEqual(self.reviews.decisions(task), [])
        self.assertTrue(self.reviews.compare(proposal["id"])["approval_eligible"])
        self.assertFalse((self.root / "-").exists())

    def test_invalid_field_inputs_and_argument_conflicts(self):
        task = self.task()
        memory = self.memory.add(self.project, "Notes", CONTENT)
        bad = self.file("invalid.txt", b"\xff")
        large = self.file("large.txt", b"x" * (MAX_TEXT + 1))
        empty = self.file("empty.txt", b"")
        nul = self.file("nul.txt", b"text\x00")
        lists = [
            self.file("object.json", b"{}"),
            self.file("many.json", json.dumps(["x"] * (MAX_ITEMS + 1)).encode()),
            self.file("wrong.json", b"[1]"),
            self.file("big-item.json", json.dumps(["x" * (MAX_TEXT + 1)]).encode()),
            self.file("big-list.json", b" " * (MAX_FILE + 1)),
            bad,
        ]
        baseline = self.workspace.database.read_bytes()
        for path in (bad, large, empty, nul, self.root):
            self.run_cli("memory", "update", memory["id"], "--body-file", path, code=2)
        for value in (b"\xff", b"\x00", b"x" * (MAX_TEXT + 1), b""):
            self.run_cli("memory", "add", "--project", self.project, "--title", "Bad",
                         "--body-file", "-", data=value, code=2)
        for path in (bad, large, nul):
            self.run_cli("task", "update", task, "--description-file", path, code=2)
        for path in lists:
            self.run_cli("task", "update", task, "--requirements-file", path, code=2)
            self.run_cli("task", "update", task, "--criteria-file", path, code=2)
        self.run_cli("task", "update", task, "--criteria-file", "-", data=b"[]", code=2)
        for args in (
            ("memory", "update", memory["id"], "--body", "text", "--body-file", bad),
            ("task", "update", task, "--description", "text", "--description-file", bad),
            ("task", "update", task, "--requirement", "text", "--requirements-file", bad),
            ("task", "update", task, "--clear-requirements", "--requirements-file", bad),
            ("task", "update", task, "--criterion", "text", "--criteria-file", bad),
            ("task", "update", task, "--description-file", "-", "--criteria-file", "-"),
        ):
            with self.subTest(args=args):
                self.run_cli(*args, code=2)
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        valid = self.record("memory", "update", memory["id"], "--body-file", "-",
                            data=b"x" * MAX_TEXT)
        self.assertEqual(len(valid["body"]), MAX_TEXT)

    def test_invalid_interchange_streams_are_atomic(self):
        task = self.task()
        proposal = proposal_for(self.tasks.handoff(task))
        self.check_bad_imports("proposal", proposal)
        self.record("proposal", "import", "-", data=canonical(proposal))
        request = self.reviews.request(task)
        review = review_for(request)
        self.check_bad_imports("review", review)
        self.record("review", "import", "-", data=canonical(review))
        changed = json.loads(canonical(review))
        changed["payload"]["summary"] = "Different"
        before = self.workspace.database.read_bytes()
        self.run_cli("review", "import", "-", data=canonical(changed), code=3)
        self.assertEqual(self.workspace.database.read_bytes(), before)

    def check_bad_imports(self, command, record):
        baseline = self.workspace.database.read_bytes()
        for data in (b"\xff", b"", canonical(record)[:-1], b" " * (MAX_FILE + 1),
                     b'{"id":"a","id":"b"}'):
            with self.subTest(command=command, size=len(data)):
                self.run_cli(command, "import", "-", data=data, code=2)
                self.assertEqual(self.workspace.database.read_bytes(), baseline)

    def test_interrupted_streams_and_snapshot_retry(self):
        task = self.task()
        with self.assertRaisesRegex(StorageError, "saved handoff"):
            self.tasks.export(task, InterruptedOutput(BrokenPipeError("closed")))
        handoff = self.tasks.get_handoff(task)
        output = ShortIO()
        self.assertEqual(self.tasks.export(task, output), handoff)
        self.assertEqual(output.getvalue(), canonical(handoff))
        proposal = proposal_for(handoff)
        baseline = self.workspace.database.read_bytes()
        for error in (OSError("read failed"), KeyboardInterrupt()):
            with self.assertRaises(StorageError):
                self.tasks.import_proposal(InterruptedInput(canonical(proposal)[:7], error))
            with self.assertRaises(StorageError):
                read_text(InterruptedInput(b"partial", error), "memory body")
            self.assertEqual(self.workspace.database.read_bytes(), baseline)
        self.assertEqual(self.tasks.import_proposal(ShortIO(canonical(proposal))), proposal)
        with self.assertRaisesRegex(StorageError, "saved review request"):
            self.reviews.export(task, InterruptedOutput(KeyboardInterrupt()))
        request = self.reviews.get_request(proposal["id"])
        output = ShortIO()
        self.assertEqual(self.reviews.export(task, output), request)
        self.assertEqual(output.getvalue(), canonical(request))
        review = review_for(request)
        baseline = self.workspace.database.read_bytes()
        with self.assertRaises(StorageError):
            self.reviews.import_review(InterruptedInput(canonical(review)[:7], OSError("closed")))
        self.assertEqual(self.workspace.database.read_bytes(), baseline)
        self.assertEqual(self.reviews.import_review(ShortIO(canonical(review))), review)
        with self.assertRaises(ValidationError):
            read_text(io.StringIO("text"), "memory body")

    def test_closed_stdout_pipe_returns_retryable_error(self):
        task = self.task()
        memory = self.memory.add(self.project, "Large", "x" * (128 * 1024))
        with subprocess.Popen(
            [sys.executable, "-m", "agentrelay", "handoff", "export", task,
             "--memory", memory["id"], "--out", "-"],
            cwd=self.root, env=environment(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as process:
            process.stdout.close()
            error = process.stderr.read()
            self.assertEqual(process.wait(timeout=30), 1, error)
        handoff = self.tasks.get_handoff(task)
        self.assertIn(handoff["id"].encode(), error)
        self.assertNotIn(b"Traceback", error)
        retry = self.run_cli("handoff", "export", task, "--out", "-")
        self.assertEqual(retry.stdout, canonical(handoff))

    def test_native_shell_binary_redirection(self):
        task = self.task()
        self.file("body input.txt", CONTENT.encode())
        env = dict(environment(), AR_PYTHON=sys.executable, AR_PROJECT=self.project, AR_TASK=task)
        if os.name == "nt":
            shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
            if not shell:
                self.skipTest("PowerShell unavailable")
            script = self.file("exchange.ps1", b'''$ErrorActionPreference = 'Stop'
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay memory add --project %AR_PROJECT% --title Notes --body-file - --format id < "body input.txt" > "memory id.txt""
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$env:AR_MEMORY = (Get-Content "memory id.txt").Trim()
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay handoff export %AR_TASK% --memory %AR_MEMORY% --out - > "handoff stream.json""
exit $LASTEXITCODE
''')
            command = [shell, "-NoProfile", "-NonInteractive", "-File", str(script)]
        else:
            shell = shutil.which("bash")
            if not shell:
                self.skipTest("Bash unavailable")
            script = self.file("exchange.sh", b'''set -eu
memory=$("$AR_PYTHON" -m agentrelay memory add --project "$AR_PROJECT" --title Notes --body-file - --format id < "body input.txt")
"$AR_PYTHON" -m agentrelay handoff export "$AR_TASK" --memory "$memory" --out - > "handoff stream.json"
''')
            command = [shell, str(script)]
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = (self.root / "handoff stream.json").read_bytes()
        handoff = json.loads(data)
        self.assertEqual(handoff["payload"]["context"][0]["body"], CONTENT)
        self.assertEqual(data, canonical(handoff))
        proposal = proposal_for(handoff)
        proposal["payload"]["summary"] = CONTENT
        self.file("proposal input.json", canonical(proposal))
        if os.name == "nt":
            script = self.file("exchange-import.ps1", b'''$ErrorActionPreference = 'Stop'
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay proposal import - < "proposal input.json" > "proposal result.json""
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
cmd.exe --% /d /s /c ""%AR_PYTHON%" -m agentrelay review export %AR_TASK% --out - > "review stream.json""
exit $LASTEXITCODE
''')
            command = [shell, "-NoProfile", "-NonInteractive", "-File", str(script)]
        else:
            script = self.file("exchange-import.sh", b'''set -eu
"$AR_PYTHON" -m agentrelay proposal import - < "proposal input.json" > "proposal result.json"
"$AR_PYTHON" -m agentrelay review export "$AR_TASK" --out - > "review stream.json"
''')
            command = [shell, str(script)]
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.root / "proposal result.json").read_bytes()), proposal)
        request_data = (self.root / "review stream.json").read_bytes()
        request = json.loads(request_data)
        self.assertEqual(request["payload"]["proposal"], proposal)
        self.assertEqual(request_data, canonical(request))
